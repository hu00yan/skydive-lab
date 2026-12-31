"""Relational target resolution: "the smaller of the two red buttons" -> one element.

`results/free-model-sweep.json` measured the gap this file closes. Five free
vision models, at 256, 768 and 2048 visual tokens, clicked the *larger* of two
red buttons 14 times out of the 14 cells that answered: the error was always the
distance between the two boxes, so they were not misplacing a point, they were
choosing the salient object and never comparing at all. More budget made it
worse, not better -- so this cannot be fixed by asking better. It has to be
decided before a model is asked.

Comparison is arithmetic over boxes the accessibility tree already reports, so
it belongs here. `target.resolve` answers "which element is called this"; this
module answers "which element is this one relative to the others", over the same
`TreeNode` list. Four families:

    comparatives   smaller / larger, left-most, top-most, nearest to X
    superlatives   smallest / widest / longest label over a shared attribute
    negation       not the Save button, anything but the left one
    counting       the second button, the third from the left, the last

It returns the whole candidate list ordered by score, and says *unresolved* when
the tree does not actually decide. That is deliberate: an extra model call costs
a second, a wrong click costs a task, and a guess dressed up as a resolution is
what the harness exists to prevent. `confidence == "assumed"` marks the middle
ground -- resolved, but one clause could not be checked against the tree (usually
a colour, which accessibility trees do not carry) and was dropped because it
does not narrow anything.

Pure Python, no model, headless.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .nodes import TreeNode


# --------------------------------------------------------------------------- vocabulary
ACTIONS = ("click", "press", "tap", "select", "choose", "pick", "focus", "open",
           "activate", "hit", "double", "right")

# Longest phrase first: "menu item" must win over "item".
ROLES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("menubutton", ("menu button", "menubutton", "pull down button", "pull-down button")),
    ("editor", ("editor", "text area", "text view")),
    ("menu item", ("menu item", "menu entry", "menu")),
    ("popup", ("popup button", "popup")),
    ("file", ("file",)),
    ("button", ("button", "btn")),
    ("checkbox", ("checkbox", "check box", "tick box")),
    ("radio", ("radio button", "radio")),
    ("field", ("text field", "text box", "textbox", "input field", "search field", "field")),
    ("link", ("link", "hyperlink")),
    ("tab", ("tab",)),
    ("slider", ("slider",)),
    ("switch", ("switch", "toggle")),
    ("row", ("row",)),
    ("cell", ("cell",)),
    ("item", ("item", "entry")),
)

# Roles a person can actually click. Used only when the instruction names no
# role at all, so that "the smaller one" does not compare a button against the
# one-pixel divider bar behind it.
ACTIONABLE = frozenset({"button", "menubutton", "menu item", "checkbox", "radio", "field",
                        "link", "tab", "slider", "switch", "row", "cell", "item", "text",
                        "editor"})

PALETTE: dict[str, tuple[int, int, int]] = {
    "red": (220, 38, 38), "green": (22, 163, 74), "blue": (37, 99, 235),
    "yellow": (234, 179, 8), "orange": (249, 115, 22), "purple": (147, 51, 234),
    "pink": (236, 72, 153), "grey": (107, 114, 128), "black": (17, 24, 39),
    "white": (255, 255, 255), "teal": (13, 148, 136), "brown": (120, 53, 15),
}
COLOR_WORDS = tuple(PALETTE) + ("gray",)
CANON = {"gray": "grey"}

# (axis, direction): "area" is w*h, "x"/"y" are left/top edges, "dist" needs a
# reference point, "label_len" is the length of the accessibility label.
EXTREMES: dict[str, tuple[str, int]] = {
    "small": ("area", -1), "smaller": ("area", -1), "smallest": ("area", -1),
    "tiny": ("area", -1), "tiniest": ("area", -1), "little": ("area", -1),
    "big": ("area", 1), "bigger": ("area", 1), "biggest": ("area", 1),
    "large": ("area", 1), "larger": ("area", 1), "largest": ("area", 1),
    "tall": ("h", 1), "taller": ("h", 1), "tallest": ("h", 1),
    "short": ("h", -1), "shorter": ("h", -1), "shortest": ("h", -1),
    "wide": ("w", 1), "wider": ("w", 1), "widest": ("w", 1), "broadest": ("w", 1),
    "narrow": ("w", -1), "narrower": ("w", -1), "narrowest": ("w", -1),
    "left": ("x", -1), "leftmost": ("x", -1), "leftward": ("x", -1),
    "right": ("x", 1), "rightmost": ("x", 1),
    "top": ("y", -1), "topmost": ("y", -1), "highest": ("y", -1), "upper": ("y", -1),
    "above": ("y", -1),
    "bottom": ("y", 1), "bottommost": ("y", 1), "lowest": ("y", 1), "lower": ("y", 1),
    "below": ("y", 1),
    "nearest": ("dist", -1), "closest": ("dist", -1), "near": ("dist", -1),
    "furthest": ("dist", 1), "farthest": ("dist", 1),
    "longest": ("label_len", 1), "longer": ("label_len", 1),
}

ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
            "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10,
            "last": -1}
COUNT_WORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6}
CURSOR_WORDS = frozenset({"cursor", "pointer", "mouse", "here", "me", "the pointer"})
NEGATORS = ("not", "except", "other than", "anything but", "but not", "apart from",
            "excluding", "besides", "instead of")

# Words that describe the act of using the element rather than which element it
# is: "the button that goes back to the previous folder" is the "back" button.
LIGHT_WORDS = frozenset("""
    named called labeled labelled goes go going previous next folder selected shows
    show display displays as files into
