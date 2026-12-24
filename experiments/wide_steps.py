"""The expanded frozen-snapshot step script: 36 mechanically pinned steps.

The first nine are the original `policy_steps.py` script, kept verbatim so the
old table can still be sliced out of the new one. The other 27 are new steps
read off the same two frozen AX trees (`results/policy-trees.json`, captured
2026-12-23T16:16:33Z) -- nothing was captured or touched for this set.

Every step is a machine rule over the tree, not a sentence a person has to
re-read. `selector` names the rule (role, label, axis, which one), the pin is
built from it against the frozen tree (`policy_wide.py --pins`), and the
expected answer is that pin's role + label + path + rect. Steps whose reading
is not unique are in `EXCLUDED` with the reason, never guessed.

Four families:
    semantic    the instruction names a label/role the tree can be matched on
    relational  a position/size relation, no vocabulary for the node itself
    typing      type into the editor; read-back expectation from the artefact
    scroll      the target is below the visible window fold; needs a scroll
"""

from __future__ import annotations

from harness.pins import Selector

STEPS = [
    # ---- the original nine (same ids, asks and selectors as policy_steps.py) ----
    {"id": "te_focus", "app": "TextEdit", "window": "rich.rtf", "verb": "focus",
     "ask": "Focus the text editor.", "family": "semantic",
     "selector": Selector(role="editor"), "ignore_label": True},
    {"id": "te_type", "app": "TextEdit", "window": "rich.rtf", "verb": "type",
     "ask": "Type skydive-lab into the text editor.", "family": "typing",
     "text": "skydive-lab",
     "readback": "helloskydive-lab",
     "readback_from": "the frozen tree's editor label 'hello' plus the typed string; "
                      "the read-back was recorded on live in results/hybrid-live.json "
                      "(model arm: seen='helloskydive-lab')",
     "selector": Selector(role="editor"), "ignore_label": True},
    {"id": "te_second_checkbox", "app": "TextEdit", "window": "rich.rtf", "verb": "click",
     "ask": "Click the second checkbox from the left.", "family": "relational",
     "selector": Selector(role="checkbox", order="left", index=1)},
    {"id": "te_leftmost_checkbox", "app": "TextEdit", "window": "rich.rtf", "verb": "click",
     "ask": "Click the leftmost checkbox.", "family": "relational",
     "selector": Selector(role="checkbox", order="left", index=0)},
    {"id": "te_smallest_button", "app": "TextEdit", "window": "rich.rtf", "verb": "click",
     "ask": "Click the smallest button.", "family": "relational",
     "selector": Selector(role="button", order="area", index=0, require_unique=True)},
    {"id": "finder_file", "app": "Finder", "window": "Hybrid Folder", "verb": "click",
     "ask": "Click the file named charlie.txt.", "family": "semantic",
     "selector": Selector(role="image", label="charlie.txt")},
    {"id": "finder_back", "app": "Finder", "window": "Hybrid Folder", "verb": "click",
     "ask": "Click the button that goes back to the previous folder.", "family": "semantic",
     "selector": Selector(role="button", label="back")},
    {"id": "finder_share", "app": "Finder", "window": "Hybrid Folder", "verb": "click",
     "ask": "Click the button that shares the selected item.", "family": "semantic",
     "selector": Selector(role="button", label="Share")},
    {"id": "finder_listview", "app": "Finder", "window": "Hybrid Folder", "verb": "click",
     "ask": "Click the radio button that shows the files as a list.", "family": "semantic",
     "selector": Selector(role="radio", label="list view")},

    # ---- TextEdit rich.rtf: new semantic + relational ----
    {"id": "te_strikethrough", "app": "TextEdit", "window": "rich.rtf", "verb": "click",
     "ask": "Click the strikethrough checkbox.", "family": "semantic",
     "selector": Selector(role="checkbox", label="strikethrough")},
    {"id": "te_text_color", "app": "TextEdit", "window": "rich.rtf", "verb": "click",
     "ask": "Click the text color button.", "family": "semantic",
     "selector": Selector(role="button", label="text color")},
    {"id": "te_text_bg_color", "app": "TextEdit", "window": "rich.rtf", "verb": "click",
     "ask": "Click the text background color button.", "family": "semantic",
     "selector": Selector(role="button", label="text background color")},
    {"id": "te_typeface", "app": "TextEdit", "window": "rich.rtf", "verb": "click",
     "ask": "Open the typeface popup.", "family": "semantic",
     "selector": Selector(role="popup", label="typeface")},
    {"id": "te_rightmost_checkbox", "app": "TextEdit", "window": "rich.rtf", "verb": "click",
     "ask": "Click the rightmost checkbox.", "family": "relational",
     "selector": Selector(role="checkbox", order="left", index=-1)},
    {"id": "te_third_checkbox", "app": "TextEdit", "window": "rich.rtf", "verb": "click",
     "ask": "Click the third checkbox from the left.", "family": "relational",
     "selector": Selector(role="checkbox", order="left", index=2)},
    {"id": "te_second_checkbox_right", "app": "TextEdit", "window": "rich.rtf", "verb": "click",
     "ask": "Click the second checkbox from the right.", "family": "relational",
     "selector": Selector(role="checkbox", order="left", index=-2)},
    {"id": "te_second_align_left", "app": "TextEdit", "window": "rich.rtf", "verb": "click",
     "ask": "Click the second alignment checkbox from the left.", "family": "relational",
     "selector": Selector(role="checkbox", label_contains="align", order="left", index=1)},
    {"id": "te_smallest_popup", "app": "TextEdit", "window": "rich.rtf", "verb": "click",
     "ask": "Click the smallest popup.", "family": "relational",
     "selector": Selector(role="popup", order="area", index=0, require_unique=True)},

    # ---- Finder Hybrid Folder: new semantic ----
    {"id": "finder_alpha", "app": "Finder", "window": "Hybrid Folder", "verb": "click",
     "ask": "Click the file named alpha.txt.", "family": "semantic",
     "selector": Selector(role="image", label="alpha.txt")},
    {"id": "finder_bravo", "app": "Finder", "window": "Hybrid Folder", "verb": "click",
     "ask": "Click the file named bravo.txt.", "family": "semantic",
     "selector": Selector(role="image", label="bravo.txt")},
    {"id": "finder_forward", "app": "Finder", "window": "Hybrid Folder", "verb": "click",
     "ask": "Click the button that goes forward to the next folder.", "family": "semantic",
     "selector": Selector(role="button", label="forward")},
    {"id": "finder_columnview", "app": "Finder", "window": "Hybrid Folder", "verb": "click",
     "ask": "Click the radio button that shows the files in columns.", "family": "semantic",
     "selector": Selector(role="radio", label="column view")},
    {"id": "finder_group", "app": "Finder", "window": "Hybrid Folder", "verb": "click",
     "ask": "Click the Group menu button.", "family": "semantic",
     "selector": Selector(role="menubutton", label="Group")},
    {"id": "finder_search", "app": "Finder", "window": "Hybrid Folder", "verb": "click",
     "ask": "Click the Search button.", "family": "semantic",
     "selector": Selector(role="button", label="Search")},
    {"id": "finder_googledrive", "app": "Finder", "window": "Hybrid Folder", "verb": "click",
     "ask": "Click Google Drive in the sidebar.", "family": "semantic",
     "selector": Selector(role="text", label="Google Drive")},
    {"id": "finder_path_tmp", "app": "Finder", "window": "Hybrid Folder", "verb": "click",
     "ask": "Click tmp in the path bar.", "family": "semantic",
     "selector": Selector(role="text", label="tmp")},

    # ---- Finder Hybrid Folder: new relational ----
    {"id": "finder_leftmost_button", "app": "Finder", "window": "Hybrid Folder", "verb": "click",
     "ask": "Click the leftmost button.", "family": "relational",
     "selector": Selector(role="button", order="left", index=0)},
    {"id": "finder_rightmost_button", "app": "Finder", "window": "Hybrid Folder", "verb": "click",
     "ask": "Click the rightmost button.", "family": "relational",
     "selector": Selector(role="button", order="left", index=-1)},
    {"id": "finder_second_button", "app": "Finder", "window": "Hybrid Folder", "verb": "click",
     "ask": "Click the second button from the left.", "family": "relational",
     "selector": Selector(role="button", order="left", index=1)},
    {"id": "finder_largest_button", "app": "Finder", "window": "Hybrid Folder", "verb": "click",
     "ask": "Click the largest button.", "family": "relational",
     "selector": Selector(role="button", order="area", index=-1, require_unique=True)},
    {"id": "finder_leftmost_radio", "app": "Finder", "window": "Hybrid Folder", "verb": "click",
     "ask": "Click the leftmost radio button.", "family": "relational",
     "selector": Selector(role="radio", order="left", index=0)},
    {"id": "finder_rightmost_radio", "app": "Finder", "window": "Hybrid Folder", "verb": "click",
     "ask": "Click the rightmost radio button.", "family": "relational",
     "selector": Selector(role="radio", order="left", index=-1)},
    {"id": "finder_second_radio", "app": "Finder", "window": "Hybrid Folder", "verb": "click",
     "ask": "Click the second radio button from the left.", "family": "relational",
     "selector": Selector(role="radio", order="left", index=1)},
    {"id": "finder_second_file", "app": "Finder", "window": "Hybrid Folder", "verb": "click",
     "ask": "Click the second file from the left.", "family": "relational",
     "selector": Selector(role="image", label_contains=".txt", order="left", index=1)},

    # ---- scroll: target is below the visible window fold in the frozen tree ----
    {"id": "finder_bluetag", "app": "Finder", "window": "Hybrid Folder", "verb": "click",
     "ask": "Scroll down in the sidebar and click the Blue tag.", "family": "scroll",
     "requires_scroll": "down",
     "selector": Selector(role="text", label="Blue")},
    {"id": "finder_orbstack", "app": "Finder", "window": "Hybrid Folder", "verb": "click",
     "ask": "Scroll down in the sidebar and click OrbStack.", "family": "scroll",
     "requires_scroll": "down",
     "selector": Selector(role="text", label="OrbStack")},
]

