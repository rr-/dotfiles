# track: what to build next

A design, nothing implemented. It is measured against your 17 use cases
(section 1) and your binding decisions of 6 Dec. Facts were read on
6 Dec 2026 from the working tree of `~/dotfiles/opt/track` (HEAD
545459e3, only `track/bus.py` uncommitted), the live DB read with
`sqlite3 -readonly`, `~/dotfiles/opt/diffview`, the Claude Code and Codex
configs and a Codex rollout file, and the push tests of 6 Dec.
`DESIGN.md` is the older design; the last slice rewrites it.

Every slice ends with **how you'll know**: what changes in a normal day
if it worked. Slice 1a stands alone, so you can live with it for a few
days before deciding on the rest.

Contents: 1 use cases · 2 facts that shape the plan · 3 one store, two
programs · 4 one state per item · 5 tabs and trees · 6 links · 7 the bus ·
8 the review loop · 9 sessions · 10 actions · 11 tool surface and
deletions · 12 slices · 13 risks · 14 open questions.

---

## 1. The use cases, and where each is met

| # | use case | section | slice |
|---|---|---|---|
| 1 | Work grouped by Linear project with due date under ruled headings, one nordhealth tab; private work per plan | 5 | 5 |
| 2 | Workstreams apart, tabs for trx and misc, new tabs at will, a project never in two tabs | 5, 7.2 | 5, 4 |
| 3 | Trees of any depth, foldable | 5.4 | 8 |
| 4 | One state per item, the same colour everywhere; others' MRs never mine | 4 | 3 |
| 5 | Merging and ready-for-review visible at once and distinctly | 4.5 | 3 |
| 6 | The board is never stale after an agent acts | 7.1 | 1a, 1b |
| 7 | The "needs you now" count matches the red dots | 4.4 | 3 |
| 8 | What each LLM is doing; the tmux layout stays | 9 | 4, 9 |
| 9 | Links on every item, `o` opens them anywhere | 6 | 7 |
| 10 | No resync when a sync ran recently | 7.6 | done (6eac6b8a); kept as an invariant |
| 11 | Review in git review: comments go back to the agent, a clean approval lands unless a worker is on it | 8 | 6 |
| 12 | Recommended actions: retry a pipeline, a drafted reply, "implement this" handed to the agent in its window | 10 | 11 |
| 13 | Respond per ticket, plan, design back and forth | 7.3 | 4 |
| 14 | Plain-language agent commands: start th05 in its own tab, retire, pivot | 5.5, 5.6 | 5, 10 |
| 15 | Maximum agent power; only deletes ask | 11 | 2 |
| 16 | A mechanical bus: nothing relies on an LLM remembering or on you relaying; harness-native only, never typed into a chat | 7 | 1a, 4 |
| 17 | Fewer tools; thin usable slices, one at a time | 3, 12 | all |

Use case 13 gets nothing new beyond delivery: decisions (`?`) and
messages on items (`c`, da28c455) already carry the back and forth. What
was missing is that an idle agent heard nothing until you typed; slice 4
fixes that.

---

## 2. Facts that shape the plan

Checked on 6 Dec. Counts drift; the plan does not depend on them.

- **Koko does not use this track.** Codex's `[mcp_servers.track]` (in
  `~/.codex/config.toml`, which `_codex-account` symlinks into each
  account home; `accounts/nh` and `accounts/web` exist today) runs
  `~/work/priv/track/bin/track-mcp`: the old file-based track, which
  writes markdown into `~/work/priv/plans`. Claude Code runs
  `~/dotfiles/opt/track/bin/track-mcp` against the sqlite store. th04's
  rows in sqlite came from the importer (5 Dec 23:40); its last commit
  in the plans repo is 5 Dec 18:01, so nothing is lost yet, but Koko's
  next th04 work goes to the old store.
- **Kuu wrote the old store too.** The plans repo has 12 commits from
  5 Dec 23:33 to 6 Dec 00:22, 10 of them after the 23:40 import, all
  `oth-refactors/scene-driver: note`; a later importer run pulled them
  in. The plans repo also holds `tomb-cleanup`, which the store lacks.
- **Two Claude config dirs.** Kuu runs under `~/.claude` and, for
  nordhealth, `~/.claude-nh`; each has its own `settings.json` with the
  track hooks (including the `track-guard.py` PreToolUse guard: DB
  writes only through track) and its own `.claude.json` with
  `track-mcp`. `~/.claude-wpp` has no track hooks.
- **How Koko runs.** Your decision of 6 Dec: Koko always starts with
  full access (`c-web` launches `--sandbox danger-full-access -a never`;
  today it still says `workspace-write`, which you overrode in each
  session with `/permissions`). Codex has no counterpart of
  `track-guard.py`, so her shell can write the DB directly. Codex keeps a `trusted_hash` per hook in `[hooks.state]`:
  each new or changed hook needs your approval once. Stale entries point
  at an `opentouhou/.codex/hooks.json` that is no longer on disk. No
  `hooks.json` exists in `~/.codex` or either account home.
- **Codex session ids.** A rollout file's first line is `session_meta`
  with `id` (equal to `session_id`) and `cwd`; the binary's hook schema
  has a `session_id` field. Whether every hook event carries it is not
  tested.
- **The DB.** 3 local projects (oth-refactors 115 tickets, th04 68,
  tr05 112); 52 Linear tickets; 78 MRs/PRs (68 nh-gitlab, 9 priv-github,
  1 wpp-github). Local ticket states: 171 done, 108 todo, 7 review,
  3 wip, 2 hold, 4 none.
