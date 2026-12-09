"""
Context Manager GUI (tkinter recreation).

All backend actions are stubs that print to the terminal.
Run with:  python3 context_manager_gui.py

Drag and drop of files needs:  python3 -m pip install tkinterdnd2
(without it the app still runs, just without drag and drop)
"""

import os
import re
import subprocess
import tkinter as tk
from tkinter import ttk

try:
    from tkinterdnd2 import TkinterDnD, DND_FILES
    DND_AVAILABLE = True
except ImportError:
    DND_AVAILABLE = False

# ---------------------------------------------------------------------------
# Sample data
# ---------------------------------------------------------------------------
CONTEXTS = [
    "Human Behavior", "Preparation Study", "Business Office", "M2M Workshop",
    "VIST_271", "Context Manager", "CSE_Switch", "Admin Stuff",
    "Application Dev", "HCI_Class", "Kaiser Project", "Colonias Project",
    "PHP Tutorial", "Context Switch Data Analysis", "RW Swift ML",
]

FILES = [
    ("cardWrap.graffle", "graffle"),
    ("Assignment_1.oo3", "oo3"),
    ("HCI_Class_Final.oo3", "oo3"),
    ("Literature_Review", "folder"),
    ("PythonScripts", "folder"),
    ("Fabrication", "folder"),
    ("DeviceEcology", "folder"),
]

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


class ContextManagerApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Context Manager")
        self.root.geometry("980x800")
        self.root.minsize(820, 640)

        self.current_context = "HCI_Class"
        self.scanner_connected = False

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

        # Activation state: start with nothing activated. Pre-select the
        # context named in the heading so "Activate Context" is ready to use.
        self.context_active = False
        self._setup_locking()
        for iid in self.context_tree.get_children():
            if self.context_tree.set(iid, "name") == self.current_context:
                self.context_tree.selection_set(iid)
                self.context_tree.see(iid)
        self._apply_activation_state()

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
        self.context_tree.heading("name", text="Created contexts", anchor="w")
        self.context_tree.heading("accessed", text="Date Last Accessed", anchor="w")
        self.context_tree.column("name", width=230, anchor="w")
        self.context_tree.column("accessed", width=170, anchor="w")

        # Rows get auto-generated ids; the context name lives in the "name"
        # column so it can be renamed.
        for name in CONTEXTS:
            self.context_tree.insert("", "end", values=(name, "..."))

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
            parent, text=f"Current Context: {self.current_context}",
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
            parent, text="cardWrap.graffle was added to HCI_Class",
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

        for name, kind in FILES:
            self._add_file_row(name, name, kind, "...")

        fx = ttk.Scrollbar(files_frame, orient="horizontal",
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
            print("[Files] tkinterdnd2 not installed - drag and drop disabled "
                  "(pip install tkinterdnd2)")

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

        self.notes = tk.Text(parent, height=8, wrap="word",
                             font=("Helvetica", 14), relief="flat", bd=4)
        self.notes.insert("1.0", "Type your notes here.")
        self.notes.pack(fill="both", expand=True, padx=20, pady=(2, 4))
        self.notes.bind("<FocusIn>", self.on_notes_focus)
        self.notes.bind("<FocusOut>", self.on_notes_saved)

    # ---------------------------------------------------------------- actions
    def _selected_context_iid(self):
        sel = self.context_tree.selection()
        return sel[0] if sel else None

    def _selected_context(self):
        iid = self._selected_context_iid()
        return self.context_tree.set(iid, "name") if iid else None

    def _context_names(self, exclude_iid=None):
        return [self.context_tree.set(i, "name")
                for i in self.context_tree.get_children() if i != exclude_iid]

    def _set_current_context(self, name):
        self.current_context = name
        self.context_title.config(
            text=f"Current Context: {name if name else '(none)'}")

    def _selected_file(self):
        sel = self.file_tree.selection()
        return sel[0] if sel else None

    def on_context_selected(self, _event=None):
        ctx = self._selected_context()
        self._apply_activation_state()   # updates Delete / Activate buttons
        if not ctx:
            return
        print(f"[Context List] Selected context: {ctx}")
        if ctx != self.current_context:
            self._set_current_context(ctx)
            print(f"[Context List] Switched current context to: {ctx}")

    # ------------------------------------------------ add / delete / rename
    def _next_new_context_name(self):
        """'New Context N', N = one more than the highest existing number."""
        numbers = [int(m.group(1)) for m in
                   (re.fullmatch(r"New Context (\d+)", n)
                    for n in self._context_names()) if m]
        return f"New Context {max(numbers, default=0) + 1}"

    def on_add_context(self):
        self._commit_rename()
        name = self._next_new_context_name()
        iid = self.context_tree.insert("", "end", values=(name, "..."))
        print(f"[Context List] Added context: {name}")
        self.context_tree.selection_set(iid)
        self.context_tree.see(iid)
        # Open the rename box straight away (like a new Finder folder).
        self.context_tree.after_idle(lambda: self._start_rename(iid))

    def on_delete_context(self):
        iid = self._selected_context_iid()
        if not iid:
            return
        self._cancel_rename()
        name = self.context_tree.set(iid, "name")
        self.context_tree.delete(iid)
        print(f"[Context List] Deleted context: {name}")
        self.status_msg.config(text=f"Context {name} was deleted")
        if name == self.current_context:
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
        if new in self._context_names(exclude_iid=iid):
            print(f"[Context List] Rename rejected, {new!r} already exists")
            self.status_msg.config(text=f"A context named {new} already exists")
            return
        self.context_tree.set(iid, "name", new)
        print(f"[Context List] Renamed context: {old!r} -> {new!r}")
        if self.current_context == old:
            self._set_current_context(new)

    def on_popup_toggled(self):
        print(f"[Pop-Up Box] Enabled: {self.popup_var.get()}")

    def on_connect(self):
        self.scanner_connected = not self.scanner_connected
        if self.scanner_connected:
            self.led.itemconfig(self.led_dot, fill=LED_ON)
            self.scanner_label.config(text="Scanner is connected.")
            self.connect_btn.config(text="Disconnect")
            print("[Scanner] Connect clicked -> scanner connected")
        else:
            self.led.itemconfig(self.led_dot, fill=LED_OFF)
            self.scanner_label.config(text="Scanner is disconnected.")
            self.connect_btn.config(text="Connect")
            print("[Scanner] Disconnect clicked -> scanner disconnected")

    def on_activate_context(self):
        self._commit_rename()
        ctx = self._selected_context()
        if not ctx:
            print("[Context] Activate Context: no context selected")
            return
        self.context_active = True
        self._apply_activation_state()
        print(f"[Context] Activate Context: {ctx}")
        self.status_msg.config(text=f"{ctx} activated")

    def on_close_context(self):
        if not self.context_active:
            return
        self.context_active = False
        self._apply_activation_state()
        print(f"[Context] Close Current Context: {self.current_context}")
        self.status_msg.config(text=f"{self.current_context} closed")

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

    def _apply_activation_state(self):
        """Enable/disable widgets for the activated vs. not-activated state.

        Not activated: left pane usable; right pane only "Activate Context"
                       (when a context is selected).
        Activated:     left pane locked except Pop-Up Box + Connect;
                       right pane usable except "Activate Context".
        """
        active = self.context_active
        on = lambda flag: "normal" if flag else "disabled"
        has_ctx = self._selected_context_iid() is not None

        # Left pane (Pop-Up Box checkbox and Connect are never touched)
        self.add_ctx_btn.config(state=on(not active))
        self.delete_ctx_btn.config(state=on(not active and has_ctx))
        self._set_tree_locked(self.context_tree, active)

        # Right pane
        self.right_btns["Activate Context"].config(
            state=on(not active and has_ctx))
        for name in ("Close Current Context", "Associate Card",
                     "Disassociate Card"):
            self.right_btns[name].config(state=on(active))
        if not active:
            self.file_tree.selection_remove(self.file_tree.selection())
            self._update_path_bar(None)
        self._set_tree_locked(self.file_tree, not active)
        self.remove_btn.config(
            state=on(active and self._selected_file() is not None))
        self.notes.config(state=on(active),
                          fg="black" if active else "#9a9a9a")

    def on_associate_card(self):
        print(f"[Card] Associate Card with: {self.current_context}")
        self.status_msg.config(text=f"Card associated with {self.current_context}")

    def on_disassociate_card(self):
        print(f"[Card] Disassociate Card from: {self.current_context}")
        self.status_msg.config(text=f"Card disassociated from {self.current_context}")

    def on_file_selected(self, _event=None):
        f = self._selected_file()
        if f:
            print(f"[Files] Selected file: {f}")
        self.remove_btn.config(
            state="normal" if f and self.context_active else "disabled")
        self._update_path_bar(f)

    def on_file_double_clicked(self, _event=None):
        print(f"[Files] Open file: {self._selected_file()}")

    def on_remove_file(self):
        f = self._selected_file()
        if f:
            name = os.path.basename(f)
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
        self._open_in_os(path)

    def _open_in_os(self, path):
        """Open a folder in Finder, or a file in its default app (macOS `open`)."""
        name = os.path.basename(path) or path
        if not os.path.exists(path):
            print(f"[Path Bar] Can't open, no longer exists: {path}")
            self.status_msg.config(text=f"{name} could not be found")
            return
        try:
            # Popen (not run) so the GUI doesn't wait for the app to launch.
            subprocess.Popen(["open", path])
            print(f"[Path Bar] Opened: {path}")
            self.status_msg.config(text=f"Opened {name}")
        except OSError as exc:
            print(f"[Path Bar] Failed to open {path}: {exc}")
            self.status_msg.config(text=f"{name} could not be opened")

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
        if not self.context_active:
            return "refuse_drop"
        self.files_section.config(highlightbackground=DROP_HIGHLIGHT)
        return event.action

    def on_drag_leave(self, event):
        self.files_section.config(highlightbackground=RIGHT_BG)
        return event.action

    def on_files_dropped(self, event):
        self.files_section.config(highlightbackground=RIGHT_BG)
        if not self.context_active:
            print("[Files] Drop ignored - activate a context first")
            return "refuse_drop"
        # event.data is a Tcl list; paths with spaces come wrapped in {}.
        paths = self.root.tk.splitlist(event.data)
        last_added = None
        for raw in paths:
            path = os.path.normpath(raw)
            name = os.path.basename(path)
            if self.file_tree.exists(path):
                print(f"[Files] Already in context, skipped: {path}")
                continue
            kind = self._kind_for(path)
            self._add_file_row(path, name, kind)
            last_added = path
            print(f"[Files] Dropped file added to {self.current_context}: "
                  f"name={name!r}, kind={kind!r}, path={path!r}")
            self.status_msg.config(
                text=f"{name} was added to {self.current_context}")
        if last_added:
            self.file_tree.see(last_added)
        return event.action

    def on_notes_focus(self, _event=None):
        if self.notes.get("1.0", "end-1c") == "Type your notes here.":
            self.notes.delete("1.0", "end")

    def on_notes_saved(self, _event=None):
        text = self.notes.get("1.0", "end-1c")
        print(f"[Notes] Notes for {self.current_context}: {text!r}")


if __name__ == "__main__":
    # TkinterDnD.Tk is a drop-in replacement for tk.Tk that enables DnD.
    root = TkinterDnD.Tk() if DND_AVAILABLE else tk.Tk()
    ContextManagerApp(root)
    root.mainloop()
