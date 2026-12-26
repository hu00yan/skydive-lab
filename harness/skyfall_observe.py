"""Incremental accessibility observation: re-read only the branch that changed.

A full AX tree read of a Finder window costs 7-9 IPC round-trips per node
(role, title, description, value, position, size, children, plus actions and
focused for every labelled node) and measured 0.4-1.9 s for 78 elements. The
decisions themselves cost milliseconds. What changes between two observations
is usually one branch: an AX notification names the element whose value or
layout changed, and the rest of the tree is the same nodes it was.

`IncrementalObserver` keeps the last read tree as a cache of nodes keyed by
their AX element handles. Given `ChangeHint`s (the notification name and the
element it fired on, or a window title), it re-reads only the smallest cached
subtree containing that element (or only the named window), splices the fresh
branch into the cache, and returns `Element`s for everything else from the
cache. Elements for untouched nodes keep their cached handle, so a click that
follows the observation addresses the same AX element.

Safety rules, in order: a cold cache reads everything; a hint that matches no
cached node and no cached ancestor falls back to a full read (`fallback`);
`observe(None)` on a warm cache re-reads everything (`full`). Only the
`incremental` / `window` modes reuse cached nodes.

The reading rules (which attributes, which nodes are emitted, what rides in
`meta`) are the ones `driver_macos.flatten` uses, so a cold read and the full
read it replaces return the same Elements.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Any, Iterable

from .driver_macos import SYNTHETIC_LABELS, normalise_role
from .elements import Element

# Notifications about the window list / z-order. Resolving AXWindows already
# picks up a new or dropped window; nothing inside a cached window changed.
WINDOW_LIST_ONLY = frozenset({
    "AXWindowMiniaturized", "AXWindowDeminiaturized", "AXFocusedWindowChanged",
    "AXApplicationActivated", "AXApplicationDeactivated",
    "AXApplicationHidden", "AXApplicationShown",
})
# Notifications that mean the window's own geometry or lifecycle changed.
WINDOW_BODY = frozenset({
    "AXWindowCreated", "AXWindowMoved", "AXWindowResized", "AXTitleChanged",
    "AXLayoutChanged",
})
DESTROYED = "AXUIElementDestroyed"
MAX_CLIMB = 32


@dataclass(frozen=True)
class ChangeHint:
    """What an event source says changed.

    `name` is the AX notification name (or "" when the source only knows the
    window). `element` is the AX element the notification fired on, when the
    source has it. `window` is the window title, when the source knows it.
    """

    name: str = ""
    element: Any = None
    window: str | None = None


@dataclass
class ObserveStats:
    """What one `observe` call cost: counted attribute IPC and cached nodes."""

    mode: str = "cold"          # cold | full | incremental | window | fallback
    calls: int = 0              # counted AX attribute/children/actions calls
    nodes_read: int = 0         # nodes whose attributes were re-read
    nodes_kept: int = 0         # nodes served from the cache
    fresh_roots: int = 0        # windows read in full this call
    patched: int = 0            # branches re-read this call
    ms: float = 0.0

    def as_dict(self) -> dict:
        return {"mode": self.mode, "calls": self.calls, "nodes_read": self.nodes_read,
                "nodes_kept": self.nodes_kept, "fresh_roots": self.fresh_roots,
                "patched": self.patched, "ms": round(self.ms, 2)}


@dataclass
class _Node:
    handle: Any
    level: int
    role: str = "ax"
    title: Any = None
    desc: Any = None
    value: Any = None
    point: Any = None
    size: Any = None
    actions: list[str] = field(default_factory=list)
    focused: bool = False
    selected: bool = False
    children: list["_Node"] = field(default_factory=list)
    parent: "_Node | None" = None
    emittable: bool = False

    @property
    def label(self) -> str:
        if self.title:
            return str(self.title)
        if self.desc:
            return str(self.desc)
        if isinstance(self.value, str) and self.value:
            return self.value
        if self.role in SYNTHETIC_LABELS:
            return SYNTHETIC_LABELS[self.role]
        return ""


@dataclass
class _Root:
    handle: Any
    title: str
    node: _Node


class _CountingAX:
    """Counts the attribute IPC calls the observation makes."""

    def __init__(self, ax, stats: ObserveStats):
        self._ax = ax
        self._stats = stats

    def attr(self, element, name: str):
        self._stats.calls += 1
        return self._ax.attr(element, name)

    def children(self, element) -> list:
        self._stats.calls += 1
        return list(self._ax.children(element) or [])

    def actions(self, element) -> list[str]:
        self._stats.calls += 1
        return list(self._ax.actions(element) or [])

    def equal(self, a, b) -> bool:
        fn = getattr(self._ax, "equal", None)
        if fn is not None:
            try:
                return bool(fn(a, b))
            except Exception:  # noqa: BLE001 - a broken handle is just unequal
                return False
        return a is b or a == b

    def __getattr__(self, name: str):
        return getattr(self._ax, name)


def _emittable(node: _Node) -> bool:
    point, size = node.point, node.size
    try:
        finite = all(math.isfinite(float(v)) for v in
                     (point[1], point[2], size[1], size[2]))
    except (TypeError, ValueError, IndexError):
        finite = False
    return bool(
        isinstance(point, tuple) and point[0] == "point"
        and isinstance(size, tuple) and size[0] == "size"
        and finite
        and node.label and size[1] > 0 and size[2] > 0)


def _read_node(ax, handle, level: int, depth: int, state: dict, stats: ObserveStats) -> _Node | None:
    """Read one AX node and, below `depth`, its children. Mirrors `flatten`."""
    if state["emitted"] >= state["limit"] or level > depth:
        return None
    node = _Node(
        handle=handle, level=level,
        role=normalise_role(ax.attr(handle, "AXRole")),
        title=ax.attr(handle, "AXTitle"),
        desc=ax.attr(handle, "AXDescription"),
        value=ax.attr(handle, "AXValue"),
        point=ax.attr(handle, "AXPosition"),
        size=ax.attr(handle, "AXSize"),
    )
    stats.nodes_read += 1
    node.emittable = _emittable(node)
    if node.emittable:
        state["emitted"] += 1
        node.actions = ax.actions(handle)
        node.focused = bool(ax.attr(handle, "AXFocused"))
        node.selected = bool(ax.attr(handle, "AXSelected"))
    if level < depth and state["emitted"] < state["limit"]:
        for kid in ax.children(handle):
            child = _read_node(ax, kid, level + 1, depth, state, stats)
            if child is not None:
                child.parent = node
                node.children.append(child)
    return node


def _copy_into(dst: _Node, src: _Node) -> None:
    """Replace a cached node's contents in place (its parent keeps its slot)."""
    dst.level = src.level
    dst.role = src.role
    dst.title = src.title
    dst.desc = src.desc
    dst.value = src.value
    dst.point = src.point
    dst.size = src.size
    dst.actions = src.actions
    dst.focused = src.focused
    dst.selected = src.selected
    dst.emittable = src.emittable
    dst.children = src.children
    for child in dst.children:
        child.parent = dst


