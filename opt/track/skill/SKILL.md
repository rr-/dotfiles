---
name: track
description: The user's private progress tracker for big multi-session work (ports, multi-PR modules, agent phase chains) — one sqlite file in ~/.config/track, changed only through the track MCP tools (track_set, track_handoff, track_note, track_add, ...). Use at the start of work in a repo that has a tracked project (the SessionStart hook prints it), whenever a tracked ticket changes state (agent report, PR opened or merged, decision, blocker), at the end of every step (track_handoff), and before handing a ticket to a subagent. Not for bug fixes, one-offs or small PRs.
---

# Tracking big work with `track`

The user tracks **big** pieces of work only: anything that outlives one
session or one PR (a game port, a module spread over several PRs, an agent
chain, a feature with a header round). Bug fixes, one-offs, small PRs,
questions and CI fixes are **not** tracked; when one happens inside a tracked
ticket, it is one line in that ticket's note ("#44 fixed the stage test
leak"). Never create a project on your own, and never grow the plan beyond
what the rules below allow: suggest it ("this looks like several PRs, track
it?") and let the user decide.

Everything is private and local: one sqlite file,
`~/.config/track/inbox.sqlite`. There are no commits: every tool call is
recorded as events (status changes, notes, handoffs, decisions and their
talk), so the history is complete without git. The first run each day
snapshots the file to `~/.config/track/backups/` (14 days kept).

## Layout

`track` lives in `~/dotfiles/opt/track`: `bin/track` is the user's live
view (terse text when piped), `bin/track-mcp` the MCP server you change
things through. `~/.config/track/config.toml` names the identities
(private, nordhealth, wpp) and their folders; a folder resolves to an
identity, then to the project whose repos hold it, then to the ticket its
git branch belongs to.

A project holds one ticket table, its prose (why, decisions, process,
"Now"), notes per ticket and on the project, its repository paths, and
its decisions. The ticket table is the only source of status. Its columns:

| column | meaning |
|---|---|
| `id` | short slug, lowercase-dashes; the ticket's name everywhere |
| `parent` | the group it belongs to; empty for a top-level ticket |
| `item` | what it is, for humans; at most 100 characters, details go in a note |
| `size` | S, S–M, M, M–L, L, L–XL, XL — weights the progress bar |
| `status` | whose move, one of seven words: `todo` ⚪ nobody's yet · `agent` 🔵 an agent's or a machine's · `user` 🔴 the user's (👁 a review) · `other` 🟡 someone else's · `hold` ⏸ parked · `done` 🟢 · `none` ➖ not yours or out of scope; with a reason (`agent·work`, `agent·land`, `user·review`, `user·task`, ...) and a line saying why |
| `origin` | how a ticket came in; set once, never changed |

Extra columns (e.g. `decomp`) are allowed and kept. Plans nest to any
depth: adding under a leaf makes it a group. A group's status comes from its leaves, and its item
says what done means. Siblings keep their place in the table; `track_move`
reorders them and a new ticket goes after its last sibling. The bar is
completed leaf weight: done counts 1, every other word but none counts 0, weighted by
size; none is left out.

Every view draws the same dot for an item, resolved on read from its
claim, decisions, messages and linked PRs: 🔴 the user's (❓ a question,
↩ a reply, ✗ CI, ⇥ merge it, ! anything else), 👁 ready for their
review, 🔵 an agent's, 🔀 merging, 🟡 someone else's, ⭕ a parent with
something of the user's below. The count is the user's own items: the
red dots and 👁 marks. Keep the claim true.

NOW ends with a strip of the agents' sessions: each one's tmux window,
working, idle or gone, minutes since its last prompt or tool call, the
projects it hears about and what it is doing. The hooks fill it (your
last prompt or tool call, at most every 30 s); nothing to report by hand.

## Rules

- **Freedom:** add, split, reorder and finish work in any order, with as
  many leaves in progress as the work needs. `track_next` lists what is
  started and the first todos. A blocked todo is set to hold with its
  reason.
- **Deletion:** never add or delete projects, and delete only when the user
  asked; `track_delete` and `track_delete_project` ask them to approve.
