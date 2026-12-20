"""The one data type everything in the harness agrees on: a clickable thing."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Element:
    role: str                 # "button" | "text" | "field" | ...
    label: str                # accessibility title, OCR text, or menu name
    x: int
    y: int
    w: int
    h: int
    source: str               # "ax" | "ocr" | "code" | "model"
    confidence: float = 1.0
    meta: dict = field(default_factory=dict)

    @property
    def cx(self) -> int:
        return self.x + self.w // 2

    @property
    def cy(self) -> int:
        return self.y + self.h // 2

    @property
    def area(self) -> int:
        return max(self.w, 1) * max(self.h, 1)

    def contains(self, px: int, py: int) -> bool:
        return self.x <= px <= self.x + self.w and self.y <= py <= self.y + self.h

    def __str__(self) -> str:
        return f"{self.role}:{self.label!r}@{self.cx},{self.cy} ({self.w}x{self.h}, {self.source})"
