---
name: bubblesub2-headless
description: Run bubblesub2's ex commands and plugins (:time2, :transcribe, :translate, the editor's checks) on .bsub files without its UI. Use when working on subtitles in ~/work/oc (the subs repo's .bsub files) or in ~/work/priv/bubblesub2 and a task needs what the editor does — timing lines with a plugin, transcribing, listing problems, running an ex command — rather than a plain edit to the file.
---

# bubblesub2 headless

The editor runs without a frontend, plugins included. Full docs:
`~/work/priv/bubblesub2/docs/HEADLESS.md`.

## File or headless?

- **Edit the .bsub directly** for text, times, styles, scripts, bulk
  rewrites: a Python pass over the file, reviewed as a git diff. The editor
  reloads files that change on disk.
- **Headless** for what needs the editor: plugin commands on the episode's
  media (`:time2`, `:transcribe`, `:translate`), the editor's
  checks (`--problems`), any ex command run the way the editor runs it.
  Don't reimplement those.

## Run

Always from the bubblesub2 checkout, with its venv:

    cd ~/work/priv/bubblesub2
    uv run python -m bubblesub2.run FILE -c time2 --video          # try, don't save
    uv run python -m bubblesub2.run FILE -c time2 -c w --video     # and save
    uv run python -m bubblesub2.run FILE --problems
    uv run python -m bubblesub2.run --commands QUERY               # what exists, with usage

- `-c` takes a command as typed after `:` and is repeatable. Each waits for
  its background jobs and prints what it flashed. Errors are printed
  messages too ("Unknown command: …"), so read the output; exit code 1 only
  for a missing video, a `--timeout`, or arguments that don't parse.
- **Nothing is saved without `-c w`.** Do a run without `w` first when the
  result is uncertain, and look at what it says.
- Ranges are vim's: `%s/a/b/`, `2,5d`, `3d` (line 3, not three lines),
  `2s/a/b/`, `$d`, `.s/a/b/`.
- Python, for more than a few commands or to inspect lines in between:
  `from bubblesub2.headless import open_session` (see the docs).

## Mind

- **The user may have the file open.** Saving from headless while their
  editor holds unsaved edits makes the two collide. Before `-c w` on a file
  they might be editing, ask.
- **`--video` and heavy compute.** It needs the video's band cache
  (`~/.cache/bubblesub2/*-video-band.npz`); an uncached video is decoded
  whole on this machine, which the heavy-compute rule forbids. Check first:
  `uv run python -c "from bubblesub2.media.video_band import _cache_path; print(_cache_path('VIDEO').exists())"`.
  If it's missing, ask the user. `:time2` without `--video` still runs, but
  doesn't snap to cuts or frames.
- Plugin jobs (`:time2`, `:transcribe`…) run on the desktop's worker
  (`~/.config/bubblesub2/remote.ini`), so they're fine to start; they need
  the desktop reachable.
- It reads `~/.config/bubblesub2/settings.txt` but never writes it (that
  file is the user's; never edit it).
- Commits in the subs repo follow its "Show: …" convention.
