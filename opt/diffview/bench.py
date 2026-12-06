"""Time the viewer headless on a real range, for finding what is slow.

    python -m diffview.bench [--branch] [--profile] [<range>]

Run inside the repository. It opens the review as git review does (or
git review branch with --branch), without pruning or writing to the
store, and times opening to the first frame, then on the biggest file a
cursor move, a page scroll, a page change and typing in the comment
prompt. --profile prints where the time of each goes.
"""

import cProfile
import pstats
import sys
import time

from .app import App
from .cli import branch_review, open_review
from .gitio import (
    branch_diff_args,
    log_args,
    range_branch,
    review_range,
    run_git,
)
from .highlight import Highlighter


class Term:
    fd = -1

    def size(self) -> tuple[int, int]:
        return 200, 50

    def write(self, text: str) -> None:
        pass

    def pending(self) -> bool:
        return False


def timed(label: str, fn, repeat: int = 1, profile: bool = False) -> None:
    prof = cProfile.Profile() if profile else None
    start = time.perf_counter()
    if prof:
        prof.enable()
    for _ in range(repeat):
        fn()
    if prof:
        prof.disable()
    ms = (time.perf_counter() - start) * 1000 / repeat
    print(f"{label:<28} {ms:9.2f} ms")
    if prof:
        pstats.Stats(prof).sort_stats("cumulative").print_stats(18)


def main(argv: list[str]) -> None:
    profile = "--profile" in argv
    branch = "--branch" in argv
    rest = [a for a in argv if not a.startswith("--")]
    rng = review_range(rest[0] if rest else None)
    app: App | None = None

    def open_app() -> None:
        nonlocal app
        if branch:
            store, unit = branch_review(rng)
            args = branch_diff_args(rng)
            app = App(args, run_git("diff", args), store, "diff", unit=unit)
        else:
            store = open_review(range_branch(rng))
            args = log_args(rng)
            app = App(args, run_git("log", args), store, "log")
        app.term = Term()
        app.draw()

    timed("open to first frame", open_app, profile=profile)
    print(f"  {len(app.files)} files, {len(app.rows)} rows")

    def key(k: str):
        def press() -> None:
            app.handle(k)
            app.draw()

        return press

    big = max(range(len(app.files)), key=lambda fi: app.files[fi].added)
    timed("open the biggest file", lambda: (app.goto_file(big), app.draw()))
    timed("cursor move (j)", key("j"), 50, profile)
    timed("page scroll (C-f)", key("C-f"), 20, profile)
    timed("next page (C-j)", key("C-j"), 20, profile)
    app.goto_file(big)
    app.draw()
    while app.rows[app.cur].kind != "line":
        app.handle("j")
    app.handle("c")
    timed("type a character", key("x"), 50, profile)
    app.handle("esc")
    timed(
        "reload the review",
        lambda: (app.refresh({"review"}), app.draw()),
        3,
        profile,
    )

    # As the viewer runs: big files colored in the back, and the pages
    # next to the open one colored ahead while it waits for a key.
    app.highlighter = Highlighter(app.root, lambda: None)
    app.highlights = {}
    timed("open it, colored in back", lambda: (app.goto_file(big), app.draw()))
    pages = 0

    def next_page() -> None:
        nonlocal pages
        app.poll_highlights()
        time.sleep(0.3)  # the reader looks at the page meanwhile
        app.poll_highlights()
        start = time.perf_counter()
        key("C-j")()
        pages += time.perf_counter() - start

    for _ in range(10):
        next_page()
    print(f"{'next page, colored ahead':<28} {pages * 100:9.2f} ms")
    app.highlighter.stop()


if __name__ == "__main__":
    main(sys.argv[1:])
