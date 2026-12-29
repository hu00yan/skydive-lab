"""Deterministic intent grammar: zero-model commands matched before the planner.

Every family here maps one instruction shape to ordinary `Plan` steps the
existing executor already runs. A phrase that is compound, ambiguous, or
outside the grammar returns None so a model planner (or the templates in
skyfall_agent) handles it, and a named target must resolve to exactly one
element in the accessibility tree (see `gate_step`).

Key and gesture families:
    scroll up|down|left|right [N]           -> scroll dy or dx (3 lines a notch)
    scroll up|down a page|half a page       -> scroll a page (24 lines)
    page up | page down                     -> scroll a page
    next tab | previous tab                 -> key ctrl+tab | ctrl+shift+tab
    new tab | new window | next window      -> key cmd+t / cmd+n / cmd+`
    zoom in | zoom out                      -> key cmd+= | cmd+- (ctrl off macOS)
    open <app> | switch to <app>            -> the existing open-app mapping
    quit | quit <app>                       -> key cmd+q (ctrl+q off macOS)
    close window | close                    -> key cmd+w (ctrl+w off macOS)
    type <text> [into the focused field]    -> type <text>
    again | repeat                          -> the previous instant action (15 s)
    stop | cancel | never mind | abort      -> interrupt: nothing is done

Task families (all decline on compound or ambiguous wording):
    type <text> into the <name> field       -> click <name>, type <text>
    compute <a> plus|minus|times|divided by <b>  -> Calculator button clicks
    create a folder named <name>            -> cmd+shift+n, type, return
    rename <old> to <new>                   -> click old, return, type new, return
    delete <file> | move <file> to the trash -> click file, cmd+delete
    move <file> to <folder>                 -> cut, open folder, move item here
    go to <path>                            -> cmd+shift+g, type path, return
    search Finder for <query>               -> cmd+f, type query
    switch Finder to list|column|gallery|icon view -> cmd+2/3/4/1
    select all | select <item>              -> cmd+a | click item
    toggle [Finder] sidebar|status bar|...  -> click the matching menu item
    toggle <menu item> [in <app>]           -> click <menu item>

Chinese equivalents (打开/退出/关闭窗口/放大/缩小/输入/停止/再说一次/新建文件夹/
重命名/删除/计算/搜索 ...) match too. The state for "again" is one small JSON
record; it is read only when the instruction looks like a repeat, and written
only after an instant command matched.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

REPEAT_WINDOW_S = 15.0
NOTCH_LINES = 3
DEFAULT_NOTCHES = 4
MAX_NOTCHES = 30
PAGE_LINES = 24
MAX_TYPE_CHARS = 400
DEFAULT_STATE_PATH = Path.home() / ".capy/work/skydive-instant/last.json"
STATE_ENV = "SKYDIVE_INSTANT_STATE"

# Words that turn a phrase into a task for the planner, plus multi-part joins.
_TASKY = re.compile(
    r"\b(and|then|in|into|on|onto|to|with|for|from|at|about|after|before|until|so|that|which|if)\b|[,;:!?]",
    re.I,
)
_CN_COMPOUND = re.compile(r"然后|接着|并且|并|再|，|；|,|;")
_ARTICLE = re.compile(r"^(?:a|an|the|my|some|this|that|new)\b", re.I)
_POLITE_PREFIX = re.compile(
    r"^(?:please\s+|hey\s+skydive[,\s]+|skydive[,\s]+|can\s+you\s+|could\s+you\s+)+", re.I)
_PLEASE_SUFFIX = re.compile(r"\s+please[.!]*$", re.I)
_TAIL_PUNCT = " .!。！？"

_STOP = re.compile(
    r"^(?:stop(?:\s+(?:it|that|now))?|cancel(?:\s+(?:it|that))?|abort|halt"
    r"|never\s*mind|nevermind|停止|停下|停|取消|别动)$",
    re.I)
_REPEAT = re.compile(
    r"^(?:again|do\s+(?:it|that)\s+again|repeat(?:\s+(?:it|that))?|one\s+more\s+time"
    r"|once\s+more|same\s+again|再来一次|再来|重复|再重复一次|重做)$",
    re.I)

_SCROLL = re.compile(
    r"^scroll\s+(?P<dir>up|down|left|right)(?:\s+(?:(?:by\s+)?(?P<n>\d{1,3})(?:\s+(?P<unit>notches?|lines?|steps?|times))?"
    r"|(?P<amount>a\s+page|half\s+a\s+page|a\s+bit|a\s+little|a\s+lot)))?$",
    re.I)
_PAGE_KEY = re.compile(r"^page\s+(?P<dir>up|down)$", re.I)
_CN_SCROLL = re.compile(
    r"^(?:scroll\s*)?(?P<dir>向上|向下|向左|向右|往上|往下|往左|往右)(?:滚动|滚)\s*(?P<n>\d{1,2})?$", re.I)

_TAB = re.compile(
    r"^(?:(?:go|switch)\s+to\s+)?(?:the\s+)?(?P<dir>next|previous|prev)\s+tab$"
    r"|^(?P<cn>下一个标签页?|下个标签页?|上一(?:个)?标签页?)$",
    re.I)
_ZOOM = re.compile(r"^zoom\s+(?P<dir>in|out)$|^(?P<cn>放大|缩小)$", re.I)
_QUIT = re.compile(r"^(?:quit(?:\s+(?:the\s+)?app(?:lication)?)?|exit|退出|退出应用|退出程序)$", re.I)
_CLOSE = re.compile(
    r"^(?:(?:please\s+)?)?(?:close|关闭|关掉)"
    r"(?:\s+(?:the\s+|this\s+)?(?:[\w-]+\s+)?window)?$|^关闭窗口$|^关掉窗口$", re.I)
_OPEN = re.compile(r"^(?:open|launch|start|打开|启动)\s+(?P<app>.+)$", re.I)
_OPEN_CN = re.compile(r"^(?:打开|启动)\s*(?P<app>[\w\u4e00-\u9fff .&+'-]+?)$")
_TYPE = re.compile(r"^(?:type|enter|输入|键入)\s*[:：]?\s*(?P<body>.+)$", re.I)
_INTO_FIELD = re.compile(
    r"^(?P<body>.+?)\s+(?:in|into|to)\s+(?:the\s+|this\s+|the\s+current\s+|the\s+focused\s+)?"
    r"(?:focused\s+|current\s+)?(?:text\s+)?field$",
    re.I)
_APP_TAIL = re.compile(r"\s+(?:app|application)$", re.I)
_MAX_OPEN_WORDS = 4

# --- task families ---------------------------------------------------------
# A compound or multi-party phrase is never claimed by a single family.
_COMPOUND = re.compile(
    r"\b(and|then|after|before|while|followed\s+by|also|finally)\b|[,;]|[，；]|然后|接着|并且|并|再", re.I)
_NOT_A_TARGET = re.compile(
    r"^(?:it|that|this|them|those|these|one|something|anything|everything|"
    r"(?:the\s+)?(?:right|wrong|first|second|third|last|other)\s+one|"
    r"the\s+selection|the\s+selected\s+\w+)$", re.I)
_NOT_APP = re.compile(
    r"^(?:it|that|this|them|they|something|anything|everything|things?|stuff|"
    r"app|application|apps|file|files|folder|folders|document|documents|doc|docs|"
    r"window|windows|tab|tabs|page|pages|link|links|url|website|webpage|door|doors|"
    r"pod\s+bay\s+doors|(?:something|anything|everything|nothing|someone)\b.*|"
    r"文件|文件夹|窗口|标签页|网页|链接|应用|程序|东西)$", re.I)
_FIELD_EXCLUDE = frozenset({"focused", "current", "the", "text", "this"})

_TYPE_FIELD = re.compile(
    r"^(?:type|enter|input)\s+(?P<body>.+?)\s+(?:in|into)\s+(?:the\s+)?"
    r"(?P<field>[\w' -]{1,30}?)\s+field$", re.I)
_CN_TYPE_FIELD = re.compile(
    r"^在\s*(?P<field>[\w\u4e00-\u9fff '\"-]{1,12}?)(?:里|中|内|上)?(?:输入|键入|填写|填)\s*(?P<body>.+)$")
_CN_FIELD_REJECT = re.compile(
    r"新建|打开|关闭|删除|文档|并|然后|接着|编辑|"
    r"textedit|文本编辑|notes|备忘录|finder|访达|safari|calculator|计算器", re.I)

_CALC = re.compile(
    r"^(?:(?:open|launch)\s+calculator(?:\s+app)?\s*(?:[,;.]\s*|\s+(?:and|then)\s+)?)?"
    r"(?P<clear>clear(?:\s+it)?|reset|清除)?\s*(?:(?P<clear_join>and|then)\s+)?"
    r"(?:compute|calculate|evaluate|work\s+out|what(?:'s| is)|算一下|计算|算)\s+"
    r"(?P<expr>.+?)(?:\s+using\s+its\s+buttons)?$", re.I)

_GO_FOLDER = re.compile(
    r"^(?:go\s+to|navigate\s+to|前往|跳转到)\s*(?:the\s+)?(?:folder|文件夹)?\s*"
    r"(?P<path>~?/[\w./~-]+)$", re.I)

_NEW_WINDOW = re.compile(
    r"^(?:(?:open|create|make)\s+(?:a\s+)?new\s+(?:(?P<app>[A-Za-z][\w]*)\s+)?window"
    r"|new\s+window|(?:打开|新建|创建)(?:一个)?新(?:的)?窗口)$", re.I)
_NEW_TAB = re.compile(
    r"^(?:(?:open|create)\s+(?:a\s+)?new\s+tab|new\s+tab|(?:打开|新建|创建)(?:一个)?(?:新的?)?标签页?)$", re.I)
_WINDOW_CYCLE = re.compile(
    r"^(?P<dir>next|previous|prev)\s+window$|^(?P<cn>下一个窗口|上一个窗口)$", re.I)

_FINDER_VIEW = re.compile(
    r"^(?:switch|change|set|put)\s+(?:the\s+)?(?:finder(?:'s)?\s+)?(?:window\s+)?"
    r"(?:(?:default\s+)?view\s+)?(?:to\s+)?(?P<view>list|column|gallery|icon)(?:\s+view)?$", re.I)
_CN_FINDER_VIEW = re.compile(
    r"^(?:把|将)?\s*finder(?:\s*窗口)?\s*(?:的)?(?:默认)?(?:视图)?\s*"
    r"(?:切换|更改|设为|设|改)为?\s*(?P<view>列表|分栏|图标|画廊)视图$", re.I)

_NEW_FOLDER = re.compile(
    r"^(?:create|make|add)\s+(?:a\s+)?(?:new\s+)?folder(?:\s+(?:named|called))?\s+"
    r"(?P<name>.+?)(?:\s+(?:in|inside|under)\s+(?P<where>.+?))?$", re.I)
_CN_NEW_FOLDER = re.compile(
    r"^(?:新建|创建|建)(?:一个)?(?:新的?)?文件夹\s*(?:名为|叫做|叫|名)?\s*(?P<name>.+)$")

_RENAME_PREFIX = re.compile(
    r"^(?:in|from)\s+(?:the\s+)?(?:[\w-]+\s+)?finder(?:\s+(?:list|column|icon|gallery)\s+view)?"
    r"(?:\s+window)?\s+", re.I)
_RENAME_TAIL = re.compile(
    r"\s+(?:in|from)\s+(?:the\s+)?(?:[\w-]+\s+)?(?:finder(?:\s+window)?|window|list\s+view|folder)\b.*$", re.I)
_RENAME = re.compile(
    r"^rename\s+(?:the\s+)?(?:(?:file|folder|item)\s+)?(?:at\s+)?(?P<old>.+?)\s+(?:to|as)\s+(?P<new>.+?)$",
    re.I)
_CN_RENAME = re.compile(
    r"^(?:把|将)?\s*(?:文件|文件夹)?\s*(?P<old>.+?)\s*"
    r"(?:重命名为|重命名|改名成|改名为|改为|改成)\s*(?P<new>.+?)$")

_DELETE = re.compile(
    r"^(?:delete|remove|trash)\s+(?:the\s+)?(?:(?:file|folder|item)\s+)?(?:at\s+)?"
    r"(?P<name>.+?)(?:\s+from\s+(?:the\s+)?finder)?$", re.I)
_TRASH = re.compile(
    r"^move\s+(?:the\s+)?(?:(?:file|folder|item)\s+)?(?:at\s+)?(?P<name>.+?)\s+"
    r"to\s+(?:the\s+)?trash(?:\s+from\s+(?:the\s+)?finder)?$", re.I)
_CN_TRASH = re.compile(
    r"^(?:把|将)?\s*(?:文件|文件夹)?\s*(?P<name>.+?)\s*(?:移到|放入|扔进)\s*"
    r"(?:废纸篓|回收站)$")
_CN_DELETE = re.compile(r"^删除\s*(?:文件|文件夹)?\s*(?P<name>.+)$")
_MOVE = re.compile(
    r"^move\s+(?:the\s+)?(?:(?:file|folder|item)\s+)?(?:at\s+)?(?P<src>.+?)\s+"
    r"(?:from\s+.+?\s+)?to\s+(?:the\s+)?(?:folder\s+)?(?P<dst>.+?)$", re.I)
_CN_MOVE = re.compile(
    r"^(?:把|将)?\s*(?:文件|文件夹)?\s*(?P<src>.+?)\s*(?:移到|移动到|放到)\s*(?P<dst>.+?)$")

_FINDER_SEARCH = re.compile(
    r"^(?:search\s+(?:in\s+)?(?:the\s+)?finder\s+for\s+(?P<q0>.+?)|"
    r"search\s+the\s+finder\s+for\s+(?P<q1>.+?)|"
    r"search\s+for\s+(?P<q2>.+?)\s+in\s+(?:the\s+)?finder|"
    r"在\s*finder\s*(?:中|里)?\s*(?:搜索|查找)\s*(?P<q3>.+))$", re.I)

_SELECT_ALL = re.compile(r"^(?:select\s+(?:all|everything)|全选)$", re.I)
_SELECT = re.compile(r"^(?:select\s+(?:the\s+)?|选中\s*)(?P<item>.+)$", re.I)

_FINDER_TOGGLE = re.compile(
    r"^(?:toggle\s+(?:the\s+)?(?:finder\s+)?|切换\s*(?:访达|finder)?\s*)"
    r"(?P<what>sidebar|side\s+bar|status\s+bar|path\s+bar|toolbar|side\s+panel|"
    r"侧边栏|状态栏|路径栏|工具栏)(?:\s+(?:visibility|view))?$", re.I)
_TOGGLE_APP = re.compile(
    r"^toggle\s+(?:the\s+)?(?P<item>.+?)\s+in\s+(?P<app>[A-Za-z][\w .]{0,24})$", re.I)
_TOGGLE = re.compile(r"^toggle\s+(?:the\s+)?(?P<item>[A-Za-z\u4e00-\u9fff][\w' -]{0,40})$", re.I)

_FINDER_TOGGLES = {
    "sidebar": ("Hide Sidebar", ["Show Sidebar"]),
    "侧边栏": ("隐藏边栏", ["隐藏侧边栏", "Show Sidebar", "Hide Sidebar"]),
    "状态栏": ("Hide Status Bar", ["Show Status Bar"]),
    "路径栏": ("Show Path Bar", ["Hide Path Bar"]),
    "工具栏": ("Hide Toolbar", ["Show Toolbar"]),
    "side bar": ("Hide Sidebar", ["Show Sidebar"]),
    "side panel": ("Hide Sidebar", ["Show Sidebar"]),
    "status bar": ("Hide Status Bar", ["Show Status Bar"]),
    "path bar": ("Show Path Bar", ["Hide Path Bar"]),
    "toolbar": ("Hide Toolbar", ["Show Toolbar"]),
}
_VIEW_KEYS = {"list": "2", "column": "3", "gallery": "4", "icon": "1"}
_VIEW_CN = {"列表": "list", "分栏": "column", "图标": "icon", "画廊": "gallery"}
_CALC_OPS = {"+": ("Add", ["plus"]), "-": ("Subtract", ["minus"]),
             "*": ("Multiply", ["times"]), "/": ("Divide", ["divided"])}

_SWITCH_APP = re.compile(
    r"^(?:switch(?:\s+over)?\s+to|切换到?|转到)\s*(?P<app>.+)$", re.I)
_QUIT_APP = re.compile(r"^(?:quit|exit)\s+(?P<app>[\w .&+'-]+?)$|^退出\s*(?P<app_cn>[\w\u4e00-\u9fff .&+'-]+?)$", re.I)

FAMILIES: tuple[dict[str, object], ...] = (
    {"family": "app/window open, close, switch",
     "kinds": ("open", "close", "quit", "quit_app", "new_window", "new_tab",
               "next_window", "prev_window"),
     "en": ("open Safari", "switch to Safari", "quit Safari", "close window",
            "open a new Finder window", "new tab", "next window"),
     "zh": ("切换到备忘录", "退出备忘录", "打开新窗口", "新建标签页", "上一个窗口")},
    {"family": "file/folder create, rename, delete, move",
     "kinds": ("new_folder", "rename", "delete_file", "move_file"),
     "en": ("create a folder named reports", "rename report.txt to final.txt",
            "delete report.txt", "move report.txt to Archive"),
     "zh": ("新建文件夹 reports", "把 report.txt 重命名为 final.txt",
            "把 report.txt 移到废纸篓", "删除 report.txt")},
    {"family": "type into a named field",
     "kinds": ("type_field",),
     "en": ("type hello into the Name field",),
     "zh": ("在搜索框里输入 hello",)},
    {"family": "search in Notes/Finder, go to folder",
     "kinds": ("finder_search", "go_folder", "notes-search"),
     "en": ("search Finder for invoices", "search in Notes for skyfall", "go to /tmp"),
     "zh": ("在 Finder 中搜索 invoices", "在 Notes 中搜索 skyfall", "前往文件夹 /tmp")},
    {"family": "calculator arithmetic",
     "kinds": ("calc",),
     "en": ("compute 12 minus 4", "what is 10 divided by 2",
            "open Calculator and compute 7 plus 8 using its buttons"),
     "zh": ("计算 8 加 9", "算一下 3 乘以 4")},
    {"family": "toggle a named setting or menu item",
     "kinds": ("toggle",),
     "en": ("toggle Show item info", "toggle the Finder sidebar visibility",
            "toggle the inspector in Preview"),
     "zh": ("切换侧边栏",)},
    {"family": "scroll and list selection",
     "kinds": ("scroll", "select", "select_all"),
     "en": ("scroll down", "select all", "select report.txt"),
     "zh": ("向下滚动", "全选", "选中 report.txt")},
)


@dataclass(frozen=True)
class Intent:
    kind: str                       # scroll | tab | zoom | open | quit | close | type | stop | <family>
    text: str = ""                  # typed text / new name / query / path
    keys: tuple[str, ...] = ()      # key chord pieces
    dx: int = 0
    dy: int = 0
    app: str = ""                   # resolved app name for open
    target: str = ""                # named target resolved in the AX tree
    alternatives: tuple[str, ...] = ()
    dst: str = ""                   # destination for move
    clear: bool = False             # calculator: clear before entering the expression
    again: bool = False             # this Intent repeats the previous one

    def as_dict(self) -> dict:
        return {"kind": self.kind, "text": self.text, "keys": list(self.keys),
                "dx": self.dx, "dy": self.dy, "app": self.app,
                "target": self.target, "alternatives": list(self.alternatives),
                "dst": self.dst, "clear": self.clear}

    @classmethod
    def from_dict(cls, raw: dict) -> "Intent":
        return cls(
            kind=str(raw.get("kind", "")),
            text=str(raw.get("text", "")),
            keys=tuple(str(k) for k in raw.get("keys") or ()),
            dx=int(raw.get("dx", 0) or 0),
            dy=int(raw.get("dy", 0) or 0),
            app=str(raw.get("app", "")),
            target=str(raw.get("target", "")),
            alternatives=tuple(str(a) for a in raw.get("alternatives") or ()),
            dst=str(raw.get("dst", "")),
            clear=bool(raw.get("clear", False)),
        )


@dataclass
class State:
    """The last instant action, for `again`."""
    last: Intent | None = None
    at: float = 0.0


def _state_path(path: str | Path | None = None) -> Path:
    if path is not None:
        return Path(path)
    env = os.environ.get(STATE_ENV)
    return Path(env) if env else DEFAULT_STATE_PATH


def load_state(path: str | Path | None = None) -> State:
    file = _state_path(path)
    try:
        raw = json.loads(file.read_text())
        last = raw.get("last")
        return State(last=Intent.from_dict(last) if isinstance(last, dict) else None,
                     at=float(raw.get("at", 0.0)))
    except (OSError, ValueError, TypeError):
        return State()


def save_state(state: State, path: str | Path | None = None) -> None:
    file = _state_path(path)
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {"at": state.at}
        if state.last is not None:
            payload["last"] = state.last.as_dict()
        file.write_text(json.dumps(payload))
    except OSError:
        return


def _mac(platform: str | None) -> bool:
    name = (platform or sys.platform or "").lower()
    return name in ("darwin", "macos", "mac", "osx")


def _clean(text: str) -> str:
    s = text.strip()
    s = _POLITE_PREFIX.sub("", s)
    m = _PLEASE_SUFFIX.search(s)
    if m:
        s = s[:m.start()].rstrip().removesuffix(",")
    return s.strip()


def _simple(text: str) -> str:
    """Cleaned, single-spaced, lowercased text with sentence-final marks cut."""
    s = _clean(text)
    s = re.sub(r"\s+", " ", s).strip().rstrip(_TAIL_PUNCT).strip()
    return s


def _quoted(s: str) -> str | None:
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("\"", "'"):
        return s[1:-1]
    if len(s) >= 2 and s[0] in ("“", "「", "『") and s[-1] in ("”", "」", "』"):
        return s[1:-1]
    return None


def _fold_cn_dir(direction: str) -> str:
    return {"上": "up", "下": "down", "左": "left", "右": "right"}.get(direction[-1], direction)


def _scroll_amount(text: str, d: str) -> Intent | None:
    m = _SCROLL.match(text)
    if m:
        direction = m.group("dir").lower()
        if m.group("n"):
            n = int(m.group("n"))
            if not 1 <= n <= MAX_NOTCHES:
                return None
            unit = (m.group("unit") or "notches").lower()
            lines = n if unit.startswith("line") else n * NOTCH_LINES
        else:
            amount = (m.group("amount") or "").lower()
            if amount == "a page":
                lines = PAGE_LINES
            elif amount == "half a page":
                lines = PAGE_LINES // 2
            elif amount == "a lot":
                lines = PAGE_LINES * 2
            elif amount in ("a bit", "a little"):
                lines = NOTCH_LINES
            else:
                lines = DEFAULT_NOTCHES * NOTCH_LINES
        return _scroll_intent(direction, lines)
    m = _PAGE_KEY.match(text)
    if m:
        return _scroll_intent(m.group("dir").lower(), PAGE_LINES)
    m = _CN_SCROLL.match(text)
    if m:
        direction = _fold_cn_dir(m.group("dir")[1])
        n = int(m.group("n")) if m.group("n") else DEFAULT_NOTCHES
        if not 1 <= n <= MAX_NOTCHES:
            return None
        return _scroll_intent(direction, n * NOTCH_LINES)
    return None


def _scroll_intent(direction: str, lines: int) -> Intent:
    if direction == "up":
        return Intent("scroll", dy=-lines)
    if direction == "down":
        return Intent("scroll", dy=lines)
    if direction == "left":
        return Intent("scroll", dx=-lines)
    return Intent("scroll", dx=lines)


def _open_intent(app_raw: str) -> Intent | None:
    """Resolve `open <name>` through the existing open-app template mapping."""
    from .skyfall_agent import _open_app_steps

    rest = app_raw.strip().rstrip(_TAIL_PUNCT).strip()
    if not rest:
        return None
    rest = re.sub(r"^(?:the|my)\s+", "", rest, flags=re.I).strip()
    rest = _APP_TAIL.sub("", rest).strip()
    if not rest or len(rest.split()) > _MAX_OPEN_WORDS or len(rest) > 60:
        return None
    if _ARTICLE.match(rest) or _TASKY.search(rest) or _NOT_APP.match(rest):
        return None
    try:
        base = _open_app_steps(f"open {rest}")
    except Exception:  # noqa: BLE001 - a broken mapping is a miss, not a crash
        base = None
    if base is None or not base.steps:
        return None
    return Intent("open", app=base.steps[0].app or base.steps[0].text)


def _type_intent(raw: str) -> Intent | None:
    body = raw.strip()
    field = _INTO_FIELD.match(body)
    if field:
        body = field.group("body").strip()
    quoted = _quoted(body)
    if quoted is not None:
        body = quoted
    elif _CN_COMPOUND.search(body) or (not field and (_ARTICLE.match(body) or _TASKY.search(body))):
        return None
    if not body or len(body) > MAX_TYPE_CHARS or "\n" in body or not body.isprintable():
        return None
    return Intent("type", text=body)


# ------------------------------------------------------------ task families


def _strip_quotes(s: str) -> str:
    s = s.strip()
    quoted = _quoted(s)
    if quoted is not None:
        return quoted.strip()
    return s.strip("\"'“”「」『』").strip()


def _basename(name: str) -> str:
    return re.split(r"[/\\]", _strip_quotes(name).rstrip("/"))[-1]


def _file_like(name: str) -> bool:
    quoted = _quoted(name.strip())
    raw = _strip_quotes(name)
    if not raw or len(raw) > 120 or _NOT_A_TARGET.match(raw):
        return False
    if _COMPOUND.search(raw):
        return False
    if quoted is not None:
        return True
    if re.search(r"\s", raw):
        return False
    if "/" in raw or raw.startswith("~"):
        return True
    if re.search(r"\.[A-Za-z0-9]{1,8}$", raw):
        return True
    return False


def _clean_new_name(name: str) -> str | None:
    out = _strip_quotes(name)
    if not out or len(out) > 80 or out.startswith("the "):
        return None
    if "/" in out or "\\" in out or _COMPOUND.search(out) or _TASKY.search(out):
        return None
    if _NOT_A_TARGET.match(out):
        return None
    return out


def _type_field_intent(raw: str) -> Intent | None:
    for pattern in (_TYPE_FIELD, _CN_TYPE_FIELD):
        m = pattern.match(raw)
        if not m:
            continue
        field = m.group("field").strip().strip("\"'“”「」")
        if (not field or len(field) > 30 or field.lower() in _FIELD_EXCLUDE
                or _CN_FIELD_REJECT.search(field)):
            continue
        body = m.group("body").strip()
        quoted = _quoted(body)
        if quoted is not None:
            body = quoted
        elif _ARTICLE.match(body) or _TASKY.search(body):
            continue
        if not body or len(body) > MAX_TYPE_CHARS or not body.isprintable() or _COMPOUND.search(body):
            continue
        return Intent("type_field", text=body, target=field)
    return None


def _calc_expression(expr: str) -> tuple[str, str, str] | None:
    s = expr.strip().lower()
    s = re.sub(r"\b(plus)\b|加", " + ", s)
    s = re.sub(r"\b(minus|subtract(?:ed\s+by)?)\b|减", " - ", s)
    s = re.sub(r"\b(times|multiplied\s+by)\b|乘以|乘|[x×]", " * ", s)
    s = re.sub(r"\b(divided\s+by)\b|除以|÷", " / ", s)
    parts = s.split()
    if len(parts) != 3:
        return None
    a, op, b = parts
    if op not in _CALC_OPS:
        return None
    for num in (a, b):
        if not re.fullmatch(r"\d+(?:\.\d+)?", num):
            return None
    return a, op, b


def _calculator_intent(raw: str) -> Intent | None:
    m = _CALC.match(raw)
    if not m:
        return None
    parsed = _calc_expression(m.group("expr"))
    if parsed is None:
        return None
    a, op, b = parsed
    return Intent("calc", text=f"{a} {op} {b}", clear=bool(m.group("clear")))


def _calc_plan_steps(expr: str):
    from .skyfall_agent import PlanStep

    parts = expr.split()
    if len(parts) != 3:
        return []
    a, op, b = parts
    steps = []
    for index, num in enumerate((a, b)):
        if index:
            label, alts = _CALC_OPS[op]
            steps.append(PlanStep("click", target=label, alternatives=list(alts), strict=True))
        for ch in num:
            steps.append(PlanStep("click", target="Point" if ch == "." else ch, strict=True))
    steps.append(PlanStep("click", target="Equals", strict=True))
    return steps


def _rename_intent(raw: str) -> Intent | None:
    s = raw.strip()
    s = _RENAME_PREFIX.sub("", s)
    s = re.sub(r"\s*\([^)]*\)\s*$", "", s).strip()
    s = _RENAME_TAIL.sub("", s).strip()
    for pattern in (_RENAME, _CN_RENAME):
        m = pattern.match(s)
        if not m:
            continue
        old = _strip_quotes(m.group("old")).strip()
        if not _file_like(old):
            continue
        new = _clean_new_name(m.group("new"))
        if new is None:
            continue
        return Intent("rename", text=new, target=_basename(old))
    return None


def _delete_intent(raw: str) -> Intent | None:
    if re.search(r"\b(tags?|colou?rs?|labels?|contents?|paragraphs?|lines?|text)\b", raw, re.I):
        return None
    for pattern in (_TRASH, _DELETE, _CN_TRASH, _CN_DELETE):
        m = pattern.match(raw)
        if not m:
            continue
        name = m.group("name").strip()
        if _file_like(name):
            return Intent("delete_file", target=_basename(name))
    return None


def _move_intent(raw: str) -> Intent | None:
    for pattern in (_MOVE, _CN_MOVE):
        m = pattern.match(raw)
        if not m:
            continue
        src = m.group("src").strip()
        dst = m.group("dst").strip()
        if not _file_like(src):
            continue
        dst_clean = _strip_quotes(dst)
        if not dst_clean or dst_clean.lower() in ("trash", "the trash", "废纸篓", "回收站"):
            continue
        if _COMPOUND.search(raw) or _TASKY.search(dst_clean):
            continue
        return Intent("move_file", target=_basename(src), dst=_basename(dst_clean))
    return None


def _resolve_app(name: str) -> str:
    from .skyfall_agent import APP_ALIASES

    app = name.strip()
    if app in APP_ALIASES:
        return APP_ALIASES[app]
    return app[:1].upper() + app[1:] if app.islower() else app


def _family_match(raw: str, simple: str, platform: str) -> Intent | None:
    """One of the task families, or None when the phrase is not an exact shape."""
    # calculator arithmetic
    calc = _calculator_intent(raw)
    if calc is not None:
        return calc

    # go to a folder path in Finder
    m = _GO_FOLDER.match(raw)
    if m:
        return Intent("go_folder", text=m.group("path").strip())

    # window / tab management
    m = _NEW_WINDOW.match(raw)
    if m:
        app = (m.group("app") or "").strip()
        return Intent("new_window", app=_resolve_app(app) if app else "")
    if _NEW_TAB.match(raw):
        return Intent("new_tab")
    m = _WINDOW_CYCLE.match(raw)
    if m:
        if (m.group("dir") or "").lower() in ("previous", "prev") or (m.group("cn") or "").startswith("上"):
            return Intent("prev_window")
        return Intent("next_window")

    # Finder view switch (mac shortcuts, no menu needed)
    if re.search(r"finder|访达", raw, re.I):
        m = _FINDER_VIEW.match(raw)
        view = m.group("view").lower() if m else None
        if not view:
            m = _CN_FINDER_VIEW.match(raw)
            if m:
                view = _VIEW_CN.get(m.group("view"))
        if view and view in _VIEW_KEYS and not _COMPOUND.search(raw):
            return Intent("finder_view", target=view)

    # create a folder in the current Finder window
    for pattern in (_NEW_FOLDER, _CN_NEW_FOLDER):
        m = pattern.match(raw)
        if not m:
            continue
        where = (m.groupdict().get("where") or "").strip().lower()
        if where and where not in ("the current finder folder", "the current folder",
                                   "the current window", "current folder", "finder",
                                   "the finder window"):
            break
        name = _clean_new_name(m.group("name"))
        if name:
            return Intent("new_folder", text=name)
        break

    # rename / delete / move a named file or folder
    if re.match(r"^(?:in|from)\s+.*\brename\b|^rename\b|^把|^将|重命名", raw, re.I) or "重命名" in raw:
        ren = _rename_intent(raw)
        if ren is not None:
            return ren
    dele = _delete_intent(raw)
    if dele is not None:
        return dele
    mov = _move_intent(raw)
    if mov is not None:
        return mov

    # search inside Finder
    m = _FINDER_SEARCH.match(raw)
    if m:
        query = _strip_quotes(m.group("q0") or m.group("q1") or m.group("q2") or m.group("q3") or "")
        if query and len(query) <= 100 and not _COMPOUND.search(query):
            return Intent("finder_search", text=query)

    # selection
    if _SELECT_ALL.match(raw):
        return Intent("select_all")
    m = _SELECT.match(raw)
    if m:
        item = m.group("item").strip()
        if _file_like(item):
            return Intent("select", target=_basename(item))

    # toggle a named menu item / Finder menu toggle
    raw_plain = re.sub(r"\s*\([^)]*\)\s*$", "", raw).strip()
    m = _FINDER_TOGGLE.match(raw_plain)
    if m and not _COMPOUND.search(raw_plain):
        key = re.sub(r"\s+", " ", m.group("what").lower())
        target, alts = _FINDER_TOGGLES[key]
        return Intent("toggle", app="Finder", target=target, alternatives=tuple(alts))
    if re.match(r"^toggle\b", raw_plain, re.I) and not _COMPOUND.search(raw_plain):
        if re.search(r"\btwice\b|两次", raw_plain, re.I):
            return None
        m = _TOGGLE_APP.match(raw_plain)
        if m:
            item = m.group("item").strip()
            app_raw = m.group("app").strip()
            if (not _NOT_A_TARGET.match(item) and not _TASKY.search(item)
                    and re.search(r"\b(window|tab|view|panel|folder|file|page)\b", app_raw, re.I) is None):
                return Intent("toggle", app=_resolve_app(app_raw), target=item,
                              alternatives=(_resolve_app(app_raw),))
        m = _TOGGLE.match(raw_plain)
        if m:
            item = m.group("item").strip()
            if (not _NOT_A_TARGET.match(item) and not _TASKY.search(item)
                    and not re.search(r"\b(?:right|wrong|first|last|other)\s+one\b", item, re.I)
                    and not re.match(r"^(?:on|off|it|that|this)\b", item, re.I)):
                return Intent("toggle", target=item)

    # switch to / quit an app
    m = _SWITCH_APP.match(raw)
    if m:
        opened = _open_intent(m.group("app"))
        if opened is not None and not re.search(
                r"\b(window|tab|view|panel|folder|file|page|list|column|icon|gallery)\b",
                m.group("app"), re.I):
            return opened
    m = _QUIT_APP.match(raw)
    if m:
        app_raw = (m.groupdict().get("app") or m.groupdict().get("app_cn") or "").strip()
        if re.search(r"\b(window|tab|view|panel)\b", app_raw, re.I) is None:
            if not app_raw.startswith(("the ", "my ")):
                return Intent("quit_app", app=_resolve_app(app_raw))
    return None


def match(text: str, *, state: State | None = None, now: float | None = None,
          platform: str | None = None) -> Intent | None:
    """The instant Intent `text` asks for, or None for the normal planner."""
    if not isinstance(text, str) or not text.strip():
        return None
    if len(text) > MAX_TYPE_CHARS + 64:
        return None
    now = time.time() if now is None else float(now)
    simple = _simple(text)
    if not simple:
        return None

    if _STOP.match(simple):
        return Intent("stop")

    if _REPEAT.match(simple):
        if state is None or state.last is None:
            return None
        if now - state.at < 0 or now - state.at > REPEAT_WINDOW_S:
            return None
        return replace(state.last, again=True)

    scroll = _scroll_amount(simple, simple)
    if scroll is not None:
        return scroll

    m = _TAB.match(simple)
    if m:
        cn = m.group("cn") or ""
        direction = "previous" if (m.group("dir") or "").lower() in ("previous", "prev") or cn.startswith("上一") else "next"
        keys = ("ctrl", "shift", "tab") if direction == "previous" else ("ctrl", "tab")
        return Intent("tab", keys=keys)

    m = _ZOOM.match(simple)
    if m:
        direction = (m.group("dir") or "").lower() or ("in" if m.group("cn") == "放大" else "out")
        mod = "cmd" if _mac(platform) else "ctrl"
        return Intent("zoom", keys=(mod, "=" if direction == "in" else "-"))

    if _QUIT.match(simple):
        return Intent("quit", keys=("cmd" if _mac(platform) else "ctrl", "q"))

    if _CLOSE.match(simple):
        return Intent("close", keys=("cmd" if _mac(platform) else "ctrl", "w"))

    raw = _clean(text).strip().rstrip(_TAIL_PUNCT).strip()
    named = _type_field_intent(raw)
    if named is not None:
        return named

    m = _TYPE.match(_clean(text).strip())
    if m:
        return _type_intent(m.group("body"))

    family = _family_match(raw, simple, platform or sys.platform)
    if family is not None:
        return family

    m = _OPEN.match(raw)
    if m:
        return _open_intent(m.group("app"))
    m = _OPEN_CN.match(raw)
    if m:
        intent = _open_intent(m.group("app"))
        if intent is not None:
            return intent
    return None


def _key_text(intent: Intent) -> str:
    return "+".join(intent.keys)


def _to_plan(intent: Intent, instruction: str = "", platform: str | None = None):
    from .skyfall_agent import Plan, PlanStep

    source = "instant:again" if intent.again else f"instant:{intent.kind}"
    mod = "cmd" if _mac(platform) else "ctrl"
    if intent.kind == "stop":
        return Plan([], source="instant:stop", note="stop word")
    if intent.kind == "scroll":
        if intent.dx:
            step = PlanStep("scroll", text="0", note=f"dx={intent.dx}")
            return Plan([step], source="instant:scroll-x", note=f"scroll dx={intent.dx}")
        return Plan([PlanStep("scroll", text=str(intent.dy))],
                    source=source, note=f"scroll dy={intent.dy}")
    if intent.kind == "tab":
        return Plan([PlanStep("key", text=_key_text(intent), note="tab")],
                    source=source, note="previous tab" if "shift" in intent.keys else "next tab")
    if intent.kind == "zoom":
        return Plan([PlanStep("key", text=_key_text(intent), note="zoom")],
                    source=source, note="zoom " + ("in" if intent.keys[-1] == "=" else "out"))
    if intent.kind == "quit":
        return Plan([PlanStep("key", text=_key_text(intent), note="quit")],
                    source=source, note="quit app")
    if intent.kind == "close":
        return Plan([PlanStep("key", text=_key_text(intent), note="close window")],
                    source=source, note="close window")
    if intent.kind == "open":
        return Plan([PlanStep("open", app=intent.app)],
                    source=source, note=f"open {intent.app}")
    if intent.kind == "type":
        return Plan([PlanStep("type", text=intent.text)],
                    source=source, note=f"type {len(intent.text)} chars")
    if intent.kind == "type_field":
        return Plan([PlanStep("click", target=intent.target, strict=True),
                     PlanStep("type", text=intent.text, expect=intent.text)],
                    source=source, note=f"type into {intent.target}")
    if intent.kind == "calc":
        steps = []
        if intent.clear:
            steps.append(PlanStep("click", target="All Clear",
                                  alternatives=["C", "AC", "Clear"], strict=True))
        steps.extend(_calc_plan_steps(intent.text))
        return Plan([PlanStep("open", app="Calculator"), *steps],
                    source=source, note=f"calculator {intent.text}")
    if intent.kind == "go_folder":
        return Plan([PlanStep("open", app="Finder"),
                     PlanStep("key", text=f"{mod}+shift+g", note="go to folder"),
                     PlanStep("type", text=intent.text, expect=intent.text),
                     PlanStep("key", text="return")],
                    source=source, note=f"go to {intent.text}")
    if intent.kind == "new_window":
        steps = [PlanStep("open", app=intent.app)] if intent.app else []
        steps.append(PlanStep("key", text=f"{mod}+n", note="new window"))
        return Plan(steps, source=source, note="new window")
    if intent.kind == "new_tab":
        return Plan([PlanStep("key", text=f"{mod}+t", note="new tab")],
                    source=source, note="new tab")
    if intent.kind in ("next_window", "prev_window"):
        key = f"{mod}+shift+`" if intent.kind == "prev_window" else f"{mod}+`"
        return Plan([PlanStep("key", text=key, note="cycle window")],
                    source=source, note="previous window" if intent.kind == "prev_window" else "next window")
    if intent.kind == "finder_view":
        return Plan([PlanStep("open", app="Finder"),
                     PlanStep("key", text=f"{mod}+{_VIEW_KEYS[intent.target]}",
                              note=f"{intent.target} view")],
                    source=source, note=f"Finder {intent.target} view")
    if intent.kind == "new_folder":
        return Plan([PlanStep("open", app="Finder"),
                     PlanStep("key", text=f"{mod}+shift+n", note="new folder"),
                     PlanStep("type", text=intent.text, expect=intent.text),
                     PlanStep("key", text="return")],
                    source=source, note=f"new folder {intent.text}")
    if intent.kind == "rename":
        return Plan([PlanStep("open", app="Finder"),
                     PlanStep("click", target=intent.target, app="Finder", strict=True),
                     PlanStep("key", text="return", note="rename"),
                     PlanStep("type", text=intent.text, expect=intent.text),
                     PlanStep("key", text="return")],
                    source=source, note=f"rename {intent.target} to {intent.text}")
    if intent.kind == "delete_file":
        return Plan([PlanStep("open", app="Finder"),
                     PlanStep("click", target=intent.target, app="Finder", strict=True),
                     PlanStep("key", text=f"{mod}+delete", note="move to trash")],
                    source=source, note=f"trash {intent.target}")
    if intent.kind == "move_file":
        return Plan([PlanStep("open", app="Finder"),
                     PlanStep("click", target=intent.target, app="Finder", strict=True),
                     PlanStep("key", text=f"{mod}+c", note="copy"),
                     PlanStep("click", target=intent.dst, app="Finder", strict=True),
                     PlanStep("key", text=f"{mod}+alt+v", note="move item here")],
                    source=source, note=f"move {intent.target} to {intent.dst}")
    if intent.kind == "finder_search":
        return Plan([PlanStep("open", app="Finder"),
                     PlanStep("key", text=f"{mod}+f", note="search"),
                     PlanStep("type", text=intent.text, expect=intent.text),
                     PlanStep("key", text="return")],
                    source=source, note=f"Finder search {intent.text}")
    if intent.kind == "select_all":
        return Plan([PlanStep("key", text=f"{mod}+a", note="select all")],
                    source=source, note="select all")
    if intent.kind == "select":
        return Plan([PlanStep("click", target=intent.target, strict=True)],
                    source=source, note=f"select {intent.target}")
    if intent.kind == "toggle":
        steps = []
        if intent.app:
            steps.append(PlanStep("open", app=intent.app))
        steps.append(PlanStep("click", target=intent.target,
                              alternatives=list(intent.alternatives), app=intent.app,
                              strict=True))
        return Plan(steps, source=source, note=f"toggle {intent.target}")
    if intent.kind == "quit_app":
        return Plan([PlanStep("open", app=intent.app),
                     PlanStep("key", text=f"{mod}+q", note="quit app")],
                    source=source, note=f"quit {intent.app}")
    return None


def _norm_label(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip()).casefold()


def gate_step(step, elements: list) -> tuple[bool, str]:
    """Whether a named target step can run: exactly one matching element, or decline.

    Deterministic grammar steps carry literal labels (a file name, a menu item,
    a calculator key). Fuzzy/role matching is reserved for model plans, so this
    gate accepts only an exact case-folded label hit; a missing label, two
    different labels among the alternatives, or more than one element sharing
    the label all decline with a reason.
    """
    targets = [t for t in [getattr(step, "target", ""), *getattr(step, "alternatives", ())] if t]
    if not targets:
        return False, "no target"
    wanted = {_norm_label(t) for t in targets}
    hits = [el for el in elements if _norm_label(getattr(el, "label", "")) in wanted]
    if not hits:
        return False, f"no element labelled {' / '.join(repr(t) for t in targets)}"
    action = getattr(step, "action", "")
    if action in ("click", "press"):
        from .skyfall_agent import CLICKABLE_ROLES

        clickable = [el for el in hits if (getattr(el, "role", "") or "").lower() in CLICKABLE_ROLES]
        if clickable:
            hits = clickable
    labels = {_norm_label(getattr(el, "label", "")) for el in hits}
    if len(labels) > 1:
        return False, f"several candidate labels present: {sorted(labels)}"
    if len(hits) != 1:
        return False, f"{len(hits)} elements match {sorted(labels)[0]!r}; ambiguous"
    return True, ""


def plan(instruction: str, *, state: State | None = None, now: float | None = None,
         platform: str | None = None, path: str | Path | None = None, persist: bool = True):
    """Match `instruction` and build a Plan for it, or None.

    `state` keeps "again" in memory; without one the small JSON state at
    `path` (SKYDIVE_INSTANT_STATE or DEFAULT_STATE_PATH) is used, so "again"
    also works across one-shot CLI invocations. `persist=False` disables the
    file write for a state loaded from disk.
    """
    if not isinstance(instruction, str) or not instruction.strip():
        return None
    now = time.time() if now is None else float(now)
    simple = _simple(instruction)
    repeat_like = bool(simple) and bool(_REPEAT.match(simple))
    st = state
    if repeat_like and st is None:
        st = load_state(path)
    intent = match(instruction, state=st, now=now, platform=platform)
    if intent is None:
        return None
    built = _to_plan(intent, instruction, platform=platform)
    if built is None:
        return None
    if intent.kind != "stop":
        remembered = replace(intent, again=False)
        if state is not None:
            state.last = remembered
            state.at = now
        elif persist and not repeat_like:
            save_state(State(last=remembered, at=now), path)
        elif persist and repeat_like and st is not None:
            save_state(State(last=remembered, at=now), path)
    return built


def scroll_x_value(plan_obj) -> int:
    """The horizontal delta carried by an `instant:scroll-x` Plan."""
    m = re.search(r"dx=(-?\d+)", getattr(plan_obj, "note", "") or "")
    return int(m.group(1)) if m else 0


def run_scroll_x(agent, instruction: str, plan_obj, started: float, log: list[str]):
    """Execute a horizontal scroll through the driver (no PlanStep verb has dx)."""
    from .skyfall_agent import AgentResult

    dx = scroll_x_value(plan_obj)
    try:
        before = agent._observe()
    except Exception as exc:  # noqa: BLE001
        before = []
        log.append(f"instant scroll-x observe failed: {type(exc).__name__}: {exc}")
    receipt: dict[str, Any]
    error = ""
    try:
        driver = getattr(agent.device, "driver", None)
        if driver is not None and hasattr(driver, "scroll"):
            receipt = driver.scroll(0, dx)
        else:
            receipt = agent.device.act("scroll", None, str(dx))
    except Exception as exc:  # noqa: BLE001
        receipt, error = {}, f"{type(exc).__name__}: {exc}"
    try:
        after = agent._observe()
    except Exception:  # noqa: BLE001
        after = before
    changed = (not error) and agent._tree_key(before) != agent._tree_key(after)
    reason = error and f"scroll: {error}" or ("tree changed after scroll" if changed else "tree unchanged")
    step = {"action": "scroll", "verified": bool(changed), "reason": reason,
            "text": f"0,{dx}", "by": "instant", "calls": 0, "receipt": receipt,
            "ms": round((time.perf_counter() - started) * 1000.0, 2)}
    steps_out = [step]
    log.append(f"instant scroll-x dx={dx}: {reason}")
    result = AgentResult(
        instruction=instruction, status="done" if changed else "failed",
        plan_source=plan_obj.source, steps=steps_out, replans=0, calls=0,
        reason="" if changed else reason,
        log=list(log), wall_ms=(time.perf_counter() - started) * 1000.0,
        plan={"source": plan_obj.source, "note": plan_obj.note,
              "steps": [s.as_dict() for s in plan_obj.steps]},
        reads=agent._reads, memory_prefix=agent._prefix)
    if changed:
        result.summary_id = agent._record_summary(result)
    return result
