"""Syntax highlighting with pygments, and word-level emphasis."""

import dataclasses as dc
import difflib
import functools
import re
import threading
from collections.abc import Callable
from pathlib import Path

from pygments.lexer import Lexer
from pygments.lexers import get_lexer_by_name, get_lexer_for_filename
from pygments.token import Token, _TokenType
from pygments.util import ClassNotFound

from .model import FileDiff

LEXER_OPTIONS = {"stripnl": False, "ensurenl": True}


def lexer_from_shebang(line: str) -> Lexer | None:
    if not line.startswith("#!"):
        return None
    words = [w for w in line[2:].split() if not w.startswith("-")]
    words = [w for w in words if "=" not in w]
    if words and Path(words[0]).name == "env":
        words = words[1:]
    if not words:
        return None
    name = re.sub(r"[\d.]+$", "", Path(words[0]).name)
    name = {"uv": "python", "node": "javascript"}.get(name, name)
    try:
        return get_lexer_by_name(name, **LEXER_OPTIONS)
    except ClassNotFound:
        return None


def pick_lexer(f: FileDiff, root: Path | None) -> Lexer | None:
    try:
        return get_lexer_for_filename(f.path, **LEXER_OPTIONS)
    except ClassNotFound:
        pass
    for hunk in f.hunks:
        for line in hunk.lines:
            if (line.new == 1 and line.kind == "+") or line.old == 1:
                return lexer_from_shebang(line.text)
    if root is not None:
        try:
            with (root / f.path).open(errors="replace") as handle:
                return lexer_from_shebang(handle.readline())
        except OSError:
            pass
    return None


def split_token_lines(
    tokens: list[tuple[_TokenType, str]], count: int
) -> list[list[tuple[_TokenType, str]]]:
    out: list[list[tuple[_TokenType, str]]] = [[]]
    for ttype, value in tokens:
        for i, part in enumerate(value.split("\n")):
            if i:
                out.append([])
            if part:
                out[-1].append((ttype, part))
    return (out + [[]] * count)[:count]


WORD_RE = re.compile(r"\w+|\s+|[^\w\s]")


def emph_ranges(
    a: str, b: str
) -> tuple[list[tuple[int, int]], list[tuple[int, int]]] | None:
    """The spans that differ between a removed line and its replacement."""
    wa = [(m.start(), m.end()) for m in WORD_RE.finditer(a)]
    wb = [(m.start(), m.end()) for m in WORD_RE.finditer(b)]
    matcher = difflib.SequenceMatcher(
        None, [a[s:e] for s, e in wa], [b[s:e] for s, e in wb], autojunk=False
    )
    if matcher.ratio() < 0.4:
        return None
    ra: list[tuple[int, int]] = []
    rb: list[tuple[int, int]] = []
    for op, i1, i2, j1, j2 in matcher.get_opcodes():
        if op == "equal":
            continue
        if i1 < i2:
            ra.append((wa[i1][0], wa[i2 - 1][1]))
        if j1 < j2:
            rb.append((wb[j1][0], wb[j2 - 1][1]))
    return ra, rb


@dc.dataclass
class Highlight:
    tokens: dict[tuple[int, int], list[tuple[_TokenType, str]]]
    emph: dict[tuple[int, int], list[tuple[int, int]]]


def highlight_file(f: FileDiff, root: Path | None) -> Highlight:
    tokens: dict[tuple[int, int], list[tuple[_TokenType, str]]] = {}
    emph: dict[tuple[int, int], list[tuple[int, int]]] = {}

    lexer = None if f.binary else pick_lexer(f, root)
    if lexer is not None:
        # Each side reads as one stretch of code, so a string or comment that
        # opens in one line still colors the lines after it.
        for kinds in (" +", "-"):
            keys = [
                (hi, li)
                for hi, hunk in enumerate(f.hunks)
                for li, line in enumerate(hunk.lines)
                if line.kind in kinds
            ]
            if not keys:
                continue
            source = "\n".join(
                f.hunks[hi].lines[li].text.replace("\r", " ")
                for hi, li in keys
            )
            lines = split_token_lines(
                list(lexer.get_tokens(source)), len(keys)
            )
            tokens.update(zip(keys, lines))

    for hi, hunk in enumerate(f.hunks):
        lines = hunk.lines
        i = 0
        while i < len(lines):
            if lines[i].kind != "-":
                i += 1
                continue
            j = i
            while j < len(lines) and lines[j].kind == "-":
                j += 1
            k = j
            while k < len(lines) and lines[k].kind == "+":
                k += 1
            for a, b in zip(range(i, j), range(j, k)):
                ranges = emph_ranges(lines[a].text, lines[b].text)
                if ranges:
                    emph[hi, a], emph[hi, b] = ranges
            i = k
    return Highlight(tokens, emph)


