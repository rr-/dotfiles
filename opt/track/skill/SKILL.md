---
name: track
description: The user's private progress tracker for big multi-session work (ports, multi-PR modules, agent phase chains) — one sqlite file in ~/.config/track, changed only through the track MCP tools (track_set, track_handoff, track_note, track_add, ...). Use at the start of work in a repo that has a tracked project (the session-start hook prints it; without hooks, run `track --here`), whenever a tracked ticket changes state (agent report, PR opened or merged, decision, blocker), at the end of every step (track_handoff), and before handing a ticket to a subagent. Not for bug fixes, one-offs or small PRs.
---

# Tracking big work with `track`

The user tracks **big** work only: anything that outlives one session or
one PR (a game port, a module over several PRs, an agent chain). Bug
fixes, one-offs, small PRs and CI fixes are not tracked; inside a
tracked ticket they are one line of its note ("#44 fixed the stage test
leak"). Never create a project on your own: suggest it ("this looks like
several PRs, track it?") and let the user decide.

The same skill serves Claude Code, Codex and pi; the tools are the track
MCP server's in all three. What differs is the hooks: Claude Code has
all of them below, Codex all but the Stop hook's checks, and pi none, so
in pi you do their part by hand (said where it matters).

One sqlite file, `~/.config/track/inbox.sqlite`, holds local plans and a
cache of the user's forges (GitLab MRs, GitHub PRs, Linear issues). Every
tool call is recorded as events; there are no commits. The design is in
`~/dotfiles/opt/track/DESIGN.md`.

## What is in it

- **Projects** are plans; a top-level project is a tab in the user's live
  view and has an **owner**, the agent that rows it (`kuu`, `koko`, or
  the user). Only the owner's sessions hear a project's news.
- **Local tickets** nest to any depth: `id` (a short slug), `item` (at
  most 100 characters), `size` (S, S–M, M, M–L, L, L–XL, XL; weights the
  progress bar), a claimed state, notes, and a one-to-three line status.
- **Remote tickets and change requests** are a read-only cache a
  background sync keeps. Reads never fetch.

A folder resolves to an identity (private, nordhealth), then to the
project whose repos hold it, then to the ticket its git branch belongs
to. Tools without `project` use that.

## States

Every item has one state, saying whose move it is, with a reason:

| state | whose move | reasons |
|---|---|---|
| `todo` ⚪ | nobody's yet | |
| `agent` 🔵 | an agent's or a machine's | `work`, `reply` (the user wrote), `land`, `merging` 🔀, `ci` |
| `user` 🔴 | the user's | `ask` ❓, `review` 👁, `reply` ↩, `ci` ✗, `merge` ⇥, `conflict draft manual reviewer task work` ! |
| `other` 🟡 | someone else's | `review author draft maintainers nudge qa work` |
| `hold` ⏸ | parked | any words: why |
| `done` 🟢 | finished | `merged closed` |
| `none` ➖ | not the user's business | `scope linked retired` |

You claim a local ticket's state; track adds what it knows on top, on
read: an open decision makes it `user·ask`, a message waiting on you
`agent·reply`, a linked PR on auto-merge `agent·merging`. When every
linked PR is merged and its branch is in the target, sync stores `done`
by itself. Remote items derive their state from the forge. The user's
count is the items whose own state is `user`. Keep the claim true.

## Tools

```
track_projects                    every project, one bar each
track_list [active]               the ticket tree; active: live leaves + last note line
track_show [id]                   a ticket's row, children and notes; no id: the project's notes
track_next                        the live leaves and the first todos
track_handoff id text next        end of a step; next is required:
                                    review + range or branch  → user·review (agent·land if
                                                                git review already approved it all)
                                    continue                  → agent·work
                                    blocked + reason          → hold
                                    ask + question            → a decision (options, pick, context)
track_set id state [reason]       one of the seven words; hold, none, user, other need a
                                  reason (a listed word, or a line for people)
track_note text [id] [kind]       note | decision | open | status (replaces the status lines);
                                  no id: on the project; kind=handoff is refused
track_add id size item [parent] [links]   a todo ticket; under a leaf makes it a group
track_split id pieces             a leaf into [{id, size, item}]
track_update id changes [links]   item, size, id, parent ("-" top level), extra columns
track_move id [where other] [under]   among siblings (top, bottom, before, after), or under
                                  another ticket or project at any depth ("-" clears);
                                  works on remote keys too
track_bulk [add] [edits]          many tickets in one change ({id: {column: value}}, under=)
track_new name [repos] [under]    a project, only when the user asked; owned by you
track_owner project agent         hand a project and all under it to another agent
track_release [id] [project]      stop holding a ticket (or all) so other sessions hear it
track_retire / track_revive project   hide a finished workstream / bring it back
track_rename_project name new     only when the user asked
track_decision_ask question [options pick ticket context]   returns q12
track_decisions [status]          decisions, one line each
track_decision_answer id answer   the user's answer given in chat
track_decision_reply id text      your message under an open decision
track_decision_withdraw id why    a question that no longer needs the user
track_now [everything project]    what waits on whom, plans and remotes together;
                                  project keeps one project's tab only
track_items [kind state query] / track_item key   the remote cache with states and links
track_sync                        start a background sync; returns at once
track_refresh key                 fetch one item now (10 s), or start tracking one by URL
track_link a b [title] [remove]   link items (key or project/ticket) or attach any URL
track_bury key [reason] / track_unbury key   hide an item until it changes remotely
track_dig                         buried a week, an item sinks out of every view: these; track_unbury digs one up (gone for good at 45 days)
track_review_threads [repo]       the user's git review comments, with replies
track_review_reply ref text       answer a review thread, or a message (ref m12)
track_actions [id]                recommended actions of one item, or of NOW's red rows
track_delete ids / track_delete_project name   the user approves in the client first
```

With the nordhealth rules: `track_work_actions` (what to do next),
`track_tasks`, `track_action_propose`, `track_action_status`,
`track_item_note`, `track_addressing` (you are on it), `track_reviewers`,
`track_merge_check`. Before any nudge: `track_may_nudge` right before
sending, send only after the user's OK, then `track_nudge`.

## When to write

- **Session start in a tracked repo:** the hook prints the tickets and
  what waits on you; without one (pi), run `track --here` and `track now`
  yourself first. `track_show` a ticket before working on it and pick
  up from its last handoff instead of asking the user to re-explain.
- **Work starts:** `track_set id agent`.
- **End of every step:** `track_handoff`, written so a fresh session can
  continue from it alone: what happened, PR number, branch or worktree,
  checks run, the next concrete action. `next=review` with the range or
  the ticket's own branch (never `main`) the moment it is ready for the
  user; once its PR merged and it is done, a handoff only adds the note. Never just say "you can
  review" in chat. In Claude Code a Stop hook blocks the end of a turn
  once when your ticket is `agent`, the turn committed or noted, and no
  handoff followed; elsewhere nothing checks, so hand off unprompted.
- **Long sessions:** before the context gets compacted, write the
  ticket's status (`track_note` kind=status) and what a fresh session
  needs, so nothing lives only in the context. In Claude Code the Stop
  hook asks for it once the context passes 150k tokens.
- **Approved:** `track_set id agent land`, then land it. Merging and done
  follow from the PRs.
- **Blocked or deferred:** `track_handoff next=blocked` or `track_set id
  hold` with the reason.
- **Other notes:** `decision` (what the user decided and why), `open`
  (an unresolved question or assumption a later ticket must remember),
  `note` (anything else), `status` (where it stands, in the user's terms;
  write it whole when it changes).
- **Subagents** do not write to track; summarise their report into your
  handoff.

Notes are bullets, one fact per line: no prose, no pasted logs or diffs,
no restating the ticket. Refer by `#49`, `abc1234`, `src/file.c:35`.

**Planning is free:** add, split, reorder, nest and finish in any order,
as many in progress as the work needs. To tidy history, add group
tickets and move the done ones under them in one `track_bulk`. To move a
ticket to another project, `track_move id under=<project>` or
`under=<project>/<slug>`: its subtree, notes, decisions and links go
along. Link a PR, issue, CI run or doc with `track_link`; the user's `o`
opens it.

## What reaches you

In Claude Code and Codex the hooks bring you what the user did since
you last looked (in pi, check `track now` and `track_decisions` at the
start of a session and between steps): decision
answers and replies, git review comments and verdicts, messages on
items, review results, state changes that hand you work (`agent·land`,
`agent·reply`), and forge facts (merged, pipeline, conflicts). An idle
session is woken for the ones that need an answer. Act on them.

- **A git review comment:** fix it, then `track_review_reply` with the
  commit. Never resolve a thread; the user does.
- **A review closed with comments:** the ticket is `agent·reply`; work
  through them and hand off with `next=review` again.
- **A review approved, nobody working:** the ticket is `agent·land`;
  land it.
- **A message** (`message on X: "..." (answer with track_review_reply
  ref=m12)`): do what it asks or say why not, then answer in the same
  thread. The item stays blue until someone answers.

`track_actions` only lists: `open`, `run` (one forge command, only
through a connector with write access), `dispatch` (a message for the
owner) and `draft` (asking the owner for a reply draft, not to post it).
The user runs them from the live view after a `y`. You never run them,
but you may do the work one names yourself. Nothing in track sends,
merges or comments on a forge for you; outward steps are yours, after
the user's OK.

## Where a question goes

| the thing | its home |
|---|---|
| blocks your next step while the user is at the keyboard | chat |
| outlives the session, needs context, or comes up while they are away | `track_decision_ask` (or `track_handoff next=ask`) |
| about specific lines or a commit | a git review comment |
| "please look at this" | `track_handoff next=review` with the range |

An unanswered chat question at session end, or a "later", becomes a
decision. An answer to a filed decision given in chat is recorded with
`track_decision_answer`. Never ask the same thing in both places.

**Writing a decision:** the user reads it cold, hours later. The question
is one plain sentence, no ids or codes, one choice per decision. The
context opens with the story in prose (what was wrong or asked, what was
looked at, what the proposal changes), then the details, then the
options: short phrases saying what happens, and which you would pick and
why.

## Rules

- Never write the database directly. In Claude Code and Codex a hook
  blocks `sqlite3` writes, Edit, `rm`, `mv` and redirects on
  `inbox.sqlite` and its -wal/-shm files; pi has no such hook, so the
  rule is yours to keep. `sqlite3 -readonly` and `track --plain` are
  fine.
- `TRACK_ADMIN=1` is the user's, for one-off repairs in a session they
  start. Never set it; ask.
- Never add, retire, hand over or delete projects unless the user asked.
  Deletes ask the user to approve the exact list.
- A project's plan prose is the user's to edit (`E` in the live view);
  say what to change.
- The command line reads: `track --here`, `track now`, `track <project>
  --plain`, `track --json`, `track log <project>`, `track show KEY`.
