"""The box desktop as a pair of hands for our loop.

Our shell does the deciding (resolve a label to an element, act on that element,
verify the effect); the box does the looking and the clicking. That is the whole
point of the comparison: both sides get the *same* accessibility tree and the
same input primitives, so a difference in outcome is a difference in strategy,
not in eyes or fingers.

Cost is tracked per observation because a frame is not free: one 1024x640
screen report is about 874 input tokens.
"""

from __future__ import annotations

import hashlib

from .elements import Element
from .simular import SimularClient, parse_observation

FRAME_TOKENS = 874  # measured: computer_state on a 1280x800 desktop


class BoxHands:
    def __init__(self, client: SimularClient, box: str = "main"):
        self.client = client
        self.box = box
        self.frames = 0
        self.frame_tokens = 0
        self.acts = 0
        self.last: dict = {}

    def observe(self) -> tuple[list[Element], str]:
        """(elements, frame digest). The digest stands in for a screenshot file."""
        state = self.client.state()
        self.frames += 1
        self.frame_tokens += FRAME_TOKENS
        self.last = state
        elements, _windows = parse_observation(state.get("text", ""))
        return elements, state.get("image_sha", "")

    def windows(self) -> list[dict]:
        return parse_observation(self.last.get("text", ""))[1]

    def act(self, action, element: Element | None = None, text: str = "", **extra) -> dict:
        """One input action by element index, the way the box addresses elements."""
        args = {k: v for k, v in extra.items() if v is not None}
        if element is not None and element.meta.get("index") is not None:
            args["element"] = element.meta["index"]
        if text:
            args["text"] = text
        self.acts += 1
        return self.client.call("computer_act", action=action, **args)

    def reset(self) -> None:
        self.frames = self.frame_tokens = self.acts = 0

    def cost(self) -> dict:
        return {"frames": self.frames, "frame_tokens": self.frame_tokens, "acts": self.acts}


def alias_digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]
