---
name: arm-review
description: Arm the review loop for the user's local diff viewer (git-diff-view, gdp/gshp), which keeps comments and approvals in track (git review). Use when the user says /arm-review, starts reviewing commits there, or runs a PR drip: keep a background waiter on track's inbox so comments and approvals reach you unprompted, answer in the review, fix small things yourself at once, and turn approvals into PRs that merge in a chain.
---

# Arm review

The user reviews commit ranges in `git-diff-view` (aliases `gdp`, `gshp`).
Since 2026-12-06 git review keeps everything in track: comments,
replies, approvals and review closes. `<repo>/.git/review.jsonl` is no
longer written; never wait on it. The review conversation happens in the
viewer, not in chat: the user reads your answers inline there.

Helpers next to this file (`~/.claude/skills/arm-review/`):

- `review-wait.sh REPO SEEN [PROJECT]` waits for the user's news in track
  for REPO (`track inbox`), prints it as JSON lines, exits.
- Replies: `track_review_reply` (MCP) on the thread's ref; open threads:
  `track_review_threads`.
- `drip-chain.sh WAIT_PR BRANCH[:N]...` lands approved branches in any
  repo; run it from inside the repo, `-` as WAIT_PR for none.

A repo's own checks go in `<repo>/.claude/drip-check.sh WORKTREE` (exit
nonzero to stop the chain); opentouhou has one (prek, the desktop test via
`.claude/bin/desk-test.sh`, the Windows WERROR build). Without it the chain
runs prek when the repo has a prek or pre-commit config, then `just test`
when the justfile has a test recipe. Write a `drip-check.sh` when a repo
needs more, such as extra platforms or CI-only flags.

## Records

`track inbox` lines (`review-wait.sh` prints them):

- `{"type": "review", "ticket", "record": {...}}`: a comment or reply by the
  user; `record` has `id`, `text`, `reply_to`, `branch`, `commit_title`,
  `path`, `line_text`. Answer with `track_review_reply` on `record.id`.
- `{"type": "review_closed", "ticket", "range", "outcome", "said",
  "comments", "changes_asked"}`: the user closed the review of a range.
  `outcome: "land"` with every commit approved is the approval of that
  ticket's branch (track has already set it to landing); `"reply"` means
  comments wait for answers; `changes_asked` lists requested changes.
- Decision answers, replies on items and messages the user landed on items
  come through the same inbox.

Anchors are the commit title, path, side and line text, never hashes: keep a
commit's title when you rewrite it, or its comments lose their commit.

## The loop

1. Arm: start `review-wait.sh <repo> <scratchpad>/review-track.seen` as a
   Bash call with `run_in_background: true`. Never a Monitor (they expire
   and replies get missed), never `&`/`disown` (no wake-up). The first run
   marks everything present as seen, so after arming fresh, read
   `track_review_threads` once for what came before.
2. On its completion notice, read its output file. It holds every new user
   record since the last run.
3. Handle each record (below), then re-arm at once, before anything slow.
   An unarmed waiter is the one failure the user notices: re-arm after
   every wake, after a compaction and after a restart.
   To check it runs, use `pgrep -af review-wait.sh | grep -v pgrep`; a bare
   `pgrep -f review-wait.sh && echo armed` matches its own shell.
4. In chat, one or two lines per wake: what you answered, changed or
   queued. Never paste the reply text.

## Comments

- A question: answer it with facts read from the code (grep the callers,
  check the real values), not from memory. Short, plain prose, no chat
  voice: the reply is review text.
- A requested change: do small fixes yourself right away (minutes, not a
  worker round trip). Fold the change into the commit it belongs to
  (`git commit --fixup=<sha>` then `GIT_SEQUENCE_EDITOR=: git rebase -i
  --autosquash --update-refs <sha>~1`), so the stacked branches follow. For
  a message-only change, reword with an `exec git commit --amend -F` line.
  Check that the commit took (hooks can abort it) and run the per-commit
  checks.