# Candidates taken from the same frozen trees that are NOT steps. Each failed
# because the sentence has more than one answer in the tree, or because the
# target is a duplicate label with no mechanical way to say which.
EXCLUDED = [
    {"id": "te_largest_checkbox", "app": "TextEdit", "window": "rich.rtf",
     "ask": "Click the largest checkbox.", "why": "tie",
     "selector": Selector(role="checkbox", order="area", index=0, require_unique=True)},
    {"id": "te_widest_popup", "app": "TextEdit", "window": "rich.rtf",
     "ask": "Click the widest popup.", "why": "tie",
     "selector": Selector(role="popup", label=None, order="left", index=0)},
    {"id": "te_font_size_unqualified", "app": "TextEdit", "window": "rich.rtf",
     "ask": "Click the font size control.", "why": "two labels share 'font size' (combo and button)",
     "selector": Selector(role=None, label="font size")},
    {"id": "finder_recents", "app": "Finder", "window": "Hybrid Folder",
     "ask": "Open Recents.", "why": "two sidebar rows share the label 'Recents'",
     "selector": Selector(role="text", label="Recents")},
    {"id": "finder_airdrop", "app": "Finder", "window": "Hybrid Folder",
     "ask": "Open AirDrop.", "why": "two sidebar rows share the label 'AirDrop'",
     "selector": Selector(role="text", label="AirDrop")},
    {"id": "finder_iconview_unqualified", "app": "Finder", "window": "Hybrid Folder",
     "ask": "Switch to icon view.", "why": "a list and a radio both carry 'icon view'",
     "selector": Selector(role=None, label="icon view")},
]


def by_id(step_id: str) -> dict:
    for step in STEPS:
        if step["id"] == step_id:
            return step
    raise KeyError(step_id)
