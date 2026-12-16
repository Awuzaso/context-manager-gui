"""
Storage layer for the Work Context Manager (WCM) prototype.

A small SQLite-backed store for contexts, the file aliases inside them,
the RFID/NFC cards associated with them, one note per context, and the
windows that were open when a context was last closed.
The GUI calls this module instead of touching the database directly.

Data model
----------
contexts        one row per user-created context (name, dates, note)
context_items   file/folder aliases in a context (path + kind)
cards           RFID/NFC cards; a context can have many cards
                (e.g. one at home, one at the office), each card
                belongs to exactly one context
window_sets     the Finder / Firefox windows saved when a context was last
                closed: one row per context and app, with the windows as
                JSON in the format described in resumption.py

Deleting a context deletes its items, cards and saved windows with it.

Usage
-----
    with ContextStore() as store:                 # default location
        ctx = store.add_context()                 # "New Context 1"
        store.add_item(ctx.id, "/Users/me/Docs/report.pdf", "pdf")
        store.associate_card(ctx.id, "04:A2:3B:1C", label="Home")
        store.context_for_card("04a23b1c")        # -> ctx

Pass ":memory:" as the path for a throwaway in-memory database (tests).
"""

import json
import os
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import List, Optional

# Kept outside the project folder so personal data never lands in git.
DEFAULT_DB_PATH = os.path.expanduser(
    "~/Library/Application Support/WCM/wcm.sqlite3")

SCHEMA_VERSION = 2

# Local time, sortable as text, and one of the formats the GUI's
# "Date Last Accessed" column already knows how to read.
TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S"

DEFAULT_NAME_PREFIX = "New Context"

_SCHEMA_V1 = """
CREATE TABLE contexts (
    id               INTEGER PRIMARY KEY,
    name             TEXT    NOT NULL UNIQUE COLLATE NOCASE,
    created_at       TEXT    NOT NULL,
    last_accessed_at TEXT,
    notes            TEXT    NOT NULL DEFAULT ''
);

CREATE TABLE context_items (
    id             INTEGER PRIMARY KEY,
    context_id     INTEGER NOT NULL
                   REFERENCES contexts(id) ON DELETE CASCADE,
    path           TEXT    NOT NULL,
    kind           TEXT    NOT NULL,
    added_at       TEXT    NOT NULL,
    last_opened_at TEXT,
    UNIQUE (context_id, path)
);

CREATE TABLE cards (
    card_uid      TEXT    PRIMARY KEY,
    context_id    INTEGER NOT NULL
                  REFERENCES contexts(id) ON DELETE CASCADE,
    label         TEXT,
    associated_at TEXT    NOT NULL
);

CREATE INDEX idx_context_items_context ON context_items(context_id);
CREATE INDEX idx_cards_context ON cards(context_id);
"""

_SCHEMA_V2 = """
CREATE TABLE window_sets (
    context_id INTEGER NOT NULL
               REFERENCES contexts(id) ON DELETE CASCADE,
    app        TEXT    NOT NULL,
    windows    TEXT    NOT NULL,
    saved_at   TEXT    NOT NULL,
    PRIMARY KEY (context_id, app)
);
"""


# ---------------------------------------------------------------- errors
class StoreError(Exception):
    """Base class for all storage errors."""


class UnknownContextError(StoreError):
    """The context id doesn't exist (e.g. it was deleted)."""


class DuplicateNameError(StoreError):
    """Another context already has this name (case-insensitive)."""


class DuplicateItemError(StoreError):
    """This path is already in the context."""


class CardInUseError(StoreError):
    """The card is already associated with a different context."""

    def __init__(self, card_uid, context_name):
        super().__init__(
            f"Card {card_uid} is already associated with {context_name!r}")
        self.card_uid = card_uid
        self.context_name = context_name


# ---------------------------------------------------------------- records
@dataclass(frozen=True)
class Context:
    id: int
    name: str
    created_at: str
    last_accessed_at: Optional[str]
    notes: str


@dataclass(frozen=True)
class Item:
    id: int
    context_id: int
    path: str
    kind: str
    added_at: str
    last_opened_at: Optional[str]

    @property
    def name(self):
        return os.path.basename(self.path) or self.path


@dataclass(frozen=True)
class Card:
    card_uid: str
    context_id: int
    label: Optional[str]
    associated_at: str