def _normalise_hints(hints) -> list[ChangeHint] | None:
    if hints is None:
        return None
    if isinstance(hints, ChangeHint):
        return [hints]
    out = []
    for item in hints:
        if item is None:
            continue
        out.append(item if isinstance(item, ChangeHint) else ChangeHint(
            name=str(getattr(item, "name", "") or ""),
            element=getattr(item, "element", None),
            window=getattr(item, "window", None)))
    return out or None


def hint_from_change(change) -> ChangeHint:
    """Map a `skyfall_loop.Change` (or `skyfall_notify.Change`) to a hint."""
    detail = getattr(change, "detail", None)
    detail = detail if isinstance(detail, dict) else {}
    name = detail.get("name") or getattr(change, "kind", "") or ""
    window = detail.get("window")
    if window is None and isinstance(detail.get("windows"), (list, tuple)) and detail["windows"]:
        window = detail["windows"][0]
    return ChangeHint(name=str(name), element=detail.get("element"), window=window)


def hints_from_notify(events) -> list[ChangeHint]:
    """Map `skyfall_notify.NotifyEvent`s to hints.

    NotifyEvent carries the raw AXUIElement pointer as an int; callers that
    keep the live element should pass `ChangeHint(element=...)` themselves.
    """
    out: list[ChangeHint] = []
    for event in events or ():
        out.append(ChangeHint(name=str(getattr(event, "name", "") or ""),
                              element=getattr(event, "element", None) or None))
    return out