- **Live Linear tickets** (not completed, cancelled or duplicate): 8.
  6 have no `project` (ENT-4111, ENT-4311, ENT-4391, QA-19617,
  REPORT-1721, REPORT-2573); among them only QA-19617 has a parent
  (ENT-4082, not synced). 6 are yours (`mine`); ENT-4111 (unassigned)
  and VFOUND-286 (someone else's) are not. Linear tickets carry `mine`
  and `assignee`, not `role`. A depth-3 chain exists (ENT-4223 →
  QA-21528 → QA-21536), all completed.
- **Their open MRs.** REPORT-1721: clickhouse!276 (yours), mcp!45 (you
  are assignee), reporting-mcp!71 (no role). REPORT-2573 shares mcp!45.
  QA-19617's two MRs are merged and closed. VFOUND-286 has 20 open or
  draft MRs with no role and provetcloud!21023 where you are reviewer.
- **MRs.** 70 have one link to a ticket, 1 has several (mcp!45), 7 have
  none. 20 live MRs have an empty `role`; the adapters' `mine = … or not
  roles` reads them as yours.
- **Today's ticket rule.** `ball.derive_ticket` gives a remote ticket the
  most pressing ball of its open MRs, and a ticket not yours is yellow
  "with <assignee>". The new rules keep both.
- **git review.** No tracked repo sets `review.store`; opentouhou's
  1,273 records live in `.git/review.jsonl`, and track sees them only
  when the review was started from track (`R`). diffview decides whether
  an approval holds by a per-file hash of the lines a diff adds and
  deletes (`FileDiff.digest`; commit approvals keep them in `diffs`;
  `Session.verdict` and `Review.lapsed` apply them), so an approval
  survives a rebase that leaves the change alone. `git review list
  [<range>]` already prints each commit's approval, read-only. `gdp` is
  only `git diff` with diffview as pager: it has no range.
- **The bus is half-built.** `track/bus.py` has `touched`, `spawn_react`,
  `news` and `react`, but there is no `bin/track-bus-hook`, `cli.py` has
  no `react` command, no settings file wires it, and there are no tests.
  Its `react` starts a forced full sync for an unknown key, though
  `sync.refresh` can fetch an unknown key through `connector_for`'s
  `owns()`. `bus.news` first compares the newest event id with a mark
  file, so a tool call with no news costs one query.
- **The inbox.** `inbox.unseen` prints, per session, your decision
  answers, replies, review records and messages on items since it last
  looked. A session's first look marks everything seen except messages
  still waiting on an agent, which it prints. `inbox.scope` keeps a line
  when it is about the cwd's project, **or the cwd's repository, or a
  message whose repos share a forge remote with it**; `project_here`
  picks the first project on a tie. `oth-refactors` and `th04` both list
  `~/work/priv/opentouhou`, so today Kuu's review records reach Koko and
  the reverse.
- **Push, tested 6 Dec.** A Claude Code hook with `asyncRewake` runs in
  the background; when it exits 2, its stderr wakes the idle model (woke
  in 15 s). `codex queue --thread <uuid> --message <text>` (0.174.0)
  reached an idle Codex TUI in tmux within seconds, without `--resume`,
  run with the session's `CODEX_HOME` and `-c
  cli_auth_credentials_store="file"`. Claude Code channels work but need
  a development flag and a confirm prompt at every launch. Not tested:
  how long an async hook may live; `codex queue` mid-turn.
- **Already shipped:** no sync at startup within 15 min of the last
  (`STARTUP_AGE`, 6eac6b8a); others' linked MRs off your count in NOW
  (cd0c3a75); NOW as a project tree with ruled headings and Linear
  target dates (545459e3); messages to an item's agent (da28c455).
- **Size.** `track/` is about 12,700 lines (8,721 top level, 2,076 TUI,
  1,032 rules, 910 adapters) plus 4,904 lines of tests. `tui/app.py` and
  `tui/render.py` are 1,493 lines together.

---

## 3. One store, two programs

track is the one store and the one bus. Two programs draw on it: the
track TUI and git review (diffview). Forges are connectors. dashgpt is
retired once the actions of slice 11 reach parity with it. The bus is
not a tool: it is track's `events` table plus hooks (section 7).

git review stays its own program (your most used tool; track never draws
a diff) but writes into track wherever a repo is tracked, and is the one
judge of whether a commit is approved (section 8).

Stop building: dashgpt; a second vocabulary for whose move it is (the
"ball"); every guard on what an agent may plan or start (section 11);
fixed tree levels; file handoffs (`koko_*_handoff.md`), `review-wait.sh`
and the old file-based track; anything that starts an agent or types
into a harness.

---

## 4. One state per item

### 4.1 Seven words

Every item has one state. The word says whose move it is.

| state | whose move | dot |
|---|---|---|
| `todo` | nobody yet | ⚪ |
| `hold` | nobody, parked with a reason | ⏸ |
| `agent` | an agent or a machine (CI, a merge in flight) | 🔵 |
| `user` | you | 🔴, or the mark of 4.5 |
| `other` | someone else | 🟡 |
| `done` | nobody, finished | 🟢 |
| `none` | not your business | ❌ local, dim remote |

Beside it: `reason`, one word from a closed list that picks the mark,
the sort order and the action; `who` (`kuu`, `koko`, `@ana`, `ci`);
`why`, one line for people; `since`.

Reasons. `user`: `ask` ❓, `review` 👁 (💋 in `private`), `reply` ↩,
`ci` ✗, `merge` ⇥, and `conflict draft manual reviewer task work` (all
`!`). `agent`: `work`, `reply` (someone wrote, an agent must answer),
`land`, `merging` 🔀, `ci`. `other`: `review author draft maintainers
nudge qa work`. `done`: `merged closed`. `none`: `scope linked retired`.

`wip`, `review`, `landing`, `proposed`, `attention` and "ball" leave the
code, the tools, the TUI and the skill. For one release `track_set`
accepts the old words, maps them and says so.

### 4.2 Derived on read, from one function

`track/state.py` holds `resolve(row, facts) -> State`, `GLYPH`, `rank`
and `rollup`. Every view calls it: each tab, NOW, the tallies, `text.py`,
`show.py`, `track_now`, `track_items`. It replaces `ball.py` and the
read-time plumbing in `tree.py` and `show.py`. Nothing derived is
stored; one function means views cannot disagree. Store it later only if
derivation proves slow.

**Local tickets** store a claim: `items.state` in the seven words plus
two new columns, `reason` and `why` (`since` is the time of the last
claim event). The claim comes from `track_set`, `track_handoff` or a TUI
key. `resolve` then applies, in order: an open decision → `user·ask`; a
thread waiting on an agent → `agent·reply`; all linked PRs merged →
`done·merged`, one merging → `agent·merging`; else the claim.

### 4.3 Remote items

**Your relation.** For an MR, from `remote.role` with precedence author
> assignee > reviewer > mentioned, and **no role means `linked`**: the
adapters' `mine = … or not roles` goes. For a Linear ticket, from
`mine`.

| an MR, relation | resolves to (first match) |
|---|---|
| author, assignee | merged/closed → `done`; a thread waits on an agent → `agent·reply`; agent on it → `agent·work`; threads on you or changes asked → `user·reply`; pipeline failed → `user·ci`; conflicts → `user·conflict`; auto-merge or merge queue → `agent·merging`; pipeline running → `agent·ci`; approved and green → `user·merge`; cannot merge → `other·maintainers`; open nudge → `other·nudge`; open task → `user·task`; draft → `user·draft`; manual job → `user·manual`; reviewers set → `other·review`; else `user·reviewer` (the order `derive_mr` has today, with `agent·reply` added) |
| reviewer | thread on you → `user·reply`; you approved → `other·author`; draft → `other·draft`; else `user·review` |
| mentioned | `user·reply` while a thread waits on you, else `none·linked` |
| linked | `none·linked`: dim, under its ticket, never counted |

**A remote ticket**, first match:

1. done type → `done`;
2. a thread waits on an agent → `agent·reply`;
3. an agent is on it → `agent·work`;
4. an open task → `user·task`; an open question to you → `user·ask`;
   an open nudge → `other·nudge`;
5. **it has an open child ticket, or an open MR whose relation is not
   `linked` → no state of its own.** It is drawn with the roll-up of its
   children (4.4) and is not counted: today's "a ticket takes its MR's
   state", without counting the same work twice. Someone else's MR
   under it does not count, so it cannot hide your ticket;
6. not yours → `other·work`, "with @x" (or "unassigned");
7. unstarted → `todo`;
8. else `user·work`: yours, started, and none of your MRs is open on it.

The plugin hook `rules.adjust` stays, called from `resolve` only
(nordhealth's QA rule gives `other·qa`).

On today's data: REPORT-1721 and REPORT-2573 take the roll-up of
clickhouse!276 and mcp!45 (reporting-mcp!71, with no role, does not
count); QA-19617 is `user·work` and counted, since its MRs are closed;
VFOUND-286 rolls up from provetcloud!21023, where you are reviewer (👁);
ENT-4111 is 🟡 "unassigned".

### 4.4 What "needs you now" counts

**The count is the number of items whose own state is `user`.** Each is
counted once, wherever it sits. A parent with no state of its own (a
project, a local group, a remote ticket under rule 5) is drawn with its
children's roll-up and never counted: a hollow ⭕ when something below is
`user`, else the most pressing live child's dot, dim (`user` > `agent` >
`other` > `todo` > `hold`; ties to the older `since`). Folded, it shows
the number of counted items below (`▸ th03 refactors ⭕ 2`). A parent
with its own `user` state (a question on a ticket) shows a solid 🔴 and
is counted, and so are its red children.

So every tally is checkable by eye: count the solid red dots and the 👁
marks, and you get the tab's number. NOW lists exactly the counted items.
A project's percent is done leaves over leaves not `none`.

### 4.5 Ready for review and merging

| situation | state | mark | shown |
|---|---|---|---|
| ready for your review | `user·review` | 👁 (💋 in `private`) | bold row; first band in NOW; tab tally `👁2`; the track window rings the bell once (tmux flags it; one config line turns it off) |
| merging | `agent·merging` | 🔀 | second band in NOW; tally `🔀1`; the forge cell says what it waits for ("auto-merge · pipeline running") |

Tab tally format: `🔴3 👁2 🔀1`. 🔴 counts `user` items other than
review, 👁 counts reviews; together they are 4.4's count. 🔀 is not
yours to act on and is not in it. The two marks mean nothing else: plain
agent work is a bare 🔵; "approved, merge it yourself" stays ⇥.

When they appear:

- **Ready for review**: inside the `track_handoff(next="review")` call.
  The TUI watches the DB file and redraws at once.
- **Merging**: the agent runs `gh pr merge --auto` or `glab mr merge
  --when-pipeline-succeeds`; the PostToolUse hook starts `track react`
  for that PR, which refetches it; the adapters already read auto-merge
  and the merge queue into `merge_queued`. A second or two.
- **Merged**: nobody is at a keyboard, so `react` keeps watching the PRs
  it fetched while they are merging or their pipeline runs: one refetch
  per PR every 20 s, for at most 30 min, then the next sync takes over.
  One watcher per PR, by a lock file per key.

---

## 5. Tabs and trees

### 5.1 Tabs

A **tab is a top-level project**. A project has one parent, so it is
never in two tabs. There is no separate view object; "its own dashboard"
means "top level".

```
 NOW 🔴3 👁2 │ oth-refactors kuu 👁2 │ th04 koko 🔵1 │ trx │ misc │ nordhealth 🔴3 │ wpp
```

- Local plans are tabs: `oth-refactors`, `th04`, `tr05` (until put
  under `trx`).
- Each identity has a catch-all tab (`misc` for private, `nordhealth`,
  `wpp`) for remote items no project claims.
- Config adds tabs and routes loose items: `[project.trx]` with
  `identity`, `match` (connector, repo glob) and `under`. `tr05` goes
  under `trx`; the TRX repos' PRs match into it.
- Agents add them: `track_new(name, under=None)` makes a tab unless
  `under` names a project. Project rows already have an `items.parent`
  column; nesting projects needs no migration.
- A project has an **owner**, an agent name or empty for you; children
  inherit it. `track_new` sets it to the calling agent (`TRACK_AGENT`);
  slice 5 sets the existing ones once: `oth-refactors` → kuu, `th04` →
  koko, `tr05` → kuu. It labels the tab, scopes delivery (7.2), names
  the dispatch target (10) and breaks ties in `here.resolve`. Never a
  lock. New column `items.owner`.
- **Owners change hands, never mix.** You swap who rows a workstream
  for a week ("week 3: koko takes tr05, week 4: back to kuu"):
  `track_owner(project, agent)` or a TUI key sets the owner of the
  project and everything under it at once, records an `owner` event,
  and from then on only the new owner's sessions hear its news. There is
  never a shared owner; the previous owner's live session gets one
  ride-along line saying the project left it.
- `Tab`, `S-Tab` and digits switch. This replaces the identity filter
  and the project list view.
- Each tab header: owner, progress, and (from slice 9) what its agent is
  doing. Kuu's refactors and Koko's port are separate tabs, though both
  list `~/work/priv/opentouhou`: the repository is not a unit of
  anything on screen or on the bus.
- **A tab holds everything in it**: todo, live and done. It is built
  from all of the tab's items, not from `tree.groups`, which keeps only
  live ones for NOW; only the heading and due-date code is shared. The
  fold defaults (5.3) keep the screen to what is live.
- **NOW** is the first tab and the only one that cuts across: the
  counted items of 4.4, each with its path (`nordhealth › big project ›
  ENT-4391 › repo!12`), the review and merging bands first. `Enter`
  jumps to the item in its tab.

### 5.2 The nordhealth tab

One tab; one ruled heading per Linear project with its target date
(`—— [CVS] Legal compliance · due 31 mar (115d) ————`, red when overdue),
in order of due date. A ticket with no Linear project goes under a
heading for its Linear team, read from its key with no request (`—— ENT
· no project ————`). MRs with no ticket go under "No ticket". Today's 6
live project-less tickets land under ENT, QA and REPORT headings.

Private work is grouped per plan: each local project is its tab, its
groups are headings or foldable rows.

### 5.3 Folding

The existing keys (`za zo zc zR zM zr zm`, `h l`, `Enter`) work at every
depth. Fold state is kept per item in the TUI's state file. Defaults: a
node with something live below is open; a node with only `done`, `none`
or `todo` below is folded; finished children of an open node collapse
into one line (`… 97 done`).

### 5.4 Any depth (slice 8)

One function, `tree.parent_of(item)`, computed on read like state. The
first rule that names a parent present in the DB wins:

1. **You placed it**: `track_move(id, under=…)` records a `place` event;
   it holds until moved again or cleared (`under="-"`).
2. **A local ticket**: its parent in the plan. The two-level limit goes
   (`Plan.validate`'s depth check, `Plan.flatten`); adding under a leaf
   makes it a group.
3. **A remote ticket**: its `remote.parent` if synced; else its Linear
   project's heading; else its team heading. A link to a local ticket
   does not move it.
4. **An MR**: its linked ticket. With several (mcp!45 today): a link you
   made by hand; else a local ticket; else the deeper of an ancestor and
   descendant; else the lowest id, so it never flips. The other tickets
   still count it for rule 5 of 4.3.
5. **No ticket**: the first project whose `match` fits, else the
   identity's catch-all under "No ticket".

**Tidying what is done.** Two everyday uses of the same rules:

- `b` buries any finished row, local tickets included (today only
  remote items): the row and its finished children leave every view
  until `track --buried` or `U`; nothing is deleted.
- "regroup old done tickets into a nice hierarchy" (to Kuu): she reads
  the done tickets, creates group tickets with `track_add`, and moves
  the done ones under them with `track_move(id, under=…)`, all in one
  `track_bulk`. Groups whose children are all done fold to one dim
  line, so a 100-ticket history becomes a handful of headings.

No cycles (placing under a descendant is refused, the walk gives up after
32 steps). A missing parent is skipped: the item climbs to the next
ancestor that exists. A done parent stays visible, dim, while it has a
live descendant. Links to tickets that are not an item's parent show in
the `O` picker (section 6), not as extra rows.

### 5.5 Your sentences as calls

"start th05 port and create a plan for it in its own dashboard" (to
Koko):

```
track_new(name="th05", repos=["~/work/priv/opentouhou"])   # top level: a tab; owner koko
track_add(project="th05", tickets=[
    {"id": "survey", "item": "Map th05.exe against th04's shape"},
    {"id": "stages", "item": "Stages"},
    {"id": "stage-1", "item": "Stage 1 start to boss", "under": "stages"}])
track_set("survey", "agent", project="th05")
```

Until slice 8, `under` in `track_add` names a group and the plan's two
levels hold.

"pivot koko-chan from th04 to th05": `track_handoff` on the live ticket
worth keeping, `track_retire("th04", reason=…)`, `track_new("th05")`.
"put tr06 under trx": `track_new("tr06", under="trx")`.
"koko takes tr05 this week": `track_owner("tr05", "koko")`.

### 5.6 Retiring (slice 10)

Retiring marks the project `none·retired`: its tab, its items in NOW and
its sessions' scope go; nothing is deleted. Writes to a retired project
are accepted like any other; the tool's answer says it is retired.
`track_revive` brings it back as it was. Open MRs under it re-parent by
rule 5. A Linear project is buried, as today, not retired.

---

## 6. Links, and `o` from anywhere (slice 7)

`links.of(item)` gives an ordered list; nothing is stored twice:

1. the item's own URL (the Linear issue, the MR);
2. its children with a URL (the MRs under a ticket);
3. tickets it links to elsewhere in the tree;
4. attached URLs. This is a schema change: `links.via` today is `key`,
   `branch`, `remote` or `slug`; it gains `url`, and the table gains a
   `title` column (a GitHub issue, a CI run, a doc).

How a local ticket finds its PRs: by branch (`track_handoff` stores the
branch; `react` matches it against open PRs' source branches), at
creation (`gh pr create` in a session is seen by the PostToolUse hook
and linked to the session's ticket), and by key or slug in the branch
or title, as `remote.relink` does today.

Keys, on any row of any tab: `o` opens the most relevant link (its own
URL; else the most pressing live child with one; else the first
attached; else the newest finished child). `O` opens a picker of all of
them; a digit or `Enter` opens one. The detail panel shows the same list
above the notes. Agents add links with `track_link(a, b, title="")`,
where `b` is a key or any URL, and `track_add`/`track_update` take
`links: [...]`.

---

## 7. The bus

The bus is track's `events` table, the hooks both harnesses run, and one
waiter per idle session that a hook starts. No daemon, no broker. Nothing
is ever typed into a chat: no `tmux send-keys`, no simulated input.
Delivery is a hook's added context, Claude Code's `asyncRewake`, or
`codex queue`.

Each agent's name comes from its MCP server and hook environment:
`TRACK_AGENT=kuu` in both Claude config dirs, `TRACK_AGENT=koko` in
Codex's. `events.actor` becomes that name instead of `agent`.

### 7.1 Agent → track

One hook script, `bin/track-bus-hook` (stdlib only), on PostToolUse in
`~/.claude/settings.json`, `~/.claude-nh/settings.json` and Codex.
`bus.touched` reads the call; a forge-writing call (`gh pr
close|merge|create|…`, `glab mr …`, `git push`, a forge MCP tool) starts
a detached `track react --key … --branch …` and returns at once.
`react` takes its own lock, refetches each key with `sync.refresh`
(which handles unknown keys through `connector_for`), and only when no
connector owns a key falls back to `sync.kick(force=False)`. Codex
payloads get a small adapter in `bus.touched`, tested with recorded
payloads from both harnesses.

`gh pr close 12` → refetch → the TUI redraws: about a second. This
works for a PR Koko touches even before she switches stores, since a PR
is a forge fact in the sqlite store.

**Koko's mode.** Koko runs with full access, as you decided:
`_codex-account` (so `c-web`, `c-nh` and `c-api`) launches with
`--sandbox danger-full-access -a never`. `react` and the waiter then have
the network and the DB without anything else. Full access makes the DB
guard required, so Koko gets the same guard as Kuu: `track-guard.py` as a Codex PreToolUse
hook, with a small payload adapter (Codex's shell tool, and
`apply_patch` on the DB files). Both ship in slice 1a, before her hooks
do anything else.

**Where Codex reads hooks.** Slice 1a starts by finding out, with a
hook that writes a marker file: `$CODEX_HOME/hooks.json` per account
(then `hooks.json` joins `_codex-account`'s list of shared symlinks, so
accounts created later get it too), or inline in the shared
`config.toml`. You approve each hook once in Codex, and again after each
change; the stale `[hooks.state]` entries go.

### 7.2 Which session is told what

**Scope comes from the session's row, never from the repository.** A
session is scoped to:

1. the project of `sessions.item`, which `here.resolve` finds by
   worktree and branch (a ticket's branch);
2. else the projects whose owner is the session's agent and that list
   the session's repo;
3. else, by repository, only when exactly one project lists it.

In opentouhou, Kuu's session is scoped to `oth-refactors` and Koko's to
`th04` (later `th05`), so neither hears the other's reviews or messages.
`review_closed` and messages on an item go to sessions scoped to that
item's project, and a `review_closed` with a working session on the item
goes to that session first. `inbox.scope`'s repository and forge-remote
matches go; `project_here` stays only for `track --here`.

**What a session is told.** `inbox.unseen` stays the one function and
the seen file the one record of what was delivered; `bus.news` calls it,
and its separate mark file goes. Its cheap gate stays: the newest event
id is kept with the session's seen state, and a hook whose id has not
moved stops after one query. The inbox gains:

- forge facts on items in scope: merged, pipeline failed, conflicts,
  approved (from the `observe` events sync and `react` write);
- `review_closed` with its bundle of comments (section 8);
- state moves that hand the agent work: `agent·land`, `agent·reply`.

**Which news wakes an idle agent.** Lines are of two kinds:

| wakes (waiter delivers at once) | rides along (delivered at the next turn) |
|---|---|
| your decision answers and replies; your messages on an item; `review_closed`; an item turning `agent·land` or `agent·reply`; merged | pipeline failed or passed, approvals, conflicts, other forge facts |

**First look.** Today's first look already prints messages still
waiting on an agent and marks the rest seen. The same rule extends to
the new lines: items in scope that are `agent·land` or `agent·reply`
print on the first look too. So a dispatch or a review result sent while
the owner had no session reaches her next one.

### 7.3 How it reaches a session

| the session is | Kuu (Claude Code) | Koko (Codex) |
|---|---|---|
| mid-turn | PostToolUse hook adds it as context | the same hook |
| idle | the Stop hook's waiter exits 2; `asyncRewake` wakes Kuu with the news | the Stop hook's waiter runs `codex queue` into her thread |
| your next prompt | UserPromptSubmit hook adds what is unread (`track inbox --session`) | the same |
| starting | SessionStart hook prints the first look (7.2) | the same |

**The waiter.** `track wait --session <id>`, started by the Stop hook
every time a turn ends. The harness runs the hook; no model starts or
re-arms anything.

- It polls cheaply (the newest event id, then `inbox.unseen` for wake
  lines) and exits 0 when the session becomes active again
  (`sessions.last_active` moves, written by UserPromptSubmit and
  PostToolUse), when the session ends, or when the session's pid is
  gone (a killed terminal sends no SessionEnd).
- One per session: it holds a per-session lock; a newer waiter replaces
  an older one. Before it delivers, it takes the session's delivery
  lock, which UserPromptSubmit also takes, and checks `last_active`
  again; so a wake never lands on a turn that has started.
- Kuu: a Stop hook entry in both Claude config dirs with `"async":
  true, "asyncRewake": true` and `"timeout": 86400`, whose command is
  `track wait`. On news it writes the lines to stderr and exits 2. An
  agent idle for more than 24 h is deaf until its next turn; that gap is
  accepted.
- Koko: Codex's Stop hook starts the same command detached. On news it
  runs `CODEX_HOME=<the session's> codex -c
  cli_auth_credentials_store="file" queue --thread <uuid> --message
  "<the news lines>"` and exits. `CODEX_HOME` comes from the hook's
  environment. The thread UUID comes from the hook payload's
  `session_id`; if a payload lacks it, track looks for the rollout under
  that `CODEX_HOME` whose `session_meta.cwd` and start time match the
  session, and if two match it records no thread and says so in the
  strip (section 9) instead of guessing.
- The existing blocking Stop hook (`stophook.py`: hand off before you
  stop when you committed or noted on an `agent·work` item) stays; it
  only asks the agent. If it blocks, the turn goes on and the waiter
  started alongside sees `last_active` move and exits 0.

**Slice 4 opens with the lifetime test**, before anything else is built:
Kuu idle for more than an hour with the waiter armed, then a message;
then the same across `/clear`, a compaction and `/exit` (the hook must
not block the exit, show as a stuck task, or outlive the session). If an
async hook cannot live that long, the base for Kuu becomes a channel
(track's MCP server pushing `notifications/claude/channel`, with its
launch flag and confirm prompt), not a waiter the model re-arms. If it
can, channels stay an optional upgrade.

Between agents there is no direct channel: Kuu writes a handoff or a
message on a ticket, and Koko gets it by the table above. That replaces
`koko_<topic>_handoff.md`.

### 7.4 Koko's switch to this store (slice 1b)

Rerun the importer once, point Codex's `mcp_servers.track` at
`~/dotfiles/opt/track/bin/track-mcp` with `TRACK_AGENT=koko`, keep
`~/work/priv/plans` read-only, and retire `~/work/priv/track`,
`.claude/bin/trk.py` and the importer; it never runs after the switch.
Long-running Kuu sessions that still hold the old tools are restarted at
the same moment. When is your call (section 14).

### 7.5 What stays out

No daemon. No polling of forges except `react`'s bounded merge watch.
No delivery by repository. No `tmux send-keys`.

### 7.6 Invariants

- No new sync trigger bypasses `STARTUP_AGE`/`MIN_AGE`: `react` refetches
  single keys and never forces a full sync; the session hooks never
  sync.
- `react` and the merge watch hold locks of their own and never wait on
  the sync lock.
- A hook never blocks or fails a tool call: 200 ms DB timeout, stdlib
  only, errors swallowed and logged to `sync.log`.

---

## 8. The review loop (slice 6)

**track as the store everywhere it is tracked.** track sets
`review.store` in every repo its projects list, after importing that
repo's `.git/review.jsonl` once (opentouhou: 1,273 records), so `git
review` and `gdp` from a shell write into track like `R` does.

**Open and close.** diffview's store protocol (`lines`, `append`,
`version`, `drop`) gains `open` and `close`, called by a `git review`
session at start and on exit with its range; `JsonlBackend` ignores
them. `gdp` has no range, so it records comments but never opens or
closes an item. track records `review_opened {pid, range}` and
`review_closed {range, comments, changes_asked, verdicts}` on the item
the branch belongs to; `close` carries diffview's verdict per commit.
Comments and verdicts are recorded as you make them but move nothing
until close. While open, the row shows "👁 open". If diffview dies
without `close`, the next `react` or sync finds the dead pid and writes
the close from `git review list --json`.

**Covered** means every commit of `base..branch` is approved by
diffview's own rule (`Session.verdict`: a commit approval whose `diffs`
hashes match the files' current `FileDiff.digest`, or every file
approved at its current hash). track never judges it. Outside a running
review it asks `git review list --json <range>`: the existing `list`
command, which already prints each commit's approval, given a JSON
output. So track and git review cannot disagree.

**Being worked on**: the item is `agent·work` or `agent·reply`, or a
session scoped to it (or a ticket under it) is working.

**On close:**

- any comment or reply of yours, or a change asked, since
  `review_opened` → `agent·reply` ("3 comments"), and the comments reach
  the item's agent as one bundle (section 7);
- no comments, covered, not being worked on → `agent·land`, and the
  agent is woken to land it;
- no comments, covered, being worked on → state unchanged; the approvals
  are recorded and the working agent is told "5 commits approved; not
  landing while you work";
- otherwise unchanged; the event lists what is approved and what is not.

When that work ends with `track_handoff(next="review")`, track asks
`git review list --json` on the branch: covered → straight to
`agent·land` ("approved earlier, nothing new"); otherwise `user·review`
saying what is new ("3 of 5 commits approved; 2 new or changed").

This replaces `reviews.settle`, which ran only for reviews started from
track and landed without asking whether anyone was still working.

---

## 9. Sessions: what each LLM is doing (slices 4 and 9)

The tmux layout stays: windows `koko` (Codex), `kuu` (Claude), `track`.
track learns it from the hooks, which run inside each agent's process,
and never starts, arranges or types into a window.

```sql
CREATE TABLE sessions (
    id          TEXT PRIMARY KEY,           -- Claude session id, Codex thread UUID
    harness     TEXT NOT NULL,              -- claude | codex
    agent       TEXT NOT NULL,              -- kuu | koko
    codex_home  TEXT NOT NULL DEFAULT '',   -- for codex queue
    thread      TEXT NOT NULL DEFAULT '',   -- Codex thread UUID, '' when unknown
    pid INTEGER, cwd TEXT, branch TEXT,
    item        INTEGER REFERENCES items(id),  -- what here.resolve found, or NULL
    pane        TEXT NOT NULL DEFAULT '',   -- $TMUX_PANE; display and jump only
    status      TEXT NOT NULL,              -- working | idle | ended
    doing       TEXT NOT NULL DEFAULT '',   -- last prompt or tool, one line
    started     TEXT NOT NULL,
    last_active TEXT NOT NULL,              -- last prompt or tool call
    last_event  INTEGER NOT NULL DEFAULT 0  -- newest event id it has looked at
);
```

Slice 4 creates the table with what delivery needs. Slice 9 adds the
view: PostToolUse also sets `doing`, at most every 30 s; NOW ends with a
strip, one line per agent: window, `working`/`idle`/`gone`, minutes since
`last_active`, what it is doing, its scope, and a count of its
subagents. `⚠` marks a session `working` with no tool call for 30 min,
one with no scope, and a Codex session with no thread (it cannot be
woken). `g` on a strip line runs `tmux select-window` to take you there.
The tab header and the ticket row show the same agent (`🔵 koko`).

---

## 10. Recommended actions (slice 11)

An action is a verb the state implies, looked up in one table in
`state.py`. NOW shows the top verb at the end of each row; `a` runs it
after a `y`; `A` lists the others. An agent reads the same list with
`track_actions`, so "action what can be actioned" works.

| state·reason | action | executor |
|---|---|---|
| `user·review` | open git review on the stored range | open |
| `user·ask` | answer it | open |
| `user·ci` | retry the pipeline, or hand the job log to the agent | run / dispatch |
| `user·merge` | merge | run |
| `user·conflict` | hand the rebase to the agent | dispatch |
| `user·reply` | draft a reply to the thread | draft |
| `user·reviewer` | pick a reviewer (`suggest_reviewers`) | run |
| a `todo` ticket, owner idle | implement it | dispatch |

- **open**: git review, the decision panel, or the browser.
- **run**: one forge command through the connector (`access = write`).
  This reverses `DESIGN.md` §6 "no remote editing UI", for these verbs
  only, each behind `y`.
- **dispatch**: a message on the item to the project's owner; the item
  becomes `agent·reply` and delivery is section 7.3, so an idle owner is
  woken. With no session, the TUI says "koko: no session" and her next
  session's first look prints it.
- **draft**: a dispatch asking the owner for a reply; the answer comes
  back as a message, opens in your editor, and is posted on `y`
  (`access = comment`).

nordhealth's action engine (`proposed → confirmed → done`, review-app
gates, nudges, "green the pipeline before chasing reviews") stays as
`DESIGN.md` §9 decided; it feeds this list through
`rules.actions(row, state)`. dashgpt and Codex's `mcp_servers.dashgpt`
go after a week of parity.

---

## 11. Tool surface and deletions

### 11.1 MCP changes

- `track_set(id, state, reason="")` takes the seven words; `hold`,
  `none`, `user` and `other` need a reason. Local items only.
- `track_handoff`: `review` → `user·review` (range or branch required),
  `continue` → `agent·work`, `blocked` → `hold`, `ask` → `user·ask`.
- `track_add(tickets=[{id, size, item, under?, links?}], project)`: a
  list, always `todo`.
- `track_move(id, where=None, other=None, under=None)`: the existing
  sibling reorder (`where=top|bottom|before|after`) keeps working;
  `under` adds placing under another ticket or project (5.4).
- `track_new(name, repos, under=None)` (slice 5), `track_link` (7),
  `track_retire`, `track_revive` (10), `track_actions` (11).
- Gone: `track_next` (its useful part moves into `track_list(open=True)`),
  `track_attention` (now `track_set user reason=task`), `track_replan`.
- Only `track_delete` and `track_delete_project` ask for your approval.
- TUI keys: `M-t M-w M-d M-h M-n M-u` set `todo agent done hold none
  user`; `p` goes; `a` becomes "act"; `o`/`O` on every row.

### 11.2 Deleted in slice 2 (your decision: maximum agent power)

- Proposals and promotion: `Status.PROPOSED`, `changes.promote`,
  `proposals_only`, `add()`'s proposal branch, "only a proposal's size
  grows", key `p`, the `mcp.py` instructions and docstrings about them.
- `model.WIP_LIMIT` and every use (`changes`, `mcp`, `text`,
  `Plan.wip`).
- Start order: `Plan.next_todo`, the order checks in `changes`, the
  "work at hand" check in `split`, "review and landing follow started
  work".
- `model.DISCOVERY_SHARE`, `FOUND`, `Plan.discovery`.
- `model.SPLIT_SLACK`, the split budget, "size only shrinks".
- `track_replan`, `changes.replan*`, `store.flag_review`/`clear_review`,
  the `items.review` flag, key `a` (replan reviewed), "⚠ replanned
  unattended", and what exists only for them: the `TRACK_UNATTENDED`
  rule in `track-guard.py` and its handling in `mcp.py`.
- `track_bulk`'s approval step (`approve_then` around it).
- The tests that pin these rules, and the matching lines in
  `skill/SKILL.md`. `mcp.py`'s instructions shrink to a few lines.

Untouched: `ActionStatus "proposed"` in `rules/nordhealth_mcp.py` (the
action engine's own word), the rest of `track-guard.py` (DB writes only
through track; `TRACK_ADMIN`), and the blocking Stop hook, which keeps
the board honest rather than limiting work.

### 11.3 Falls out later

- Slice 3: `ball.py` whole, `model.Status`/`EMOJI`/`ATTENTION`/`ACTIVE`,
  `changes.set_attention`, `BALL_MOVES` (the Stop hook switches to the
  claim events), `show.ball_of`, `track_items(colour=…)`,
  `rules/nordhealth.py`'s match on the `why` text; `test_ball.py`
  becomes `test_state.py`.
- Slice 4: `bus.mark_file` (its newest-event gate moves to
  `sessions.last_event`), `inbox.scope`'s repository matches,
  `review-wait.sh` and its seen files.
- Slice 1b: `~/work/priv/track`, `~/work/priv/plans` (read-only),
  `.claude/bin/trk.py`, `importer.py`, `files.py`.
- Slice 5: the identity filter and the project list view.
- Slice 8: `tree.groups`' fixed passes and `Node.depth` 0/1, the plan
  depth rule, `remote.project_of`'s `@connector` pseudo-project.
- Slice 12: `DESIGN.md` rewritten whole.

---

## 12. Slices

Each slice ships alone and is useful alone. Sizes are rough estimates of
lines added, without tests. **How you'll know** says what changes in a
normal day if it worked; if it doesn't show, stop and rethink before the
next slice.

**First milestone (slices 1a to 7): 14 of the 17 use cases (UC14 in
part); UC3, UC8 and UC12 come after.**

**1a. Fresh after any agent acts** (UC6, UC10). Stands alone: nothing
else in this plan is needed for it, and nothing in it has to be undone
if you stop here. First the Codex groundwork (find where hooks are read;
full-access launch in `_codex-account`) and `track-guard.py` as
Koko's PreToolUse hook. Then `track react` in `cli.py`,
`bin/track-bus-hook`, PostToolUse in both Claude config dirs and in
Codex, `TRACK_AGENT` per harness; unknown keys refetched, never a forced
sync; tests with recorded payloads. ~300 lines.
*How you'll know:* when Kuu or Koko closes, merges or opens a PR, the
row in the TUI changes before you switch windows, and you stop typing
"update track" or "it's merged". Each refetch leaves a `react:` line in
`~/.config/track/sync.log`, so after a few days `grep -c react:` against
your count of those prompts tells you whether it paid off.

**1b. Koko on this store** (UC6). Section 7.4: config and an importer
rerun, no new code. Your timing.
*How you'll know:* when Koko finishes a th04 ticket, the th04 rows in
track move; you never open `~/work/priv/plans` again.

**2. No guards** (UC15). Section 11.2. Deletion only: roughly 800 lines
of code and tests out.
*How you'll know:* no agent reports a refusal for a WIP limit, an order
rule, a proposal or a split budget; plans grow in one `track_add`
without a back and forth with you.

**3. One state** (UC4, UC5, UC7). `state.py` derived on read with the
rules of 4.3; local claims migrated to the seven words (`ALTER TABLE
items ADD reason, why`; wip → `agent·work`, review → `user·review`,
landing → `agent·land`, proposed → `todo`, attention → `user·task`; the
importer maps the same way while it lives); `linked` default; one glyph
table; the count rule and ⭕; the 👁 and 🔀 bands, tallies and bell; the
merge watch in `react`. ~700 lines, ~450 removed with `ball.py`.
*How you'll know:* the number on NOW equals the solid red dots and 👁
marks you can count; the same ticket has the same dot in NOW and in its
project; teammates' MRs stop showing red; the bell tells you a review
is ready without looking; a PR set to auto-merge turns 🔀, then 🟢,
without you asking.

**4. Push to idle agents** (UC16, UC13, UC2 on the bus). First the
lifetime test of 7.3, which picks waiter or channel for Kuu. Then the
`sessions` table, per-session scope (7.2), wake and ride-along lines,
`track wait`, the asyncRewake Stop hook in both Claude dirs, the Codex
Stop hook with `codex queue`, the inbox as the one delivery path with
its gate kept and its first look extended. ~500 lines.
*How you'll know:* you answer a decision or leave a message in the TUI
and the idle agent starts on it without you going to its window; Koko
never mentions Kuu's reviews and the reverse; "merged" stops being
something you type.

**5. Tabs** (UC1, UC2, UC14 start). Top-level projects and identity
catch-alls as tabs with all their items, `[project.*]` config with
`match`/`under`, `items.owner` (existing projects set once), the
nordhealth tab with Linear and team headings, `track_new(under=)`,
`track_add` with a list. Tree depth stays as today. ~750 lines, mostly
`tui/app.py` and `render.py`.
*How you'll know:* you look at one tab per workstream instead of
filtering; the nordhealth tab reads like your sketch, ordered by due
date; "start th05 in its own dashboard" gives Koko a tab with no help
from you.

**6. The review loop** (UC11). `review.store` in tracked repos with the
jsonl import; `open`/`close` in diffview and `list --json`; the close
rules of section 8; the bundle to the agent rides on slice 4. ~450 lines
(~120 in diffview).
*How you'll know:* you close `git review` with comments and the agent
starts on them unprompted; you approve everything and the PR lands
without "merge pls"; an early approval while the worker is busy stays
an approval and nothing lands under it.

**7. Links and `o`** (UC9). Section 6. ~300 lines.
*How you'll know:* `o` on any row, local ticket or group included,
opens the PR or issue you wanted; you stop asking agents for PR links.

**After it:**

**8. Any depth** (UC3). `parent_of`, the recursive tree, folds at any
depth, the plan depth rule gone. ~400.
*How you'll know:* a QA child ticket with its own MRs sits under its
parent; agents nest plans without flattening them.

**9. Sessions view** (UC8). The strip, `doing`, `⚠`, `g`. ~250.
*How you'll know:* you stop asking "why is it still running" or "what
is Koko doing"; the strip tells you.

**10. Retire, revive** (UC14 rest). ~150.
*How you'll know:* "retire th04" makes its tab go away and nothing is
lost; `track_revive` brings it back.

**11. Actions** (UC12): open and run first, then dispatch and draft;
dashgpt retired after a week of parity. ~600.
*How you'll know:* red rows carry a verb and `a` does it; you stop
pasting CI logs and review threads into chat; you don't open dashgpt
for a week.

**12. Docs**: `skill/SKILL.md` and `DESIGN.md` rewritten whole for what
shipped.

In all, about 4,400 lines added and 1,250 removed, plus tests. The
milestone alone is about 3,000 added.

Why this order: 1a fixes the complaint you make most ("update track")
for both agents, alone and cheaply, so you can judge the approach in
daily use before the rest. Slice 2 is pure deletion. Slice 3 defines the
count every later view uses, and has to get nordhealth's tickets right
the first time. Slice 4 comes before tabs because it removes the
relaying you do by hand every day, and slice 6 needs it. Tabs (5) ship
over today's tree because any depth (8) changes little in today's live
data: the deep nordhealth chain is all completed, and local plans are
two levels deep.

---

## 13. Risks

- **Stale old tools.** Until 1b, Koko writes the old store; a Kuu
  session that predates the switch may too (it did on 5 Dec).
- **Koko at full access.** Her shell can reach anything you can; the
  PreToolUse guard covers the DB, as it does for Kuu, and nothing more.
- **Derived state can be slow.** `resolve` runs per row per redraw.
  About 430 items is small; if a tab redraw passes 50 ms, cache per DB
  version before considering stored state.
- **The waiter is a process per idle session.** One per session by
  lock; it exits on activity, on session end and when the agent's pid
  is gone.
- **Scope can be empty.** A session that resolves to no item, owns no
  project in its repo and sits in a shared repo hears nothing; the
  strip marks it `⚠`.
- **Run and draft act outward.** Behind `y` and behind `access` in the
  connector config.
- **Visible changes.** Linked MRs leave NOW, half-done groups turn ⚪,
  nordhealth tickets with your open MRs stop showing their own red. All
  honest.

---

## 14. Open questions

Settled on 6 Dec: Koko switched to this store (slice 1b, done; th04 was
already in sync and `tomb-cleanup` is empty); `tr05` is Kuu's, with
owners swappable week to week (5.1); wpp is wired like nordhealth;
teammate MRs in git review wait.

1. **Async hook lifetime** decides waiter or channel for Kuu; the test
   running since 10:38 on 6 Dec answers it.
2. **`codex queue` mid-turn** is untested (expected: delivered after the
   turn). If it interrupts, Koko's waiter waits until her session is
   idle.
3. **Does PostToolUse added context reach Codex mid-turn?** If not, Koko
   gets news from her waiter and at her next prompt, which is still
   mechanical.
