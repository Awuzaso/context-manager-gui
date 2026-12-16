"""Tests for card_reader and the card handling in the GUI.
Run with:  python3 -m unittest -v test_card_reader

No hardware is needed: a virtual serial port plays the Arduino. Finder and
Firefox windows are never touched.
"""

import contextlib
import io
import os
import time
import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest import mock

import card_reader
import context_manager_gui as gui
from card_reader import CardReader, CardReaderError, CardTracker, find_port
from context_manager_gui import ContextManagerApp
from wcm_store import ContextStore

LINE_A, A = "0x04 0xA2 0x3B 0x1C", "04A23B1C"
LINE_B, B = "0x04 0x11 0x22 0x33 0x44 0x55 0x66", "04112233445566"


class TestTracker(unittest.TestCase):
    def events(self, *timed_lines):
        tracker = CardTracker()
        return [event for now, line in timed_lines
                for event in (tracker.tick(now) if line is None
                              else tracker.feed(line, now)[1])]

    def test_place_and_lift(self):
        self.assertEqual(
            self.events((0, "TIMEOUT!"), (1, LINE_A), (5, "TIMEOUT!"),
                        (6, "XXXXXX"), (6, ""), (7, "TIMEOUT!"),
                        (7.6, "TIMEOUT!"), (8, "TIMEOUT!")),
            [("placed", A), ("removed", A)])

    def test_one_failed_read_is_not_a_lift(self):
        self.assertEqual(
            self.events((0, LINE_A), (5, "TIMEOUT!"), (6, "XXXXXX"),
                        (6.7, LINE_A), (20, None)),
            [("placed", A)])

    def test_swapping_cards(self):
        self.assertEqual(
            self.events((0, LINE_A), (5, "TIMEOUT!"), (6, "XXXXXX"),
                        (6.7, LINE_B), (20, None)),
            [("placed", A), ("placed", B)])

    def test_library_that_doesnt_print_timeouts(self):
        self.assertEqual(
            self.events((0, LINE_A), (6, "XXXXXX"), (7, None), (9, None)),
            [("placed", A), ("removed", A)])

    def test_broken_lines_are_ignored(self):
        for line in ("", "��0x04 0xA2", "0x04 0xA2", "0x04 0xA2 0x3",
                     "Found PN532", "TIMEO"):
            self.assertEqual(CardTracker().feed(line, 0), (False, []), line)


