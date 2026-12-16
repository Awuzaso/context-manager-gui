"""Tests for resumption.  Run with:  python3 -m unittest -v test_resumption

These cover the logic only, using made-up data: no windows are opened and
neither Finder nor Firefox is contacted.
"""

import time
import unittest
from unittest import mock

import resumption
from resumption import (ContextWindows, FinderWindows, FirefoxWindows,
                        ResumptionError, _lz4_block_decompress,
                        _reachable_bounds)

MAIN = {"x": 0, "y": 25, "width": 1440, "height": 875}


def finder_row(id, name, onscreen=True, minimized=False, x=0, url=None):
    return {"id": id, "title": name, "x": x, "y": 50, "width": 800,
            "height": 400, "minimized": minimized, "onscreen": onscreen,
            "url": f"file:///f/{name}/" if url is None else url}


class TestFinderTabs(unittest.TestCase):
    def group(self, rows, *bars):
        return [(w["tabs"], w["active_tab"])
                for w in FinderWindows._group_tabs(rows, bars)]

    def test_tabs_follow_the_tab_bar_not_the_stacking_order(self):
        rows = [finder_row(3, "b"), finder_row(1, "a", False),
                finder_row(2, "c", False)]
        bar = {"titles": ["c", "b", "a"], "active": 1}
        self.assertEqual(self.group(rows, bar),
                         [(["/f/c", "/f/b", "/f/a"], 1)])

    def test_without_a_tab_bar_uses_the_order_opened(self):
        rows = [finder_row(2, "b"), finder_row(1, "a", False),
                finder_row(3, "c", False)]
        self.assertEqual(self.group(rows), [(["/f/a", "/f/b", "/f/c"], 1)])

    def test_minimized_window_takes_front_tab_from_the_tab_bar(self):
        rows = [finder_row(i, n, False, True)
                for i, n in enumerate("abc", start=1)]
        bar = {"titles": ["a", "b", "c"], "active": 2}
        self.assertEqual(self.group(rows, bar),
                         [(["/f/a", "/f/b", "/f/c"], 2)])

    def test_visible_windows_in_the_same_place_are_not_tabs(self):
        rows = [finder_row(2, "b"), finder_row(1, "a")]
        self.assertEqual(self.group(rows), [(["/f/b"], 0), (["/f/a"], 0)])

    def test_windows_without_a_real_folder_are_skipped(self):
        rows = [finder_row(1, "Recents", url=""), finder_row(2, "a", x=9)]
        self.assertEqual(self.group(rows), [(["/f/a"], 0)])

    def test_paths_are_decoded(self):
        rows = [finder_row(1, "x", url="file:///f/50%25%20n%C3%A1me%20%231/")]
        self.assertEqual(self.group(rows), [(["/f/50% náme #1"], 0)])
        self.assertEqual(self.group([finder_row(1, "x", url="file:///")]),
                         [(["/"], 0)])


class TestFirefoxSession(unittest.TestCase):
    @staticmethod
    def tab(url, title="", **extra):
        return dict(entries=[{"url": url, "title": title}], index=1, **extra)

    def test_reads_current_page_and_selected_tab(self):
        history = {"entries": [{"url": "https://old", "title": "Old"},
                               {"url": "https://now", "title": "Now"}],
                   "index": 2}
        session = {"windows": [{"selected": 2, "screenX": 1, "screenY": 2,
                                "width": 3, "height": 4,
                                "tabs": [self.tab("https://a"), history]}]}
        (window,) = FirefoxWindows._session_windows(session)
        self.assertEqual(window, {"tabs": ["https://a", "https://now"],
                                  "active_tab": 1, "title": "Now",
                                  "bounds": (1, 2, 3, 4)})

    def test_hidden_tabs_dont_shift_the_active_tab(self):
        session = {"windows": [{"selected": 3, "tabs": [
            self.tab("https://a"), self.tab("https://h", hidden=True),
            self.tab("https://b", "B")]}]}
        (window,) = FirefoxWindows._session_windows(session)
        self.assertEqual((window["tabs"], window["active_tab"]),
                         (["https://a", "https://b"], 1))

    def test_private_and_popup_windows_are_left_out(self):
        tabs = [self.tab("https://a")]
        session = {"windows": [{"tabs": tabs, "isPrivate": True},
                               {"tabs": tabs, "isPopup": True}]}
        self.assertEqual(FirefoxWindows._session_windows(session), [])

    def test_empty_tab(self):
        session = {"windows": [{"selected": 1, "tabs": [{"entries": []}]}]}
        (window,) = FirefoxWindows._session_windows(session)
        self.assertEqual(window["tabs"], ["about:newtab"])


