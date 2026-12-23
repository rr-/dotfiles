---
name: resident-workers
description: Orchestrate long-running work through one or two resident subagents that are paused and resumed with SendMessage instead of respawned. Use when a task spans several tickets or steps that a subagent should do, when the user asks for resident workers, or before spawning any subagent for multi-step work in any project.
---

# Resident workers

You orchestrate; at most **two** workers exist at once (one is often
enough). A worker is spawned once, does one ticket, reports, and sits
idle. The next ticket goes to the same worker by `SendMessage`, so it
keeps its context and never rediscovers the repository.

## Before delegating

- Plan first: name the critical-path step you do yourself right now and
  delegate only bounded sidecar work that doesn't block it. Never hand off
  the immediate blocker and then sit waiting on it.
- Give parallel workers disjoint write scopes (separate worktrees or
  files).

## Spawning

- Spawn with `subagent_type: "worker"` (~/.claude/agents/worker.md):
  Sonnet, and the Agent tool is disallowed, so it cannot spawn its own.
  Pass a `model` override only when the work needs a stronger model.
- Use the cheapest model that fits: Sonnet for mechanical work
  (refactors, renames, surveys, byte comparisons), a stronger model only
  for design or tricky correctness work.
- Before spawning, `cd` your own shell into the worker's directory: the
  worker inherits your cwd and distrusts a brief that names another one.
- The first brief carries everything once: the working directory as an
  absolute path, the project's rules, the target shape, the checks, the
  report format, and these lines:
  - "You are a resident worker; I will send follow-up tasks with
    SendMessage, so keep what you learn."
  - "Do not spawn subagents; do all the work yourself."
  - "Hard budget: stop and report at ~150k tokens of context, with a
    handoff (done, next, exact files)."
  - "Keep tool output small: pipe through head/tail/grep; never dump
    whole files, logs or diffs."
  - "Do not push, open PRs or merge" (unless the user said otherwise).
- Count running workers before every spawn or resume; never a third.
  Every `SendMessage` to an idle worker resumes it, and a "completed"
  notice can belong to an earlier run, so a worker you messaged counts
  as running until a notice arrives after that message. When unsure,
  stop it with TaskStop rather than guess.

## Running

- Follow-up messages are short: the next ticket, the files, any
  decision. No repeated rules.
- Tell a worker to keep going between steps without asking; it reports
  once at the end or at its budget. Answer its questions in one message
  and let it continue.
- Resume within about an hour: after that the prompt cache is cold and
  the resume pays for the whole context once.
- When a worker nears its budget, have it write a handoff (to the
  tracker or a scratch file), stop it, and start a fresh worker from that
  handoff. Don't resume a worker that already hit its cap: read the
  `subagent_tokens` in its completion notice before any resume (each
  resumed turn rereads that whole context), and past ~120k spawn fresh
  for the next ticket. Auto-compaction runs at ~180k (`autoCompactWindow`
  200k); a worker that reaches it loses its working detail without a
  handoff, so the budget must fire first.
- Workers never spawn subagents. If one does, tell the user.

## Long goals (`/goal`)

Write the condition as an audit, not a vibe, and give it an exit:

> Done when every item of <ticket list / doc> has current evidence (commit,
> green check, merged PR) proving it; a plausible diff or a passing subset
> is not enough. Also done the moment the user says stop or enough.

- Name concrete, checkable items; "work through X" never passes.
- Before claiming done, list each requirement with its evidence; weak or
  missing evidence means keep going.
- Don't call yourself blocked on the first blocker; only when the same
  blocker repeats three turns running.
- Never shrink the goal to what already exists or to what is easy to
  pass.

## Your own side

- Don't wait by reflex: while workers run, do useful non-overlapping
  work, or end the turn; read a worker's result only when the next step
  needs it.

- Verify cheaply: rerun the project's per-commit checks on the tip, read
  stats rather than diffs, and pipe everything through head/tail/grep.
- Speak to the user only with finished work or a bundled real decision;
  no relaying of every worker message.
- Unattended (the user is away): no new workers or extra rounds beyond
  what the user set up; the user doesn't want to come back to a big bill.
