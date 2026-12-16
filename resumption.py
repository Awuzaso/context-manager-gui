"""
Resumption mechanisms for the Work Context Manager (macOS only).

Captures and closes the open Finder and Firefox windows when a context is
closed, and rebuilds them when it is resumed:

    finder = FinderWindows()                 firefox = FirefoxWindows()
    windows = finder.save_windows()          windows = firefox.save_windows()
    finder.close_windows()                   firefox.close_windows()
    finder.recreate_windows(windows)         firefox.recreate_windows(windows)

close_windows() only closes windows the last save_windows() captured, so a
window that couldn't be saved is never lost. ContextWindows does each step for
both apps at once; it is what the GUI uses.

Both classes use the same plain-dictionary format, frontmost window first, so
the database can store it as JSON (see wcm_store.py):

    {"x": 200, "y": 120, "width": 900, "height": 600,   # screen points
     "minimized": False,
     "tabs": ["https://...", "https://..."],            # or folder paths
     "active_tab": 1}                                   # index into tabs

All calls keep going when one thing fails (say, a deleted folder). Afterwards
the object's `problems` list has a message for each; empty means all went well.
ResumptionError means nothing could be done, e.g. permission was refused.

These calls take seconds (recreating Firefox takes about 0.7 s per tab, and
saving it can wait for Firefox; see save_windows), so a GUI should run them in
a background thread.

Permissions (System Preferences > Security & Privacy > Privacy), granted to
the app that launches Python, such as Terminal or Visual Studio Code:
    Automation      to control Finder and Firefox; macOS asks the first time
    Accessibility   only for Finder *tabs*. Without it, each tab is reopened
                    as its own window.

Try it by hand:
    python3 resumption.py save windows.json
    python3 resumption.py recreate windows.json
"""

import glob
import json
import os
import re
import subprocess
import sys
import time
from urllib.parse import unquote, urlparse


class ResumptionError(Exception):
    """Windows couldn't be saved or recreated at all."""


