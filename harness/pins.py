"""Ground truth that cannot drift: a step's target pinned to an AX node.

Two live runs were labelled in prose -- "the smaller button", "the second
checkbox" -- and one of them was simply wrong: a 12x18 menubutton was *smaller*
than the button the sentence named. A sentence can be re-read two ways; a node
cannot. So a step's truth is now a machine identity:

    role + label + its path from the window root + its rect

captured at script-build time from the live tree (`build`), and re-verified at
run time against a fresh tree (`resolve`). A pin also records the *selector*
that produced it -- the rule a person would say out loud, applied mechanically
("checkbox, second from the left") -- and the pin only stays valid while that
rule still points at the same node. When the rule stops selecting the same
node, or selects more than one, the step is dropped rather than scored: a
smaller set of trustworthy steps beats a bigger drifting one.

Nothing here acts, and nothing here is gated: it only reads.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

from .driver_macos import normalise_role

SYNTHETIC_LABELS = {"editor": "editable area", "field": "text field"}


# ---------------------------------------------------------------- the tree


@dataclass
class Node:
    """One accessibility node, with the one property the tree gives for free."""

    path: tuple[int, ...]          # child indices from the window root
    role: str
    label: str
    x: int
    y: int
    w: int
    h: int
    depth: int
    actions: list[str] = field(default_factory=list)
    enabled: bool = True

    @property
    def cx(self) -> int:
        return self.x + self.w // 2

    @property
    def cy(self) -> int:
        return self.y + self.h // 2

    @property
    def area(self) -> int:
        return max(self.w, 1) * max(self.h, 1)

    def as_dict(self) -> dict:
        return {"path": list(self.path), "role": self.role, "label": self.label,
                "x": self.x, "y": self.y, "w": self.w, "h": self.h,
                "depth": self.depth, "actions": list(self.actions),
                "enabled": self.enabled}


def label_of(ax, node) -> tuple[str, str]:
    role = normalise_role(ax.attr(node, "AXRole"))
    title = ax.attr(node, "AXTitle")
    desc = ax.attr(node, "AXDescription")
    value = ax.attr(node, "AXValue")
    label = title or desc or (value if isinstance(value, str) else "")
    if not label and role in SYNTHETIC_LABELS:
        label = SYNTHETIC_LABELS[role]
    return role, str(label)


def rect_of(ax, node) -> tuple[int, int, int, int] | None:
    point = ax.attr(node, "AXPosition")
    size = ax.attr(node, "AXSize")
    if not (isinstance(point, tuple) and point[0] == "point"
            and isinstance(size, tuple) and size[0] == "size"):
        return None
    if size[1] <= 0 or size[2] <= 0:
        return None
    return int(point[1]), int(point[2]), int(size[1]), int(size[2])


def window(ax, app_element, title: str, *, tries: int = 10, pause: float = 0.3):
    """The window whose title matches, retried while AX reports none.

    `AXWindows` comes back empty on this box while the app is merely busy, and
    an empty list reads exactly like "the window closed". The read is retried;
    nothing else is.
    """
    for attempt in range(tries):
        windows = ax.attr(app_element, "AXWindows")
        windows = windows if isinstance(windows, list) else []
        for candidate in windows:
            name = str(ax.attr(candidate, "AXTitle") or "")
            if title.lower() in name.lower():
                return candidate, name
        if not windows:
            main = ax.attr(app_element, "AXMainWindow")
            if main:
                name = str(ax.attr(main, "AXTitle") or "")
                if title.lower() in name.lower():
                    return main, name
        if attempt + 1 < tries:
            time.sleep(pause)
    raise LookupError(f"no window titled {title!r} after {tries} reads")


def scan(ax, app: str, title: str, *, depth: int = 14, limit: int = 4000):
    """Every addressable node under one window, in tree order, with its path."""
    pid = ax.pid_named(app)
    if pid is None:
        raise LookupError(f"no running application named {app!r}")
    root, name = window(ax, ax.app(pid), title)
    nodes: list[Node] = []

    def visit(node, path: tuple[int, ...], level: int) -> None:
        if len(nodes) >= limit or level > depth:
            return
        role, label = label_of(ax, node)
        rect = rect_of(ax, node)
        if label and rect:
            enabled = ax.attr(node, "AXEnabled")
            nodes.append(Node(path, role, label, rect[0], rect[1], rect[2], rect[3],
                              level, list(ax.actions(node)),
                              enabled if isinstance(enabled, bool) else True))
        for index, kid in enumerate(ax.children(node)):
            visit(kid, path + (index,), level + 1)

    visit(root, (), 1)
    return nodes, name


# ------------------------------------------------------------ the selector


@dataclass
class Selector:
    """What a person would say, spelled so a machine cannot re-read it.

    `role` and `label` are predicates (`None` = any), `order` picks the axis a
    relational phrase is about, `index` picks which one along that axis. The
    rule is applied to the tree, never to a sentence about the tree.
    """

    role: str | None = None
    label: str | None = None        # exact, case-insensitive
    label_contains: str | None = None
    order: str | None = None        # None | "x" | "left" | "y" | "area"
    index: int = 0
    require_unique: bool = False    # a prose label with no uniqueness check

    def apply(self, nodes: list[Node]) -> tuple[list[Node], str]:
        pool = [n for n in nodes
                if (self.role is None or n.role == self.role)
                and (self.label is None or n.label.lower() == self.label.lower())
                and (self.label_contains is None
                     or self.label_contains.lower() in n.label.lower())]
        if self.order in ("x", "left"):
            pool.sort(key=lambda n: (n.cx, n.cy))
        elif self.order == "y":
            pool.sort(key=lambda n: (n.cy, n.cx))
        elif self.order == "area":
            pool.sort(key=lambda n: (n.area, n.cx, n.cy))
        if not pool:
            return [], f"no node matches role={self.role!r} label={self.label or self.label_contains!r}"
        if self.order is not None and self.require_unique and len(pool) > 1:
            # "the smallest button" with two equal minima is not a fact about
            # the screen, it is a fact about the sentence. Refuse it.
            key = self.order
            if key == "area" and pool[0].area == pool[1].area:
                return [], f"{len(pool)} nodes tie on the smallest area ({pool[0].area} px^2)"
            if key in ("x", "left") and pool[0].cx == pool[1].cx:
                return [], "two nodes tie on the leftmost x"
            if key == "y" and pool[0].cy == pool[1].cy:
                return [], "two nodes tie on the topmost y"
        if self.index >= len(pool):
            return [], f"only {len(pool)} candidates, index {self.index} out of range"
        return [pool[self.index]], ""

    def as_dict(self) -> dict:
        return {"role": self.role, "label": self.label,
                "label_contains": self.label_contains, "order": self.order,
                "index": self.index, "require_unique": self.require_unique}


def selector_from_dict(payload: dict) -> Selector:
    return Selector(**{k: payload.get(k) for k in
                       ("role", "label", "label_contains", "order", "index",
                        "require_unique")})


# ---------------------------------------------------------------- the pin


@dataclass
class Pin:
    step: str
    app: str
    window: str
    selector: Selector
    role: str
    label: str
    path: tuple[int, ...]
    x: int
    y: int
    w: int
    h: int
    twins: int = 1          # nodes in the tree sharing this role+label
    note: str = ""
    # An editor's accessibility label *is* its text, so it changes the moment
    # anyone types. Identity for those is role + path + rect, and the label is
    # recorded but not compared.
    ignore_label: bool = False

    @property
    def cx(self) -> int:
        return self.x + self.w // 2

    @property
    def cy(self) -> int:
        return self.y + self.h // 2

    @property
    def area(self) -> int:
        return max(self.w, 1) * max(self.h, 1)

    def as_dict(self) -> dict:
        return {"step": self.step, "app": self.app, "window": self.window,
                "selector": self.selector.as_dict(), "role": self.role,
                "label": self.label, "path": list(self.path),
                "x": self.x, "y": self.y, "w": self.w, "h": self.h,
                "twins": self.twins, "note": self.note,
                "ignore_label": self.ignore_label}

    @classmethod
    def from_dict(cls, payload: dict) -> "Pin":
        return cls(step=payload["step"], app=payload["app"], window=payload["window"],
                   selector=selector_from_dict(payload["selector"]),
                   role=payload["role"], label=payload["label"],
                   path=tuple(payload["path"]), x=payload["x"], y=payload["y"],
                   w=payload["w"], h=payload["h"],
                   twins=payload.get("twins", 1), note=payload.get("note", ""),
                   ignore_label=payload.get("ignore_label", False))

    def same_identity(self, node: Node) -> bool:
        if node.role != self.role or node.path != self.path:
            return False
        return True if self.ignore_label else node.label == self.label


def build(spec: dict, nodes: list[Node]) -> tuple[Pin | None, str]:
    """Pin one step's truth from the tree the script was written against."""
    picked, why = spec["selector"].apply(nodes)
    if not picked:
        return None, why
    node = picked[0]
    twins = sum(1 for n in nodes if n.role == node.role and n.label == node.label)
    return Pin(step=spec.get("step") or spec["id"], app=spec["app"], window=spec["window"],
               selector=spec["selector"], role=node.role, label=node.label,
               path=node.path, x=node.x, y=node.y, w=node.w, h=node.h,
               twins=twins), ""


