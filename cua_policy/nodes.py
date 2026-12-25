"""The input types: a rectangle and one accessibility node.

These are plain data. Nothing in this package reads the screen, talks to an
accessibility API, or imports a platform module; adapters translate whatever
your platform hands you into `TreeNode`s.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Rect:
    """Screen rectangle in pixels (origin top-left, like both AX and UIA)."""

    x: int
    y: int
    w: int
    h: int

    @property
    def cx(self) -> int:
        return self.x + self.w // 2

    @property
    def cy(self) -> int:
        return self.y + self.h // 2

    @property
    def area(self) -> int:
        return max(self.w, 1) * max(self.h, 1)

    def as_tuple(self) -> tuple[int, int, int, int]:
        return self.x, self.y, self.w, self.h

    def contains(self, px: int, py: int) -> bool:
        return self.x <= px <= self.x + self.w and self.y <= py <= self.y + self.h


@dataclass
class TreeNode:
    """One addressable control.

    Required: `role`, `label`, `rect`. `path` is the child-index path from the
    window root when you have it; `id` is any stable string your host uses
    (AutomationId, handle, path). `state` carries the optional extras:
    `enabled`, `visible`, `actions`, and a colour (`color` / `fill` / `bg`)
    when an observer can report one.
    """

    id: str
    role: str
    label: str
    rect: Rect
    path: tuple[int, ...] = ()
    state: dict = field(default_factory=dict)

    @property
    def x(self) -> int:
        return self.rect.x

    @property
    def y(self) -> int:
        return self.rect.y

    @property
    def w(self) -> int:
        return self.rect.w

    @property
    def h(self) -> int:
        return self.rect.h

    @property
    def cx(self) -> int:
        return self.rect.cx

    @property
    def cy(self) -> int:
        return self.rect.cy

    @property
    def area(self) -> int:
        return self.rect.area

    def contains(self, px: int, py: int) -> bool:
        return self.rect.contains(px, py)

    def __str__(self) -> str:
        return f"{self.role}:{self.label!r}@{self.cx},{self.cy} ({self.w}x{self.h})"


@dataclass
class Tree:
    """A flat node list plus enough geometry to clip to the visible window."""

    nodes: list[TreeNode]
    window: tuple[int, int, int, int] | None = None   # x, y, w, h
    screen: tuple[int, int] = (1440, 900)             # width, height


def visible_nodes(nodes: list[TreeNode],
                  window: tuple[int, int, int, int] | None,
                  screen: tuple[int, int]) -> list[TreeNode]:
    """Nodes whose centre lies inside both the window frame and the display."""
    if window is None:
        return list(nodes)
    wx, wy, ww, wh = window
    sw, sh = screen
    out = []
    for node in nodes:
        if not (wx <= node.cx <= wx + ww and wy <= node.cy <= wy + wh):
            continue
        if not (0 <= node.cx <= sw and 0 <= node.cy <= sh):
            continue
        out.append(node)
    return out
