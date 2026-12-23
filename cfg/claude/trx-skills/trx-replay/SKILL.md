---
name: trx-replay
description: How to run and debug TRX test-replay recordings. Use only when the user explicitly asks for it by name or hands over a recording to play; never invoke it on your own initiative, including to verify a change.
---

# Skill: trx-replay

How to run and debug TRX test-replay recordings.

Invoke this skill only when the user explicitly asks for it. It is never the way
to verify a change on your own initiative.

---

## Running a recording

Play a supplied recording headlessly:

```
j trx-test --test-replay record-<name>.txt --headless
```

Substitute the actual file the user gave you for `record-<name>.txt`.

`j` is the shell alias for `myjust`, which runs `justfile.user` where it
exists; plain `just` does not have the `trx-test` recipe, so call `myjust` from
the Bash tool. The recipe builds, then copies the executables into `test/`
through `trx-copy-exes`. That write is expected and allowed: running justfile
recipes overrides the `test/` rules of CLAUDE.md.

---

## Rules

- **Recordings are non-interactive.** They replay a fixed sequence of inputs — you
  cannot steer them, pause them, or feed input while they run.
- **Do not edit the recordings.** Treat every `record-*.txt` as read-only.
- **Only play recordings the user supplies.** Don't invent, generate, or record new
  ones unless explicitly asked.
- **Debug with `printf` / log statements.** Since you can't interact with the replay,
  the way to observe behavior is to add temporary logging in the C code, rebuild, and
  read the output. Remove the instrumentation once you're done.

---

## Reference

The retail PC games live as matching decompilations in `../tr01`-`../tr04`
(`../tr04/src` for TR4). They compile to the original machine code almost
completely, so compare against them first when verifying that TRX behavior
matches the OG. `src/tomb4` is a modified decomp; use it only where `../tr04`
has no match yet.