- **Handoff:** every step ends with `track_handoff`, which writes the note
  *and* says whose move it is, in one call. Never just say "you can review"
  in chat: the ticket would stay agent·work. A Stop hook blocks the end of a turn
  once when the session's ticket is `agent` and the turn committed on its
  branch or wrote a note without a handoff after it.

## Tools

All take an optional `project`; without it they use the project the
session's folder resolves to.

```
track_projects                  every project, one bar each
track_list [active]             the ticket tree (🗒 = has notes); active: only live leaves (user, agent, other) + last note line
track_show [id]                 a ticket's row, children and notes — read it before working on a ticket;
                                no id: the project's own notes
track_next                      the live leaves and the first todos
track_handoff id text next      end of a step; next is required:
                                  review   + range or branch: ready for the user's review (user·review)
                                  continue                    you or the next session carry on (agent·work)
                                  blocked  + reason           held with the reason (status hold)
                                  ask      + question         opens a decision for the user on the ticket
                                    (options, pick, context as track_decision_ask)
track_set id state [reason]     todo agent user other hold done none; hold, none, user and other need a reason (a word like land, task, or a line); `user` + a line flags a check only the user can make
track_note text [id] [kind]     kind: note, decision, open, status; no id: a note on the project
                                (handoffs go through track_handoff; kind=handoff is refused)
track_add id size item [parent] [links] a todo ticket after its last sibling
track_split id pieces           a leaf into [{id, size, item}]
track_update id changes         {item, size, id, parent ("-" top level), extra column}
track_move id where [other]     top, bottom, before other, after other — among siblings
track_move id under=X           under another ticket or project, any depth; "-" clears;
                                works on remote items too (ENT-4391 under QA-1)
track_bulk edits add=[...]      add tickets, then {id: {column: value}} (under= moves),
                                all in one change: regroup old done tickets by adding
                                group tickets and moving the done ones under them
track_new name [repos] [under]  a project — only when the user asked; top level
                                it is a tab, owned by you (TRACK_AGENT)
track_owner project agent       hand a tab and all under it to another agent
track_retire project            when the user says so ("retire th04"): its tab, its items
                                in NOW and its sessions' news go; nothing is deleted, no
                                approval needed; writes still work and say it is retired
track_revive project            bring a retired project back exactly as it was
track_decision_ask question ... a choice for the user; returns an id like q12
track_decisions [status]        open decisions, one line each
track_decision_answer id answer the user's answer given in chat
track_decision_reply id text    your message under an open decision
track_decision_withdraw id why  a question that no longer needs the user
track_review_threads [repo]     the user's git review comments on commits, with replies
track_review_reply ref text     answer one (e.g. "fixed in abc123"); never resolve it, the user does
```

Remote tickets and change requests (GitLab MRs, GitHub PRs, Linear issues)
are a cache a background sync keeps; reads never fetch:

```
track_now                       what waits on whom, plans and remotes together
track_items [kind] / track_item key   the cache, with each item's state
track_sync                      start a sync, returns at once
track_refresh key               fetch one item now (10 s at most), or start tracking one by URL
track_link a b [title] [remove] link an item (key or project/ticket) with another
                                or any URL (PR, issue, CI run, doc); the user's o opens it
track_bury key [reason] / track_unbury key   hide an item until it changes remotely
track_actions [id]              what can be actioned: one item's recommended actions,
                                or every red or todo row's in NOW
```

`track_actions` only lists. Each action names its executor: `open` (git
review, the decision panel, the browser), `run` (one forge command such as
merge or retry, only through a connector with write access), `dispatch` (a
message for the project's owner) or `draft` (a dispatch asking the owner
for a reply draft). The user runs one from the live view (`a`, `A`, then
`y`); you never run them, but you may do the work an action names yourself
("hand the rebase to the agent": rebase it). A message one lands on your
item arrives like any other (below).

With the nordhealth rules: `track_work_actions` is what to do next,
`track_tasks` the tasks flagged with `track_action_propose`;
`track_reviewers` whom to ask; before any nudge, `track_may_nudge` right
before sending, send only after the user's OK, then `track_nudge`. Nothing
here sends, merges or comments on a forge.

Everything the user wrote since the session last looked (decision
answers, replies, review comments and verdicts) arrives through the
`track inbox --session` hook as prompt context; act on it.