def resolve(pin: Pin, nodes: list[Node], *, tol_px: int = 6) -> dict:
    """Re-verify a pin against a fresh tree. Ok, or a reason it is not.

    Three outcomes are ok:
      `path`    the same node is at the same place, and the selector still
                agrees it is the one the sentence names.
      `moved`   the rect shifted by more than `tol_px` (a window was moved or
                resized) but identity and selector still agree.
      `shifted` the path changed (the app inserted a control) but the
                role+label is unique and the selector still lands on it.

    Anything else is `stale` (selector disagrees), `ambiguous` (label not
    unique and the path is gone) or `missing`, and the step is dropped.
    """
    picked, why = pin.selector.apply(nodes)
    by_path = next((n for n in nodes if n.path == pin.path), None)
    def identity(n: Node) -> bool:
        return n.role == pin.role and (pin.ignore_label or n.label == pin.label)
    same_id = [n for n in nodes if identity(n)]
    node, mode = None, ""
    if by_path is not None and identity(by_path):
        node, mode = by_path, "path"
    elif len(same_id) == 1:
        node, mode = same_id[0], "shifted"
    elif len(same_id) > 1:
        return {"ok": False, "why": f"{len(same_id)} nodes now carry {pin.role}:{pin.label!r} "
                                    f"and the pinned path is gone; the step is ambiguous",
                "mode": "ambiguous"}
    if node is None:
        return {"ok": False, "why": f"{pin.role}:{pin.label!r} is not in the tree", "mode": "missing"}
    if not picked:
        return {"ok": False, "why": f"selector no longer selects anything: {why}", "mode": "stale"}
    if picked[0] is not node:
        return {"ok": False, "mode": "stale",
                "why": (f"the rule now picks {picked[0].role}:{picked[0].label!r} at "
                        f"{picked[0].path} instead of the pinned {node.path}")}
    moved = max(abs(node.x - pin.x), abs(node.y - pin.y)) > tol_px
    return {"ok": True, "why": "at the pinned path" if mode == "path"
            else "same role+label, new path", "mode": "moved" if moved else mode,
            "node": node, "dx": node.x - pin.x, "dy": node.y - pin.y}


def save(path: str | Path, payload: dict) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(payload, indent=1, ensure_ascii=False))


def load(path: str | Path) -> dict:
    return json.loads(Path(path).read_text())