class TestFirefoxMatching(unittest.TestCase):
    @staticmethod
    def live(title, x=0):
        return {"title": title, "x": x, "y": 0, "width": 9, "height": 9}

    @staticmethod
    def saved(title, x=0, url="https://a"):
        return {"title": title, "tabs": [url], "active_tab": 0,
                "bounds": (x, 0, 9, 9)}

    def test_same_titles_are_told_apart_by_position(self):
        a, b = self.saved("Inbox", 1), self.saved("Inbox", 2)
        pairs, fresh = FirefoxWindows._match(
            [self.live("Inbox", 2), self.live("Inbox", 1)], [a, b])
        self.assertEqual([s for _, s, _ in pairs], [b, a])
        self.assertTrue(fresh)

    def test_moved_window_still_matches(self):
        pairs, fresh = FirefoxWindows._match(
            [self.live("Inbox", 500)], [self.saved("Inbox", 1)])
        self.assertEqual(len(pairs), 1)
        self.assertTrue(fresh)

    def test_changed_page_is_paired_by_position_but_not_up_to_date(self):
        pairs, fresh = FirefoxWindows._match(
            [self.live("New page", 1)], [self.saved("Old page", 1)])
        self.assertEqual([certain for _, _, certain in pairs], [False])
        self.assertFalse(fresh)

    def test_unknown_window_is_never_given_another_windows_tabs(self):
        pairs, fresh = FirefoxWindows._match(
            [self.live("New", 1)], [self.saved("Other", 2)])
        self.assertEqual(pairs, [])
        self.assertFalse(fresh)

    def test_blank_window(self):
        pairs, fresh = FirefoxWindows._match(
            [self.live("Mozilla Firefox", 5)],
            [self.saved("", 1, "about:newtab")])
        self.assertEqual(len(pairs), 1)
        self.assertTrue(fresh)

    def test_blank_window_titled_with_the_profile_name(self):
        live = [self.live("Work — Mozilla Firefox", 5)]
        blank = self.saved("about:blank", 5, "about:blank")
        pairs, fresh = FirefoxWindows._match(live, [blank])
        self.assertEqual([certain for _, _, certain in pairs], [True])
        self.assertTrue(fresh)
        elsewhere = dict(blank, bounds=(1, 0, 9, 9))
        self.assertEqual(FirefoxWindows._match(live, [elsewhere]), ([], False))


