"""Drawing the tree, the diff and the status line."""

from .help import HELP
from .model import Commit, FileDiff, relative_date
from .notes import NOTE_PROMPTS
from .rows import Row
from .term import TAB, LineBuf, cwidth, expand
from .theme import (
    PLAIN,
    VERDICT_CHIP,
    VERDICT_HERE,
    VERDICT_MARK,
    VERDICT_TINT,
    Color,
    Style,
    role,
    sgr,
    token_style,
)
from .tree import Node, tree_guides

FINDER_ROWS = 12  # the matches the file finder shows


class Draw:
    # drawing

    def diff_width(self) -> int:
        if self.tree_visible:
            return self.width - self.tree_width() - 1
        return self.width

    def widest_line(self) -> int:
        return max(
            (
                len(line.text.expandtabs(TAB))
                for f in self.files
                for h in f.hunks
                for line in h.lines
            ),
            default=0,
        )

    def draw(self) -> None:
        size = self.term.size()
        if (
            not self.dirty
            and size == (self.width, self.height)
            and self.prompt is not None
            and self.prompt[0] != "file"
        ):
            status = self.draw_status()
            self.term.write(
                f"\x1b[?2026h\x1b[{self.height};1H{status}\x1b[?2026l"
            )
            return
        self.dirty = False
        self.width, self.height = size
        # The tree's width walks the whole tree: once a frame.
        tree_w = self.tree_width() if self.tree_visible else 0
        diff_w = self.width - tree_w - 1 if tree_w else self.width
        self.rewrap(diff_w)
        self.follow()
        out = ["\x1b[?2026h"]
        tree_lines = self.draw_tree(tree_w) if tree_w else []
        diff_lines = self.draw_diff(diff_w)
        sep = sgr(Style(fg=role("text.faint"))) + "│\x1b[0m"
        for y in range(self.body_h):
            out.append(f"\x1b[{y + 1};1H")
            if tree_w:
                out.append(tree_lines[y] + sep)
            out.append(diff_lines[y])
        if self.show_help or self.alert:
            out.append(self.draw_modal())
        if self.prompt is not None and self.prompt[0] == "file":
            out.append(self.draw_finder())
        out.append(f"\x1b[{self.height};1H")
        out.append(self.draw_status())
        out.append("\x1b[?2026l")
        self.term.write("".join(out))

    def draw_tree(self, width: int) -> list[str]:
        rows = self.tree_rows()
        h = self.body_h - 1
        self.tree_cur = self.clamp(self.tree_cur, 0, len(rows) - 1)
        # The tree keeps a third of itself below the open file, so what
        # comes next is in sight.
        above, below = min(2, (h - 1) // 2), min(h // 3, (h - 1) // 2)
        if self.tree_free:
            pass
        elif self.tree_cur < self.tree_top + above:
            self.tree_top = self.tree_cur - above
        elif self.tree_cur >= self.tree_top + h - below:
            self.tree_top = self.tree_cur - h + 1 + below
        self.tree_top = self.clamp(self.tree_top, 0, max(0, len(rows) - h))

        left = self.files_left()
        added = sum(f.added for f in left)
        deleted = sum(f.deleted for f in left)
        title = LineBuf(width)
        noun = "file" if len(self.files) == 1 else "files"
        if len(left) < len(self.files):
            title.add(
                f" {len(left)} of {len(self.files)} {noun} left ",
                Style(bold=True),
            )
        else:
            title.add(f" {len(self.files)} {noun} ", Style(bold=True))
        if not left:
            pass
        elif all(f.whole for f in left):
            title.add(f"{added} lines", Style(fg=role("text.muted")))
        else:
            title.add(f"+{added} ", Style(fg=role("diff.add.accent")))
            title.add(f"-{deleted}", Style(fg=role("diff.del.accent")))
        title.fill(PLAIN)
        lines = [title.render()]

        current = self.current_page()
        # A folded commit stands in for the open file under it.
        folded_here = self.tree.children.get(f"c:{self.page_commit()}")
        if folded_here is not None and folded_here.expanded:
            folded_here = None
        status_colors = {
            "A": "state.success",
            "D": "state.error",
            "M": "accent.info",
            "R": "accent.link",
            "C": "accent.link",
        }
        for i in range(self.tree_top, self.tree_top + h):
            buf = LineBuf(width)
            if i >= len(rows):
                lines.append(buf.render() + " " * width)
                continue
            depth, node = rows[i]
            verdict = self.verdict(node.rank) if node.commit else ""
            if verdict:
                selected = node is folded_here
                lines.append(
                    self.draw_verdict_node(buf, node, depth, selected, verdict)
                )
                continue
            # Files and directories with a verdict get a faint tint of
            # it; the loud rows are the commits'.
            tint = self.verdict(self.commit_of(node))
            mark = ""
            if node.file is not None:
                mark = self.file_verdict(node.file)
            elif node.is_dir and not node.commit:
                mark = self.dir_verdict(node)
            tint = tint or mark
            here = self.node_page(node) == current or node is folded_here
            bg = None
            if tint:
                bg = VERDICT_HERE[tint] if here else VERDICT_TINT[tint]
            elif here:
                bg = role("surface.raised")
            base = Style(bg=bg)
            buf.add(" ", base)
            guide = base._replace(fg=role("text.faint"))
            buf.add(tree_guides(node, depth), guide)
            if node.is_dir:
                arrow = "▾ " if node.expanded else "▸ "
                color = "state.warning" if node.commit else "file.dir"
                style = Style(fg=role(color), bg=bg, bold=True)
                buf.add(arrow, style)
                name = node.name if node.commit else node.name + "/"
                buf.add_clipped(name, style, width - buf.col)
                if mark:
                    self.add_mark(buf, mark, bg)
                if node.commit and node.rank >= 0:
                    self.draw_commit_node(buf, node.rank, bg)
            elif node.message is not None:
                style = Style(fg=role("state.warning"), bg=bg, bold=True)
                buf.add("≡ ", style)
                name_style = Style(bg=bg, bold=self.node_page(node) == current)
                buf.add_clipped(node.name, name_style, width - buf.col)
            else:
                f = self.files[node.file]
                buf.add(
                    f.status + " ",
                    Style(
                        fg=role(status_colors.get(f.status, "text.muted")),
                        bg=bg,
                        bold=True,
                    ),
                )
                counts = self.file_counts(f)
                badge, badge_color = self.file_badge(node.file)
                room = width - buf.col
                name_style = Style(bg=bg, bold=self.node_page(node) == current)
                tail = len(badge) + len(counts)
                if mark:
                    tail += 2
                if len(node.name) + tail + 1 <= room:
                    buf.add(node.name, name_style)
                    if mark:
                        self.add_mark(buf, mark, bg)
                    buf.fill(base, width - tail - 1)
                    if badge:
                        style = Style(fg=role(badge_color), bg=bg, bold=True)
                        buf.add(badge, style)
                    buf.add(counts, Style(fg=role("text.faint"), bg=bg))
                else:
                    buf.add_clipped(node.name, name_style, room)
            buf.fill(base)
            lines.append(buf.render())
        return lines

    def files_left(self, ci: int | None = None) -> list[FileDiff]:
        """The files of commits not approved yet, or of commit ci."""
        if ci is not None:
            if self.approved(ci):
                return []
            return [self.files[fi] for fi in self.commit_files.get(ci, [])]
        return [f for f in self.files if not self.approved(f.commit)]

    def commit_counts(self, ci: int) -> str:
        """How much of a commit is left: its files and lines, until it is
        approved."""
        left = self.files_left(ci)
        if not left:
            return ""
        noun = "file" if len(left) == 1 else "files"
        if all(f.whole for f in left):
            return f" {len(left)} {noun} {sum(f.added for f in left)}"
        added = sum(f.added for f in left)
        deleted = sum(f.deleted for f in left)
        return f" {len(left)} {noun} +{added} -{deleted}"

    def commit_of(self, node: Node) -> int | None:
        """The commit a tree row sits under, if any."""
        while node is not None and not node.commit:
            node = node.parent
        return node.rank if node is not None else None

    def draw_verdict_node(
        self,
        buf: LineBuf,
        node: Node,
        depth: int,
        selected: bool,
        verdict: str,
    ) -> str:
        """A commit's row, loud from edge to edge, once it has a verdict."""
        ci = node.rank
        parts = [
            "▶" if selected else " ",
            tree_guides(node, depth),
            "▾ " if node.expanded else "▸ ",
            node.name,
            " " + VERDICT_MARK[verdict],
        ]
        if n := self.open_threads.get(ci):
            parts.append(f" ●{n}")
        parts += [" ", self.commits[ci].subject]
        style = VERDICT_CHIP[verdict]
        tail = self.commit_counts(ci)
        head = "".join(parts)
        if (
            tail
            and len(head) - len(self.commits[ci].subject) + len(tail) + 1
            <= buf.width
        ):
            buf.add_clipped(head, style, buf.width - len(tail) - 1)
            buf.fill(style, buf.width - len(tail) - 1)
            buf.add(tail, style)
        else:
            buf.add_clipped(head, style, buf.width)
        buf.fill(style)
        return buf.render()

    def file_counts(self, f: FileDiff) -> str:
        """+added -deleted, or a whole file's lines, for the tree."""
        if f.binary:
            return ""
        if f.whole:
            return f" {f.added}" if f.hunks else ""
        return f" +{f.added} -{f.deleted}"

    def add_mark(self, buf: LineBuf, verdict: str, bg: Color) -> None:
        """✓ or ✗ after a file's or a directory's name."""
        color = "state.success" if verdict == "approved" else "state.error"
        buf.add(" " + VERDICT_MARK[verdict], Style(fg=role(color), bg=bg))

    def draw_commit_node(self, buf: LineBuf, ci: int, bg: Color) -> None:
        """A commit's review badge, then as much of its subject as fits."""
        if (badge := self.commit_badge(ci)) and "●" in badge[0]:
            text, color = badge
            text = text.lstrip("✓")
            buf.add(" " + text, Style(fg=role(color), bg=bg, bold=True))
        subject = self.commits[ci].subject
        tail = self.commit_counts(ci) if self.review is not None else ""
        if len(tail) + 1 > buf.width - buf.col:
            tail = ""
        end = buf.width - len(tail) - 1 if tail else buf.width
        if subject and self.review is not None:
            muted = Style(fg=role("text.muted"), bg=bg)
            if end - buf.col > 4:
                buf.add(" ", muted)
                buf.add_clipped(subject, muted, end - buf.col)
        if tail:
            buf.fill(Style(bg=bg), end)
            buf.add(tail, Style(fg=role("text.faint"), bg=bg))

    # the keys, in a box over the diff

    def help_lines(self) -> list[str]:
        if self.alert:
            return self.alert[1]
        return HELP.rstrip("\n").splitlines()

    def help_box(self) -> tuple[int, int, int, int]:
        """Left, top, width and the rows of text inside the box."""
        widest = max(len(line) for line in self.help_lines())
        if self.alert:
            widest = max(widest, len(self.alert[0]) + 4)
        width = min(widest + 6, self.width - 2)
        rows = min(len(self.help_lines()), self.body_h - 2)
        return (
            (self.width - width) // 2,
            (self.body_h - rows - 2) // 2,
            width,
            rows,
        )

    def help_scroll(self, delta: int) -> None:
        rows = self.help_box()[3]
        most = max(0, len(self.help_lines()) - rows)
        self.help_top = self.clamp(self.help_top + delta, 0, most)

    def help_key(self, key: str) -> None:
        rows = self.help_box()[3]
        steps = {
            "j": 1,
            "down": 1,
            "C-n": 1,
            "C-e": 1,
            "k": -1,
            "up": -1,
            "C-p": -1,
            "C-y": -1,
            "C-d": rows // 2,
            "C-u": -(rows // 2),
            "C-f": rows,
            " ": rows,
            "pgdn": rows,
            "C-b": -rows,
            "pgup": -rows,
            "g": -(10**6),
            "G": 10**6,
        }
        if key in steps:
            self.help_scroll(steps[key])
        else:
            self.show_help = False
            self.alert = None

    def draw_modal(self) -> str:
        left, top, width, rows = self.help_box()
        bg = role("surface.raised")
        edge = Style(fg=role("accent.primary"), bg=bg)
        lines = self.help_lines()
        more = len(lines) - rows
        title = " keys "
        if self.alert:
            edge = Style(fg=role("state.error"), bg=bg)
            title = f" {self.alert[0]} "
        foot = " j k scroll · any other key closes "
        if more > 0:
            pct = 100 * self.help_top // more
            foot = f" {pct}%{foot}"
        out = []

        def border(left_ch: str, label: str, right_ch: str) -> str:
            buf = LineBuf(width)
            buf.add(left_ch + "─", edge)
            buf.add_clipped(label, edge._replace(bold=True), width - 4)
            while buf.col < width - 1:
                buf.add("─", edge)
            buf.add(right_ch, edge)
            return buf.render()

        out.append(border("╭", title, "╮"))
        for text in lines[self.help_top : self.help_top + rows]:
            buf = LineBuf(width)
            buf.add("│ ", edge)
            heading = text and not text.startswith(" ")
            style = (
                Style(bg=bg, bold=True, fg=role("state.warning"))
                if heading
                else Style(bg=bg)
            )
            buf.add_clipped(" " + text, style, width - 4)
            buf.fill(Style(bg=bg), width - 2)
            buf.add(" │", edge)
            out.append(buf.render())
        out.append(border("╰", foot, "╯"))
        return "".join(
            f"\x1b[{top + y + 1};{left + 1}H{line}"
            for y, line in enumerate(out)
        )

    # the file finder, above the prompt

    def draw_finder(self) -> str:
        """The best matches, the best at the bottom by the prompt."""
        found = self.finds()
        rows = min(len(found), FINDER_ROWS, self.body_h)
        bg = role("surface.raised")
        top = self.body_h - max(rows, 1)
        out = []
        if not found:
            buf = LineBuf(self.width)
            buf.add(" no file matches", Style(fg=role("text.faint"), bg=bg))
            buf.fill(Style(bg=bg))
            out.append(buf.render())
        shown = found[:rows]
        for i in reversed(range(len(shown))):
            picked = i == self.picked
            style = Style(
                fg=role("accent.primary" if picked else "text.normal"),
                bg=role("surface.overlay") if picked else bg,
                bold=picked,
            )
            buf = LineBuf(self.width)
            buf.add_clipped(
                (" ▸ " if picked else "   ") + self.files[shown[i]].path,
                style,
                self.width - 12,
            )
            buf.fill(style._replace(bold=False), self.width - 10)
            buf.add(f"{len(found):>8}  " if i == 0 else " " * 10, style)
            out.append(buf.render())
        return "".join(
            f"\x1b[{top + y + 1};1H{line}" for y, line in enumerate(out)
        )

    def draw_diff(self, width: int) -> list[str]:
        lines = []
        commit = self.pinned_commit()
        if commit is not None:
            bg = role("surface.raised")
            buf = LineBuf(width)
            self.draw_commit_head(buf, commit, Style(bg=bg), commit.subject)
            buf.fill(Style(bg=bg))
            lines.append(buf.render())
        hi = self.span[1]
        for i in range(self.top, self.top + self.view_h):
            buf = LineBuf(width)
            if i <= hi:
                row = self.rows[i]
                self.draw_row(buf, row, i == self.cur)
                if row.kind == "note" and row.note:
                    self.on_screen.add(row.note)
            buf.fill(PLAIN)
            lines.append(buf.render())
        return lines

    def draw_commit_head(
        self, buf: LineBuf, commit: Commit, base: Style, subject: str = ""
    ) -> None:
        """sha, author and date on one line, the subject after them if any."""
        muted = base._replace(fg=role("text.muted"))
        buf.add("  ", base)
        ci = next((i for i, c in enumerate(self.commits) if c is commit), -1)
        if verdict := self.verdict(ci):
            self.add_verdict(buf, verdict)
            buf.add(" ", base)
        buf.add(
            commit.sha[:7], base._replace(fg=role("state.warning"), bold=True)
        )
        for part, style in (
            (commit.author, base),
            (relative_date(commit.date), muted),
        ):
            if part:
                buf.add(" · ", muted)
                buf.add(part, style)
        if commit.refs:
            buf.add(
                "  (" + commit.refs + ")",
                base._replace(fg=role("accent.link")),
            )
        if subject:
            buf.add(" · ", muted)
            buf.add_clipped(
                subject, base._replace(bold=True), buf.width - buf.col
            )

    def draw_row(self, buf: LineBuf, row: Row, is_cur: bool) -> None:
        f = self.files[row.file] if row.file >= 0 else None
        sign = Style(fg=role("accent.primary"))

        def sign_col(bg: Color = None) -> None:
            buf.add("▌" if is_cur else " ", sign._replace(bg=bg))

        match row.kind:
            case "file":
                bg, fg = role("diff.meta.bg"), role("diff.meta.fg")
                sign_col(bg)
                base = Style(fg=fg, bg=bg, bold=True)
                status = {
                    "A": "added",
                    "D": "deleted",
                    "R": "renamed",
                    "C": "copied",
                }
                buf.add(" ", base)
                buf.add(f.label, base)
                if verdict := self.file_verdict(row.file):
                    buf.add("  ", base)
                    self.add_verdict(buf, verdict)
                if f.path in self.folded:
                    buf.add("  (folded)", base._replace(bold=False))
                buf.add("  ", base)
                if f.status in status:
                    buf.add(status[f.status] + "  ", base._replace(bold=False))
                if f.whole:
                    lines = f"{f.added} line{'' if f.added == 1 else 's'}"
                    buf.add(lines, base._replace(bold=False))
                else:
                    buf.add(
                        f"+{f.added}",
                        base._replace(fg=role("diff.add.accent")),
                    )
                    buf.add(" ", base)
                    buf.add(
                        f"-{f.deleted}",
                        base._replace(fg=role("diff.del.accent")),
                    )
                buf.fill(base)
            case "meta":
                sign_col()
                buf.add(
                    " " * (self.num_width * 2 + 3) + row.text,
                    Style(fg=role("text.muted")),
                )
            case "commit":
                sign_col()
                if row.tone == "head":
                    commit = self.commits[row.hunk]
                    self.draw_commit_head(buf, commit, PLAIN)
                    return
                style = {
                    "subject": Style(bold=True),
                    "dim": Style(fg=role("text.muted")),
                }.get(row.tone, PLAIN)
                buf.add("  " + row.text, style)
            case "hunk":
                bg = role("diff.frag.bg")
                sign_col(bg)
                base = Style(fg=role("diff.frag.fg"), bg=bg)
                buf.add(" " + f.hunks[row.hunk].header, base)
                buf.fill(base)
            case "line":
                self.draw_code(buf, row, is_cur, sign_col)
            case "note":
                self.draw_note(buf, row, is_cur, sign_col)

    def draw_code(
        self, buf: LineBuf, row: Row, is_cur: bool, sign_col
    ) -> None:
        f = self.files[row.file]
        line = f.hunks[row.hunk].lines[row.line]
        bg = {
            "+": role("diff.add.bg"),
            "-": role("diff.del.bg"),
        }.get(line.kind)
        if bg is None and is_cur:
            bg = role("surface.raised")
        sign_col(bg)

        w = self.num_width
        gutter = Style(fg=role("text.faint"), bg=bg)
        if is_cur:
            gutter = Style(fg=role("accent.primary"), bg=bg, bold=True)
        old = "" if line.old is None or f.whole else str(line.old)
        new = "" if line.new is None else str(line.new)
        buf.add(f"{old:>{w}} {new:>{w}} ", gutter)
        marker_color = {"+": "diff.add.accent", "-": "diff.del.accent"}.get(
            line.kind
        )
        marker = line.kind if line.kind in "+-" else " "
        buf.add(
            marker + " ",
            Style(
                fg=role(marker_color) if marker_color else None,
                bg=bg,
                bold=True,
            ),
        )

        base = Style(bg=bg)
        if line.kind == "\\":
            base = base._replace(fg=role("text.faint"))
        chars = [base] * len(line.text)

        hl = self.highlight(row.file)
        pos = 0
        for ttype, value in hl.tokens.get((row.hunk, row.line), []):
            for k in range(pos, min(pos + len(value), len(chars))):
                chars[k] = token_style(ttype, chars[k])
            pos += len(value)
        emph_bg = role(
            "diff.add.emph" if line.kind == "+" else "diff.del.emph"
        )
        for start, end in hl.emph.get((row.hunk, row.line), []):
            for k in range(start, min(end, len(chars))):
                chars[k] = chars[k]._replace(bg=emph_bg)
        if self.search:
            match_style = Style(
                fg=role("text.inverse"), bg=role("state.warning")
            )
            for m in self.search[0].finditer(line.text):
                for k in range(m.start(), m.end()):
                    chars[k] = match_style

        cells = expand(list(zip(line.text, chars)))
        col = 0
        for ch, cw, st in cells:
            if col < self.hscroll:
                if col + cw > self.hscroll:
                    for _ in range(col + cw - self.hscroll):
                        buf.put(" ", 1, st)
                col += cw
                continue
            if not buf.put(ch, cw, st):
                break
            col += cw
        buf.fill(base)

    def draw_prompt_text(
        self, buf: LineBuf, text: str, pos: int, base: Style
    ) -> None:
        """The line with its cursor, scrolled so the cursor shows."""
        room = buf.width - buf.col - 1
        start = 0
        while start < pos and sum(map(cwidth, text[start:pos])) > room - 2:
            start += 1
        if start:
            buf.add("…", base._replace(fg=role("text.faint")))
        buf.add(text[start:pos], base)
        under = text[pos : pos + 1] or " "
        buf.add(under, base._replace(rev=True))
        buf.add(text[pos + 1 :], base)

    def draw_status(self) -> str:
        bg = role("surface.overlay")
        base = Style(fg=role("text.normal"), bg=bg)
        buf = LineBuf(self.width)
        if self.prompt is not None:
            kind, text = self.prompt
            label = {**NOTE_PROMPTS, "file": "file: "}.get(kind, kind)
            buf.add(label, base._replace(bold=kind in NOTE_PROMPTS))
            self.draw_prompt_text(buf, text, self.prompt_pos, base)
            buf.fill(base)
            return buf.render()

        buf.add(" ", base)
        if verdict := self.here_verdict() if self.review else "":
            self.add_verdict(buf, verdict)
            buf.add(" ", base)
        row = self.rows[self.cur]
        lo, hi = self.span
        pct = 100 * (self.cur - lo) // max(1, hi - lo)
        text, style = self.message
        if row.file < 0:
            commit = self.commits[row.hunk]
            where = f"commit {row.hunk + 1}/{len(self.commits)}"
            if not text and row.kind == "commit" and row.tone == "head":
                text = " ".join([commit.sha, commit.author, commit.date])
            text = text or commit.title
        else:
            fi = row.file
            f = self.files[fi]
            hunks = (
                0
                if f.path in self.folded
                else sum(1 for h in f.hunks if h.header)
            )
            hunk_no = (
                row.hunk + 1 if row.kind in ("hunk", "line", "note") else 0
            )
            where = f"hunk {hunk_no}/{hunks}  file {fi + 1}/{len(self.files)}"
            text = text or self.files[fi].label
        if not self.message[0]:
            style = base
        if self.unified != self.base_context:
            where = f"{'full' if self.full else f'U{self.context}'}  {where}"
        if summary := self.review_summary():
            where = f"{summary}  {where}"
        if self.source is not None and self.source.loading:
            where = f"{self.source.progress()}  {where}"
        right = f" {self.count or self.pending}  {where}  {pct}% "
        room = self.width - buf.col - len(right)
        buf.add_clipped(text, style._replace(bg=bg), max(1, room))
        buf.fill(base, self.width - len(right))
        buf.add(right, base)
        buf.fill(base)
        return buf.render()
