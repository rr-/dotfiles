# Wiring slice 4 (push to idle agents)

Hook entries to add or change once this branch is merged. `TRACK` below is
`/home/dash/dotfiles/opt/track/bin/track`; the existing entries call
`track` from PATH, which works the same.

Run the lifetime test of REDESIGN.md 7.3 first, with only the Claude Stop
entry added in one config dir.

## Claude Code: `~/.claude/settings.json` and `~/.claude-nh/settings.json`

| event | matcher | command | options |
|---|---|---|---|
| SessionStart | (none) | `TRACK inbox --session --event SessionStart 2>/dev/null \|\| true` | `timeout: 10`; new, next to `track --here` |
| UserPromptSubmit | (none) | `track inbox --session 2>/dev/null \|\| true` | unchanged |
| PostToolUse | `.*` (was `Bash\|mcp__.*`) | `/home/dash/dotfiles/opt/track/bin/track-bus-hook` | `timeout: 5`; every call now marks the session active and brings its news |
| Stop | (none) | `TRACK wait` | new: `async: true`, `asyncRewake: true`, `timeout: 86400`; no `2>/dev/null` (its stderr is the wake) and no `\|\| true` (exit 2 is the wake) |
| SessionEnd | (none) | `TRACK inbox --session --event SessionEnd 2>/dev/null \|\| true` | new: `timeout: 5` |

The blocking `track-stop-hook` stays as it is, beside the new Stop entry.

## Codex: `~/.codex/hooks.json` (shared by the accounts' symlinks)

| event | matcher | command | options |
|---|---|---|---|
| SessionStart | (none) | `TRACK inbox --session --event SessionStart 2>/dev/null \|\| true` | `timeout: 10`; new |
| UserPromptSubmit | (none) | `track inbox --session 2>/dev/null \|\| true` | unchanged |
| PostToolUse | `.*` | `/home/dash/dotfiles/opt/track/bin/track-bus-hook` | unchanged |
| Stop | (none) | `TRACK wait --detach 2>/dev/null \|\| true` | new: `timeout: 10`; returns at once, the waiter runs on its own and runs `codex queue` |
| SessionEnd | (none) | `TRACK inbox --session --event SessionEnd 2>/dev/null \|\| true` | new, if Codex has the event; without it the waiter stops when the pid is gone |

Codex needs `TRACK_AGENT=koko` and `CODEX_HOME` in the hooks' environment
(the account launcher sets both); approve the changed hooks once in Codex.

## Unsure, to check when wiring

- Whether Codex adds a PostToolUse hook's `additionalContext` to the turn
  as Claude does; if not, Koko's news waits for her next prompt.
- Codex hooks may run under the shared `codex app-server` daemon, so the
  recorded pid may outlive the session; the waiter then stops on a newer
  waiter, SessionEnd or its timeout instead.

## Falls out (REDESIGN 11.3), outside opt/track

- `~/.claude/skills/arm-review/review-wait.sh` and its seen files.
- `opt/claude-hooks/review_inbox.py`, which reads those seen files.