A line `message on opentouhou-cases#2: "..." (answer with
track_review_reply ref=m12)` is a message the user landed on that item
for whichever agent works in its repository: you. The item stays blue
(an agent's move) until you answer: do what it asks, or say why not,
then `track_review_reply(ref="m12", text=...)` in the same thread. The
next session in that repository gets it again until someone answers.

These two ask the user to approve the exact change list (MCP elicitation)
before they change anything; a decline, or a client that cannot ask, changes
nothing:

```
track_delete ids                tickets with their notes, a group with all its leaves — only when the user asked
track_delete_project name       a whole project with its notes — only when the user asked
```

`track` on the command line only reads: `track --here` (what the
SessionStart hook prints), `track now` (the user's red items),
`track <project> --plain`, `track --json`, `track log <project>`. The
live view (`track` in a terminal) is the user's: `e`/`E` edit notes and
the plan in their editor, `d` then `y` deletes a
ticket (or, on the project list, a whole project), Tab and 0-3 filter by identity.

Direct writes to `~/.config/track/inbox.sqlite` (and its -wal and -shm
files) are blocked by a hook: no `sqlite3` writes, no Edit, `rm`, `mv` or
redirects there. Reading with `sqlite3 -readonly` is fine. Prose in a
project's plan (decisions, "Now", process) is the user's to edit from the
live view (`E`); when it must change, tell the user what to change.
Admin work the hook blocks (a repair, say) runs
only in a session the user started with `TRACK_ADMIN=1`; never set it
yourself, ask.

## When to write

- **Session start in a tracked repo:** the hook prints the tickets an agent holds.
  Before working on one, `track_show` it and pick up from its last handoff
  instead of asking the user to re-explain.
- **At the end of every step of a tracked ticket**, `track_handoff`:
  what happened and what is next — agent report summary, PR number,
  branch/worktree, checks run, the next concrete action — written so a
  fresh session (or a fork) can continue from it alone, and `next` saying
  whose move it is. `next=review` with the range or branch the moment it
  is ready for the user's review.
- **Other notes**, one `track_note` each:
  - `decision`: what the user decided and why, in one or two lines.
  - `open`: an unresolved question, an unverified assumption, a deferred
    quirk, something a later ticket must remember.
  - `note`: anything else worth keeping.
  Notes about the project as a whole go to `track_note` without an id.
- **State:** `track_set id agent` when work on it starts (headers drafted,
  agent sent); `user·review` through `track_handoff next=review`; back to
  `agent` when the review asks for changes; `agent land` once approved
  (merging and merged follow from its PRs); `done` when its last PR is
  merged; `hold` with the reason when it is blocked or the user defers it.
- **Subagents:** a brief may point the agent at `track_show <id>` output.
  The agent does not write to track; you summarise its report into a
  `track_handoff`.

Notes are for the two of you: bullets, no prose, no pasted logs or diffs,
no restating the ticket. Link by reference (`#49`, `abc1234`,
`src/th07/player/chain.c:35`). One line per fact.

## Where a question goes

| the thing | its home |
|---|---|
| blocks your next step while the user is at the keyboard | chat |
| outlives the session, needs context, or comes up while they are away | `track_decision_ask` (or `track_handoff next=ask`) |
| about specific lines or a specific commit | a git review comment |
| "please look at this" (not a question) | `track_handoff next=review` with the range |

When a chat question goes unanswered at session end, or the user says
"later", file it as a decision. When the user answers a filed decision in
chat, record it with `track_decision_answer` (`by: chat`). Never ask the
same thing in both places.

## Writing a decision for the user

The user reads a decision cold, often hours later. Write it as a person
explaining a choice to a colleague, not as notes.

- The question is one plain sentence a person would say out loud, with
  no ids, no abbreviations like q1/q2, no type names unless the choice
  is about that name. Ask one thing; several unrelated choices are
  several decisions.
- The context starts with the story in prose: what was wrong or what
  the user asked for, what was looked at, what the proposal changes and
  what it gets rid of. Only then the details (a short header block, a
  list), and last the options with what each one means in practice and
  which one I'd pick and why.
- Options are short phrases a person can pick without decoding: say
  what happens ("keep it inside the title screen"), not codes ("q2
  page").
- Never lead with the question and leave the reasons in scraps after
  it; never paste a survey's shorthand.
