"""The frozen step script, with every truth a mechanical selector.

Nothing in this file is prose a person has to re-read: each step names the rule
that picks its target (role + label + which one along an axis), and the pin the
rule produced is captured from the live tree once and re-verified at run time
(`harness/pins.py`). Two earlier runs labelled truths in prose and one of them
was wrong.

The set is deliberately small. A step that cannot be pinned mechanically is
dropped rather than scored, and the count of survivors is part of the result.
"""

from __future__ import annotations

from harness.pins import Selector

# `family` is what the instruction asks the decider to do:
#   semantic  -- label words the tree can be matched on
#   relational -- a position/size relation, no vocabulary at all
STEPS = [
    {"id": "te_focus", "app": "TextEdit", "window": "rich.rtf", "verb": "focus",
     "ask": "Focus the text editor.", "family": "semantic",
     "selector": Selector(role="editor"), "ignore_label": True},
    {"id": "te_type", "app": "TextEdit", "window": "rich.rtf", "verb": "type",
     "ask": "Type skydive-lab into the text editor.", "family": "semantic",
     "text": "skydive-lab",
     "selector": Selector(role="editor"), "ignore_label": True},
    {"id": "te_second_checkbox", "app": "TextEdit", "window": "rich.rtf", "verb": "click",
     "ask": "Click the second checkbox from the left.", "family": "relational",
     "selector": Selector(role="checkbox", order="left", index=1)},
    {"id": "te_leftmost_checkbox", "app": "TextEdit", "window": "rich.rtf", "verb": "click",
     "ask": "Click the leftmost checkbox.", "family": "relational",
     "selector": Selector(role="checkbox", order="left", index=0)},
    {"id": "te_smallest_button", "app": "TextEdit", "window": "rich.rtf", "verb": "click",
     "ask": "Click the smallest button.", "family": "relational",
     # role is exactly `button`: a menubutton is not a button, and re-reading
     # the sentence to include one is what made this step's truth drift before.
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
]

SURFACES = [("TextEdit", "rich.rtf"), ("Finder", "Hybrid Folder")]


def by_id(step_id: str) -> dict:
    for step in STEPS:
        if step["id"] == step_id:
            return step
    raise KeyError(step_id)