# ---------------------------------------------------------------- helpers
def _run_script(language, script, *args, timeout=30):
    """Run a script that controls other apps and return what it prints.

    Values are passed as arguments, never pasted into the script, so odd file
    names are harmless.
    """
    try:
        result = subprocess.run(
            ["osascript", "-l", language, "-", *args], input=script, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            universal_newlines=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ResumptionError("The app didn't respond in time")
    if result.returncode != 0:
        error = result.stderr.strip()
        if "-1743" in error:
            raise ResumptionError(
                "macOS blocked the request. Allow it in System Preferences > "
                "Security & Privacy > Privacy > Automation")
        raise ResumptionError(error or "osascript failed")
    return result.stdout


def _run_jxa(script, *args):
    """Run a JavaScript-for-Automation script: run(argv) gets each argument
    as JSON text and must return JSON text."""
    return json.loads(_run_script("JavaScript", script,
                                  *[json.dumps(arg) for arg in args]))


_CLOSE_JS = """
function run(argv) {
    var windows = Application(JSON.parse(argv[0]))[JSON.parse(argv[1])];
    var ids = JSON.parse(argv[2]);
    ids.forEach(function (id) {
        try { windows.byId(id).close(); } catch (e) {}   // already closed
    });
    var left = ids;
    for (var n = 0; n < 30 && left.length; n++) {
        delay(0.1);
        var open = windows.id();
        left = ids.filter(function (id) { return open.indexOf(id) >= 0; });
    }
    return JSON.stringify(left.length);
}
"""


def _close_windows(app, collection, ids):
    """Close windows by id. Returns how many stayed open."""
    return _run_jxa(_CLOSE_JS, app, collection, ids) if ids else 0


def _is_running(process_name):
    return subprocess.run(["pgrep", "-x", process_name],
                          stdout=subprocess.DEVNULL).returncode == 0


_SCREENS_JS = """
function run() {
    ObjC.import("AppKit");
    var screens = $.NSScreen.screens.js;
    var mainHeight = screens[0].frame.size.height;
    // Cocoa measures y upwards from the main screen's bottom edge; window
    // bounds measure it downwards from the top.
    return JSON.stringify(screens.map(function (s) {
        var f = s.visibleFrame;
        return {x: f.origin.x, y: mainHeight - f.origin.y - f.size.height,
                width: f.size.width, height: f.size.height};
    }));
}
"""


def _reachable_bounds(window, screens):
    """The window's saved bounds, or bounds on the main screen if its title
    bar would be off every screen (e.g. an external monitor was unplugged)."""
    bounds = {k: window[k] for k in ("x", "y", "width", "height")}
    for s in screens:
        visible = (min(bounds["x"] + bounds["width"], s["x"] + s["width"])
                   - max(bounds["x"], s["x"]))
        # A little slack above, for full-screen windows under the menu bar.
        if (visible >= 60
                and s["y"] - 30 <= bounds["y"] <= s["y"] + s["height"] - 20):
            return bounds
    main = screens[0]
    return {"x": main["x"] + 40, "y": main["y"] + 40,
            "width": min(bounds["width"], main["width"] - 80),
            "height": min(bounds["height"], main["height"] - 80)}


# ---------------------------------------------------------------- Finder
_FINDER_LIST_JS = """
function run() {
    ObjC.import("CoreGraphics");
    var onscreen = {};
    ObjC.deepUnwrap(ObjC.castRefToObject(
        $.CGWindowListCopyWindowInfo(0, 0))).forEach(function (w) {
        onscreen[w.kCGWindowNumber] = !!w.kCGWindowIsOnscreen;
    });
    var windows = Application("Finder").finderWindows, rows = [];
    for (var i = 0; i < windows.length; i++) {
        var w = windows[i], b = w.bounds(), url = null;
        try { url = w.target().url(); } catch (e) {}  // Recents, AirDrop, ...
        rows.push({id: w.id(), title: w.name(), x: b.x, y: b.y, width: b.width,
                   height: b.height, minimized: w.collapsed(),
                   onscreen: !!onscreen[w.id()], url: url});
    }
    return JSON.stringify(rows);
}
"""

# The tab titles of each tabbed Finder window, left to right, and which tab is
# selected.
_FINDER_TAB_BARS_JS = """
function run() {
    var process = Application("System Events").processes.byName("Finder");
    var bars = [];
    process.windows().forEach(function (w) {
        w.tabGroups().forEach(function (group) {
            bars.push({titles: group.radioButtons.name(),
                       active: group.radioButtons.value().indexOf(true)});
        });
    });
    return JSON.stringify(bars);
}
"""

# These two are AppleScript: Finder rejects paths sent from JavaScript.
_FINDER_OPEN = """
on run argv
    set folderAlias to POSIX file (item 1 of argv) as alias
    tell application "Finder"
        return id of (make new Finder window to folderAlias)
    end tell
end run
"""

_FINDER_SET_FOLDER = """
on run argv
    set folderAlias to POSIX file (item 2 of argv) as alias
    tell application "Finder"
        set target of Finder window id (item 1 of argv as integer) to folderAlias
    end tell
end run
"""

# Presses File > New Tab in Finder. The item is found by its Cmd-T shortcut,
# not its name, so it works in any language.
_FINDER_NEW_TAB_JS = """
function run(argv) {
    var windowId = JSON.parse(argv[0]);
    var finder = Application("Finder");
    finder.activate();
    finder.finderWindows.byId(windowId).index = 1;
    delay(0.3);
    var before = finder.finderWindows.id();
    var process = Application("System Events").processes.byName("Finder");
    var items = process.menuBars[0].menuBarItems[2].menus[0].menuItems;
    var pressed = false;
    for (var i = 0; i < items.length && !pressed; i++) {
        var a = items[i].attributes;
        if (a.byName("AXMenuItemCmdChar").value() === "T" &&
                a.byName("AXMenuItemCmdModifiers").value() === 0) {
            items[i].actions.byName("AXPress").perform();
            pressed = true;
        }
    }
    if (!pressed) throw new Error("Finder has no New Tab menu item");
    for (var n = 0; n < 30; n++) {
        delay(0.1);
        var added = finder.finderWindows.id().filter(function (id) {
            return before.indexOf(id) < 0;
        });
        if (added.length) return JSON.stringify(added[0]);
    }
    throw new Error("Finder didn't open a new tab");
}
"""

_FINDER_PLACE_JS = """
function run(argv) {
    var w = Application("Finder").finderWindows.byId(JSON.parse(argv[0]));
    var b = JSON.parse(argv[1]);
    w.index = 1;                      // also brings this tab to the front
    w.bounds = {x: b.x, y: b.y, width: b.width, height: b.height};
    if (JSON.parse(argv[2])) w.collapsed = true;
    return "true";
}
"""

_ACCESSIBILITY_JS = """
function run() {
    ObjC.import("ApplicationServices");
    return JSON.stringify(!!$.AXIsProcessTrusted());
}
"""


class FinderWindows:
    """Saves, closes and recreates Finder windows. Tabs are folder paths."""

    def __init__(self):
        self.problems = []
        self._saved_ids = []

    def save_windows(self):
        """Describe every open Finder window, frontmost first. Windows that
        don't show a real folder (Recents, AirDrop, searches) are skipped."""
        self.problems = []
        self._saved_ids = []
        rows = _run_jxa(_FINDER_LIST_JS)
        tab_bars = []
        if rows and _run_jxa(_ACCESSIBILITY_JS):
            try:
                tab_bars = _run_jxa(_FINDER_TAB_BARS_JS)
            except ResumptionError as exc:
                self.problems.append(f"Finder's tab order may be off: {exc}")
        windows = self._group_tabs(rows, tab_bars)
        self._saved_ids = [r["id"] for r in rows if self._is_folder(r)]
        return windows

    def close_windows(self):
        """Close the windows captured by the last save_windows()."""
        self.problems = []
        left = _close_windows("Finder", "finderWindows", self._saved_ids)
        self._saved_ids = []
        if left:
            self.problems.append(f"{left} Finder window(s) didn't close")

    @staticmethod
    def _is_folder(row):
        return (row["url"] or "").startswith("file://")

    @staticmethod
    def _group_tabs(rows, tab_bars=()):
        """Turn Finder's window list into windows with tabs.

        Finder reports each tab as a window of its own. Tabs of one window
        share the same bounds, and only the front tab is on screen. `rows` is
        ordered front to back, so the left-to-right order comes from
        `tab_bars` or, failing that, from the order in which the tabs were
        opened.
        """
        groups = []
        for row in rows:
            bounds = (row["x"], row["y"], row["width"], row["height"],
                      row["minimized"])
            group = next(
                (g for g in groups if g["bounds"] == bounds
                 and not (row["onscreen"] and g["has_front"])), None)
            if group is None:
                group = {"bounds": bounds, "has_front": False, "rows": []}
                groups.append(group)
            group["rows"].append(row)
            group["has_front"] = group["has_front"] or row["onscreen"]

        windows = []
        for group in groups:
            # Nothing is on screen if the window is minimized or in another
            # Space. Then the tab bar, if known, says which tab is in front.
            front = next((r for r in group["rows"] if r["onscreen"]),
                         group["rows"][0])
            ordered = sorted(group["rows"], key=lambda r: r["id"])
            titles = sorted(r["title"] for r in ordered)
            bar = next((b for b in tab_bars if sorted(b["titles"]) == titles),
                       None)
            if bar:
                by_title = []
                for title in bar["titles"]:
                    row = next(r for r in ordered if r["title"] == title)
                    ordered.remove(row)
                    by_title.append(row)
                ordered = by_title
                if not front["onscreen"] and bar["active"] >= 0:
                    front = ordered[bar["active"]]

            tabs, active = [], 0
            for row in ordered:
                if not FinderWindows._is_folder(row):
                    continue
                if row is front:
                    active = len(tabs)
                path = unquote(urlparse(row["url"]).path)
                tabs.append(path.rstrip("/") or "/")
            if tabs:
                x, y, width, height, minimized = group["bounds"]
                windows.append({"x": x, "y": y, "width": width,
                                "height": height, "minimized": minimized,
                                "tabs": tabs, "active_tab": active})
        return windows

    def recreate_windows(self, windows):
        """Reopen saved Finder windows."""
        self.problems = []
        if not windows:
            return
        screens = _run_jxa(_SCREENS_JS)
        can_make_tabs = _run_jxa(_ACCESSIBILITY_JS)
        if not can_make_tabs and any(len(w["tabs"]) > 1 for w in windows):
            self.problems.append(
                "Finder tabs were opened as separate windows. To rebuild tabs, "
                "allow this app in System Preferences > Security & Privacy > "
                "Privacy > Accessibility")

        for window in reversed(windows):   # back to front, to keep the order
            try:
                self._recreate_one(window, screens, can_make_tabs)
            except ResumptionError as exc:
                self.problems.append(
                    f"A Finder window couldn't be reopened: {exc}")

    def _recreate_one(self, window, screens, can_make_tabs):
        bounds = _reachable_bounds(window, screens)
        opened = {}   # tab index -> Finder window id
        for index, path in enumerate(window["tabs"]):
            if not os.path.isdir(path):
                self.problems.append(f"Folder no longer exists: {path}")
                continue
            if opened and can_make_tabs:
                last = opened[max(opened)]
                try:
                    tab = _run_jxa(_FINDER_NEW_TAB_JS, last)
                    _run_script("AppleScript", _FINDER_SET_FOLDER,
                                str(tab), path)
                    opened[index] = tab
                    continue
                except ResumptionError as exc:
                    self.problems.append(
                        f"Opened as a window, not a tab: {path} ({exc})")
            opened[index] = int(
                _run_script("AppleScript", _FINDER_OPEN, path))

        # Place the active tab last so it ends up in front, and only then
        # minimize: a minimized window can't switch tabs.
        order = sorted(opened, key=lambda i: i == window["active_tab"])
        for index in order:
            _run_jxa(_FINDER_PLACE_JS, opened[index], bounds,
                     window["minimized"]
                     and (not can_make_tabs or index == order[-1]))


# ---------------------------------------------------------------- Firefox
_FIREFOX_LIST_JS = """
function run() {
    var windows = Application("Firefox").windows, rows = [];
    for (var i = 0; i < windows.length; i++) {
        try {
            var w = windows[i], b = w.bounds(), minimized = w.miniaturized();
            // Skip menus, tooltips and other helper windows.
            if (w.id() > 0 && b.width > 0 && (w.visible() || minimized))
                rows.push({id: w.id(), title: w.name() || "", x: b.x, y: b.y,
                           width: b.width, height: b.height,
                           minimized: minimized});
        } catch (e) {}                // the window closed while we looked
    }
    return JSON.stringify(rows);
}
"""

_FIREFOX_PLACE_JS = """
function run(argv) {
    var w = Application("Firefox").windows.byId(JSON.parse(argv[0]));
    var b = JSON.parse(argv[1]);
    w.bounds = {x: b.x, y: b.y, width: b.width, height: b.height};
    if (JSON.parse(argv[2])) w.miniaturized = true;
    return "true";
}
"""


def _lz4_block_decompress(data, size):
    """Decompress one LZ4 block. Python has no built-in LZ4, and this is all
    Firefox's session file needs."""
    out = bytearray()
    i, end = 0, len(data)
    while i < end:
        token = data[i]
        i += 1
        length = token >> 4
        if length == 15:
            while True:
                extra = data[i]
                i += 1
                length += extra
                if extra != 255:
                    break
        out += data[i:i + length]
        i += length
        if i >= end:          # the last sequence has no match part
            break
        start = len(out) - (data[i] | data[i + 1] << 8)
        i += 2
        if not 0 <= start < len(out):
            raise ValueError("corrupt LZ4 data")
        length = token & 15
        if length == 15:
            while True:
                extra = data[i]
                i += 1
                length += extra
                if extra != 255:
                    break
        length += 4
        while length > 0:     # a match may overlap the bytes it produces
            chunk = out[start:start + length]
            out += chunk
            start += len(chunk)
            length -= len(chunk)
    if len(out) != size:
        raise ValueError("corrupt LZ4 data")
    return bytes(out)


class FirefoxWindows:
    """Saves, closes and recreates Firefox windows. Tabs are web addresses.

    Firefox's scripting support covers window positions but not tabs, so tabs
    are read from the session file Firefox keeps for crash recovery. Firefox
    updates that file about every 15 seconds. Private windows are never in it,
    so they are never saved, nor closed.
    """

    # Firefox writes a change to its session file within this many seconds of
    # the previous write. An older file therefore has no changes pending.
    SETTLE_SECONDS = 18

    APP = "/Applications/Firefox.app"
    PROFILES = os.path.expanduser(
        "~/Library/Application Support/Firefox/Profiles")

    def __init__(self):
        self.problems = []
        self._saved_ids = []

    # -- saving -----------------------------------------------------------
    def save_windows(self, max_wait=40):
        """Describe every open Firefox window, frontmost first.

        Waits until Firefox's session file has caught up: normally somewhere
        between 0 and SETTLE_SECONDS, and at most `max_wait` seconds.
        """
        self.problems = []
        self._saved_ids = []
        if not _is_running("firefox"):
            return []
        started = time.time()
        deadline = time.monotonic() + max_wait
        while True:
            live = [w for w in _run_jxa(_FIREFOX_LIST_JS)
                    if "Private Browsing" not in w["title"]]
            if not live:
                return []
            session, written = self._read_session()
            pairs, up_to_date = self._match(live,
                                            self._session_windows(session))
            # A background tab opened moments ago changes nothing we can see,
            # so also make sure no change can still be waiting to be written.
            settled = (written >= started
                       or time.time() - written > self.SETTLE_SECONDS)
            if (up_to_date and settled) or time.monotonic() >= deadline:
                break
            time.sleep(1)
        if not up_to_date:
            self.problems.append(
                "Firefox hadn't recorded its latest changes yet, so recently "
                "opened tabs may be missing")
        if len(pairs) < len(live):
            self.problems.append(
                f"{len(live) - len(pairs)} Firefox window(s) couldn't be saved")
        self._saved_ids = [lw["id"] for lw, _, certain in pairs if certain]
        return [{"x": lw["x"], "y": lw["y"], "width": lw["width"],
                 "height": lw["height"], "minimized": lw["minimized"],
                 "tabs": sw["tabs"], "active_tab": sw["active_tab"]}
                for lw, sw, _ in pairs]

    def close_windows(self):
        """Close the windows captured by the last save_windows(), except any
        whose tabs may have been out of date."""
        self.problems = []
        left = _close_windows("Firefox", "windows", self._saved_ids)
        self._saved_ids = []
        if left:
            # A page can ask "Leave this page?", e.g. with a half-filled form.
            self.problems.append(f"{left} Firefox window(s) didn't close")

    def _read_session(self):
        """Returns (session data, when Firefox wrote it)."""
        files = glob.glob(os.path.join(
            glob.escape(self.PROFILES), "*", "sessionstore-backups",
            "recovery.jsonlz4"))
        if not files:
            raise ResumptionError("Firefox's session file wasn't found")
        # The running profile is the one being written to.
        path = max(files, key=os.path.getmtime)
        try:
            written = os.path.getmtime(path)
            with open(path, "rb") as f:
                data = f.read()
            if data[:8] != b"mozLz40\0":
                raise ValueError("unexpected file format")
            size = int.from_bytes(data[8:12], "little")
            return json.loads(_lz4_block_decompress(data[12:], size)), written
        except (OSError, ValueError, IndexError) as exc:
            raise ResumptionError(
                f"Firefox's session file couldn't be read: {exc}")

    @staticmethod
    def _session_windows(session):
        """Reduce Firefox's session data to the parts we need."""
        windows = []
        for w in session.get("windows", []):
            if w.get("isPrivate") or w.get("isPopup"):
                continue
            tabs, active, title = [], 0, ""
            for number, tab in enumerate(w.get("tabs", []), start=1):
                if tab.get("hidden"):
                    continue
                entries = tab.get("entries") or [{"url": "about:newtab"}]
                # `index` is the 1-based position in the tab's back/forward
                # history.
                position = min(max(tab.get("index", 1), 1), len(entries))
                entry = entries[position - 1]
                if number == w.get("selected", 1):
                    active, title = len(tabs), entry.get("title", "")
                tabs.append(entry["url"])
            if tabs:
                windows.append({
                    "tabs": tabs, "active_tab": active, "title": title,
                    "bounds": (w.get("screenX"), w.get("screenY"),
                               w.get("width"), w.get("height"))})
        return windows

    @staticmethod
    def _match(live, session):
        """Pair open windows with session windows, by the front tab's title
        and then by position. Returns (pairs, whether the session looks up to
        date), each pair being (open window, session window, whether the
        match is certain)."""
        def same_title(lw, sw):
            if not sw["title"]:
                return False
            return lw["title"].startswith(sw["title"])

        def same_bounds(lw, sw):
            return sw["bounds"] == (lw["x"], lw["y"], lw["width"],
                                    lw["height"])

        def blank(lw, sw):
            # An empty tab has no title to compare. The window is then called
            # "Mozilla Firefox" or "<profile name> — Mozilla Firefox"; the
            # latter could also be a page's title, so check its position too.
            return (sw["tabs"][sw["active_tab"]].startswith("about:")
                    and (lw["title"].startswith("Mozilla Firefox")
                         or (lw["title"].endswith("Mozilla Firefox")
                             and same_bounds(lw, sw))))

        found = {}                                  # live index -> session
        remaining = list(session)

        def pair_up(test):
            for i, lw in enumerate(live):
                if i not in found:
                    match = next((sw for sw in remaining if test(lw, sw)), None)
                    if match is not None:
                        found[i] = match
                        remaining.remove(match)

        pair_up(lambda lw, sw: same_title(lw, sw) and same_bounds(lw, sw))
        pair_up(same_title)
        pair_up(blank)
        certain = set(found)
        up_to_date = len(found) == len(live) == len(session)
        # Same place but another title: the same window, showing a newer page.
        pair_up(same_bounds)
        return [(live[i], found[i], i in certain)
                for i in sorted(found)], up_to_date

    # -- recreating -------------------------------------------------------
    def recreate_windows(self, windows):
        """Reopen saved Firefox windows.

        Avoid using Firefox while this runs: new tabs go to whichever Firefox
        window was used last.
        """
        self.problems = []
        if not windows:
            return
        if not os.path.isdir(self.APP):
            raise ResumptionError(f"Firefox isn't installed at {self.APP}")
        screens = _run_jxa(_SCREENS_JS)
        for window in reversed(windows):   # back to front, to keep the order
            try:
                self._recreate_one(window, screens)
            except ResumptionError as exc:
                self.problems.append(
                    f"A Firefox window couldn't be reopened fully: {exc}")

    def _recreate_one(self, window, screens):
        # An address always starts with a scheme such as "https:". Anything
        # else could be mistaken for a command-line option.
        tabs = [(i == window["active_tab"], url)
                for i, url in enumerate(window["tabs"])
                if re.match(r"[A-Za-z][A-Za-z0-9+.-]*:", url)]
        if not tabs:
            raise ResumptionError("it has no usable tabs")
        window_id = self._open_window(tabs[0][1])
        for is_active, url in tabs[1:]:
            # Background tabs keep the order without stealing the front spot.
            self._send("--new-tab" if is_active else "--url-background", url)
        _run_jxa(_FIREFOX_PLACE_JS, window_id,
                 _reachable_bounds(window, screens), window["minimized"])

    def _open_window(self, url, timeout=30):
        """Open a window showing `url` and return its id once it exists."""
        if _is_running("firefox"):
            before = {w["id"] for w in _run_jxa(_FIREFOX_LIST_JS)}
            self._send("--new-window", url)
        else:
            before = set()
            subprocess.run(["open", "-a", self.APP, "--args",
                            "--new-window", url])
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            time.sleep(0.3)
            if not _is_running("firefox"):
                continue
            # Frontmost first, so this is the newest window.
            for w in _run_jxa(_FIREFOX_LIST_JS):
                if w["id"] not in before:
                    return w["id"]
        raise ResumptionError("Firefox didn't open a window in time")

    def _send(self, option, url):
        """Ask the running Firefox to open `url`."""
        try:
            subprocess.run(
                [os.path.join(self.APP, "Contents/MacOS/firefox"), option, url],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=30, check=True)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ResumptionError(f"Firefox didn't accept a tab ({exc})")


# ---------------------------------------------------------------- both apps
class ContextWindows:
    """Does each step for Finder and Firefox together. If one app fails, the
    other is still handled and `problems` says what went wrong."""

    def __init__(self):
        self.apps = {"finder": FinderWindows(), "firefox": FirefoxWindows()}
        self.problems = []

    def _for_each(self, names, step):
        self.problems, results = [], {}
        for name in names:
            try:
                results[name] = step(self.apps[name], name)
                self.problems += self.apps[name].problems
            except ResumptionError as exc:
                self.problems.append(f"{name.capitalize()}: {exc}")
        return results

    def save_windows(self):
        """{"finder": [...], "firefox": [...]}, without any app that
        couldn't be read."""
        return self._for_each(self.apps, lambda app, _: app.save_windows())

    def close_windows(self):
        """Close what the last save_windows() captured."""
        self._for_each(self.apps, lambda app, _: app.close_windows())

    def recreate_windows(self, saved):
        self._for_each([name for name in self.apps if saved.get(name)],
                       lambda app, name: app.recreate_windows(saved[name]))


# ---------------------------------------------------------------- try it out
def _main(argv):
    if len(argv) != 3 or argv[1] not in ("save", "recreate"):
        sys.exit("Usage: python3 resumption.py save|recreate FILE.json")
    windows = ContextWindows()
    if argv[1] == "save":
        saved = windows.save_windows()
        with open(argv[2], "w") as f:
            json.dump(saved, f, indent=2)
        for name, app_windows in saved.items():
            print(f"{name}: saved {len(app_windows)} window(s), "
                  f"{sum(len(w['tabs']) for w in app_windows)} tab(s)")
    else:
        with open(argv[2]) as f:
            saved = json.load(f)
        windows.recreate_windows(saved)
    for problem in windows.problems:
        print(problem)


if __name__ == "__main__":
    _main(sys.argv)