class TestFirefoxSaveAndClose(unittest.TestCase):
    """save_windows() and close_windows() against a pretend Firefox."""

    def setUp(self):
        self.firefox = FirefoxWindows()
        self.closed = []
        self.live = []
        self.sessions = []      # (data, time written), the last one repeats
        self.reads = 0
        for target, name, fake in [
                (resumption, "_is_running", lambda _: True),
                (resumption, "_run_jxa", lambda *_: self.live),
                (resumption, "_close_windows", self.close),
                (resumption.time, "sleep", lambda _: None),
                (self.firefox, "_read_session", self.read)]:
            patch = mock.patch.object(target, name, side_effect=fake)
            patch.start()
            self.addCleanup(patch.stop)

    def close(self, app, collection, ids):
        self.closed += ids
        return 0

    def read(self):
        self.reads += 1
        return (self.sessions.pop(0) if len(self.sessions) > 1
                else self.sessions[0])

    @staticmethod
    def window(id, title, x=0):
        return {"id": id, "title": title, "x": x, "y": 0, "width": 9,
                "height": 9, "minimized": False}

    @staticmethod
    def session(*windows):
        return {"windows": [
            {"selected": 1, "screenX": x, "screenY": 0, "width": 9,
             "height": 9, "tabs": [{"entries": [{"url": u, "title": title}]}
                                   for u in urls]}
            for title, x, urls in windows]}

    def test_saves_then_closes_exactly_those_windows(self):
        self.live = [self.window(1, "A"), self.window(2, "B", 5)]
        self.sessions = [(self.session(("A", 0, ["https://a"]),
                                       ("B", 5, ["https://b"])), 0)]
        saved = self.firefox.save_windows()
        self.assertEqual([w["tabs"] for w in saved],
                         [["https://a"], ["https://b"]])
        self.assertEqual(self.closed, [])          # saving closes nothing
        self.firefox.close_windows()
        self.assertEqual(self.closed, [1, 2])
        self.firefox.close_windows()               # nothing left to close
        self.assertEqual(self.closed, [1, 2])

    def test_waits_for_a_tab_that_isnt_in_the_session_file_yet(self):
        self.live = [self.window(1, "A")]
        now = time.time()
        self.sessions = [
            (self.session(("A", 0, ["https://a"])), now - 5),
            (self.session(("A", 0, ["https://a", "https://new"])), now + 5)]
        (window,) = self.firefox.save_windows()
        self.assertEqual(window["tabs"], ["https://a", "https://new"])
        self.assertEqual(self.reads, 2)

    def test_private_windows_are_neither_saved_nor_closed(self):
        self.live = [self.window(1, "A"),
                     self.window(2, "B \u2014 Mozilla Firefox Private Browsing")]
        self.sessions = [(self.session(("A", 0, ["https://a"])), 0)]
        self.assertEqual(len(self.firefox.save_windows()), 1)
        self.firefox.close_windows()
        self.assertEqual(self.closed, [1])

    def test_window_whose_tabs_may_be_outdated_stays_open(self):
        self.live = [self.window(1, "New page")]
        self.sessions = [(self.session(("Old page", 0, ["https://old"])), 0)]
        self.assertEqual(len(self.firefox.save_windows(max_wait=0)), 1)
        self.assertTrue(self.firefox.problems)
        self.firefox.close_windows()
        self.assertEqual(self.closed, [])

    def test_window_that_cant_be_saved_is_reported_and_stays_open(self):
        self.live = [self.window(1, "New", 1)]
        self.sessions = [({"windows": []}, 0)]
        self.assertEqual(self.firefox.save_windows(max_wait=0), [])
        self.assertEqual(len(self.firefox.problems), 2)
        self.firefox.close_windows()
        self.assertEqual(self.closed, [])

    def test_failed_save_forgets_the_previous_one(self):
        self.live = [self.window(1, "A")]
        self.sessions = [(self.session(("A", 0, ["https://a"])), 0)]
        self.firefox.save_windows()
        self.firefox._read_session.side_effect = ResumptionError("unreadable")
        with self.assertRaises(ResumptionError):
            self.firefox.save_windows()
        self.firefox.close_windows()
        self.assertEqual(self.closed, [])


class TestFinderClose(unittest.TestCase):
    def test_only_folder_windows_are_closed(self):
        finder, closed = FinderWindows(), []
        rows = [finder_row(1, "a"), finder_row(2, "Recents", url="", x=9)]
        with mock.patch.object(resumption, "_run_jxa",
                               side_effect=[rows, False]), \
                mock.patch.object(
                    resumption, "_close_windows",
                    side_effect=lambda a, c, ids: closed.extend(ids) or 0):
            self.assertEqual(len(finder.save_windows()), 1)
            finder.close_windows()
        self.assertEqual(closed, [1])