""".split())

STOPWORDS = frozenset("""
    the a an of in on at to that which who is are was be it this these those there
    with and or any element thing one ones please then now here me you your my
    most much very exactly just only also again so such same other both either pair
    i would like want need should can could label title text
""".split())


# --------------------------------------------------------------------------- colour
def _rgb(value: str) -> tuple[int, int, int] | None:
    m = re.fullmatch(r"#?([0-9a-f]{6}|[0-9a-f]{3})", value.strip().lower())
    if not m:
        return None
    hexed = m.group(1)
    if len(hexed) == 3:
        hexed = "".join(c * 2 for c in hexed)
    return int(hexed[0:2], 16), int(hexed[2:4], 16), int(hexed[4:6], 16)


def element_color(el: TreeNode) -> str | None:
    """Name the element's colour, from whatever the observer recorded.

    Accessibility trees do not report colour and neither do OCR boxes. A scene
    tree or a pixel probe can put `color`/`fill`/`bg` in `meta`, and then a
    colour word in the instruction is a fact rather than an assumption: named
    colours pass through, hex values are matched to the nearest palette entry.
    """
    raw = ""
    for key in ("color", "colour", "fill", "bg", "background"):
        if el.state.get(key):
            raw = str(el.state[key]).strip().lower()
            break
    if not raw:
        return None
    if raw in PALETTE:
        return raw
    if raw in CANON:
        return CANON[raw]
    rgb = _rgb(raw)
    if rgb is None:
        for name in PALETTE:
            if name in raw:
                return name
        return None
    return min(PALETTE, key=lambda n: sum((a - b) ** 2 for a, b in zip(rgb, PALETTE[n])))


# --------------------------------------------------------------------------- query
@dataclass
class Query:
    """What the instruction asks for, after the words are taken apart."""

    text: str
    role: str | None = None
    colors: tuple[str, ...] = ()
    labels: tuple[str, ...] = ()
    extreme: tuple[str, int] | None = None
    ordinal: int | None = None
    axis: str | None = None            # "x" | "y" | "reading"
    axis_from: str | None = None       # "left" | "right" | "top" | "bottom"
    nearest_ref: str | None = None
    neg_role: str | None = None
    neg_colors: tuple[str, ...] = ()
    neg_labels: tuple[str, ...] = ()
    neg_extreme: tuple[str, int] | None = None
    neg_ordinal: int | None = None
    pool_hint: int | None = None
    labels_full: tuple[str, ...] = ()
    typing: bool = False
    notes: list[str] = field(default_factory=list)

    @property
    def named_negation(self) -> bool:
        return bool(self.neg_labels or self.neg_colors or self.neg_role
                    or self.neg_extreme or self.neg_ordinal)

    @property
    def relational(self) -> bool:
        return bool(self.extreme or self.ordinal or self.named_negation)


def _norm(text: str) -> str:
    t = text.lower().replace("\u2019", "'")
    t = re.sub(r"n't\b", " not", t)
    t = re.sub(r"['\u2018\u2019\"]", "", t)
    t = t.replace("&", " and ").replace("-", "")
    t = re.sub(r"[^a-z0-9# \u3400-\u4dbf\u4e00-\u9fff]", " ", t)
    return " ".join(t.split())


def _roles_in(t: str) -> list[tuple[str, int, int]]:
    """Every role word in the text, as (role, start, end), earliest first."""
    hits: list[tuple[str, int, int]] = []
    for role, words in ROLES:
        for word in words:
            for m in re.finditer(rf"\b{re.escape(word)}s?\b", t):
                if not any(h[1] <= m.start() < h[2] for h in hits):
                    hits.append((role, m.start(), m.end()))
    return sorted(hits, key=lambda h: h[1])


def _first_extreme(t: str) -> tuple[str, int, int, int] | None:
    """Longest matching extreme word, as (word, axis, sign, start)."""
    for word in sorted(EXTREMES, key=len, reverse=True):
        m = re.search(rf"\b{word}\b", t)
        if m:
            axis, sign = EXTREMES[word]
            return word, axis, sign, m.start()
    return None


def _first_ordinal(t: str) -> tuple[int, int, int] | None:
    """First ordinal word, as (value, start, end). `last` is -1."""
    m = re.search(r"\b(" + "|".join(ORDINALS) + r")\b", t)
    if not m:
        return None
    return ORDINALS[m.group(1)], m.start(), m.end()


def _first_color(t: str) -> tuple[str, int, int] | None:
    for word in COLOR_WORDS:
        m = re.search(rf"\b{word}\b", t)
        if m:
            return CANON.get(word, word), m.start(), m.end()
    return None


def _parse_clause(t: str) -> Query:
    """Pull one clause apart into filters. No side effects, no guessing."""
    q = Query(text=t)
    t = " " + t + " "

    # "the two red buttons" names the size of the pool being talked about; it is
    # a check on the tree, not a selector.
    for word, n in COUNT_WORDS.items():
        if re.search(rf"\b{word}\b", t):
            q.pool_hint = n
            t = re.sub(rf"\b{word}\b", " ", t, count=1)
            break

    # A reference for "nearest to X" swallows the rest of the sentence.
    m = re.search(r"\b(nearest|closest|furthest|farthest)\b\s*(?:to\s+)?(?:the\s+)?(.+)$", t)
    if m:
        q.nearest_ref = m.group(2).strip()
        q.extreme = EXTREMES[m.group(1)]
        t = t[:m.start()] + " "

    # Ordinal, and the axis it counts along when the sentence says so.
    axis_m = re.search(r"\bfrom (?:the )?(left|right|top|bottom)\b", t)
    if axis_m:
        q.axis = "x" if axis_m.group(1) in ("left", "right") else "y"
        q.axis_from = axis_m.group(1)
        t = t[:axis_m.start()] + " " + t[axis_m.end():]
    om = _first_ordinal(t)
    if om:
        q.ordinal = om[0]
        q.axis = q.axis or "reading"
        t = t[:om[1]] + " " + t[om[2]:]

    # One extreme per instruction. "Second smallest" sorts by the extreme and
    # then counts, which `rank` does in that order.
    ex = _first_extreme(t)
    if ex:
        _word, q.extreme, sign, at = ex
        q.extreme = (q.extreme, sign)
        t = t[:at] + " " + t[at + len(_word):]

    col = _first_color(t)
    if col:
        q.colors = (col[0],)
        t = t[:col[1]] + " " + t[col[2]:]

    q.typing = bool(re.search(r"\btype\b", t)) and " into " in t
    roles = _roles_in(t)
    if roles:
        q.role = roles[0][0]
        for _role, start, end in sorted(roles, key=lambda h: -h[1]):
            t = t[:start] + " " + t[end:]

    def content(text: str) -> tuple[str, ...]:
        return tuple(w for w in text.split()
                     if w not in STOPWORDS and w not in ACTIONS and w not in LIGHT_WORDS
                     and not w.isdigit())

    # A scope phrase such as "in the dialog" says where, not which, and would
    # otherwise be read as part of the label. The words after it are kept in
    # `labels_full` as a fallback for "in columns" (which names the element).
    head = re.split(r"\s(?:in|on|inside|within|under)\s", t)[0]
    q.labels_full = content(t)
    if q.typing:
        q.labels = ()
        q.labels_full = ()
        return q
    q.labels = content(head)
    return q


def parse(instruction: str) -> Query:
    """Instruction -> Query. Negation becomes a second, excluded clause."""
    t = _norm(instruction)
    for action in ACTIONS:
        t = re.sub(rf"^\s*{action}\b", " ", t)
    t = " ".join(t.split())

    neg_at: tuple[int, int] | None = None
    for word in NEGATORS:
        m = re.search(rf"\b{re.escape(word)}\b", t)
        if m and (neg_at is None or m.start() < neg_at[0]):
            neg_at = (m.start(), m.end())
    if neg_at is None:
        return _parse_clause(t)

    main_text = t[:neg_at[0]].strip()
    neg_text = re.split(r"\b(?:then|and click|after that)\b", t[neg_at[1]:])[0].strip()
    if not main_text:
        main_text = " ".join(re.split(r"\b(?:then|and click|after that)\b",
                                      t[neg_at[1]:])[1:]).strip()

    q = _parse_clause(main_text)
    n = _parse_clause(neg_text)
    q.neg_role, q.neg_colors, q.neg_labels = n.role, n.colors, n.labels
    q.neg_extreme, q.neg_ordinal = n.extreme, n.ordinal
    q.pool_hint = q.pool_hint or n.pool_hint
    if not q.named_negation:
        # "Click anything but that" excludes nothing nameable; treating it as
        # "no exclusion" would silently click the thing the person ruled out.
        q.notes.append(f"negation {neg_text!r} names nothing this can exclude")
        q.neg_labels = ("\x00nothing\x00",)
    return q


# --------------------------------------------------------------------------- geometry
def _key(el: TreeNode, axis: str, pointer: tuple[int, int] | None,
         refs: list[TreeNode]) -> float:
    if axis == "area":
        return float(el.area)
    if axis in ("w", "h"):
        return float(getattr(el, axis))
    if axis in ("x", "y"):
        return float(getattr(el, axis))
    if axis == "label_len":
        return float(len(el.label))
    if axis == "dist":
        targets = [(r.cx, r.cy) for r in refs] or ([pointer] if pointer else [])
        if not targets:
            return 0.0
        return min(((el.cx - px) ** 2 + (el.cy - py) ** 2) ** 0.5 for px, py in targets)
    return 0.0


def reading_order(elements: list[TreeNode]) -> list[TreeNode]:
    """Top to bottom, left to right, with rows implied by overlapping heights.

    "The second button" means the second one a person would read, so a form's
    two columns are rows, not a left pile followed by a right pile.
    """
    rows: list[list] = []
    for el in sorted(elements, key=lambda e: (e.y, e.x)):
        if rows and abs(el.y - rows[-1][0]) <= max(8, min(el.h, rows[-1][1]) // 2):
            rows[-1][2].append(el)
        else:
            rows.append([el.y, el.h, [el]])
    return [el for _, _, row in rows for el in sorted(row, key=lambda e: e.x)]


def _name(el: TreeNode) -> str:
    return el.label or f"{el.role}@{el.cx},{el.cy}"


# --------------------------------------------------------------------------- result
@dataclass
class Candidate:
    element: TreeNode
    score: float
    why: str

    def __str__(self) -> str:
        return f"{self.score:5.1f} {self.element} ({self.why})"


@dataclass
class Pruned:
    candidates: list[Candidate]
    resolved: bool
    confidence: str            # "certain" | "assumed" | "none"
    reason: str
    query: Query
    pool: list[TreeNode] = field(default_factory=list)

    @property
    def target(self) -> TreeNode | None:
        return self.candidates[0].element if self.resolved and self.candidates else None

    @property
    def ok(self) -> bool:
        return self.resolved

    def as_dict(self) -> dict:
        return {"resolved": self.resolved, "confidence": self.confidence,
                "reason": self.reason,
                "target": None if self.target is None else {
                    "label": self.target.label, "role": self.target.role,
                    "x": self.target.x, "y": self.target.y,
                    "w": self.target.w, "h": self.target.h},
                "candidates": [{"label": c.element.label, "role": c.element.role,
                                "score": round(c.score, 1), "why": c.why}
                               for c in self.candidates[:4]],
                "query": {k: v for k, v in vars(self.query).items()
                          if v not in (None, (), [], "")}}


# --------------------------------------------------------------------------- filters
def _role_token(role: str) -> str:
    token = role.strip().lower().replace(" ", "").replace("_", "").replace("-", "")
    return token[2:] if token.startswith("ax") else token


def _allows_open(el: TreeNode) -> bool:
    """A Finder file icon is an `image` whose role lets a person open/press it."""
    return (_role_token(el.role) == "image"
            and any(a in (el.state.get("actions") or ())
                    for a in ("AXOpen", "open", "invoke", "AXPress", "press")))


def _actionable(el: TreeNode) -> bool:
    return el.role.strip().lower() in ACTIONABLE or _allows_open(el)


def _role_ok(el: TreeNode, role: str) -> bool:
    token = _role_token(role)
    if token == "file":
        return _allows_open(el)
    return _role_token(el.role) == token


def _stem_ok(tok: str, words: list[str], low: str) -> bool:
    """A token hits a word, its plural, or a stem of four letters or more.

    Short tokens match on word edges only: "tag" hits "Tags" but "red" does
    not hit "Redo" (a menu item named for a different word).
    """
    if tok in words:
        return True
    for word in words:
        shorter = min(len(tok), len(word))
        if shorter >= 4 and (word.startswith(tok) or tok.startswith(word)):
            return True
        if word.startswith(tok) and word[len(tok):] in ("s", "es", "'s"):
            return True
    if " " in tok and f" {tok} " in f" {low} ":
        return True
    return len(tok) >= 4 and tok in low


def _label_ok(el: TreeNode, tokens: tuple[str, ...]) -> bool:
    if not tokens:
        return True
    text = " ".join([el.label, str(el.state.get("title", "")),
                     str(el.state.get("text", ""))])
    low = _norm(text)
    words = low.split()
    return all(_stem_ok(tok, words, low) for tok in tokens)


def _color_ok(el: TreeNode, colors: tuple[str, ...]) -> bool:
    return not colors or element_color(el) in colors


def _score_all(elements: list[TreeNode], matched: list[TreeNode], chosen: TreeNode | None,
               ordered: list[TreeNode], excluded: list[TreeNode]) -> list[Candidate]:
    """60 points for passing the filters, 40 for being what the relation picks.

    The score orders the list for a caller that wants alternatives; the yes/no
    verdict comes from the criterion, never from the number.
    """
    keep = {id(e) for e in matched}
    drop = {id(e) for e in excluded}
    rank_of = {id(e): i for i, e in enumerate(ordered)}
    out: list[Candidate] = []
    for el in elements:
        if id(el) in keep:
            if ordered:
                i = rank_of.get(id(el), len(ordered))
                if el is chosen:
                    sel = 1.0
                    why = "matches the filters and the relation"
                else:
                    sel = max(0.0, 1.0 - i / (len(ordered) - 1)) if len(ordered) > 1 else 0.0
                    why = f"matches the filters, {i + 1} by the relation"
            else:
                sel = 1.0 if len(matched) == 1 else 0.0
                why = "the only candidate" if len(matched) == 1 else "matches the filters"
            out.append(Candidate(el, 60.0 + 40.0 * sel, why))
        elif id(el) in drop:
            out.append(Candidate(el, 0.0, "excluded by the negation"))
        else:
            out.append(Candidate(el, 0.0, "does not match the filters"))
    out.sort(key=lambda c: (-c.score, c.element.y, c.element.x))
    return out


def _editable_choice(matched: list[TreeNode]) -> tuple[TreeNode, str] | None:
    """Disambiguate several unnamed `editable area` controls.

    Two TextEdit windows both expose an editor labelled "editable area"; a
    person means the one they can type into. Prefer, in order: the element
    that already has keyboard focus, the one inside the frontmost window, and
    the largest one. Still tied -> None, and the caller refuses as before.
    """
    if len(matched) < 2:
        return None
    if not all(_role_token(e.role) in ("editor", "field") for e in matched):
        return None
    if len({_norm(e.label) for e in matched}) != 1:
        return None
    focused = [e for e in matched if e.state.get("focused")]
    if len(focused) == 1:
        return focused[0], f"the focused {matched[0].role} among {len(matched)} identical ones"
    in_front = [e for e in matched if e.state.get("window_index") == 0]
    if in_front:
        matched = in_front
    biggest = max(e.area for e in matched)
    top = [e for e in matched if e.area == biggest]
    if len(top) == 1:
        return top[0], (f"the largest {top[0].role} among {len(matched)} identical ones"
                        + (" in the frontmost window" if in_front else ""))
    return None


# Roles whose duplicated labels still name the same destination: Finder's
# sidebar lists "Recents" twice (smart folders and Locations) and both rows open
# the same folder. Two files called alpha.txt are different objects, so `image`
# is not here and a same-name pair of files stays refused.
SAME_TARGET_ROLES = frozenset({"row", "cell", "item", "text", "link", "tab",
                               "menuitem", "menu item"})


def _identical_choice(matched: list[TreeNode]) -> tuple[TreeNode, str] | None:
    """Several rows with the same label and role: take the one a person sees first.

    Prefer, in order: the focused/selected row, the frontmost window, then the
    top-most (then left-most) row. Returns None when the candidates are not the
    same row duplicated (different labels, or a role that names a distinct
    object such as a file icon), so the caller refuses as before.
    """
    if len(matched) < 2:
        return None
    if len({_norm(e.label) for e in matched}) != 1:
        return None
    if len({_role_token(e.role) for e in matched}) != 1:
        return None
    windows = [e.state.get("window_index") for e in matched]
    in_two_windows = (all(isinstance(w, int) for w in windows)
                      and len(set(windows)) > 1)
    if _role_token(matched[0].role) not in SAME_TARGET_ROLES and not in_two_windows:
        # Two files of one name in one window are different objects; the same
        # name in two windows is one item shown twice (Finder opened a second
        # window on the same folder), so the frontmost window decides.
        return None
    focused = [e for e in matched
               if e.state.get("focused") or e.state.get("selected")]
    if len(focused) == 1:
        return focused[0], (f"the focused or selected {focused[0].role} of "
                            f"{len(matched)} identically labelled rows")
    if in_two_windows:
        in_front = [e for e in matched
                    if e.state.get("window_index") == min(windows)]
        if len(in_front) == 1:
            return in_front[0], (f"the {in_front[0].role} in the frontmost of "
                                 f"{len(matched)} identically labelled rows")
        matched = in_front
    top = min(matched, key=lambda e: (e.y, e.x))
    return top, (f"the top-most of {len(matched)} identically labelled "
                 f"{top.role} rows ({top.label!r} at {top.x},{top.y})")


# --------------------------------------------------------------------------- entry point
def rank(instruction: str, elements: list[TreeNode], *,
         pointer: tuple[int, int] | None = None, depth: int = 0) -> Pruned:
    """Ordered candidates for one instruction over one element tree.

    `pointer` is where the cursor already is, for "the nearest one"; without it
    (or a named reference) a "nearest" instruction is unresolved, not guessed.
    """
    q = parse(instruction)
    if not elements:
        return Pruned([], False, "none", "the tree is empty", q)

    def stop(reason: str, pool: list[TreeNode] | None = None) -> Pruned:
        return Pruned([], False, "none", reason, q, pool or [])

    # A named reference for "nearest to the Save button" is itself a resolve.
    # It may also be another relation ("nearest the big one"), so the phrase is
    # tried as a label first and then as a nested instruction; if neither works
    # the whole thing is unresolved rather than measured from an invented point.
    refs: list[TreeNode] = []
    if q.nearest_ref:
        ref_phrase = q.nearest_ref.strip()
        if ref_phrase in CURSOR_WORDS:
            # "the nearest one" is measured from wherever the cursor is; with no
            # cursor there is nothing to measure from, and a zero distance would
            # silently select the first element in the list.
            if pointer is None:
                return stop("nearest to what? no pointer position and no named "
                            "reference to measure from")
            refs = []
        else:
            from ._label import resolve as resolve_label
            ref = resolve_label(ref_phrase, elements)
            if ref.ok:
                refs = [ref.element]
            elif depth < 2:
                nested = rank(f"click the {ref_phrase}", elements, pointer=pointer,
                              depth=depth + 1)
                if nested.resolved:
                    refs = [nested.target]
                else:
                    return stop(f"nearest to {ref_phrase!r}: {nested.reason}")
            else:
                return stop(f"nearest to {ref_phrase!r}: no element by that name")

    colours_available = any(element_color(e) for e in elements)
    assumed: list[str] = []
    colours = q.colors
    if q.neg_colors and not colours_available:
        # Dropping a positive colour only widens the pool. Dropping an
        # exclusion would silently include the thing that was ruled out.
        return stop(f"cannot verify the exclusion {q.neg_colors[0]!r}: "
                    "no colour anywhere in the tree")
    if q.neg_labels and q.neg_labels == ("\x00nothing\x00",):
        return stop(q.notes[-1] if q.notes else "nothing nameable to exclude")
    if q.colors and not colours_available:
        assumed.append(f"colour {q.colors[0]!r} is not in the tree; compared on the rest")
        colours = ()

    if q.role is not None:
        pool = [e for e in elements if _role_ok(e, q.role)]
        if not pool:
            # The role word can be part of the element's own name: "Rename 3
            # Items\u2026" names a menu item, and the tree has no `item` role.
            # Read that word as a label word when doing so finds a name.
            probe = (q.labels or q.labels_full) + (q.role,)
            pool = [e for e in elements if _actionable(e)] or list(elements)
            if any(_label_ok(e, probe) for e in pool):
                q.labels = q.labels_full = probe
                q.notes.append(f"the word {q.role!r} is part of a name, not a role")
            else:
                seen = sorted({e.role for e in elements})
                return stop(f"no element has role {q.role!r}; the tree has {seen}")
    elif q.extreme:
        # "The smaller one" with no role named: compare clickable things only.
        # A divider bar is smaller than every button and is never the answer.
        # Finder file icons are images with AXOpen/AXPress, not buttons.
        pool = [e for e in elements if _actionable(e)] or list(elements)
        if len(pool) < len(elements):
            q.notes.append(f"no role named; compared the {len(pool)} actionable of "
                           f"{len(elements)} elements")
    else:
        pool = [e for e in elements if _actionable(e)] or list(elements)

    labels = q.labels or q.labels_full
    matched = [e for e in pool if _label_ok(e, labels) and _color_ok(e, colours)]
    if not matched and labels and q.labels_full and q.labels_full != labels:
        labels = q.labels_full
        matched = [e for e in pool if _label_ok(e, labels) and _color_ok(e, colours)]
    if not matched and (labels or colours):
        what = " ".join(x for x in (colours[0] if colours else "", *labels) if x)
        return stop(f"no {q.role or 'element'} matches {what!r}; the pool has "
                    f"{[_name(e) for e in pool][:6]}")

    excluded: list[TreeNode] = []
    if q.named_negation:
        hits = [e for e in matched
                if _label_ok(e, q.neg_labels) and _color_ok(e, q.neg_colors)
                and (q.neg_role is None or _role_ok(e, q.neg_role))]
        # "not the small one" names a relation, not a thing: exclude whatever
        # that relation selects out of what is still in play.
        if q.neg_extreme and not (q.neg_labels or q.neg_colors or q.neg_role):
            n_axis, n_sign = q.neg_extreme
            keys = [(e, _key(e, n_axis, pointer, refs)) for e in hits]
            if keys:
                best = max(k for _, k in keys) if n_sign > 0 else min(k for _, k in keys)
                hits = [e for e, k in keys if abs(k - best) < 1e-9]
        if q.neg_ordinal and not (q.neg_labels or q.neg_colors or q.neg_role):
            seq = reading_order(hits)
            idx = q.neg_ordinal - 1 if q.neg_ordinal > 0 else len(seq) + q.neg_ordinal
            hits = [seq[idx]] if 0 <= idx < len(seq) else []
        excluded = hits
        matched = [e for e in matched if not any(e is h for h in excluded)]
        if not matched:
            return stop("the exclusion removed every candidate the instruction allows")

    if q.pool_hint and len(matched) != q.pool_hint:
        q.notes.append(f"instruction says {q.pool_hint}, the tree shows {len(matched)}")

    axis, sign = q.extreme if q.extreme else (None, 0)
    if axis == "dist" and not refs and pointer is None:
        return stop("nearest to what? no pointer position and no named reference")

    ordered: list[TreeNode] = []
    chosen: TreeNode | None = None
    reason = ""

    if axis:
        keys = [(e, _key(e, axis, pointer, refs)) for e in matched]
        ordered = [e for e, _ in sorted(keys, key=lambda pair: pair[1] * -sign)]
        best = max(k for _, k in keys) if sign > 0 else min(k for _, k in keys)
        tied = [e for e, k in keys if abs(k - best) < 1e-9]
        if len(tied) > 1:
            return Pruned(_score_all(elements, matched, None, ordered, excluded),
                          False, "none", f"tie on {axis}: "
                          f"{[_name(e) for e in tied]}", q, matched)
        chosen = tied[0]
        reason = (f"{axis} {'max' if sign > 0 else 'min'} of {len(matched)} "
                  f"-> {_name(chosen)}@{chosen.cx},{chosen.cy}")
        if axis == "area":
            # Area is one definition of "smaller". When a rival is narrower but
            # taller, "smaller" has two defensible answers and the tree cannot
            # pick one -- say so instead of reporting a certainty.
            rivals = [e for e in matched if e is not chosen
                      and ((e.w, e.h) != (chosen.w, chosen.h))
                      and (((e.w < chosen.w or e.h < chosen.h) if sign < 0
                            else (e.w > chosen.w or e.h > chosen.h)))]
            disagree = [e for e in rivals
                        if ((e.w - chosen.w) * (e.h - chosen.h) < 0)]
            if disagree:
                d = disagree[0]
                assumed.append(
                    f"area picks {chosen.w}x{chosen.h}, but {d.w}x{d.h} is "
                    f"{'narrower' if d.w < chosen.w else 'wider'} and "
                    f"{'shorter' if d.h < chosen.h else 'taller'}: "
                    "\"smaller\" has two readings here")

    if q.ordinal is not None:
        if ordered:
            base = ordered
        elif q.axis in ("x", "y"):
            sign = -1 if q.axis_from in ("right", "bottom") else 1
            base = sorted(matched, key=lambda e: sign * getattr(e, q.axis))
        else:
            base = reading_order(matched)
        idx = q.ordinal - 1 if q.ordinal > 0 else len(base) + q.ordinal
        if not (0 <= idx < len(base)):
            return Pruned(_score_all(elements, matched, None, base, excluded), False,
                          "none", f"asked for number {q.ordinal} of {len(base)}", q, matched)
        chosen = base[idx]
        ordered = [chosen] + [e for e in base if e is not chosen]
        which = "last" if q.ordinal == -1 else f"number {q.ordinal}"
        axis_label = f"{q.axis} order"
        if q.axis_from:
            axis_label += f" from the {q.axis_from}"
        reason = (reason + "; " if reason else "") + \
                 f"{which} of {len(base)} in {axis_label}"

    if chosen is None and len(matched) > 1:
        # A short label can be spelled out in the sentence while a longer one
        # that shares its words is not: "text color" in "click the text color
        # button" vs "text background color". Unique exact phrase only.
        padded = f" {_norm(q.text)} "
        exact = [e for e in matched
                 if _norm(e.label) and f" {_norm(e.label)} " in padded]
        if len(exact) == 1:
            chosen = exact[0]
            ordered = [chosen]
            reason = f"the only candidate whose label is named in the instruction ({_name(chosen)})"

    if chosen is None and len(matched) > 1:
        editable = _editable_choice(matched)
        if editable is not None:
            chosen, reason = editable
            ordered = [chosen]

    if chosen is None and len(matched) > 1:
        identical = _identical_choice(matched)
        if identical is not None:
            chosen, reason = identical
            ordered = [chosen]

    if chosen is None:
        if len(matched) > 1:
            where = ", ".join(f"{_name(e)} [{e.role}@{e.x},{e.y}]" for e in matched[:4])
            return Pruned(_score_all(elements, matched, None, [], excluded), False, "none",
                          f"{len(matched)} candidates, and they are not the same row "
                          f"repeated ({where}); the instruction does not say which; "
                          "this one is the model's call", q, matched)
        chosen = matched[0]
        ordered = [chosen]
        reason = f"the only candidate that matches ({_name(chosen)})"

    q.notes.extend(assumed)
    return Pruned(_score_all(elements, matched, chosen, ordered, excluded), True,
                  "assumed" if assumed else "certain", reason, q, matched)


def resolve_instruction(instruction: str, elements: list[TreeNode], *,
                        pointer: tuple[int, int] | None = None) -> TreeNode | None:
    """Convenience for callers that only want the answer, not the reasoning."""
    return rank(instruction, elements, pointer=pointer).target


def explain(pruned: Pruned) -> str:
    """One line for a loop log: what was decided and on what grounds."""
    if not pruned.resolved:
        return f"unresolved ({pruned.reason})"
    el = pruned.target
    tail = f" ; notes: {'; '.join(pruned.query.notes)}" if pruned.query.notes else ""
    return (f"{pruned.confidence} -> {el.role}:{el.label!r}@{el.cx},{el.cy} "
            f"({pruned.reason}{tail})")