# ---------------------------------------------------------------- helpers
def now_timestamp():
    return datetime.now().strftime(TIMESTAMP_FORMAT)


def normalize_card_uid(raw):
    """Readers format IDs differently ("04:a2:3b", "04 A2 3B", "04a23b");
    keep only the hex/alphanumeric characters, upper-cased."""
    uid = re.sub(r"[^0-9A-Za-z]", "", str(raw)).upper()
    if not uid:
        raise ValueError(f"Not a card ID: {raw!r}")
    return uid


def _clean_name(name):
    name = (name or "").strip()
    if not name:
        raise ValueError("Context name can't be empty")
    return name


# ---------------------------------------------------------------- store
class ContextStore:
    def __init__(self, path=DEFAULT_DB_PATH):
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.path = path
        self._conn = sqlite3.connect(path)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._migrate()

    # -- lifecycle --------------------------------------------------------
    def close(self):
        self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _migrate(self):
        version = self._conn.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise StoreError(
                f"{self.path} was created by a newer version of WCM "
                f"(schema {version}, this app supports {SCHEMA_VERSION})")
        if version < 1:
            self._conn.executescript(_SCHEMA_V1)
            self._conn.execute("PRAGMA user_version = 1")
            self._conn.commit()
        if version < 2:
            self._conn.executescript(_SCHEMA_V2)
            self._conn.execute("PRAGMA user_version = 2")
            self._conn.commit()
        # Future schema changes go here: `if version < 3: ...`

    def _require_context(self, context_id):
        row = self._conn.execute(
            "SELECT * FROM contexts WHERE id = ?", (context_id,)).fetchone()
        if row is None:
            raise UnknownContextError(f"No context with id {context_id}")
        return row

    # -- contexts ---------------------------------------------------------
    def list_contexts(self) -> List[Context]:
        """All contexts in the order they were created."""
        rows = self._conn.execute("SELECT * FROM contexts ORDER BY id")
        return [Context(**row) for row in rows]

    def get_context(self, context_id) -> Optional[Context]:
        row = self._conn.execute(
            "SELECT * FROM contexts WHERE id = ?", (context_id,)).fetchone()
        return Context(**row) if row else None

    def next_default_name(self) -> str:
        """'New Context N', N = one more than the highest existing number."""
        pattern = re.compile(rf"{re.escape(DEFAULT_NAME_PREFIX)} (\d+)",
                             re.IGNORECASE)
        numbers = []
        for (name,) in self._conn.execute("SELECT name FROM contexts"):
            match = pattern.fullmatch(name)
            if match:
                numbers.append(int(match.group(1)))
        return f"{DEFAULT_NAME_PREFIX} {max(numbers, default=0) + 1}"

    def add_context(self, name=None) -> Context:
        """Create a context; without a name it gets 'New Context N'."""
        name = _clean_name(name) if name is not None else self.next_default_name()
        try:
            with self._conn:
                cur = self._conn.execute(
                    "INSERT INTO contexts (name, created_at) VALUES (?, ?)",
                    (name, now_timestamp()))
        except sqlite3.IntegrityError:
            raise DuplicateNameError(f"A context named {name!r} already exists")
        return self.get_context(cur.lastrowid)

    def rename_context(self, context_id, new_name) -> Context:
        new_name = _clean_name(new_name)
        self._require_context(context_id)
        try:
            with self._conn:
                self._conn.execute(
                    "UPDATE contexts SET name = ? WHERE id = ?",
                    (new_name, context_id))
        except sqlite3.IntegrityError:
            raise DuplicateNameError(
                f"A context named {new_name!r} already exists")
        return self.get_context(context_id)

    def delete_context(self, context_id) -> bool:
        """Delete a context and everything in it. False if not found."""
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM contexts WHERE id = ?", (context_id,))
        return cur.rowcount > 0

    def mark_accessed(self, context_id, when=None) -> Context:
        """Record that the context was just activated."""
        self._require_context(context_id)
        with self._conn:
            self._conn.execute(
                "UPDATE contexts SET last_accessed_at = ? WHERE id = ?",
                (when or now_timestamp(), context_id))
        return self.get_context(context_id)

    def set_notes(self, context_id, text) -> None:
        self._require_context(context_id)
        with self._conn:
            self._conn.execute(
                "UPDATE contexts SET notes = ? WHERE id = ?",
                (text or "", context_id))

    # -- windows ----------------------------------------------------------
    def save_windows(self, context_id, window_sets) -> None:
        """Replace the context's saved windows, e.g. {"finder": [...],
        "firefox": [...]}. An app that isn't mentioned keeps what it had."""
        self._require_context(context_id)
        saved_at = now_timestamp()
        with self._conn:        # all apps together, or none
            self._conn.executemany(
                "INSERT OR REPLACE INTO window_sets"
                " (context_id, app, windows, saved_at) VALUES (?, ?, ?, ?)",
                [(context_id, app, json.dumps(windows), saved_at)
                 for app, windows in window_sets.items()])

    def load_windows(self, context_id) -> dict:
        """The windows saved for this context, by app ({} if none)."""
        rows = self._conn.execute(
            "SELECT app, windows FROM window_sets WHERE context_id = ?",
            (context_id,))
        return {row["app"]: json.loads(row["windows"]) for row in rows}

    # -- items (file aliases) ---------------------------------------------
    def list_items(self, context_id) -> List[Item]:
        rows = self._conn.execute(
            "SELECT * FROM context_items WHERE context_id = ? ORDER BY id",
            (context_id,))
        return [Item(**row) for row in rows]

    def add_item(self, context_id, path, kind) -> Item:
        """Add a file/folder alias. The same path may sit in several
        contexts, but only once per context."""
        self._require_context(context_id)
        path = os.path.normpath(path)
        try:
            with self._conn:
                cur = self._conn.execute(
                    "INSERT INTO context_items (context_id, path, kind, added_at)"
                    " VALUES (?, ?, ?, ?)",
                    (context_id, path, kind, now_timestamp()))
        except sqlite3.IntegrityError:
            raise DuplicateItemError(f"{path} is already in this context")
        row = self._conn.execute(
            "SELECT * FROM context_items WHERE id = ?",
            (cur.lastrowid,)).fetchone()
        return Item(**row)

    def remove_item(self, item_id) -> bool:
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM context_items WHERE id = ?", (item_id,))
        return cur.rowcount > 0

    def mark_item_opened(self, item_id, when=None) -> bool:
        with self._conn:
            cur = self._conn.execute(
                "UPDATE context_items SET last_opened_at = ? WHERE id = ?",
                (when or now_timestamp(), item_id))
        return cur.rowcount > 0

    # -- cards ------------------------------------------------------------
    def list_cards(self, context_id) -> List[Card]:
        rows = self._conn.execute(
            "SELECT * FROM cards WHERE context_id = ? ORDER BY associated_at",
            (context_id,))
        return [Card(**row) for row in rows]

    def associate_card(self, context_id, card_uid, label=None) -> Card:
        """Link a card to a context. Re-associating a card with the same
        context just updates its label; a card that belongs to another
        context raises CardInUseError (disassociate it there first)."""
        uid = normalize_card_uid(card_uid)
        self._require_context(context_id)
        existing = self._conn.execute(
            "SELECT cards.context_id, contexts.name FROM cards"
            " JOIN contexts ON contexts.id = cards.context_id"
            " WHERE card_uid = ?", (uid,)).fetchone()
        with self._conn:
            if existing is None:
                self._conn.execute(
                    "INSERT INTO cards (card_uid, context_id, label,"
                    " associated_at) VALUES (?, ?, ?, ?)",
                    (uid, context_id, label, now_timestamp()))
            elif existing["context_id"] != context_id:
                raise CardInUseError(uid, existing["name"])
            elif label is not None:
                self._conn.execute(
                    "UPDATE cards SET label = ? WHERE card_uid = ?",
                    (label, uid))
        row = self._conn.execute(
            "SELECT * FROM cards WHERE card_uid = ?", (uid,)).fetchone()
        return Card(**row)

    def disassociate_card(self, card_uid) -> bool:
        uid = normalize_card_uid(card_uid)
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM cards WHERE card_uid = ?", (uid,))
        return cur.rowcount > 0

    def context_for_card(self, card_uid) -> Optional[Context]:
        """The context a scanned card belongs to, or None if unknown."""
        uid = normalize_card_uid(card_uid)
        row = self._conn.execute(
            "SELECT contexts.* FROM contexts"
            " JOIN cards ON cards.context_id = contexts.id"
            " WHERE cards.card_uid = ?", (uid,)).fetchone()
        return Context(**row) if row else None
