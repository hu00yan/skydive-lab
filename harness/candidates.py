"""Which elements a decider is allowed to see, in which order.

The 2026-12-23 live run found the binding limit was not comprehension but the
candidate window: a Finder window's toolbar is walked *after* a 25-row sidebar
and content, the on-device alphabet is 51 ids, so "Share" and "list view" were
never in the list the model was shown. This module is the window:

    global    every node of the app, tree order            (the old behaviour)
    focus     the target window only, tree order
    visible   the target window, clipped to what is on screen
    blocked   the target window, every node, scored in 51-id blocks
    narrowed  what the pruner can score above zero first, then tree order

`blocked` is a scoring strategy, not a list: the caller scores in blocks and
keeps the best margin. The rest truncate a single pass, which is what the model
actually does -- their prompt has one candidate per line and one id per line,
and an id is one letter.

Ordering matters as much as membership, and for a reason that is not tuning:
the tree's order is the *app's*, not the task's. A control that is drawn on the
toolbar sits after 60-70 nodes the instruction never mentions.
"""

from __future__ import annotations

from dataclasses import dataclass

from .elements import Element
from .pins import Node

# Roles a person can land on with a click or an accessibility action. Used to
# order candidates, never to filter them: a scoping step that silently drops
# roles would look like a comprehension win.
ACTABLE = frozenset({"button", "radio", "checkbox", "menubutton", "field", "editor",
                     "image", "text", "list", "row", "cell", "tab", "menuitem",
                     "popup", "combo", "slider", "link"})

SCOPES = ("global", "focus", "visible", "blocked", "narrowed", "relevance",
          "visible-relevance")


def as_element(node: Node) -> Element:
    return Element(node.role, node.label, node.x, node.y, node.w, node.h, "ax", 1.0,
                   {"path": node.path, "actions": list(node.actions)})


def as_elements(nodes: list[Node]) -> list[Element]:
    return [as_element(n) for n in nodes]


@dataclass
class Candidates:
    nodes: list[Node]
    scope: str
    order: str
    note: str = ""

    def __len__(self) -> int:
        return len(self.nodes)

    def truncate(self, n: int = 51) -> "Candidates":
        if len(self.nodes) <= n:
            return self
        return Candidates(self.nodes[:n], self.scope, self.order,
                          f"{self.note}; truncated to {n}" if self.note else f"truncated to {n}")


def _words(text: str) -> set[str]:
    return {w for w in "".join(c if c.isalnum() else " " for c in text.lower()).split()
            if len(w) > 1}


def relevance(nodes: list[Node], query: str) -> list[Node]:
    """Task-first ordering: label words the instruction shares, then actability.

    Deliberately dull -- it is a bag of words, not a model. If an ordering this
    cheap recovers the toolbar, then the fix to the old ceiling never needed to
    be a better model.
    """
    wanted = _words(query)
    def key(item):
        index, node = item
        shared = len(wanted & _words(node.label))
        return (-shared, 0 if node.role in ACTABLE else 1, index)
    return [node for _, node in sorted(enumerate(nodes), key=key)]


def on_screen(nodes: list[Node], window: tuple[int, int, int, int],
              screen: tuple[int, int]) -> list[Node]:
    """Nodes whose centre is inside both the window frame and the display.

    A window can be taller than the screen (Finder's sidebar measured 177x844
    inside a 464-tall window), so "in the window" alone is not what a person
    means by "on the screen".
    """
    wx, wy, ww, wh = window
    sw, sh = screen
    out = []
    for node in nodes:
        cx, cy = node.cx, node.cy
        if not (wx <= cx <= wx + ww and wy <= cy <= wy + wh):
            continue
        if not (0 <= cx <= sw and 0 <= cy <= sh):
            continue
        out.append(node)
    return out


def select(nodes_window: list[Node], nodes_app: list[Node], spec: str, query: str,
           *, window: tuple[int, int, int, int] | None = None,
           screen: tuple[int, int] = (1440, 900),
           pruner_scores: dict[tuple, float] | None = None) -> Candidates:
    """Apply one scoping rule. Never reorders inside `global`/`focus`."""
    if spec == "global":
        if len(nodes_app) <= len(nodes_window):
            return Candidates(nodes_window, spec, "tree")
        return Candidates(nodes_app, spec, "tree")
    if spec == "focus":
        return Candidates(nodes_window, spec, "tree")
    if spec == "visible":
        if window is None:
            return Candidates(nodes_window, spec, "tree", "no window frame; unclipped")
        return Candidates(on_screen(nodes_window, window, screen), spec, "tree")
    if spec == "blocked":
        return Candidates(nodes_window, spec, "tree")
    if spec == "relevance":
        return Candidates(relevance(nodes_window, query), spec, "relevance")
    if spec == "visible-relevance":
        pool = (on_screen(nodes_window, window, screen) if window is not None
                else nodes_window)
        return Candidates(relevance(pool, query), spec, "relevance")
    if spec == "narrowed":
        if not pruner_scores:
            return Candidates(nodes_window, spec, "tree", "pruner scored nothing")
        def key(item):
            index, node = item
            return (-pruner_scores.get(node.path, 0.0), index)
        ordered = [node for _, node in sorted(enumerate(nodes_window), key=key)]
        return Candidates(ordered, spec, "pruner-then-tree")
    raise ValueError(f"unknown scope {spec!r}; expected one of {SCOPES}")


def describe(cand: Candidates, n: int = 51) -> dict:
    head = cand.nodes[:n]
    return {"scope": cand.scope, "order": cand.order, "available": len(cand.nodes),
            "shown": len(head), "note": cand.note,
            "labels": [f"{x.role}:{x.label}" for x in head]}