MARKDOWN = get_lexer_by_name("markdown", **LEXER_OPTIONS)
type Tokens = list[tuple[_TokenType, str]]


@functools.lru_cache(maxsize=4096)
def markdown_lines(text: str) -> list[Tokens]:
    """The tokens of each line of a comment, read as one Markdown text, so a
    fenced block takes its language's colors. Kept, as every rebuild of
    the rows asks again; the lists are not to be changed."""
    lines = text.split("\n")
    return split_token_lines(list(MARKDOWN.get_tokens(text)), len(lines))


def wrap_tokens(line: str, tokens: Tokens, parts: list[str]) -> list[Tokens]:
    """Cut a line's tokens to the parts that wrap made of it. Wrap drops the
    spaces where it breaks and indents the parts after the first; a part it
    changed in another way keeps no tokens."""
    owner: list[_TokenType] = []
    for ttype, value in tokens:
        owner += [ttype] * len(value)
    out: list[Tokens] = []
    at = 0
    for part in parts:
        body = part.lstrip(" ") if out else part
        start = line.find(body, at) if body else -1
        if start < 0 or len(owner) < start + len(body):
            out.append([])
            continue
        cut: Tokens = (
            []
            if body is part
            else [(Token.Text, part[: len(part) - len(body)])]
        )
        for k, ch in enumerate(body, start):
            if cut and cut[-1][0] is owner[k]:
                cut[-1] = (owner[k], cut[-1][1] + ch)
            else:
                cut.append((owner[k], ch))
        out.append(cut)
        at = start + len(body)
    return out


SYNC_LINES = 400  # a file this short is colored at once, not in the back
MAX_QUEUED = 8


def file_lines(f: FileDiff) -> int:
    return sum(len(h.lines) for h in f.hunks)


class Highlighter:
    """Colors files on a thread of its own, so a big file never holds up
    a key: the open one first, then the pages next to it. Each result
    names the file and the hunks it was made from, for the viewer to
    drop one whose file changed meanwhile."""

    def __init__(self, root: Path | None, wake: Callable[[], None]) -> None:
        self.root = root
        self.wake = wake
        self.lock = threading.Lock()
        self.more = threading.Condition(self.lock)
        self.queue: list[tuple[int, FileDiff]] = []  # the first goes next
        self.done: list[tuple[int, FileDiff, list, Highlight]] = []
        self.asked: set[tuple[int, int]] = set()  # queued, busy or done
        self.stopped = False
        self.thread = threading.Thread(target=self.work, daemon=True)
        self.thread.start()

    def want(self, items: list[tuple[int, FileDiff]]) -> None:
        """Color these next, in this order, before what was asked before."""
        keys = {(fi, id(f)) for fi, f in items}
        with self.lock:
            # One being colored or done already is not asked for again.
            items = [
                it
                for it in items
                if (it[0], id(it[1])) not in self.asked
                or any(q[0] == it[0] and q[1] is it[1] for q in self.queue)
            ]
            rest = [q for q in self.queue if (q[0], id(q[1])) not in keys]
            self.queue = items + rest
            self.asked |= {(fi, id(f)) for fi, f in items}
            # Pages flipped past long ago are not worth coloring now.
            for fi, f in self.queue[MAX_QUEUED:]:
                self.asked.discard((fi, id(f)))
            del self.queue[MAX_QUEUED:]
            if items:
                self.more.notify()

    def take(self) -> list[tuple[int, FileDiff, list, Highlight]]:
        with self.lock:
            done, self.done = self.done, []
            self.asked -= {(fi, id(f)) for fi, f, _, _ in done}
        return done

    def stop(self) -> None:
        with self.lock:
            self.stopped = True
            self.more.notify()
        self.thread.join(timeout=1)

    def work(self) -> None:
        while True:
            with self.lock:
                while not self.queue and not self.stopped:
                    self.more.wait()
                if self.stopped:
                    return
                fi, f = self.queue.pop(0)
            hunks = f.hunks
            try:
                hl = highlight_file(f, self.root)
            except Exception:
                hl = Highlight({}, {})  # plain text, rather than a dead thread
            with self.lock:
                self.done.append((fi, f, hunks, hl))
            self.wake()
