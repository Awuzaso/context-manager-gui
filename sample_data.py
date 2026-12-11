"""
Sample contexts and file rows for trying out the GUI.

The app normally starts blank. To bring these back for testing, run:

    python3 context_manager_gui.py --sample-data

That loads them into a temporary in-memory database, so nothing you do in
that session touches your real data (and nothing is saved when you quit).
"""

SAMPLE_CONTEXTS = [
    "Human Behavior", "Preparation Study", "Business Office", "M2M Workshop",
    "VIST_271", "Context Manager", "CSE_Switch", "Admin Stuff",
    "Application Dev", "HCI_Class", "Kaiser Project", "Colonias Project",
    "PHP Tutorial", "Context Switch Data Analysis", "RW Swift ML",
]

# The file rows from the original screenshot. They are not real files: the
# path bar shows them as "sample entry, no location on disk".
SAMPLE_FILES = [
    ("cardWrap.graffle", "graffle"),
    ("Assignment_1.oo3", "oo3"),
    ("HCI_Class_Final.oo3", "oo3"),
    ("Literature_Review", "folder"),
    ("PythonScripts", "folder"),
    ("Fabrication", "folder"),
    ("DeviceEcology", "folder"),
]
SAMPLE_FILES_CONTEXT = "HCI_Class"

# A few "last accessed" dates so sorting by date has something to sort.
# HCI_Class is the most recent, so it is selected when the app opens.
SAMPLE_ACCESS_DATES = {
    "HCI_Class": "2026-12-09 16:20:00",
    "Kaiser Project": "2026-12-08 10:05:00",
    "RW Swift ML": "2026-12-02 09:00:00",
    "Human Behavior": "2026-11-30 13:45:00",
}


def load_sample_data(store):
    """Add the sample contexts and files to `store` (a ContextStore)."""
    ids = {}
    for name in SAMPLE_CONTEXTS:
        ctx = store.add_context(name)
        ids[name] = ctx.id
        if name in SAMPLE_ACCESS_DATES:
            store.mark_accessed(ctx.id, when=SAMPLE_ACCESS_DATES[name])
    for name, kind in SAMPLE_FILES:
        store.add_item(ids[SAMPLE_FILES_CONTEXT], name, kind)