- A request that is its own topic (another game's docs, a tool): its own
  commit and PR, never folded into the commit under review. Bulk mechanics
  may go to a resident worker.
- Reply with `track_review_reply`, saying what changed and where. Mark a thread
  resolved never yourself: the user does.

## Approvals

An approval is the go for that commit's PR and its merge, and nothing else
is. Without one in the file, never open-and-automerge or merge.

- Check that the approval is newer than the commit's last rewrite
  (`git log -1 --format=%cI <branch>` against `created`). If you changed
  the commit after the approval, say so and wait for a new one.
- Approved commits land in stack order. A later approval waits for the
  earlier unapproved ones when they touch the same lines (build lists,
  test lists), since it would not cherry-pick alone.
- Run one `drip-chain.sh` with every approved branch in order, waiting on
  the last open PR. To add branches, stop the queued chain and start one
  with the full list; never stack waiters that poll for each other.
- One chain per repo at a time: they share the repo's drip worktree
  (`~/.cache/drip-chain/<owner>-<repo>`). To queue one behind a
  running chain, wait for that chain's last PR to show as merged
  (`gh pr list --head <branch> --state merged`), then start it.
- The chain force-moves each branch to its main-based commit, which fails
  while a worktree has that branch checked out: detach every worktree
  that holds a branch before it goes into a chain.
- Before a multi-commit branch goes in, rebase it onto origin/main
  (`git rebase --onto origin/main <old base> <tip> --update-refs`): the
  chain cherry-picks its top N commits, which conflict when the stack was
  built on commits that landed in another form.
- A branch the user wants as one PR of several commits (e.g. pr/draw) goes
  in as `BRANCH:N`. Write its title and body first to
  `$PR_TEXT_DIR/pr-<branch, / as ->.title` and `.md` (PR_TEXT_DIR defaults to
  /tmp); the chain opens the PR with them, so it never shows the tip
  commit's text. Bodies: impersonal, what the PR adds, no jargon.
- Never wait with `pgrep -f '<text>'` when the waiting command line holds
  that text itself: it matches its own shell and waits forever. Wait on a
  PR state (`gh pr view N --json state`) or a task notice.
- For each branch the chain cherry-picks the tip alone onto origin/main,
  runs the repo's checks, pushes with lease, opens the PR (`--assignee
  @me`, the commit body with one line per paragraph, no attribution) and
  waits for the merge. With auto-merge allowed on the repo it sets `gh pr
  merge N --rebase --auto`; without, it waits for the PR's CI and
  rebase-merges it itself. Once merged, it rebases every local branch
  stacked on it onto origin/main (`RESTACKED`; `RESTACK-FAILED` when a
  worktree holds one or it conflicts: do it by hand) and deletes the
  local branch. A review range that started at the landed branch is now
  dead: hand those tickets off again with `origin/main..pr/<id>`. On a
  failure it stops and names the branch: fix, then restart from that
  branch. Delete the worktree of a landed branch yourself (or a stack
  branch, such as pr/pc98-pmd, once all its commits are on main).
- Tell the user each PR number in one line as it opens; flag CI failures at
  once.

## Slices

The user reviews in slices of about four commits. When the current slice is
nearly approved, prepare the next: one topic per commit (split commits that
do several things), tests with their code, a two-line intro in each new
module header, predictable branch names (`pr/<tracker-id>`). Give the range
to review (`<previous branch>..<last branch>`) in one line.

## Approved and changes requested

track does the bookkeeping itself: a review closed with every commit of
the range approved sets the ticket to landing, a comment sets it back to
work. A commit stays approved across a rewrite when each file's changed
lines are the same as at approval time. Do not hand-set review on an
approved branch after a fix: let the next review decide. (`approvals.py`
and `changes-requested.py` belong to the old review.jsonl waiter and are
no longer run.)
