"""A review of some units of code, apart from any way of showing it.

A unit is what a review judges as one: today a commit, whose title is its
key in the review file. The units come as the diff model has them, files
and the commits they belong to; the session places every thread on them,
counts what is open, and is the one place that writes comments, replies,
resolutions and verdicts. The viewer and git review list both read it.

A target is what a new comment is about:

    ("line", fi, hi, li)   one line of a file's diff
    ("file", fi)           a whole file
    ("commit", ci)         a whole unit
"""

from .model import Commit, FileDiff
from .review import Review, key_fields, make_anchor, place

VERDICTS = ("approved", "changes requested")


class Session:
    def __init__(
        self, store: Review, files: list[FileDiff], commits: list[Commit]
    ) -> None:
        self.store = store
        self.files = files
        self.commits = commits
        # Each unit's files, so a verdict needs no walk over all of them.
        self.unit_files: dict[int, list[int]] = {}
        for fi, f in enumerate(files):
            self.unit_files.setdefault(f.commit, []).append(fi)
        # Verdicts as worked out for the store's generation: the tree asks
        # for them on every frame, and a commit's walks its files.
        self.seen_generation = -1
        self.verdicts: dict[int, str] = {}
        self.file_verdicts: dict[int, str] = {}
        self.place()

    # units

    def unit_key(self, ci: int) -> str:
        return self.commits[ci].key

    def unit_of(self, target: tuple) -> int:
        if target[0] == "commit":
            return target[1]
        return self.files[target[1]].commit

    def has_key(self, ci: int) -> bool:
        return ci >= 0 and bool(self.unit_key(ci))

    # placing

    def place(self) -> None:
        """Find every thread's spot, and count them per unit and file."""
        self.placed: dict[str, tuple] = {}
        self.at_line: dict[tuple[int, int, int], list[dict]] = {}
        self.at_file: dict[int, list[dict]] = {}
        self.at_commit: dict[int, list[dict]] = {}
        self.open_threads: dict[int, int] = {}
        # per file: its open threads, and all of them
        self.file_threads: dict[int, tuple[int, int]] = {}
        store = self.store
        for root in store.threads():
            where = place(root, self.files, self.commits, store.branch)
            self.placed[root["id"]] = where
            if where[0] == "line":
                self.at_line.setdefault(where[1:], []).append(root)
            elif where[0] == "file":
                self.at_file.setdefault(where[1], []).append(root)
            elif where[0] in ("commit", "outdated"):
                self.at_commit.setdefault(where[1], []).append(root)
            else:
                continue
            is_open = store.is_open(root["id"])
            if where[0] in ("line", "file"):
                n_open, n_all = self.file_threads.get(where[1], (0, 0))
                self.file_threads[where[1]] = (n_open + is_open, n_all + 1)
            if is_open:
                ci = self.unit_at(where)
                self.open_threads[ci] = self.open_threads.get(ci, 0) + 1
        for roots in self.at_commit.values():
            # the whole unit's threads first, then those that lost a line
            roots.sort(key=lambda r: self.placed[r["id"]][0] == "outdated")

    def unit_at(self, where: tuple) -> int:
        if where[0] in ("line", "file"):
            return self.files[where[1]].commit
        return where[1]

    def threads_of(self, ci: int) -> list[dict]:
        """Every thread on a unit, in the order the review file has them."""
        return [
            root
            for root in self.store.threads()
            if self.placed.get(root["id"], ("elsewhere",))[0] != "elsewhere"
            and self.unit_at(self.placed[root["id"]]) == ci
        ]

    def elsewhere(self) -> int:
        """Open threads on no unit here: another branch, or a title gone."""
        return sum(
            self.store.is_open(rid)
            for rid, where in self.placed.items()
            if where[0] == "elsewhere"
        )

    # writing

    def comment(self, target: tuple, text: str, author: str = "me") -> str:
        ci = self.unit_of(target)
        fields: dict = key_fields(self.unit_key(ci))
        if target[0] == "line":
            _, fi, hi, li = target
            fields |= make_anchor(self.files[fi], hi, li)
        else:
            path = self.files[target[1]].path if target[0] == "file" else None
            fields |= {"path": path, "side": None, "line_text": None}
            fields["line"] = None
        cid = self.store.add(author, text, **fields)
        self.place()
        return cid

    def reply(self, rid: str, text: str, author: str = "me") -> bool:
        """Answer a thread, opening it again if it was resolved. Gives
        whether it was."""
        self.store.add(author, text, reply_to=rid)
        reopened = not self.store.is_open(rid)
        if reopened:
            self.store.update(rid, status="open")
        self.place()
        return reopened

    def toggle_resolve(self, rid: str) -> bool:
        """Resolve a thread, or open it again. Gives whether it is
        resolved now."""
        resolve = self.store.is_open(rid)
        self.store.update(rid, status="resolved" if resolve else "open")
        self.place()
        return resolve

    # verdicts

    def fresh(self) -> None:
        if self.seen_generation != self.store.generation:
            self.forget()
            self.seen_generation = self.store.generation

    def forget(self) -> None:
        """Work the verdicts out again, as after a file finished loading."""
        self.verdicts.clear()
        self.file_verdicts.clear()

    def digests(self, ci: int) -> dict[str, str] | None:
        """The digest of each file of the unit, or None while one is
        still loading."""
        out = {}
        for fi in self.unit_files.get(ci, []):
            f = self.files[fi]
            if f.digest is None:
                return None
            out[f.path] = f.digest
        return out

    def verdict(self, ci: int | None) -> str:
        """The unit's verdict; one approved as a whole holds while every
        file still is."""
        if ci is None:
            return ""
        self.fresh()
        if (verdict := self.verdicts.get(ci)) is None:
            verdict = self.verdicts[ci] = self.work_out_verdict(ci)
        return verdict

    def work_out_verdict(self, ci: int) -> str:
        if not self.has_key(ci):
            return ""
        key = self.unit_key(ci)
        verdict = self.store.verdict(key)
        if verdict == "approved" and self.store.commit_digests.get(key):
            files = self.unit_files.get(ci, [])
            if any(self.file_verdict(fi) != "approved" for fi in files):
                return ""
        return verdict

    def toggle_verdict(
        self, ci: int, verdict: str, from_files: bool = False
    ) -> str:
        """Give a unit a verdict, or take it back if it has it. Gives the
        verdict it has now. from_files marks one its files gave it."""
        assert verdict in VERDICTS
        now = "" if self.verdict(ci) == verdict else verdict
        self.store.approve(
            self.unit_key(ci),
            now == "approved",
            now == "changes requested",
            from_files=from_files and bool(now),
            digests=None if from_files else self.digests(ci),
        )
        return now

    def from_files(self, ci: int) -> bool:
        """Whether the unit's verdict is the one its files gave it."""
        return self.has_key(ci) and self.store.from_files.get(
            self.unit_key(ci), False
        )

    def file_verdict(self, fi: int) -> str:
        self.fresh()
        if (verdict := self.file_verdicts.get(fi)) is None:
            verdict = self.file_verdicts[fi] = self.work_out_file_verdict(fi)
        return verdict

    def work_out_file_verdict(self, fi: int) -> str:
        ci = self.files[fi].commit
        if not self.has_key(ci):
            return ""
        f = self.files[fi]
        key = self.unit_key(ci)
        if (key, f.path) in self.store.file_verdicts:
            return self.store.file_verdict(key, f.path, f.digest)
        if self.store.covered(key, f.path, f.digest):
            return "approved"
        return ""

    def lapsed(self) -> list[int]:
        """The files whose verdict lapsed: their diff changed since, also
        under a commit approved as a whole."""
        out = []
        for fi, f in enumerate(self.files):
            if not self.has_key(f.commit):
                continue
            key = self.unit_key(f.commit)
            if (key, f.path) in self.store.file_verdicts:
                if self.store.lapsed(key, f.path, f.digest):
                    out.append(fi)
            elif (was := self.store.commit_digests.get(key)) and (
                f.digest and was.get(f.path) != f.digest
            ):
                out.append(fi)
        return out

    def toggle_file_verdict(self, fi: int, verdict: str) -> str:
        """As toggle_verdict, for one file of a unit."""
        assert verdict in VERDICTS
        now = "" if self.file_verdict(fi) == verdict else verdict
        self.store.approve(
            self.unit_key(self.files[fi].commit),
            now == "approved",
            now == "changes requested",
            path=self.files[fi].path,
            digest=self.files[fi].digest,
        )
        return now

    def reset(self, ci: int) -> int:
        """Take back the unit's verdict and its files', lapsed ones too.
        Gives how many went."""
        if not self.has_key(ci):
            return 0
        key = self.unit_key(ci)
        n = 0
        if self.store.verdict(key):
            self.store.approve(key, False)
            n += 1
        for fi in self.unit_files.get(ci, []):
            f = self.files[fi]
            if self.store.file_verdicts.get((key, f.path)):
                self.store.approve(key, False, path=f.path)
                n += 1
        return n

    def file_verdicts_of(self, ci: int) -> list[tuple[str, str]]:
        """The files of a unit that have a verdict, with it."""
        return [
            (self.files[fi].path, v)
            for fi in self.unit_files.get(ci, [])
            if (v := self.file_verdict(fi))
        ]

    def summary(self) -> tuple[int, int, int]:
        """Open threads, approved units, and units."""
        keyed = [ci for ci in range(len(self.commits)) if self.has_key(ci)]
        approved = sum(self.verdict(ci) == "approved" for ci in keyed)
        return sum(self.open_threads.values()), approved, len(keyed)