class TestContextWindows(unittest.TestCase):
    def setUp(self):
        self.windows = ContextWindows()
        self.finder, self.firefox = (mock.Mock(problems=[]) for _ in "ab")
        self.windows.apps = {"finder": self.finder, "firefox": self.firefox}

    def test_one_app_failing_doesnt_stop_the_other(self):
        self.finder.save_windows.side_effect = ResumptionError("blocked")
        self.firefox.save_windows.return_value = ["w"]
        # Finder is left out, not empty, so its stored windows are kept.
        self.assertEqual(self.windows.save_windows(), {"firefox": ["w"]})
        self.assertEqual(self.windows.problems, ["Finder: blocked"])

    def test_recreates_only_apps_with_saved_windows(self):
        self.windows.recreate_windows({"finder": [], "firefox": ["w"]})
        self.finder.recreate_windows.assert_not_called()
        self.firefox.recreate_windows.assert_called_once_with(["w"])


class TestFirefoxRecreate(unittest.TestCase):
    def test_active_tab_opens_in_front_and_order_is_kept(self):
        firefox = FirefoxWindows()
        sent = []
        window = {"x": 10, "y": 50, "width": 800, "height": 600,
                  "minimized": False, "active_tab": 1,
                  "tabs": ["https://a", "https://b", "https://c"]}
        with mock.patch.object(firefox, "_open_window", return_value=7), \
                mock.patch.object(firefox, "_send",
                                  side_effect=lambda *a: sent.append(a)), \
                mock.patch.object(resumption, "_run_jxa"):
            firefox._recreate_one(window, [MAIN])
        self.assertEqual(sent, [("--new-tab", "https://b"),
                                ("--url-background", "https://c")])

    def test_text_that_could_be_an_option_is_never_sent(self):
        window = {"x": 0, "y": 50, "width": 800, "height": 600,
                  "minimized": False, "active_tab": 0,
                  "tabs": ["--ProfileManager"]}
        with self.assertRaises(ResumptionError):
            FirefoxWindows()._recreate_one(window, [MAIN])


class TestBounds(unittest.TestCase):
    def test_reachable_windows_keep_their_position(self):
        # Partly off the left and bottom edges, but still draggable.
        saved = {"x": -86, "y": 536, "width": 1440, "height": 875}
        self.assertEqual(_reachable_bounds(saved, [MAIN]), saved)

    def test_window_from_an_unplugged_monitor_moves_to_the_main_screen(self):
        saved = {"x": 2000, "y": 100, "width": 1900, "height": 600}
        self.assertEqual(_reachable_bounds(saved, [MAIN]),
                         {"x": 40, "y": 65, "width": 1360, "height": 600})

    def test_second_monitor_counts_while_connected(self):
        second = {"x": 1440, "y": 0, "width": 1920, "height": 1080}
        saved = {"x": 2000, "y": 100, "width": 900, "height": 600}
        self.assertEqual(_reachable_bounds(saved, [MAIN, second]), saved)


class TestLz4(unittest.TestCase):
    def test_literals_only(self):
        self.assertEqual(_lz4_block_decompress(b"\x50hello", 5), b"hello")

    def test_match_overlapping_its_own_output(self):
        # "ab", then copy 8 bytes from 2 back, then "!"
        self.assertEqual(
            _lz4_block_decompress(b"\x24ab\x02\x00\x10!", 11), b"ababababab!")

    def test_long_lengths(self):
        data = b"\xf0\x05" + b"x" * 20
        self.assertEqual(_lz4_block_decompress(data, 20), b"x" * 20)

    def test_corrupt_data_is_rejected(self):
        with self.assertRaises(ValueError):
            _lz4_block_decompress(b"\x50hello", 6)
        with self.assertRaises(ValueError):
            _lz4_block_decompress(b"\x14a\x09\x00\x00", 9)


if __name__ == "__main__":
    unittest.main()
