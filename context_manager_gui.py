"""
Context Manager GUI (tkinter recreation).

Contexts, their file aliases and notes are saved in a SQLite database
(see wcm_store.py). Closing a context saves and closes the open Finder and
Firefox windows, and activating it reopens them (see resumption.py). Placing
a card on the card reader switches to its context (see card_reader.py).

Run with:
    python3 context_manager_gui.py                 # your real data
    python3 context_manager_gui.py --sample-data   # sample data, not saved
    python3 context_manager_gui.py --db PATH       # a different database

Drag and drop of files needs:  python3 -m pip install tkinterdnd2
The card reader needs:          python3 -m pip install pyserial
(without them the app still runs, just without those features)
"""

import argparse
import os
import re
import subprocess
import sys
import threading
import tkinter as tk
from datetime import datetime
from tkinter import ttk

from card_reader import CardReader
from resumption import ContextWindows
from sample_data import load_sample_data
from wcm_store import (DEFAULT_DB_PATH, CardInUseError, ContextStore,
                       DuplicateItemError, DuplicateNameError, StoreError)

try:
    from tkinterdnd2 import TkinterDnD, DND_FILES
    DND_AVAILABLE = True
except ImportError:
    DND_AVAILABLE = False

NO_DATE = "..."   # shown when a context has never been activated
NOTES_PLACEHOLDER = "Type your notes here."
NOTES_AUTOSAVE_MS = 600   # save notes this long after the last keystroke

CONTEXT_HEADINGS = {"name": "Created contexts",
                    "accessed": "Date Last Accessed"}
# Formats the "Date Last Accessed" column is read in when sorting by date.
DATE_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
                "%m/%d/%Y %I:%M %p", "%m/%d/%Y")


def natural_key(text):
    """Case-insensitive sort key that orders 'New Context 2' before '10'."""
    return [int(part) if part.isdigit() else part.lower()
            for part in re.split(r"(\d+)", text)]


def parse_date(text):
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text.strip(), fmt)
        except ValueError:
            pass
    return None   # e.g. "..." (never accessed / unknown)


LEFT_BG = "#6b6b6b"
RIGHT_BG = "#efe9b0"
LED_OFF = "#8b0000"
LED_ON = "#22c55e"
DROP_HIGHLIGHT = "#3b82f6"
PATH_BAR_BG = RIGHT_BG
LINK_FG = "#1d4ed8"

# Path bar: when a file sits deeper than this many folders, show
#   <top level> › … › <last (MAX_FOLDERS_SHOWN - 1) folders> › <file>
MAX_FOLDERS_SHOWN = 3
# Long names are shortened (up to this many characters, fewer if needed so
# the whole path fits on one line in the right pane).
CRUMB_MAX_CHARS = 18
CRUMB_MIN_CHARS = 6


def boot_volume_name():
    """Name Finder shows for '/', e.g. 'Macintosh HD'."""
    try:
        for name in os.listdir("/Volumes"):
            p = os.path.join("/Volumes", name)
            if os.path.islink(p) and os.path.realpath(p) == "/":
                return name
    except OSError:
        pass
    return "Macintosh HD"


def path_crumbs(path):
    """Split an absolute path into (label, full_path, icon) items, top first.

    Files inside the home folder start at the home folder (🏠); anything else
    starts at its disk (💽).
    """
    path = os.path.abspath(path)
    home = os.path.expanduser("~")
    parts = [p for p in path.split(os.sep) if p]

    if path.startswith(home + os.sep):               # inside home folder
        current = home
        crumbs = [(os.path.basename(home), home, "🏠")]
        parts = os.path.relpath(path, home).split(os.sep)
    elif len(parts) >= 2 and parts[0] == "Volumes":  # external drive
        current = os.path.join("/Volumes", parts[1])
        crumbs = [(parts[1], current, "💽")]
        parts = parts[2:]
    else:                                            # startup disk
        current = "/"
        crumbs = [(boot_volume_name(), "/", "💽")]

    for i, part in enumerate(parts):
        current = os.path.join(current, part)
        is_last = i == len(parts) - 1
        if current == home:
            icon = "🏠"
        elif is_last and not os.path.isdir(current):
            icon = "📄"
        else:
            icon = "📁"
        crumbs.append((part, current, icon))
    return crumbs


class HoverTooltip:
    """Small pop-up shown while the mouse hovers over `widget` (incl. children).

    `exclude` is a list of sub-areas (widgets) that have their own tooltip;
    while the pointer is over one of them, this tooltip stays hidden.
    """

    POLL_MS = 100

    def __init__(self, widget, text, delay_ms=500, exclude=()):
        self.widget = widget
        self.text = text
        self.delay_ms = delay_ms
        self.exclude = list(exclude)
        self.tip = None
        self.hover_ms = 0  # how long the pointer has been inside the widget
        # Poll the pointer position instead of relying on <Enter>/<Leave>,
        # which Tk on macOS doesn't deliver reliably for container frames.
        self.widget.after(self.POLL_MS, self._poll)

    @staticmethod
    def _pointer_over(widget):
        x, y = widget.winfo_pointerxy()
        wx, wy = widget.winfo_rootx(), widget.winfo_rooty()
        return (wx <= x < wx + widget.winfo_width()
                and wy <= y < wy + widget.winfo_height())

    def _pointer_inside(self):
        return (self._pointer_over(self.widget)
                and not any(self._pointer_over(w) for w in self.exclude))

    def _poll(self):
        if not self.widget.winfo_exists():
            return
        if self._pointer_inside():
            self.hover_ms += self.POLL_MS
            if self.tip is None and self.hover_ms >= self.delay_ms:
                self._show()
        else:
            self.hover_ms = 0
            self._hide()
        self.widget.after(self.POLL_MS, self._poll)

    def _show(self):
        x, y = self.widget.winfo_pointerxy()
        self.tip = tk.Toplevel(self.widget)
        self.tip.wm_overrideredirect(True)
        try:
            # macOS: make it a non-activating "help" window (as IDLE does),
            # otherwise the borderless window may never appear on screen.
            self.tip.tk.call("::tk::unsupported::MacWindowStyle", "style",
                             self.tip._w, "help", "noActivates")
        except tk.TclError:
            pass
        self.tip.wm_attributes("-topmost", True)
        self.tip.wm_geometry(f"+{x + 12}+{y + 16}")
        tk.Label(self.tip, text=self.text, bg="#f5f5f5", fg="black",
                 relief="solid", bd=1, padx=6, pady=4).pack()
        self.tip.lift()

    def _hide(self):
        if self.tip is not None:
            self.tip.destroy()
            self.tip = None


