# trx-replay

A skill summarizing how to play and debug TRX test-replay recordings.

## What it does

Reminds Claude of the ground rules for working with TRX replay recordings:

- Run headlessly with `j trx-test --test-replay record-<name>.txt --headless`.
- Recordings are non-interactive — fixed input sequences, no steering.
- Recordings are read-only; never edit them.
- Only play recordings the user supplies.
- Debug via temporary `printf` / log statements, since you can't interact live.
- Compare against the matching retail decompilations in `../tr01`-`../tr04` when
  checking OG parity; `src/tomb4` only where `../tr04` has no match yet.