class IncrementalObserver:
    """A cached accessibility tree that re-reads only what a change touched.

    `driver` is a `MacDriver` (its `ax` and its window-bound root helpers are
    used, so bound-window refusal and the transient-title re-read behave
    exactly as in `MacDriver.elements`).
    """

    def __init__(self, driver, *, depth: int = 8, limit: int = 400,
                 branch_share: float = 0.34):
        self.driver = driver
        self.depth = int(depth)
        self.limit = int(limit)
        self.branch_share = float(branch_share)
        self._roots: list[_Root] = []
        self._app_name = ""
        self.stats = ObserveStats()

    # ------------------------------------------------------------- public

    def invalidate(self) -> None:
        self._roots = []

    @property
    def warm(self) -> bool:
        return bool(self._roots)

    def observe(self, hints: Iterable[ChangeHint] | ChangeHint | None = None, *,
                window: str | None = None) -> list[Element]:
        """Elements for the current tree, re-reading only hinted branches."""
        started = time.perf_counter()
        stats = ObserveStats()
        self.stats = stats
        ax = _CountingAX(self.driver.ax, stats)
        roots, app_name = self._resolve(ax, window)
        self._app_name = app_name
        hint_list = _normalise_hints(hints)

        if not self._roots or hint_list is None:
            stats.mode = "cold" if not self._roots else "full"
            self._roots = [self._read_root(ax, root, stats) for root in roots]
        else:
            stats.mode = "incremental"
            self._align_roots(ax, roots, stats)
            targets: list[_Node] = []
            windows: list[_Node] = []
            fallback = False
            for hint in hint_list:
                kind, nodes = self._resolve_hint(ax, hint)
                if kind == "fallback":
                    fallback = True
                    break
                if kind == "window":
                    windows.extend(nodes)
                elif kind == "branch":
                    targets.extend(nodes)
            if not fallback:
                targets = self._prune_targets(targets)
                total = self._count_nodes()
                cost = sum(self._subtree_size(node) for node in targets)
                if total and cost > max(8, int(total * self.branch_share)):
                    # Re-reading so much of the tree is not worth patching it.
                    fallback = True
            if fallback:
                self._fallback(ax, stats, roots)
            else:
                for node in windows:
                    self._reread(ax, node, stats)
                    stats.mode = "window"
                for node in targets:
                    self._reread(ax, node, stats)

        out = self._materialize()
        total = self._count_nodes()
        stats.nodes_kept = max(0, total - stats.nodes_read)
        stats.ms = (time.perf_counter() - started) * 1000.0
        return out

    # ------------------------------------------------------------ reading

    def _resolve(self, ax, window: str | None) -> tuple[list, str]:
        driver = self.driver
        element, _pid = driver._app_element(None)
        name = str(ax.attr(element, "AXTitle") or "")
        if window:
            roots = driver._window_roots(element, window, _pid) or [element]
            roots = driver._bound_roots(roots, window, name, _pid)
            return list(roots), name
        windows = ax.attr(element, "AXWindows")
        roots = list(windows) if isinstance(windows, list) and windows else [element]
        return roots, name

    def _read_root(self, ax, handle, stats: ObserveStats) -> _Root:
        title = str(ax.attr(handle, "AXTitle") or "")
        state = {"emitted": 0, "limit": self.limit}
        node = _read_node(ax, handle, 1, self.depth, state, stats)
        if node is None:
            node = _Node(handle=handle, level=1)
        return _Root(handle=handle, title=title, node=node)

    def _align_roots(self, ax, handles: list, stats: ObserveStats) -> None:
        """Keep cached roots whose handle is still open; read new or re-titled ones."""
        old = list(self._roots)
        kept: list[_Root] = []
        for handle in handles:
            title = str(ax.attr(handle, "AXTitle") or "")
            hit = next((r for r in old if self._same(ax, r.handle, handle)), None)
            if hit is None:
                kept.append(self._read_root(ax, handle, stats))
                stats.fresh_roots += 1
            elif hit.title != title:
                fresh = self._read_root(ax, handle, stats)
                fresh.title = title
                kept.append(fresh)
                stats.fresh_roots += 1
            else:
                kept.append(hit)
        self._roots = kept

    def _same(self, ax, a, b) -> bool:
        if a is b or a == b:
            return True
        return ax.equal(a, b)

    def _resolve_hint(self, ax, hint: ChangeHint) -> tuple[str, list[_Node]]:
        """What one hint asks to re-read: ("branch"|"window"|"none"|"fallback", nodes)."""
        name = hint.name or ""
        if name in WINDOW_LIST_ONLY:
            return "none", []
        handle = hint.element
        if name == "AXWindowCreated" and handle is None:
            # `_align_roots` already read any root that was not cached.
            return "none", []
        if handle is None and hint.window:
            wanted = hint.window.strip().lower()
            for root in self._roots:
                if wanted and wanted in (root.title or "").lower():
                    return "window", [root.node]
            return "fallback", []
        if handle is None:
            return "fallback", []
        node = self._find(ax, handle)
        if node is None:
            node = self._climb(ax, handle)
        if node is None:
            return "fallback", []
        if name == DESTROYED:
            if node.parent is not None:
                return "branch", [node.parent]
            # A destroyed root is already gone from the resolved root list.
            return "none", []
        return "branch", [node]

    def _prune_targets(self, nodes: list[_Node]) -> list[_Node]:
        """Drop duplicate targets and any target below another target."""
        unique: list[_Node] = []
        seen: set[int] = set()
        for node in nodes:
            if id(node) in seen:
                continue
            seen.add(id(node))
            unique.append(node)
        ids = {id(node) for node in unique}
        out: list[_Node] = []
        for node in unique:
            parent = node.parent
            covered = False
            while parent is not None:
                if id(parent) in ids:
                    covered = True
                    break
                parent = parent.parent
            if not covered:
                out.append(node)
        return out

    @staticmethod
    def _subtree_size(node: _Node) -> int:
        return 1 + sum(IncrementalObserver._subtree_size(child) for child in node.children)

    def _reread(self, ax, node: _Node, stats: ObserveStats) -> None:
        state = {"emitted": 0, "limit": self.limit}
        fresh = _read_node(ax, node.handle, node.level, self.depth, state, stats)
        if fresh is None:
            return
        _copy_into(node, fresh)
        stats.patched += 1
        if node.parent is None:
            for root in self._roots:
                if root.node is node:
                    root.title = str(ax.attr(root.handle, "AXTitle") or root.title)
                    break

    def _fallback(self, ax, stats: ObserveStats, handles: list | None = None) -> None:
        stats.mode = "fallback"
        if handles:
            self._roots = [self._read_root(ax, handle, stats) for handle in handles]
        else:
            self._roots = [self._read_root(ax, root.handle, stats) for root in self._roots]

    # ------------------------------------------------------------ lookup

    def _find(self, ax, handle) -> _Node | None:
        for root in self._roots:
            hit = self._find_in(ax, root.node, handle)
            if hit is not None:
                return hit
        return None

    def _find_in(self, ax, node: _Node, handle) -> _Node | None:
        if self._same(ax, node.handle, handle):
            return node
        for child in node.children:
            hit = self._find_in(ax, child, handle)
            if hit is not None:
                return hit
        return None

    def _climb(self, ax, handle) -> _Node | None:
        """Walk AXParent until a cached node is found (a new element's parent)."""
        current = handle
        for _ in range(MAX_CLIMB):
            parent = ax.attr(current, "AXParent")
            if parent is None:
                return None
            hit = self._find(ax, parent)
            if hit is not None:
                return hit
            current = parent
        return None

    # --------------------------------------------------------- assemble

    def _count_nodes(self) -> int:
        def walk(node: _Node) -> int:
            return 1 + sum(walk(c) for c in node.children)
        return sum(walk(root.node) for root in self._roots)

    def _materialize(self) -> list[Element]:
        out: list[Element] = []
        for index, root in enumerate(self._roots):
            self._emit(root.node, index, root.title, (), out)
        return out

    def _emit(self, node: _Node, window_index: int, window_title: str,
              path: tuple, out: list[Element]) -> None:
        if len(out) >= self.limit:
            return
        if node.emittable:
            point, size = node.point, node.size
            meta = {"handle": node.handle, "app": self._app_name,
                    "actions": list(node.actions), "window": window_title,
                    "window_index": window_index, "path": path}
            if isinstance(node.value, (str, bool, int, float)):
                meta["value"] = node.value
            if node.focused:
                meta["focused"] = True
            if node.selected:
                meta["selected"] = True
            out.append(Element(node.role, node.label, point[1], point[2],
                               size[1], size[2], "ax", 1.0, meta))
        for index, child in enumerate(node.children):
            self._emit(child, window_index, window_title, path + (index,), out)