def format_timestamp(ts, empty=NO_DATE):
    """'2026-12-09 16:20:31' -> '2026-12-09 16:20' (seconds are noise)."""
    return ts[:16] if ts else empty


class ContextManagerApp:
    def __init__(self, root: tk.Tk, store=None, windows=None, reader=None):
        """`windows` (a ContextWindows) saves, closes and reopens the Finder
        and Firefox windows; without it they are left alone."""
        self.root = root
        self.root.title("Context Manager")
        self.root.geometry("980x800")
        self.root.minsize(820, 640)

        # Without a store (e.g. in quick tests) use a throwaway one.
        self.store = store if store is not None else ContextStore(":memory:")

        self.windows = windows

        self.current_context = None      # name shown in the heading
        self.current_context_id = None   # its id in the database
        self._item_ids = {}              # file row (path) -> item id

        self.reader = reader if reader is not None else CardReader()
        self.scanner_on = False          # connected, or trying to
        self._card_on_reader = None      # its id
        self._card_to_open = None        # placed, but not acted on yet
        self._card_lifted = None         # lifted, but not acted on yet
        self._lift_dialog = None
        self._reader_after = None

        self._build_styles()

        left = tk.Frame(root, bg=LEFT_BG, padx=16, pady=12)
        right = tk.Frame(root, bg=RIGHT_BG, padx=16, pady=12)
        left.pack(side="left", fill="both", expand=True)
        right.pack(side="right", fill="both", expand=True)

        self._build_left(left)
        self._build_right(right)

        HoverTooltip(right, "The right side represents the currently opened "
                            "context and controls to access and modify its "
                            "contents.",
                     exclude=[self.files_section])

        # Activation state: start with nothing activated. Load the saved
        # contexts and pre-select the most recently activated one, so
        # "Activate Context" is ready to use.
        self.context_active = False
        self._busy = None   # "opening" / "closing" while windows are handled
        self._setup_locking()
        recent = self._load_contexts()
        if recent is not None:
            iid = str(recent.id)
            self.context_tree.selection_set(iid)
            self.context_tree.see(iid)
            self._set_current_context(iid)
        self._apply_activation_state()

        # Save pending notes and close the database when the window closes,
        # and also on ⌘Q / Quit from the app menu (which skips the above).
        self.root.protocol("WM_DELETE_WINDOW", self.on_quit)
        if self.root.tk.call("tk", "windowingsystem") == "aqua":
            self.root.createcommand("::tk::mac::Quit", self.on_quit)

        if not DND_AVAILABLE:
            # Say so in the window, not just the terminal.
            self.status_msg.config(
                text="Drag and drop is off: tkinterdnd2 isn't installed for "
                     "this Python", fg="#b91c1c")

    # ------------------------------------------------------------------ styles
    def _build_styles(self):
        style = ttk.Style()
        style.configure("Treeview", rowheight=26, font=("Helvetica", 14))
        style.configure("Treeview.Heading", font=("Helvetica", 12))

    # -------------------------------------------------------------- left side
    def _build_left(self, parent):
        # Add / Delete context buttons above the list
        top_btns = tk.Frame(parent, bg=LEFT_BG)
        top_btns.pack(fill="x", pady=(0, 12))
        self.add_ctx_btn = tk.Button(top_btns, text="Add New Context",
                                     width=16, command=self.on_add_context,
                                     highlightbackground=LEFT_BG)
        self.add_ctx_btn.pack(side="left")
        self.delete_ctx_btn = tk.Button(top_btns, text="Delete Context",
                                        width=16, state="disabled",
                                        command=self.on_delete_context,
                                        highlightbackground=LEFT_BG)
        self.delete_ctx_btn.pack(side="right")

        table_frame = tk.Frame(parent)
        table_frame.pack(fill="both", expand=True)

        self.context_tree = ttk.Treeview(
            table_frame, columns=("name", "accessed"), show="headings",
            selectmode="browse",
        )
        # Clicking a column title sorts by it; clicking again reverses.
        self._ctx_sort = None   # (column, descending) once sorted
        for col in CONTEXT_HEADINGS:
            self.context_tree.heading(
                col, text=CONTEXT_HEADINGS[col], anchor="w",
                command=lambda c=col: self.on_context_heading_clicked(c))
        # Two quick clicks on a title arrive as a double-click, which Tk's
        # own handler mistakes for a row click when the list is scrolled.
        # Treat it as another sort click instead.
        self.context_tree.bind("<Double-Button-1>",
                               self.on_context_heading_double_clicked)
        self.context_tree.column("name", width=230, anchor="w")
        self.context_tree.column("accessed", width=170, anchor="w")

        # Rows are filled from the database by _load_contexts(); each row's
        # id is the context's database id (as a string).

        xscroll = ttk.Scrollbar(table_frame, orient="horizontal",
                                command=self.context_tree.xview)
        yscroll = ttk.Scrollbar(table_frame, orient="vertical",
                                command=self.context_tree.yview)
        self.context_tree.configure(xscrollcommand=xscroll.set,
                                    yscrollcommand=yscroll.set)
        self.context_tree.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll.grid(row=1, column=0, sticky="ew")
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(0, weight=1)

        self.context_tree.bind("<<TreeviewSelect>>", self.on_context_selected)

        # Renaming: click an already-selected context to edit its name.
        # Clicking anywhere else (or Return) confirms; Escape cancels.
        self._rename_entry = None
        self._rename_iid = None
        self.context_tree.bind("<Button-1>", self.on_context_clicked)
        self.context_tree.bind("<MouseWheel>",
                               lambda e: self._commit_rename(), add="+")
        self.root.bind_all("<Button-1>", self._on_any_click, add="+")

        # Bottom area (checkbox, Connect button, scanner status) - own tooltip
        bottom = tk.Frame(parent, bg=LEFT_BG)
        bottom.pack(fill="x", pady=(10, 0))

        # Pop-up checkbox + Connect button
        controls = tk.Frame(bottom, bg=LEFT_BG)
        controls.pack(fill="x", pady=(0, 4))

        self.popup_var = tk.BooleanVar(value=True)
        tk.Checkbutton(
            controls, text="Pop-Up Box?", variable=self.popup_var,
            command=self.on_popup_toggled, bg=LEFT_BG, fg="black",
            activebackground=LEFT_BG, highlightthickness=0,
        ).pack(side="left")

        self.connect_btn = tk.Button(controls, text="Connect", width=12,
                                     command=self.on_connect,
                                     highlightbackground=LEFT_BG)
        self.connect_btn.pack(side="left", padx=(40, 0))

        # Scanner status LED
        status = tk.Frame(bottom, bg=LEFT_BG)
        status.pack(fill="x", pady=(6, 0))

        self.led = tk.Canvas(status, width=26, height=26, bg=LEFT_BG,
                             highlightthickness=0)
        self.led_dot = self.led.create_oval(3, 3, 23, 23, fill=LED_OFF,
                                            outline="#222")
        self.led.pack(side="left")

        self.scanner_label = tk.Label(
            status, text="Scanner is disconnected.", bg=LEFT_BG, fg="#3a3a3a",
            font=("Helvetica", 16, "bold"),
        )
        self.scanner_label.pack(side="left", padx=10)

        # Tooltips: the bottom area takes priority over the general pane tip.
        HoverTooltip(bottom, 'Press "connect" to connect to the WCM reader '
                             'for card based switching.')
        HoverTooltip(parent,
                     "Click to switch to the selected context shown below.",
                     exclude=[bottom])

    # ------------------------------------------------------------- right side
    def _build_right(self, parent):
        self.context_title = tk.Label(
            parent, text="Current Context: (none)",
            bg=RIGHT_BG, font=("Helvetica", 18, "bold"),
        )
        self.context_title.pack(pady=(4, 10))

        btn_grid = tk.Frame(parent, bg=RIGHT_BG)
        btn_grid.pack()
        buttons = [
            ("Activate Context", self.on_activate_context, 0, 0),
            ("Close Current Context", self.on_close_context, 0, 1),
            ("Associate Card", self.on_associate_card, 1, 0),
            ("Disassociate Card", self.on_disassociate_card, 1, 1),
        ]
        self.right_btns = {}
        for text, cmd, r, c in buttons:
            btn = tk.Button(btn_grid, text=text, width=20, command=cmd,
                            highlightbackground=RIGHT_BG)
            btn.grid(row=r, column=c, padx=6, pady=(4, 14 if r == 0 else 4))
            self.right_btns[text] = btn

        self.status_msg = tk.Label(
            parent, text="", wraplength=440,
            bg=RIGHT_BG, fg="#9a9a9a", font=("Helvetica", 13),
        )
        self.status_msg.pack(pady=(6, 30))

        # "File Alias Contents" heading + file list - has its own tooltip
        # (the border lights up blue while a file is dragged over it)
        self.files_section = tk.Frame(parent, bg=RIGHT_BG,
                                      highlightthickness=2,
                                      highlightbackground=RIGHT_BG)
        self.files_section.pack(fill="x")

        files_heading = tk.Label(self.files_section, text="File Alias Contents",
                                 bg=RIGHT_BG, font=("Helvetica", 17, "bold"))
        files_heading.pack(pady=(0, 8))

        files_frame = tk.Frame(self.files_section)
        files_frame.pack(fill="x", padx=20)

        HoverTooltip(self.files_section,
                     "Click to select a file. Double click on the listed files "
                     "to access them. Drag and drop to add file to the "
                     "currently opened context.")

        self.file_tree = ttk.Treeview(
            files_frame, columns=("name", "kind", "opened"), show="headings",
            height=8, selectmode="browse",
        )
        for col, label, width in (("name", "Name", 170),
                                  ("kind", "Kind", 100),
                                  ("opened", "Date Last Opened", 150)):
            self.file_tree.heading(col, text=label, anchor="w")
            self.file_tree.column(col, width=width, anchor="w")

        # Rows are filled from the database by _load_items().

        fx =ttk.Scrollbar(files_frame, orient="horizontal",
                           command=self.file_tree.xview)
        self.file_tree.configure(xscrollcommand=fx.set)
        self.file_tree.pack(fill="x")
        fx.pack(fill="x")

        # Drag and drop: accept files dropped anywhere on this section.
        if DND_AVAILABLE:
            for w in (self.files_section, files_heading, files_frame,
                      self.file_tree):
                w.drop_target_register(DND_FILES)
                w.dnd_bind("<<DropEnter>>", self.on_drag_enter)
                w.dnd_bind("<<DropLeave>>", self.on_drag_leave)
                w.dnd_bind("<<Drop>>", self.on_files_dropped)
        else:
            print("[Files] tkinterdnd2 not installed for this Python - drag "
                  f"and drop disabled. Install it with:\n    {sys.executable} "
                  "-m pip install tkinterdnd2")

        self.file_tree.bind("<<TreeviewSelect>>", self.on_file_selected)
        self.file_tree.bind("<Double-1>", self.on_file_double_clicked)

        self.remove_btn = tk.Button(parent, text="Remove File from Context",
                                    width=24, state="disabled",
                                    command=self.on_remove_file,
                                    highlightbackground=RIGHT_BG)
        self.remove_btn.pack(pady=(10, 6))

        # Finder-style path bar (centered, under the button) showing where
        # the selected file lives on disk.
        self.path_bar = tk.Frame(parent, bg=PATH_BAR_BG)
        self.path_bar.pack(pady=(0, 24))
        self._path_item = None
        self._right_width = 0
        self._update_path_bar(None)
        # Re-fit the path bar when the window (and so the pane) is resized.
        parent.bind("<Configure>", self._on_right_resized, add="+")

        tk.Label(parent, text="Your Notes", bg=RIGHT_BG,
                 font=("Helvetica", 13)).pack(anchor="w", padx=20)

        # One note per context, saved automatically while you type.
        self._notes_placeholder = True   # showing NOTES_PLACEHOLDER?
        self._notes_saved_text = ""      # what the database last got
        self._notes_after = None         # pending autosave timer
        self.notes = tk.Text(parent, height=8, wrap="word",
                             font=("Helvetica", 14), relief="flat", bd=4)
        self.notes.insert("1.0", NOTES_PLACEHOLDER)
        self.notes.pack(fill="both", expand=True, padx=20, pady=(2, 4))
        self.notes.bind("<FocusIn>", self.on_notes_focus)
        self.notes.bind("<FocusOut>", self.on_notes_focus_out)
        self.notes.bind("<KeyRelease>", self.on_notes_typed)

    # ---------------------------------------------------------------- actions
    def _selected_context_iid(self):
        sel = self.context_tree.selection()
        return sel[0] if sel else None

    def _report(self, message):
        """Show an error/notice in the status line and the terminal."""
        print(f"[Store] {message}")
        self.status_msg.config(text=message)

    def _load_contexts(self):
        """Fill the context list from the database. Returns the most
        recently activated context (or None)."""
        contexts = self.store.list_contexts()
        for ctx in contexts:
            self.context_tree.insert(
                "", "end", iid=str(ctx.id),
                values=(ctx.name, format_timestamp(ctx.last_accessed_at)))
        print(f"[Store] Loaded {len(contexts)} context(s)")
        dated = [c for c in contexts if c.last_accessed_at]
        return max(dated, key=lambda c: c.last_accessed_at, default=None)

    def _set_current_context(self, iid):
        """Make the context in row `iid` (or none) the current one and show
        its files and note on the right."""
        self._flush_notes()   # save the previous context's note first
        if iid is None or not self.context_tree.exists(iid):
            self.current_context, self.current_context_id = None, None
        else:
            self.current_context = self.context_tree.set(iid, "name")
            self.current_context_id = int(iid)
        self._refresh_heading()
        self._load_items()
        self._load_notes()

    def _refresh_heading(self):
        self.context_title.config(
            text=f"Current Context: {self.current_context or '(none)'}")

    def _selected_file(self):
        sel = self.file_tree.selection()
        return sel[0] if sel else None

    def on_context_selected(self, _event=None):
        iid = self._selected_context_iid()
        self._apply_activation_state()   # updates Delete / Activate buttons
        if not iid:
            return
        name = self.context_tree.set(iid, "name")
        print(f"[Context List] Selected context: {name}")
        if int(iid) != self.current_context_id:
            self._set_current_context(iid)
            print(f"[Context List] Switched current context to: {name}")

    # ------------------------------------------------ add / delete / rename
    def on_add_context(self):
        self._commit_rename()
        try:
            ctx = self.store.add_context()   # named "New Context N"
        except StoreError as exc:
            self._report(f"Couldn't add a context: {exc}")
            return
        iid = self.context_tree.insert("", "end", iid=str(ctx.id),
                                       values=(ctx.name, NO_DATE))
        print(f"[Context List] Added context: {ctx.name}")
        self._resort_contexts()   # keep the list in the chosen order
        self.context_tree.selection_set(iid)
        self.context_tree.see(iid)
        # Open the rename box straight away (like a new Finder folder).
        self.context_tree.after_idle(lambda: self._start_rename(iid))

    # ---------------------------------------------------------------- sorting
    def on_context_heading_clicked(self, col):
        self._commit_rename()
        if self._ctx_sort and self._ctx_sort[0] == col:
            descending = not self._ctx_sort[1]   # same column: flip order
        else:
            descending = False                    # new column: ascending
        self._ctx_sort = (col, descending)
        self._resort_contexts()
        print(f"[Context List] Sorted by {CONTEXT_HEADINGS[col]} "
              f"({'descending' if descending else 'ascending'})")

    def on_context_heading_double_clicked(self, event):
        tree = self.context_tree
        if tree.identify_region(event.x, event.y) != "heading":
            return None   # double-click on a row: leave to normal handling
        col_ref = tree.identify_column(event.x)   # e.g. "#1"
        cols = tree["columns"]
        index = int(col_ref.lstrip("#") or 0) - 1
        if 0 <= index < len(cols):
            self.on_context_heading_clicked(cols[index])
        return "break"

    def _resort_contexts(self):
        """Re-order rows by the current sort (no-op if never sorted)."""
        if not self._ctx_sort:
            return
        col, descending = self._ctx_sort
        rows = list(self.context_tree.get_children())

        if col == "name":
            rows.sort(key=lambda i: natural_key(self.context_tree.set(i, col)),
                      reverse=descending)
        else:
            # Real dates first (in the chosen order); unknown ones ("...")
            # always go to the bottom, keeping their relative order.
            dated = [(parse_date(self.context_tree.set(i, col)), i)
                     for i in rows]
            known = sorted((d for d in dated if d[0]), key=lambda d: d[0],
                           reverse=descending)
            rows = [i for _, i in known] + [i for d, i in dated if not d]

        for index, iid in enumerate(rows):
            self.context_tree.move(iid, "", index)

        # Show ▲ / ▼ on the sorted column only.
        for c, title in CONTEXT_HEADINGS.items():
            arrow = (" ▼" if descending else " ▲") if c == col else ""
            self.context_tree.heading(c, text=title + arrow)

        sel = self._selected_context_iid()
        if sel:
            self.context_tree.see(sel)

    def on_delete_context(self):
        iid = self._selected_context_iid()
        if not iid:
            return
        self._cancel_rename()
        name = self.context_tree.set(iid, "name")
        try:
            # Also deletes the context's file aliases, cards and note.
            self.store.delete_context(int(iid))
        except StoreError as exc:
            self._report(f"Couldn't delete {name}: {exc}")
            return
        self.context_tree.delete(iid)
        print(f"[Context List] Deleted context: {name}")
        self.status_msg.config(text=f"Context {name} was deleted")
        if int(iid) == self.current_context_id:
            self._cancel_notes_autosave()   # its note is gone with it
            self._notes_saved_text = self._notes_text()
            self._set_current_context(None)
        self._apply_activation_state()

    def on_context_clicked(self, event):
        """Clicking a row that's already selected starts renaming it."""
        if self._rename_entry is not None:
            return  # the global click handler confirms the current rename
        row = self.context_tree.identify_row(event.y)
        region = self.context_tree.identify_region(event.x, event.y)
        if row and region == "cell" and row in self.context_tree.selection():
            self._start_rename(row)
            return "break"

    def _start_rename(self, iid):
        if not self.context_tree.exists(iid):
            return
        self.context_tree.see(iid)
        self.context_tree.update_idletasks()
        bbox = self.context_tree.bbox(iid, "name")
        if not bbox:
            return
        x, y, w, h = bbox
        old = self.context_tree.set(iid, "name")

        entry = tk.Entry(self.context_tree, font=("Helvetica", 14),
                         relief="solid", bd=1)
        entry.insert(0, old)
        entry.select_range(0, "end")
        entry.icursor("end")
        entry.place(x=x, y=y, width=w, height=h)
        entry.focus_set()
        entry.bind("<Return>", lambda e: self._commit_rename())
        entry.bind("<Escape>", lambda e: self._cancel_rename())
        entry.bind("<FocusOut>", lambda e: self._commit_rename())

        self._rename_entry, self._rename_iid = entry, iid
        print(f"[Context List] Renaming context: {old}")

    def _on_any_click(self, event):
        """Clicking anywhere outside the rename box confirms the new name."""
        if self._rename_entry is not None and event.widget is not self._rename_entry:
            self._commit_rename()

    def _end_rename(self):
        entry, iid = self._rename_entry, self._rename_iid
        # Clear first: destroying the entry fires <FocusOut> again.
        self._rename_entry = self._rename_iid = None
        text = entry.get().strip()
        entry.destroy()
        return iid, text

    def _cancel_rename(self):
        if self._rename_entry is None:
            return
        iid, _ = self._end_rename()
        print(f"[Context List] Rename cancelled: "
              f"{self.context_tree.set(iid, 'name')}")

    def _commit_rename(self):
        if self._rename_entry is None:
            return
        iid, new = self._end_rename()
        if not self.context_tree.exists(iid):
            return
        old = self.context_tree.set(iid, "name")
        if not new or new == old:
            print(f"[Context List] Name unchanged: {old}")
            return
        try:
            ctx = self.store.rename_context(int(iid), new)
        except DuplicateNameError:
            # Names are unique regardless of upper/lower case.
            print(f"[Context List] Rename rejected, {new!r} already exists")
            self.status_msg.config(text=f"A context named {new} already exists")
            return
        except StoreError as exc:
            self._report(f"Couldn't rename {old}: {exc}")
            return
        self.context_tree.set(iid, "name", ctx.name)
        print(f"[Context List] Renamed context: {old!r} -> {ctx.name!r}")
        if int(iid) == self.current_context_id:
            self.current_context = ctx.name
            self._refresh_heading()
        self._resort_contexts()

    def on_popup_toggled(self):
        print(f"[Pop-Up Box] Enabled: {self.popup_var.get()}")

    # ---------------------------------------------------------- card reader
    def on_connect(self):
        if self.scanner_on:
            self.reader.stop()
            self._show_scanner("Scanner is disconnected.", on=False)
            print("[Scanner] Disconnected")
        else:
            print("[Scanner] Connecting")
            self._show_scanner("Connecting to scanner…", on=True)
            self.reader.start()
            self._poll_reader()

    def _show_scanner(self, text, on, connected=False):
        self.scanner_on = on
        self.led.itemconfig(self.led_dot, fill=LED_ON if connected else LED_OFF)
        self.scanner_label.config(text=text)
        self.connect_btn.config(text="Disconnect" if on else "Connect")
        if not on:
            # Losing the reader isn't the same as lifting the card: the
            # context stays open.
            self._card_on_reader = self._card_lifted = None

    def _poll_reader(self):
        if not self.scanner_on:
            return
        if self._reader_after is not None:
            self.root.after_cancel(self._reader_after)
        self._reader_after = self.root.after(100, self._poll_reader)
        for kind, value in self.reader.poll():
            print(f"[Scanner] {kind}: {value}")
            if kind == "connected":
                self._show_scanner("Scanner is connected.", on=True,
                                   connected=True)
            elif kind == "disconnected":
                self._show_scanner("Scanner is disconnected.", on=False)
                self.status_msg.config(text=value)
            elif kind == "placed":
                self._card_on_reader = self._card_to_open = value
                self._card_lifted = None
                self._dismiss_lift_dialog()
                self._follow_card()
            elif kind == "removed":
                self._card_on_reader, self._card_lifted = None, value
                if not self.popup_var.get():
                    # It would be opened only to be closed again.
                    self._card_to_open = None
                self._follow_card()

    def _follow_card(self):
        """Act on the last card placed or lifted. While windows are being
        opened or closed this waits; it is called again afterwards."""
        if self._busy:
            return
        if self._card_to_open:
            uid, self._card_to_open = self._card_to_open, None
            ctx = self.store.context_for_card(uid)
            if ctx is None:
                self.status_msg.config(text="New card. " + (
                    f"Press Associate Card to link it to {self.current_context}"
                    if self.context_active else
                    "Activate a context, then press Associate Card to link it"))
            elif not self.context_active:
                iid = str(ctx.id)
                self._commit_rename()
                self.context_tree.selection_set(iid)
                self.context_tree.see(iid)
                self._set_current_context(iid)
                self.on_activate_context()
            elif ctx.id != self.current_context_id:
                self._card_to_open = uid    # opened once this one has closed
                self.on_close_context()
                return
        if self._card_lifted and not self._busy:
            uid, self._card_lifted = self._card_lifted, None
            ctx = self.store.context_for_card(uid)
            if (self.context_active and ctx is not None
                    and ctx.id == self.current_context_id):
                if self.popup_var.get():
                    self._ask_to_close()
                else:
                    self.on_close_context()

    def _ask_to_close(self):
        """The card was lifted: offer to close its context."""
        self._dismiss_lift_dialog()
        # Not tied to the main window, which may be minimized or hidden
        # behind the windows being worked in.
        dialog = self._lift_dialog = tk.Toplevel(self.root, padx=24, pady=18)
        dialog.title("Card removed")
        dialog.resizable(False, False)
        dialog.attributes("-topmost", True)
        dialog.protocol("WM_DELETE_WINDOW", self._dismiss_lift_dialog)
        dialog.bind("<Escape>", lambda e: self._dismiss_lift_dialog())
        text = f"Close {self.current_context}?"
        if self.windows is not None:
            text += ("\n\nIts Finder and Firefox windows will be saved and "
                     "closed.")
        tk.Label(dialog, text=text, font=("Helvetica", 14), wraplength=320,
                 justify="left").pack(pady=(0, 16))
        tk.Button(dialog, text="Close Context", width=13,
                  command=self.on_close_context).pack(side="right")
        tk.Button(dialog, text="Keep Open", width=13,
                  command=self._dismiss_lift_dialog).pack(side="right", padx=8)
        dialog.update_idletasks()
        x = (dialog.winfo_screenwidth() - dialog.winfo_reqwidth()) // 2
        y = (dialog.winfo_screenheight() - dialog.winfo_reqheight()) // 3
        dialog.geometry(f"+{x}+{y}")

    def _dismiss_lift_dialog(self):
        if self._lift_dialog is not None:
            self._lift_dialog.destroy()
            self._lift_dialog = None

    def on_activate_context(self):
        self._commit_rename()
        if self.context_active or self._busy:
            return
        iid = self._selected_context_iid()
        if not iid:
            print("[Context] Activate Context: no context selected")
            return
        try:
            ctx = self.store.mark_accessed(int(iid))   # Date Last Accessed
        except StoreError as exc:
            self._report(f"Couldn't activate: {exc}")
            return
        self.context_tree.set(iid, "accessed",
                              format_timestamp(ctx.last_accessed_at))
        self._resort_contexts()
        self.context_active = True
        print(f"[Context] Activate Context: {ctx.name}")
        self.status_msg.config(text=f"{ctx.name} activated")
        self._reopen_windows(ctx)
        self._apply_activation_state()

    def on_close_context(self):
        if not self.context_active or self._busy:
            return
        self._dismiss_lift_dialog()
        self._flush_notes()
        print(f"[Context] Close Current Context: {self.current_context}")
        if self.windows is None:
            self._finish_closing()
            return
        self._busy = "closing"
        self._apply_activation_state()
        self.status_msg.config(
            text=f"Saving {self.current_context}'s windows…")
        self._in_background(self.windows.save_windows, self._windows_saved)

    def _finish_closing(self, problems=()):
        self._busy = None
        self.context_active = False
        self._apply_activation_state()
        self._show_outcome(f"{self.current_context} closed", problems)
        self._follow_card()

    # ------------------------------------- Finder / Firefox windows
    def _in_background(self, work, done):
        """Run `work()` in a thread, then `done(result, error)` back here.
        `work` must not touch the GUI or the database."""
        outcome = []

        def run():
            try:
                outcome.append((work(), None))
            except Exception as exc:   # whatever it is, don't stay busy
                outcome.append((None, exc))

        def check():
            if outcome:
                done(*outcome[0])
            else:
                self.root.after(100, check)

        threading.Thread(target=run, daemon=True).start()
        self.root.after(100, check)

    def _show_outcome(self, message, problems):
        for problem in problems:
            print(f"[Windows] {problem}")
        if problems:
            message += f". {problems[0]}"
            if len(problems) > 1:
                message += f" (+{len(problems) - 1} more, see the terminal)"
        self.status_msg.config(text=message)

    def _reopen_windows(self, ctx):
        """Rebuild the windows saved when `ctx` was last closed."""
        if self.windows is None:
            return
        try:
            saved = self.store.load_windows(ctx.id)
        except StoreError as exc:
            self._report(f"Couldn't load {ctx.name}'s windows: {exc}")
            return
        if not any(saved.values()):
            return
        self._busy = "opening"
        self.status_msg.config(text=f"Reopening {ctx.name}'s windows…")

        def done(_result, error):
            self._busy = None
            self._apply_activation_state()
            self._show_outcome(f"{ctx.name} activated",
                               [str(error)] if error else self.windows.problems)
            self._follow_card()

        self._in_background(lambda: self.windows.recreate_windows(saved), done)

    def _windows_saved(self, saved, error):
        """Store the windows, and close them only once that has worked."""
        problems = [str(error)] if error else list(self.windows.problems)
        if saved:
            try:
                self.store.save_windows(self.current_context_id, saved)
            except StoreError as exc:
                problems.append(f"Windows not saved, so left open: {exc}")
                saved = None
        if not saved:
            self._finish_closing(problems)
            return
        print("[Windows] Saved " + ", ".join(
            f"{len(windows)} {app.capitalize()} window(s)"
            for app, windows in saved.items()))

        def done(_result, error):
            self._finish_closing(
                problems + ([str(error)] if error else self.windows.problems))

        self._in_background(self.windows.close_windows, done)

    # ------------------------------------------------------ activation state
    def _setup_locking(self):
        """A 'Locked' bindtag that swallows clicks/keys on a locked list."""
        swallow = lambda e: "break"
        for seq in ("<ButtonPress>", "<ButtonRelease>", "<B1-Motion>",
                    "<KeyPress>"):
            self.root.bind_class("Locked", seq, swallow)
        for tree in (self.context_tree, self.file_tree):
            tree.tag_configure("locked", foreground="#9a9a9a")

    @staticmethod
    def _set_tree_locked(tree, locked):
        tags = list(tree.bindtags())
        if locked and "Locked" not in tags:
            tree.bindtags(["Locked"] + tags)   # runs first, blocks the rest
        elif not locked and "Locked" in tags:
            tags.remove("Locked")
            tree.bindtags(tags)
        for iid in tree.get_children():        # grey out / restore rows
            row_tags = set(tree.item(iid, "tags") or ())
            row_tags.discard("locked")
            if locked:
                row_tags.add("locked")
            tree.item(iid, tags=tuple(row_tags))

    def _is_usable(self):
        """Can the right pane be used? Only while a context is active."""
        return self.context_active and self._busy != "closing"

    def _apply_activation_state(self):
        """Enable/disable widgets for the activated vs. not-activated state.

        Not activated: left pane usable; right pane only "Activate Context"
                       (when a context is selected).
        Activated:     left pane locked except Pop-Up Box + Connect;
                       right pane usable except "Activate Context".
        While windows are being reopened, "Close Current Context" waits; while
        they are being saved and closed, everything does.
        """
        active = self.context_active
        usable = self._is_usable()
        on = lambda flag: "normal" if flag else "disabled"
        has_ctx = self._selected_context_iid() is not None

        # Left pane (Pop-Up Box checkbox and Connect are never touched)
        self.add_ctx_btn.config(state=on(not active))
        self.delete_ctx_btn.config(state=on(not active and has_ctx))
        self._set_tree_locked(self.context_tree, active)

        # Right pane
        self.right_btns["Activate Context"].config(
            state=on(not active and has_ctx))
        self.right_btns["Close Current Context"].config(
            state=on(active and not self._busy))
        for name in ("Associate Card", "Disassociate Card"):
            self.right_btns[name].config(state=on(usable))
        if not usable:
            self.file_tree.selection_remove(self.file_tree.selection())
            self._update_path_bar(None)
        self._set_tree_locked(self.file_tree, not usable)
        self.remove_btn.config(
            state=on(usable and self._selected_file() is not None))
        self.notes.config(state=on(usable), fg=self._notes_fg())

    def _card_for_button(self):
        """The card on the reader, or None after saying what to do."""
        if self._card_on_reader is None:
            self.status_msg.config(
                text="Place a card on the reader first" if self.scanner_on
                else "Connect to the scanner first, then place a card on it")
        return self._card_on_reader

    def on_associate_card(self):
        uid = self._card_for_button()
        if uid is None:
            return
        try:
            self.store.associate_card(self.current_context_id, uid)
        except CardInUseError as exc:
            self.status_msg.config(
                text=f"This card belongs to {exc.context_name}. Disassociate "
                     "it there first")
            return
        except StoreError as exc:
            self._report(f"Card not associated: {exc}")
            return
        print(f"[Card] Associated {uid} with: {self.current_context}")
        self.status_msg.config(
            text=f"Card associated with {self.current_context}")

    def on_disassociate_card(self):
        uid = self._card_for_button()
        if uid is None:
            return
        ctx = self.store.context_for_card(uid)
        if ctx is None or ctx.id != self.current_context_id:
            self.status_msg.config(
                text=f"This card isn't associated with {self.current_context}")
            return
        self.store.disassociate_card(uid)
        print(f"[Card] Disassociated {uid} from: {self.current_context}")
        self.status_msg.config(
            text=f"Card disassociated from {self.current_context}")

    def on_file_selected(self, _event=None):
        f = self._selected_file()
        if f:
            print(f"[Files] Selected file: {f}")
        self.remove_btn.config(
            state="normal" if f and self._is_usable() else "disabled")
        self._update_path_bar(f)

    def on_file_double_clicked(self, _event=None):
        print(f"[Files] Open file: {self._selected_file()}")

    def on_remove_file(self):
        f = self._selected_file()
        if f:
            name = os.path.basename(f)
            item_id = self._item_ids.get(f)
            try:
                if item_id is not None:
                    self.store.remove_item(item_id)
            except StoreError as exc:
                self._report(f"Couldn't remove {name}: {exc}")
                return
            self._item_ids.pop(f, None)
            print(f"[Files] Remove File from Context: {f} "
                  f"(context: {self.current_context})")
            self.file_tree.delete(f)
            self.status_msg.config(
                text=f"{name} was removed from {self.current_context}")
        self.remove_btn.config(state="disabled")
        self._update_path_bar(None)

    # -------------------------------------------------------------- path bar
    def _path_bar_text(self, text, fg="#777777"):
        tk.Label(self.path_bar, text=text, bg=PATH_BAR_BG, fg=fg,
                 font=("Helvetica", 12)).pack(side="left", padx=(6, 0))

    def _path_bar_link(self, text, on_click):
        """A clickable crumb that underlines and turns blue on hover."""
        normal, hover = ("Helvetica", 12), ("Helvetica", 12, "underline")
        lbl = tk.Label(self.path_bar, text=text, bg=PATH_BAR_BG, fg="black",
                       font=normal, cursor="hand2")
        lbl.pack(side="left", padx=(2, 0))
        lbl.bind("<Enter>", lambda e: lbl.config(fg=LINK_FG, font=hover))
        lbl.bind("<Leave>", lambda e: lbl.config(fg="black", font=normal))
        lbl.bind("<Button-1>", on_click)
        return lbl

    @staticmethod
    def _short(name, max_chars):
        if len(name) <= max_chars:
            return name
        return name[:max_chars - 1] + "…"

    def _on_right_resized(self, event):
        if event.width != self._right_width:
            self._right_width = event.width
            self._update_path_bar(self._path_item)

    def _update_path_bar(self, item_id):
        """Show `item_id`'s location, shortening names until it fits."""
        self._path_item = item_id
        available = self.path_bar.master.winfo_width() - 40  # pane padding
        max_chars = CRUMB_MAX_CHARS
        while True:
            self._render_path_bar(item_id, max_chars)
            if available <= 0 or max_chars <= CRUMB_MIN_CHARS:
                break   # pane not laid out yet, or can't shorten further
            self.path_bar.update_idletasks()
            if self.path_bar.winfo_reqwidth() <= available:
                break
            max_chars -= 2

    def _render_path_bar(self, item_id, max_chars):
        for child in self.path_bar.winfo_children():
            child.destroy()

        if item_id is None:
            self._path_bar_text("Select a file to see its location.")
            return
        if not os.path.isabs(item_id):
            # The built-in sample rows don't point at real files.
            self._path_bar_text(f"📄 {item_id} — sample entry, no location "
                                "on disk")
            return

        crumbs = path_crumbs(item_id)
        folders, item = crumbs[:-1], crumbs[-1]

        hidden = []
        if len(folders) > MAX_FOLDERS_SHOWN:
            keep_tail = MAX_FOLDERS_SHOWN - 1
            hidden = folders[1:-keep_tail]
            folders = [folders[0], None] + folders[-keep_tail:]  # None = "…"

        for crumb in folders:
            if crumb is None:
                self._path_bar_link(
                    "…", lambda e, h=hidden: self._show_hidden_folders(e, h))
            else:
                label, path, icon = crumb
                self._path_bar_link(
                    f"{icon} {self._short(label, max_chars)}",
                    lambda e, p=path: self.on_path_folder_clicked(p))
            self._path_bar_text("›", fg="#999999")

        label, path, icon = item
        self._path_bar_link(f"{icon} {self._short(label, max_chars)}",
                            lambda e, p=path: self.on_path_item_clicked(p))

    def _show_hidden_folders(self, event, hidden):
        """Pop-up menu listing the folders collapsed into '…'."""
        menu = tk.Menu(self.root, tearoff=False)
        for label, path, icon in hidden:
            menu.add_command(
                label=f"{icon} {label}",
                command=lambda p=path: self.on_path_folder_clicked(p))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def on_path_folder_clicked(self, path):
        print(f"[Path Bar] Folder clicked: {path}")
        self._open_in_os(path)

    def on_path_item_clicked(self, path):
        print(f"[Path Bar] File clicked: {path}")
        if self._open_in_os(path):
            self._record_item_opened(path)

    def _record_item_opened(self, path):
        """Update the item's Date Last Opened (database and list)."""
        item_id = self._item_ids.get(path)
        if item_id is None:
            return
        try:
            self.store.mark_item_opened(item_id)
        except StoreError as exc:
            self._report(f"Couldn't record opening {path}: {exc}")
            return
        for item in self.store.list_items(self.current_context_id):
            if item.id == item_id and self.file_tree.exists(path):
                self.file_tree.set(path, "opened",
                                   format_timestamp(item.last_opened_at, ""))

    def _open_in_os(self, path):
        """Open a folder in Finder, or a file in its default app (macOS
        `open`). Returns True if it was opened."""
        name = os.path.basename(path) or path
        if not os.path.exists(path):
            print(f"[Path Bar] Can't open, no longer exists: {path}")
            self.status_msg.config(text=f"{name} could not be found")
            return False
        try:
            # Popen (not run) so the GUI doesn't wait for the app to launch.
            subprocess.Popen(["open", path])
            print(f"[Path Bar] Opened: {path}")
            self.status_msg.config(text=f"Opened {name}")
            return True
        except OSError as exc:
            print(f"[Path Bar] Failed to open {path}: {exc}")
            self.status_msg.config(text=f"{name} could not be opened")
            return False

    # ----------------------------------------------------------- drag & drop
    def _add_file_row(self, iid, name, kind, opened=""):
        """Insert a row into the File Alias Contents list.

        `iid` is the row's unique id (the full path for dropped files).
        """
        icon = "📁 " if kind == "folder" else "📄 "
        self.file_tree.insert("", "end", iid=iid,
                              values=(icon + name,
                                      "" if kind == "folder" else kind,
                                      opened))

    @staticmethod
    def _kind_for(path):
        """File type shown in the Kind column: extension, 'folder' or 'file'."""
        if os.path.isdir(path) and not os.path.splitext(path)[1]:
            return "folder"
        ext = os.path.splitext(path)[1].lstrip(".").lower()
        return ext or "file"

    def on_drag_enter(self, event):
        if not self._is_usable():
            self.status_msg.config(
                text="Activate a context before adding files")
            return "refuse_drop"
        self.files_section.config(highlightbackground=DROP_HIGHLIGHT)
        return event.action

    def on_drag_leave(self, event):
        self.files_section.config(highlightbackground=RIGHT_BG)
        return event.action

    def on_files_dropped(self, event):
        self.files_section.config(highlightbackground=RIGHT_BG)
        if not self._is_usable():
            print("[Files] Drop ignored - activate a context first")
            self.status_msg.config(
                text="Activate a context before adding files")
            return "refuse_drop"
        # event.data is a Tcl list; paths with spaces come wrapped in {}.
        paths = self.root.tk.splitlist(event.data)
        last_added = None
        for raw in paths:
            path = os.path.normpath(raw)
            name = os.path.basename(path)
            kind = self._kind_for(path)
            try:
                item = self.store.add_item(self.current_context_id, path, kind)
            except DuplicateItemError:
                print(f"[Files] Already in context, skipped: {path}")
                continue
            except StoreError as exc:
                self._report(f"Couldn't add {name}: {exc}")
                continue
            self._add_file_row(item.path, item.name, item.kind)
            self._item_ids[item.path] = item.id
            last_added = item.path
            print(f"[Files] Dropped file added to {self.current_context}: "
                  f"name={name!r}, kind={kind!r}, path={path!r}")
            self.status_msg.config(
                text=f"{name} was added to {self.current_context}")
        if last_added:
            self.file_tree.see(last_added)
        return event.action

    # ------------------------------------------------------------ file list
    def _load_items(self):
        """Show the current context's file aliases in File Alias Contents."""
        self.file_tree.delete(*self.file_tree.get_children())
        self._item_ids = {}
        if self.current_context_id is not None:
            for item in self.store.list_items(self.current_context_id):
                self._add_file_row(item.path, item.name, item.kind,
                                   format_timestamp(item.last_opened_at, ""))
                self._item_ids[item.path] = item.id
        # Keep new rows greyed out / clickable to match the activation state.
        self._set_tree_locked(self.file_tree, not self._is_usable())
        self._update_path_bar(None)

    # ---------------------------------------------------------------- notes
    def _notes_text(self):
        return "" if self._notes_placeholder else self.notes.get("1.0", "end-1c")

    def _notes_fg(self):
        greyed = self._notes_placeholder or not self._is_usable()
        return "#9a9a9a" if greyed else "black"

    def _show_notes(self, text):
        """Put `text` (or the placeholder if empty) in the notes box."""
        state = self.notes.cget("state")
        self.notes.config(state="normal")   # a disabled Text can't be edited
        self.notes.delete("1.0", "end")
        self._notes_placeholder = not text
        self.notes.insert("1.0", text or NOTES_PLACEHOLDER)
        self.notes.config(state=state, fg=self._notes_fg())

    def _load_notes(self):
        ctx = (self.store.get_context(self.current_context_id)
               if self.current_context_id is not None else None)
        text = ctx.notes if ctx else ""
        self._notes_saved_text = text
        self._show_notes(text)

    def _cancel_notes_autosave(self):
        if self._notes_after is not None:
            self.root.after_cancel(self._notes_after)
            self._notes_after = None

    def _flush_notes(self):
        """Save the note now if it changed since the last save."""
        self._cancel_notes_autosave()
        if self.current_context_id is None:
            return
        text = self._notes_text()
        if text == self._notes_saved_text:
            return
        try:
            self.store.set_notes(self.current_context_id, text)
        except StoreError as exc:
            self._report(f"Notes not saved: {exc}")
            return
        self._notes_saved_text = text
        print(f"[Notes] Saved notes for {self.current_context}")

    def on_notes_focus(self, _event=None):
        if self._notes_placeholder and self.notes.cget("state") == "normal":
            self.notes.delete("1.0", "end")
            self._notes_placeholder = False
            self.notes.config(fg=self._notes_fg())

    def on_notes_typed(self, _event=None):
        """Autosave shortly after the user stops typing."""
        if self.notes.cget("state") != "normal" or self._notes_placeholder:
            return
        self._cancel_notes_autosave()
        self._notes_after = self.root.after(NOTES_AUTOSAVE_MS,
                                            self._flush_notes)

    def on_notes_focus_out(self, _event=None):
        self._flush_notes()
        if not self._notes_text():
            self._show_notes("")   # bring back the placeholder

    # ----------------------------------------------------------------- quit
    def on_quit(self):
        self._commit_rename()
        self._flush_notes()
        self.reader.stop()
        if self._reader_after is not None:
            self.root.after_cancel(self._reader_after)
        self.store.close()
        print("[Store] Saved and closed the database")
        self.root.destroy()


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="WCM Context Manager prototype")
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "--sample-data", action="store_true",
        help="start with the old sample contexts and files in a temporary "
             "in-memory database (nothing is saved)")
    source.add_argument(
        "--db", default=DEFAULT_DB_PATH, metavar="PATH",
        help=f"database file to use (default: {DEFAULT_DB_PATH})")
    return parser.parse_args(argv)


if __name__ == "__main__":
    args = parse_args()
    windows = None
    if args.sample_data:
        # Nothing is kept in this mode, so never close anyone's windows.
        store = ContextStore(":memory:")
        load_sample_data(store)
        print("[Store] Using a temporary sample database - changes are "
              "not saved, and Finder and Firefox windows are left alone")
    else:
        store = ContextStore(args.db)
        print(f"[Store] Using database: {store.path}")
        if sys.platform == "darwin":
            windows = ContextWindows()

    # TkinterDnD.Tk is a drop-in replacement for tk.Tk that enables DnD.
    root = TkinterDnD.Tk() if DND_AVAILABLE else tk.Tk()
    ContextManagerApp(root, store, windows)
    if args.sample_data:
        root.title("Context Manager — sample data (not saved)")
    root.mainloop()