@unittest.skipIf(card_reader.serial is None, "pyserial isn't installed")
class TestCardReader(unittest.TestCase):
    def setUp(self):
        self.arduino, port_fd = os.openpty()
        self.addCleanup(os.close, port_fd)
        self.port = os.ttyname(port_fd)
        self.reader = CardReader(self.port)
        self.addCleanup(self.reader.stop)
        self.seen = []
        quiet = contextlib.redirect_stdout(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def send(self, data):
        os.write(self.arduino, data)

    def wait_for(self, count):
        deadline = time.monotonic() + 5
        while len(self.seen) < count and time.monotonic() < deadline:
            self.seen += self.reader.poll()
            time.sleep(0.01)
        return self.seen

    def test_reads_cards_from_the_port(self):
        with mock.patch.object(CardTracker, "REMOVED_AFTER", 0.3):
            self.reader.start()
            time.sleep(0.3)
            self.send(b"TIMEOUT!\r\n")
            self.assertEqual(self.wait_for(1), [("connected", self.port)])
            self.send(b"0x04 0xA2 ")         # a line may come in pieces
            time.sleep(0.3)
            self.send(b"0x3B 0x1C\r\n\n")
            self.assertEqual(self.wait_for(2)[1:], [("placed", A)])
            self.send(b"TIMEOUT!\r\nXXXXXX\n\r\n")
            self.assertEqual(self.wait_for(3)[2:], [("removed", A)])
        os.close(self.arduino)               # unplugged
        self.assertEqual(self.wait_for(4)[3][0], "disconnected")

    def test_can_be_stopped_and_started_again(self):
        for _ in range(2):
            self.seen = []
            self.reader.start()
            time.sleep(0.3)
            self.send(b"TIMEOUT!\r\n")
            self.assertEqual(self.wait_for(1), [("connected", self.port)])
            self.reader.stop()
            self.assertEqual(self.reader.poll(), [])
        os.close(self.arduino)

    def test_silent_device_is_reported(self):
        self.reader.ANSWER_TIMEOUT = 0.3
        self.reader.start()
        self.send(b"Hello from another sketch\r\n")
        (event,) = self.wait_for(1)
        self.assertEqual(event[0], "disconnected")
        self.assertIn("Nothing heard", event[1])
        os.close(self.arduino)

    def test_port_that_cant_be_opened(self):
        self.reader = CardReader("/dev/does-not-exist")
        self.reader.start()
        (event,) = self.wait_for(1)
        self.assertIn("Couldn't open", event[1])
        os.close(self.arduino)

    def test_finds_the_arduino_among_other_ports(self):
        def port(device, vid, description="n/a"):
            return SimpleNamespace(device=device, vid=vid,
                                   description=description)
        ports = [port("bluetooth", None), port("clone", 0x1A86),
                 port("uno", 0x2341), port("modem", 0x9999)]
        with mock.patch.object(card_reader.list_ports, "comports",
                               side_effect=lambda: ports):
            self.assertEqual(find_port(), "uno")
            ports = ports[:2]
            self.assertEqual(find_port(), "clone")
            ports = [port("old", None, "IOUSBHostDevice")]
            self.assertEqual(find_port(), "old")
            ports = [port("bluetooth", None), port("modem", 0x9999)]
            with self.assertRaises(CardReaderError):
                find_port()
        os.close(self.arduino)


class FakeReader:
    def __init__(self):
        self.events = []

    def start(self):
        self.events = [("connected", "port")]

    def stop(self):
        self.events = []

    def poll(self):
        events, self.events = self.events, []
        return events


class FakeWindows:
    """Takes a moment to do each step, like the real ContextWindows."""

    def __init__(self):
        self.log, self.problems = [], []

    def _step(self, name):
        time.sleep(0.15)
        self.log.append(name)

    def save_windows(self):
        self._step("save")
        return {"finder": [{"tabs": ["/"]}]}

    def close_windows(self):
        self._step("close")

    def recreate_windows(self, saved):
        self._step("reopen")


class TestCardsInTheGui(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"no display: {exc}")
        self.root.withdraw()
        # Not needed here, and it requires a special kind of window.
        no_dnd = mock.patch.object(gui, "DND_AVAILABLE", False)
        no_dnd.start()
        self.addCleanup(no_dnd.stop)
        quiet = contextlib.redirect_stdout(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)
        self.store = ContextStore(":memory:")
        self.thesis = self.store.add_context("Thesis")
        self.grading = self.store.add_context("Grading")
        self.store.associate_card(self.thesis.id, A)
        self.store.associate_card(self.grading.id, B)
        self.reader, self.windows = FakeReader(), FakeWindows()
        self.app = ContextManagerApp(self.root, self.store, self.windows,
                                     self.reader)
        self.addCleanup(self.app.on_quit)
        self.app.on_connect()
        self.settle()

    def settle(self):
        """Let the GUI run until it has nothing left to do."""
        started = idle_since = time.monotonic()
        while time.monotonic() - idle_since < 0.25:
            # Not update(): on macOS Tk can redraw hidden windows forever, and
            # update() waits for that to end.
            for _ in range(50):
                self.root.dooneevent(tk._tkinter.DONT_WAIT)
            if self.app._busy or self.reader.events:
                idle_since = time.monotonic()
            self.assertLess(time.monotonic() - started, 10, "GUI is stuck")
            time.sleep(0.01)

    def card(self, kind, uid, settle=True):
        self.reader.events.append((kind, uid))
        if settle:
            self.settle()

    def active(self):
        return self.app.current_context if self.app.context_active else None

    def status(self):
        return self.app.status_msg["text"]

    def test_placing_a_card_activates_its_context(self):
        self.card("placed", B)
        self.assertEqual(self.active(), "Grading")
        self.assertEqual(self.app.context_tree.selection(),
                         (str(self.grading.id),))
        self.card("placed", A)          # swapping closes the first one
        self.assertEqual(self.active(), "Thesis")
        self.assertEqual(self.windows.log, ["save", "close"])
        self.card("placed", B)
        self.assertEqual(self.active(), "Grading")
        self.assertEqual(self.windows.log[2:], ["save", "close", "reopen"])

    def test_lifting_asks_first(self):
        self.card("placed", A)
        self.card("removed", A)
        self.assertEqual(self.active(), "Thesis")
        self.assertIsNotNone(self.app._lift_dialog)
        self.app._dismiss_lift_dialog()         # "Keep Open"
        self.settle()
        self.assertEqual(self.active(), "Thesis")
        self.card("placed", A)
        self.card("removed", A)
        self.app.on_close_context()             # "Close Context"
        self.settle()
        self.assertIsNone(self.app._lift_dialog)
        self.assertIsNone(self.active())

    def test_putting_the_card_back_withdraws_the_question(self):
        self.card("placed", A)
        self.card("removed", A)
        self.card("placed", A)
        self.assertIsNone(self.app._lift_dialog)
        self.assertEqual(self.active(), "Thesis")
        self.assertEqual(self.windows.log, [])

    def test_lifting_with_the_pop_up_off_closes(self):
        self.app.popup_var.set(False)
        self.card("placed", A)
        self.card("removed", A)
        self.assertIsNone(self.active())
        self.assertEqual(self.windows.log, ["save", "close"])

    def test_lifting_another_contexts_card_changes_nothing(self):
        self.app.popup_var.set(False)
        self.card("placed", A)
        self.store.disassociate_card(A)
        self.card("removed", A)
        self.assertEqual(self.active(), "Thesis")

    def test_card_tapped_while_windows_are_closing_still_switches(self):
        self.card("placed", A)
        self.app.on_close_context()
        self.card("placed", B, settle=False)
        self.card("removed", B)
        self.assertEqual(self.active(), "Grading")
        self.assertIsNotNone(self.app._lift_dialog)

    def test_associate_and_disassociate(self):
        self.app.context_tree.selection_set(str(self.thesis.id))
        self.settle()
        self.app.on_activate_context()
        self.app.on_associate_card()
        self.assertIn("Place a card", self.status())
        name, new = self.active(), "0A0B0C0D"
        self.card("placed", new)
        self.assertIn("New card", self.status())
        self.assertEqual(self.active(), name)
        self.app.on_associate_card()
        self.assertEqual(self.store.context_for_card(new).name, name)
        self.app.on_disassociate_card()
        self.assertIsNone(self.store.context_for_card(new))
        self.app.on_disassociate_card()
        self.assertIn("isn't associated", self.status())

    def test_card_of_another_context_cant_be_taken_over(self):
        self.card("placed", A)
        self.store.disassociate_card(A)
        self.store.associate_card(self.grading.id, A)
        self.app.on_associate_card()
        self.assertIn("belongs to Grading", self.status())
        self.assertEqual(self.store.context_for_card(A).name, "Grading")

    def test_losing_the_reader_keeps_the_context_open(self):
        self.app.popup_var.set(False)
        self.card("placed", A)
        self.card("disconnected", "Lost the connection")
        self.assertEqual(self.active(), "Thesis")
        self.assertFalse(self.app.scanner_on)
        self.assertEqual(self.app.connect_btn["text"], "Connect")
        self.assertEqual(self.status(), "Lost the connection")


if __name__ == "__main__":
    unittest.main()
