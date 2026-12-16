"""Tests for wcm_store.  Run with:  python3 -m unittest -v test_wcm_store"""

import os
import sqlite3
import tempfile
import unittest

from wcm_store import (
    CardInUseError, ContextStore, DuplicateItemError, DuplicateNameError,
    SCHEMA_VERSION, StoreError, UnknownContextError, _SCHEMA_V1,
    normalize_card_uid,
)


class StoreTestCase(unittest.TestCase):
    def setUp(self):
        self.store = ContextStore(":memory:")

    def tearDown(self):
        self.store.close()


class TestContexts(StoreTestCase):
    def test_default_names_count_up(self):
        names = [self.store.add_context().name for _ in range(3)]
        self.assertEqual(names, ["New Context 1", "New Context 2",
                                 "New Context 3"])

    def test_default_name_uses_highest_number_not_count(self):
        a, b, c = (self.store.add_context() for _ in range(3))
        self.store.delete_context(b.id)
        # 1 and 3 remain -> next is 4, so no duplicate "New Context 3"
        self.assertEqual(self.store.add_context().name, "New Context 4")

    def test_renamed_defaults_free_up_numbers(self):
        a = self.store.add_context()
        self.store.rename_context(a.id, "Thesis")
        self.assertEqual(self.store.add_context().name, "New Context 1")

    def test_add_named_and_list_in_creation_order(self):
        for name in ("Zeta", "Alpha", "Mid"):
            self.store.add_context(name)
        self.assertEqual([c.name for c in self.store.list_contexts()],
                         ["Zeta", "Alpha", "Mid"])

    def test_new_context_fields(self):
        ctx = self.store.add_context("HCI_Class")
        self.assertIsNone(ctx.last_accessed_at)
        self.assertEqual(ctx.notes, "")
        self.assertRegex(ctx.created_at, r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$")

    def test_duplicate_names_rejected_case_insensitively(self):
        self.store.add_context("HCI_Class")
        with self.assertRaises(DuplicateNameError):
            self.store.add_context("hci_class")

    def test_rename(self):
        ctx = self.store.add_context("Old")
        self.assertEqual(self.store.rename_context(ctx.id, "  New  ").name,
                         "New")

    def test_rename_to_existing_name_rejected(self):
        self.store.add_context("Taken")
        ctx = self.store.add_context("Mine")
        with self.assertRaises(DuplicateNameError):
            self.store.rename_context(ctx.id, "TAKEN")
        self.assertEqual(self.store.get_context(ctx.id).name, "Mine")

    def test_rename_only_changing_case_is_allowed(self):
        ctx = self.store.add_context("hci class")
        self.assertEqual(self.store.rename_context(ctx.id, "HCI Class").name,
                         "HCI Class")

    def test_empty_names_rejected(self):
        with self.assertRaises(ValueError):
            self.store.add_context("   ")
        ctx = self.store.add_context("Ok")
        with self.assertRaises(ValueError):
            self.store.rename_context(ctx.id, "")

    def test_unknown_context(self):
        with self.assertRaises(UnknownContextError):
            self.store.rename_context(999, "x")
        self.assertIsNone(self.store.get_context(999))
        self.assertFalse(self.store.delete_context(999))

    def test_mark_accessed(self):
        ctx = self.store.add_context()
        updated = self.store.mark_accessed(ctx.id, when="2026-12-10 09:15:00")
        self.assertEqual(updated.last_accessed_at, "2026-12-10 09:15:00")
        self.assertIsNotNone(self.store.mark_accessed(ctx.id).last_accessed_at)

    def test_notes(self):
        ctx = self.store.add_context()
        self.store.set_notes(ctx.id, "Pick up from section 3")
        self.assertEqual(self.store.get_context(ctx.id).notes,
                         "Pick up from section 3")
        self.store.set_notes(ctx.id, None)
        self.assertEqual(self.store.get_context(ctx.id).notes, "")


class TestItems(StoreTestCase):
    def setUp(self):
        super().setUp()
        self.ctx = self.store.add_context("Work")

    def test_add_and_list(self):
        item = self.store.add_item(self.ctx.id, "/Users/me/Docs/a.pdf", "pdf")
        self.assertEqual(item.name, "a.pdf")
        self.assertEqual(item.kind, "pdf")
        self.assertEqual(self.store.list_items(self.ctx.id), [item])

    def test_paths_are_normalized(self):
        item = self.store.add_item(self.ctx.id, "/Users/me/Docs/", "folder")
        self.assertEqual(item.path, "/Users/me/Docs")
        self.assertEqual(item.name, "Docs")

    def test_same_path_twice_in_one_context_rejected(self):
        self.store.add_item(self.ctx.id, "/tmp/a.txt", "txt")
        with self.assertRaises(DuplicateItemError):
            self.store.add_item(self.ctx.id, "/tmp/./a.txt", "txt")

    def test_same_path_allowed_in_different_contexts(self):
        other = self.store.add_context("Home")
        self.store.add_item(self.ctx.id, "/tmp/a.txt", "txt")
        self.store.add_item(other.id, "/tmp/a.txt", "txt")
        self.assertEqual(len(self.store.list_items(other.id)), 1)

    def test_add_to_unknown_context(self):
        with self.assertRaises(UnknownContextError):
            self.store.add_item(999, "/tmp/a.txt", "txt")

    def test_remove_and_mark_opened(self):
        item = self.store.add_item(self.ctx.id, "/tmp/a.txt", "txt")
        self.assertTrue(self.store.mark_item_opened(item.id))
        self.assertIsNotNone(
            self.store.list_items(self.ctx.id)[0].last_opened_at)
        self.assertTrue(self.store.remove_item(item.id))
        self.assertFalse(self.store.remove_item(item.id))
        self.assertEqual(self.store.list_items(self.ctx.id), [])


class TestCards(StoreTestCase):
    def setUp(self):
        super().setUp()
        self.ctx = self.store.add_context("Dissertation")

    def test_uid_normalization(self):
        self.assertEqual(normalize_card_uid("04:a2:3b 1c"), "04A23B1C")
        with self.assertRaises(ValueError):
            normalize_card_uid(" :: ")

    def test_one_context_many_cards(self):
        self.store.associate_card(self.ctx.id, "AAAA", label="Home")
        self.store.associate_card(self.ctx.id, "BBBB", label="Office")
        cards = self.store.list_cards(self.ctx.id)
        self.assertEqual({(c.card_uid, c.label) for c in cards},
                         {("AAAA", "Home"), ("BBBB", "Office")})

    def test_lookup_by_scanned_uid_in_any_format(self):
        self.store.associate_card(self.ctx.id, "04:A2:3B:1C")
        self.assertEqual(self.store.context_for_card("04a23b1c").id,
                         self.ctx.id)
        self.assertIsNone(self.store.context_for_card("FFFF"))

    def test_card_cannot_belong_to_two_contexts(self):
        other = self.store.add_context("Grading")
        self.store.associate_card(self.ctx.id, "AAAA")
        with self.assertRaises(CardInUseError) as err:
            self.store.associate_card(other.id, "aaaa")
        self.assertEqual(err.exception.context_name, "Dissertation")
        self.assertEqual(self.store.context_for_card("AAAA").id, self.ctx.id)

    def test_reassociating_same_context_updates_label(self):
        first = self.store.associate_card(self.ctx.id, "AAAA", label="Home")
        again = self.store.associate_card(self.ctx.id, "AAAA", label="Desk")
        self.assertEqual(again.label, "Desk")
        self.assertEqual(again.associated_at, first.associated_at)
        kept = self.store.associate_card(self.ctx.id, "AAAA")  # no label
        self.assertEqual(kept.label, "Desk")

    def test_disassociate_then_move_to_other_context(self):
        other = self.store.add_context("Grading")
        self.store.associate_card(self.ctx.id, "AAAA")
        self.assertTrue(self.store.disassociate_card("aa:aa"))
        self.assertFalse(self.store.disassociate_card("AAAA"))
        self.store.associate_card(other.id, "AAAA")
        self.assertEqual(self.store.context_for_card("AAAA").id, other.id)

    def test_associate_with_unknown_context(self):
        with self.assertRaises(UnknownContextError):
            self.store.associate_card(999, "AAAA")


class TestWindows(StoreTestCase):
    FINDER = [{"x": -5, "y": 30, "width": 800, "height": 400,
               "minimized": False, "tabs": ["/f/50% n\u00e1me"], "active_tab": 0}]

    def setUp(self):
        super().setUp()
        self.ctx = self.store.add_context("A")

    def test_nothing_saved_yet(self):
        self.assertEqual(self.store.load_windows(self.ctx.id), {})

    def test_save_and_load_per_context(self):
        other = self.store.add_context("B")
        saved = {"finder": self.FINDER, "firefox": []}
        self.store.save_windows(self.ctx.id, saved)
        self.assertEqual(self.store.load_windows(self.ctx.id), saved)
        self.assertEqual(self.store.load_windows(other.id), {})

    def test_saving_replaces_but_keeps_apps_not_mentioned(self):
        self.store.save_windows(self.ctx.id, {"finder": self.FINDER,
                                              "firefox": self.FINDER})
        self.store.save_windows(self.ctx.id, {"finder": []})
        self.assertEqual(self.store.load_windows(self.ctx.id),
                         {"finder": [], "firefox": self.FINDER})

    def test_unknown_context(self):
        with self.assertRaises(UnknownContextError):
            self.store.save_windows(999, {"finder": []})

    def test_deleted_with_the_context(self):
        self.store.save_windows(self.ctx.id, {"finder": self.FINDER})
        self.store.delete_context(self.ctx.id)
        self.assertEqual(self.store.load_windows(self.ctx.id), {})


class TestCascadeAndPersistence(unittest.TestCase):
    def test_version_1_database_is_upgraded_with_its_data(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "wcm.sqlite3")
            old = sqlite3.connect(path)
            old.executescript(_SCHEMA_V1 + """
                INSERT INTO contexts (name, created_at, notes)
                    VALUES ('Thesis', '2026-01-01 10:00:00', 'hello');
                PRAGMA user_version = 1;""")
            old.close()
            for _ in range(2):      # upgrading, then opening it again
                with ContextStore(path) as store:
                    (ctx,) = store.list_contexts()
                    self.assertEqual((ctx.name, ctx.notes),
                                     ("Thesis", "hello"))
                    store.save_windows(ctx.id, {"finder": []})
                    self.assertEqual(store.load_windows(ctx.id),
                                     {"finder": []})

    def test_deleting_context_removes_its_items_and_cards(self):
        with ContextStore(":memory:") as store:
            ctx = store.add_context("Gone")
            keep = store.add_context("Kept")
            store.add_item(ctx.id, "/tmp/a.txt", "txt")
            store.add_item(keep.id, "/tmp/a.txt", "txt")
            store.associate_card(ctx.id, "AAAA")
            self.assertTrue(store.delete_context(ctx.id))
            self.assertEqual(store.list_items(ctx.id), [])
            self.assertIsNone(store.context_for_card("AAAA"))
            self.assertEqual(len(store.list_items(keep.id)), 1)
            # the card is free to be used again
            store.associate_card(keep.id, "AAAA")

    def test_data_survives_reopening_and_folder_is_created(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "nested", "wcm.sqlite3")
            with ContextStore(path) as store:
                ctx = store.add_context("Persisted")
                store.set_notes(ctx.id, "remember me")
                store.add_item(ctx.id, "/tmp/a.txt", "txt")
                store.associate_card(ctx.id, "AAAA", label="Home")
            with ContextStore(path) as store:
                (ctx,) = store.list_contexts()
                self.assertEqual((ctx.name, ctx.notes),
                                 ("Persisted", "remember me"))
                self.assertEqual(len(store.list_items(ctx.id)), 1)
                self.assertEqual(store.context_for_card("aaaa").id, ctx.id)

    def test_schema_version_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "wcm.sqlite3")
            ContextStore(path).close()
            conn = sqlite3.connect(path)
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            conn.close()
            self.assertEqual(version, SCHEMA_VERSION)

    def test_refuses_database_from_newer_app_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "wcm.sqlite3")
            ContextStore(path).close()
            conn = sqlite3.connect(path)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
            conn.close()
            with self.assertRaises(StoreError):
                ContextStore(path)


if __name__ == "__main__":
    unittest.main()
