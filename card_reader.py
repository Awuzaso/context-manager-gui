"""
Card reader for the Work Context Manager: an Arduino with a PN532 RFID/NFC
board, read over USB serial. Replaces the old serialHandler.py.

    reader = CardReader()
    reader.start()                 # connects in a background thread
    for kind, value in reader.poll():          # call this regularly
        ...
    reader.stop()

poll() never waits. It returns what happened since the last call:

    ("connected", "/dev/cu.usbmodem1101")   the reader is answering
    ("placed", "04A23B1C")                  a card was put on the reader
    ("removed", "04A23B1C")                 it was lifted (about 2.5 s ago)
    ("disconnected", "why")                 no reader, unplugged, ... ;
                                            call start() to try again

Swapping cards quickly gives a second "placed" without a "removed".

What the Arduino sketch (arduino/readMifare_WSDM_vers_w_LED_2020) sends, at
9600 baud:
    0x04 0xA2 0x3B 0x1C     a card was placed; sent once, not repeated
    TIMEOUT!                no card in reach; repeated several times a second
    XXXXXX                  the card was lifted

Needs pyserial:  python3 -m pip install pyserial

Try the reader by hand:
    python3 card_reader.py              # finds the Arduino itself
    python3 card_reader.py PORT
"""

import queue
import re
import sys
import threading
import time

try:
    import serial
    from serial.tools import list_ports
except ImportError:
    serial = None

BAUD_RATE = 9600

# USB vendor ids: Arduino (two), then the serial chips found on clones
# (CH340, FTDI, CP210x).
ARDUINO_VENDORS = (0x2341, 0x2A03)
CLONE_VENDORS = (0x1A86, 0x0403, 0x10C4)


class CardReaderError(Exception):
    """The card reader can't be used; the message says why."""


class CardTracker:
    """Turns the sketch's lines into "placed" and "removed" events.

    A single failed read makes the sketch report the card as lifted and then,
    about 1.7 s later, as placed again. Acting on that would close someone's
    context, so a card only counts as removed once it has stayed away for
    REMOVED_AFTER seconds.
    """

    REMOVED_AFTER = 2.5

    def __init__(self):
        self.uid = None             # the card on the reader
        self._missing_since = None
        self._lift_reported = False

    def feed(self, line, now):
        """Returns (whether the sketch sent this line, events)."""
        uid = self._parse_uid(line)
        if uid:
            self._missing_since, self._lift_reported = None, False
            if uid == self.uid:
                return True, []     # a failed read, not a new card
            self.uid = uid
            return True, [("placed", uid)]
        if line not in ("TIMEOUT!", "XXXXXX"):
            return False, []
        if self.uid and self._missing_since is None:
            self._missing_since = now
        self._lift_reported = self._lift_reported or line == "XXXXXX"
        return True, self._check_removed(now, True)

    def tick(self, now):
        """Call when nothing was received. (Some versions of the Arduino
        library don't print TIMEOUT!, so XXXXXX may be the last line.)"""
        return self._check_removed(now, self._lift_reported)

    def _check_removed(self, now, still_missing):
        if (self._missing_since is None or not still_missing
                or now - self._missing_since < self.REMOVED_AFTER):
            return []
        uid, self.uid = self.uid, None
        self._missing_since, self._lift_reported = None, False
        return [("removed", uid)]

    @staticmethod
    def _parse_uid(line):
        """'0x04 0xA2 0x3B 0x1C' -> '04A23B1C', or None."""
        if not re.fullmatch(r"0x[0-9A-Fa-f]{2}( 0x[0-9A-Fa-f]{2})*", line):
            return None
        digits = line.replace("0x", "").replace(" ", "").upper()
        # Card ids are 4, 7 or 10 bytes; anything else is a broken line.
        return digits if len(digits) in (8, 14, 20) else None


def find_port():
    """The serial port of the connected Arduino."""
    def rank(port):
        if port.vid in ARDUINO_VENDORS:
            return 0
        if port.vid in CLONE_VENDORS:
            return 1
        # How the old app recognised it.
        if "IOUSBHostDevice" in (port.description or ""):
            return 2
        return None

    ports = [p for p in list_ports.comports() if rank(p) is not None]
    if not ports:
        raise CardReaderError("No card reader found. Is it plugged in?")
    return min(ports, key=rank).device


class CardReader:
    # Opening the port restarts the Arduino, which then needs about 4 s.
    ANSWER_TIMEOUT = 10

    def __init__(self, port=None):
        """Without a port, the Arduino is looked up at each start()."""
        self._port = port
        self._thread = None
        self._stop = threading.Event()
        self._events = queue.Queue()

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        # New ones each time, so an earlier connection can't interfere.
        self._stop, self._events = threading.Event(), queue.Queue()
        self._thread = threading.Thread(
            target=self._run, args=(self._stop, self._events.put), daemon=True)
        self._thread.start()

    def stop(self):
        """Disconnect. Nothing more is reported afterwards."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1)
            self._thread = None
        self._events = queue.Queue()

    def poll(self):
        events = []
        while True:
            try:
                events.append(self._events.get_nowait())
            except queue.Empty:
                return events

    # -- background thread ------------------------------------------------
    def _run(self, stop, report):
        try:
            self._listen(stop, report)
        except CardReaderError as exc:
            report(("disconnected", str(exc)))
        except Exception as exc:   # pyserial raises several kinds
            print(f"[Scanner] {type(exc).__name__}: {exc}")
            report(("disconnected", "Lost the connection to the card reader"))

    def _listen(self, stop, report):
        if serial is None:
            raise CardReaderError(
                "The card reader needs pyserial. Install it with: "
                f"{sys.executable} -m pip install pyserial")
        port = self._port or find_port()
        try:
            connection = serial.Serial(port, BAUD_RATE, timeout=0.2,
                                       exclusive=True)
        except (OSError, ValueError) as exc:   # includes SerialException
            print(f"[Scanner] {exc}")
            raise CardReaderError(
                f"Couldn't open {port}. Is another app, such as Arduino's "
                "Serial Monitor, using it?")

        tracker, buffer, answered = CardTracker(), b"", False
        with connection:
            opened = time.monotonic()
            while not stop.is_set():
                # Waits up to 0.2 s for the first byte, then takes the rest.
                buffer += connection.read(connection.in_waiting or 1)
                *lines, buffer = buffer.split(b"\n")
                buffer = buffer[-200:]      # in case a newline never comes
                now = time.monotonic()
                events = []
                for line in lines:
                    text = line.decode("ascii", errors="replace").strip()
                    known, found = tracker.feed(text, now)
                    if known and not answered:
                        answered = True
                        events.append(("connected", port))
                    events += found
                events += tracker.tick(now)
                for event in events:
                    report(event)
                if not answered and now - opened > self.ANSWER_TIMEOUT:
                    raise CardReaderError(
                        f"Nothing heard from the card reader on {port}. Is "
                        "the WCM sketch on the Arduino?")


# ---------------------------------------------------------------- try it out
def _main(argv):
    reader = CardReader(argv[1] if len(argv) > 1 else None)
    reader.start()
    print("Connecting... (Ctrl-C stops)")
    try:
        while True:
            for kind, value in reader.poll():
                print(f"{time.strftime('%H:%M:%S')}  {kind}: {value}")
                if kind == "disconnected":
                    return
            time.sleep(0.1)
    except KeyboardInterrupt:
        reader.stop()


if __name__ == "__main__":
    _main(sys.argv)
