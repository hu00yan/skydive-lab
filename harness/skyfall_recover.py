"""Failure recovery: undo a failed step, then retry it by an alternative.

A step whose verification fails used to end the run (or hand the whole step
back to the planner). Most failures, though, are one of two things:

* the action landed somewhere useless and left something open (a panel, a
  half-typed field, a sheet) — the screen has to be put back first, because a
  retry from a poisoned state fails again; and
* the action was delivered the wrong way (a pointer click on a row that does
  not react to one, a key for a menu shortcut, a row scrolled out of view) —
  the same intent has another way in.

`plan_for` maps a failed step to those two things per action class: what undo
means for it and which alternatives are worth a try before giving up. The
agent executes them in order (`SkyfallAgent._recover`) and gives up when the
list runs out, so a step that cannot be done still fails honestly.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Undo:
    """One rollback step: `device.act(kind, None, text)` or a modelled clear."""

    kind: str          # "key" | "clear"
    text: str = ""     # the key combo for "key"


@dataclass(frozen=True)
class Recovery:
    """What to undo and which alternatives to try for a failed step."""

    undo: tuple[Undo, ...] = ()
    alternatives: tuple[str, ...] = ()
    why: str = ""


ESCAPE = Undo("key", "escape")
UNDO_TYPING = Undo("key", "cmd+z")
CLEAR_FIELD = Undo("clear", "")

# Alternatives the agent knows how to run, in the order they are worth trying.
AXPRESS = "axpress"      # press the same element through accessibility
MENU = "menu"            # press the menu-bar item with the same name
SCROLL = "scroll"        # scroll the row into view, then act
REFOCUS = "refocus"      # focus the field again, then act
RETYPE = "retype"        # retry the same action once
REOPEN = "reopen"        # activate the app again, then act


def plan_for(action: str, reason: str = "") -> Recovery:
    """The undo and alternatives for a step of `action` class that failed.

    `reason` is the verifier's text; a few kinds of failure say something
    about the screen state the action left behind (`read back`, `no element`,
    `tree unchanged`).
    """
    verb = (action or "").strip().lower()
    low = (reason or "").lower()
    text_landed = "read back" in low or "typed" in low

    if verb == "type":
        # Text that landed in the wrong place (or half-way) is undone before
        # the retry, otherwise the second attempt types on top of it.
        undo = (CLEAR_FIELD,) if text_landed else ()
        return Recovery(undo=undo, alternatives=(REFOCUS, RETYPE),
                        why="typing failed verification")

    if verb in ("click", "press"):
        alternatives = [AXPRESS] if verb == "click" else []
        if "no element" in low or "declined" in low or "not in the tree" in low:
            alternatives += [SCROLL, MENU]
        else:
            alternatives += [MENU, SCROLL]
        # A click that opened something and did not verify leaves it open.
        undo = (ESCAPE,) if ("unchanged" in low or "still present" in low) else (ESCAPE,)
        return Recovery(undo=undo, alternatives=tuple(dict.fromkeys(alternatives)),
                        why="click/press did not verify")

    if verb == "key":
        # A shortcut that failed may have left a panel open or changed text:
        # undo the edit first when the key was an editing key.
        combo = (reason or "").lower()
        undo: tuple[Undo, ...] = (ESCAPE,)
        if "return" in combo or "delete" in combo or "cmd+v" in combo:
            undo = (UNDO_TYPING, ESCAPE)
        return Recovery(undo=undo, alternatives=(MENU, RETYPE),
                        why="key did not verify")

    if verb == "focus":
        return Recovery(undo=(), alternatives=(AXPRESS, RETYPE),
                        why="focus did not verify")

    if verb == "scroll":
        return Recovery(undo=(), alternatives=(RETYPE,),
                        why="scroll did not change the tree")

    if verb == "open":
        return Recovery(undo=(), alternatives=(REOPEN,),
                        why="the app did not come forward")

    return Recovery()


def undo_for(action: str) -> tuple[Undo, ...]:
    """The rollback for a step of this class, regardless of the reason."""
    return plan_for(action).undo
