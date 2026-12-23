# track

One board for all of the user's work: local plans that agents row, and
the tickets and merge requests of the forges the user works on. It keeps
one sqlite file, derives whose move each item is from what it knows, and
tells the agents what concerns them without anyone relaying it.

Two programs draw on the store: the track live view (with its MCP server
for agents) and git review (`bin/util/git-review`, `opt/diffview`). The
forges are connectors. The bus between agents and track is the store's
`events` table plus the harnesses' hooks; there is no daemon.

---

## 1. Purpose and use cases

track is for work that outlives one session or one pull request: a game
port, a module spread over several PRs, an agent chain, a feature with a
round of headers. Bug fixes, one-offs and small PRs are not tracked; at
most they are a line in a tracked ticket's note.

What it has to do, and where each is met:

| use case | section |
|---|---|
| Work grouped by Linear project with its due date, one tab per identity's catch-all; private work per plan | 9 |
| Workstreams apart: a tab per top-level project, new tabs at will, a project never in two tabs | 6, 9 |
| Trees of any depth, foldable | 6, 9 |
| One state per item, the same dot everywhere; others' MRs never counted as the user's | 5 |
| Ready for review and merging visible at once and distinctly | 5.6 |
| The "needs you now" count matches the red dots | 5.5 |
| The board is never stale after an agent acts | 12.1 |
| What each agent session is doing, without changing the tmux layout | 9.3 |
| Links on every item; `o` opens them anywhere | 8 |
| No resync when a sync ran recently | 7.2 |
| Review in git review: comments go back to the agent, a clean approval lands unless a worker is on it | 10 |
| Recommended actions: retry a pipeline, merge, hand a rebase to the agent | 13 |
| Plain-language commands to agents: start a project in its own tab, retire it, hand it over | 6, 14 |
| Agents have full power over plans; only deletes ask | 14 |
| A mechanical bus: nothing relies on an LLM remembering or on the user relaying | 12 |

The two agents are named by `TRACK_AGENT`: `kuu` (Claude Code, under
`~/.claude` and `~/.claude-nh`) and `koko` (Codex). Without the variable
a session takes its harness's default name (`sessions.AGENTS`).

---

## 2. Store and events

One sqlite file, `~/.config/track/inbox.sqlite`, in WAL mode. Writes go
in short transactions; `Store.atomic()` groups several into one, and
every MCP tool call is one transaction. Readers never wait on the
writer.

| table | holds |
|---|---|
| `items` | projects, local tickets, remote tickets, change requests; one row each, with what is derived from it |
| `events` | append-only: everything that happened to an item |
| `links` | item to item, branch or URL, and how the link was found |
| `threads`, `messages` | decisions (q12), git review's code threads, messages on items, with their talk |
| `sync_state` | each connector's cursor, last success and last error |
| `sessions` | one row per agent session (section 12.3) |
| `meta` | schema version, the rules the derived columns follow, and small facts such as when the last sync finished |

**One module holds the SQL.** `store.py` is the only module that
speaks SQL (`tests/test_layering.py` checks): the store keeps the
project and plan calls, and one store per table the rest
(`store.items`, `store.events`, `store.links`, `store.threads`,
`store.sessions`, `store.sync`, `store.reviewers`). Other modules ask
them questions by name.

**Events replace history.** The old store was a git repository of
markdown plans that took hundreds of commits a day, each one an event
dressed up as a document version. Now every change is an event row:
`status`, `handoff`, `note`, `add`, `edit`, `move`, `place`, `link`,
`ask`, `reply`, `message`, `bury`, `retire`, `observe` (a sync seeing a
remote change), `review_*`, `action`, and one `change` event per tool
call saying what it did. `track log PROJECT` prints them. A ticket's notes are its note
and handoff events, newest first.

**Derived state is stored by the write that changes it.** The live view
looks every second and on every key, agents' hooks write between looks,
and with a few thousand items working everything out on read stopped
fitting. Each `items` row carries what follows from the data:

| columns | hold |
|---|---|
| `st_word`, `st_reason`, `st_why`, `st_since`, `st_own` | its state (section 5); a group's is its roll-up |
| `st_shown`, `st_where` | a remote item's line in NOW: shown itself, and how it is named |
| `up_item`, `up_heading` | its parent (section 6.2): an item, or a heading |
| `tab`, `routed` | the tab it is in; the project a remote item routes into |
| `up_linked`, `linked` | it is linked to its parent; the items linked to it (section 8) |
| `buried` | a bury hides it: 1, or 2 once the bury has sunk (section 7.2) |

Per-connection TEMP triggers on `items`, `events`, `links`, `threads`
and `messages` note what each write touched: items and the kind of
write each took, a changed row's old parent, their projects, the refs
links name, and whether a project's name, nesting or retiring changed.
`sessions` and claims have no triggers: an agent's heartbeat derives
nothing. Before `atomic()` commits, `derive.follow` works out again
only what those can change, and reads only what that depends on:

- states: each touched item and every item linked to it before or
  after the write (a ticket's state follows its change requests', a
  change request's `where` its tickets'), from their own rows, events
  and threads and their linked items' rows. The links come from the
  `links` rows that touch those items, their refs resolved through
  indexes as a whole-graph read would, `unlinked` and `manual` included;
- a plan: the touched tickets, then each ticket above one up to the
  project's own state, rolled up from the stored states of the tickets
  beside them;
- places, after a write that can move items (an item row, a link, a
  placing): the touched items, their linked items, what names one as
  its parent (its row's parent, a synced ticket's parent key, a placing
  under it), then every item below any of those as stored and every
  change request linked to one; every other item's place is read as
  stored. A project renamed, nested, retired or revived works out every
  place;
- each touched item's burial.

It stores only what changed. A write and its consequences commit
together: no reader sees one without the other.

A follow that fails never costs the write. It runs in a savepoint; on
an error its derived writes roll back, the write commits, `meta` drops
the newest-followed mark (so readers work everything out and the next
follow refreshes it all) and keeps the error, which the view's header
shows until a follow succeeds; the traceback goes to `derive.log` next
to the database. Tests run strict: there a failed follow fails the
write, so a bug in `derive.py` fails the suite. The CLI and the MCP
server import `derive` at start, so a deploy under a running process
never mixes two versions of it with the rest of track.

The rules come from the config too, so `meta` keeps a fingerprint of
what the stored columns depend on there (each identity's rules, which
project claims and nests what) and of what `derive.py` stores. When it
differs, the next write works out everything again.

Readers take the stored columns when the fingerprint matches, every
live item has them and their own transaction has not written since;
else they work everything out with the functions `derive.py` uses, so
the two cannot disagree. Tab counts are one aggregate over `tab` and
the state; NOW and each tab read only their rows and the columns they
draw (`store.items.shown`), never every remote payload.

**Backups.** The first run of each day copies the file with `VACUUM
INTO` to `~/.config/track/backups/inbox-YYYY-MM-DD.sqlite` and drops
copies older than 14 days. No cron, no git, no off-machine copy.

---

## 3. Items and kinds

| kind | source | truth | who changes it |
|---|---|---|---|
| project | local | track | agents (`track_new`, `track_owner`, `track_retire`), the user |
| local ticket | local | track | agents through MCP, the user through the live view |
| remote ticket (Linear issue) | a connector | the remote | sync only; track adds events (nudges, tasks, notes, burial, placement) |
| change request (GitLab MR, GitHub PR) | a connector | the remote | sync only, as above |

A project is an item too: its row holds its plan prose, column order,
repositories and owner. A local ticket has a slug (`stage-1`), a title
of at most 100 characters, a size (`S`, `S–M`, `M`, `M–L`, `L`, `L–XL`,
`XL`), a position among its siblings, an origin, a one-to-three line
status note, and any extra plan columns the project keeps. A remote item
keeps the normalised remote state as JSON (`items.remote`) and when it
was synced.

**Identities.** An identity is who the user is in a directory tree:
`private`, `nordhealth`. It owns folders, connectors, glyphs (the
review mark is 💋 in private, 👁 elsewhere), whether agents may chase
people on weekends, and an optional rules plugin. A company is an
identity, never a project. A folder belongs to the identity whose
`dirs` hold it most closely; `track --here` goes on from there:
folder → identity → project (whose repos hold the folder) → item (the
branch: a branch link from a handoff, a ticket slug equal to the
branch's last part, or a title opening with the branch name).

---

## 4. Files and paths

| path | what |
|---|---|
| `~/.config/track/inbox.sqlite` | the store (`TRACK_DB`; the folder is `TRACK_HOME`) |
| `~/.config/track/config.toml` | identities, connectors, project rules (`TRACK_CONFIG`; documented in `config.example.toml`) |
| `~/.config/track/backups/` | daily snapshots (`TRACK_BACKUPS`) |
| `~/.config/track/tui.json` | the live view's folds per tab (`TRACK_TUI_STATE`) |
| `~/.config/track/sync.log` | sync, `react`, waiter and hook lines |
| `~/.config/track/sync.lock`, `react.lock`, `watch/*.lock` | one sync, one react, one merge watcher per change request |
| `~/.config/track/inbox/*.seen` | what each session was already told |
| `~/.config/track/inbox.sqlite.review` | touched on every review write, for git review to watch |
| `bin/track` | the live view in a terminal, terse text when piped, and the subcommands |
| `bin/track-mcp` | the MCP server (`track/mcp.py`, `mcp_remote.py`, `rules/nordhealth_mcp.py`) |
| `bin/track-bus-hook` | the PostToolUse hook (section 12.1) |
| `bin/track-stop-hook` | the blocking Stop hook (section 15) |
| `track-guard.py` | the PreToolUse guard (section 15) |
| `skill/SKILL.md` | what agents read; `~/.claude/skills/track` links to it |

Tests set `TRACK_HOME`, so they never touch the real files.

---

## 5. State

### 5.1 Seven words

Every item has one state. The word says whose move it is.

| word | whose move | dot |
|---|---|---|
| `todo` | nobody's yet | ⚪ |
| `hold` | nobody's, parked with a reason | ⏸ |
| `agent` | an agent's or a machine's (CI, a merge in flight) | 🔵 |
| `user` | the user's | 🔴 with a mark, or 👁 |
| `other` | someone else's | 🟡 |
| `done` | nobody's, finished | 🟢 |
| `none` | not the user's business | ➖ |

Beside the word: a **reason** from a closed list, which picks the mark,
the sort order and the actions; a **why**, one line for people; and
**since**, when it last moved. `hold` takes free words as its reason.

| word | reasons |
|---|---|
| `user` | `ask` ❓, `review` 👁/💋, `read` ↩, `reply` ↩, `ci` ✗, `merge` ⇥; `conflict draft manual reviewer task work` all draw `!` |
| `agent` | `work`, `reply` (the user wrote; an agent must answer), `land`, `merging` 🔀, `ci` |
| `other` | `review author reviewed draft maintainers nudge qa work` |
| `done` | `merged closed` |
| `none` | `scope linked retired` |

The marks and reasons live in `state.py` (`GLYPH`, `MARKS`) and
`model.py` (`REASONS`, `DEFAULT_REASON`). The legend (`:l`) is built from
the same tables, so it cannot drift. The older words (`wip`, `review`,
`landing`, `proposed`, `attention`) and emoji still parse, mapped to the
new words, so old callers and old rows keep working.

### 5.2 Local tickets: a claim plus facts

A local ticket stores a **claim**: `items.state`, `reason`, `why`. The
claim comes from `track_set`, `track_handoff` or a key in the live view.
`state.resolve` then applies, first match wins:

1. an open decision about it → `user·ask`;
2. an agent's reply on one of its code review threads that the user has
   not seen, on a live claim → `user·read` ↩. git review marks a
   comment `seen` once it has drawn it on screen; opening the review is
   not reading it. Answering or resolving the thread clears it too, as
   does closing a review that approves every commit, for the replies
   before it (a thread on a dropped commit has no page to be seen on);
3. a message of the user's waiting on an agent → `agent·reply`;
4. a decision the user replied under → `agent·reply`;
5. a live claim with a linked change request in a merge queue or on
   auto-merge → `agent·merging`;
6. else the claim.

A merged PR never makes a ticket done on read. The **landed sweep**
(`remote.landed`, run at the end of every sync and after react refetches
a change request) stores `done` with the actor `forge` once a live
ticket's work is all in: every linked change request merged or closed,
at least one merged, and each of the ticket's branches in. A branch is
in when its tip is a merged change request's head or behind it (right
for a stacked PR, which merges into another branch, and whatever the
local `origin/main` knows), or else when `git cherry` finds no commit of
it that the one target lacks (so a rebase or squash merge counts). A
ticket landing as a chain of PRs opened one by one stays live until the
last is in. When git cannot tell (no branch link, no repository), the
ticket stays for its agent to mark. Storing the result keeps the word and the
dot the same in every view, and in the events.

### 5.3 Change requests

The user's **relation** to a change request comes from the forge's
roles, author > assignee > reviewer > mentioned. With no role, it is
`author` when the forge gives no login to compare with or the author is
the user, `mentioned` when a thread waits on the user, else `linked`: a
change request found only through a link to a ticket is not the user's.

**Approved means a human approved.** The forge's `approved` (GitLab's
`approvals_left` 0, GitHub's review decision) is necessary but not
enough: track also wants one approval from someone other than the user
who is not a bot (`state.human_approvals`). Bots are GitLab project and
group token users (`project_N_bot…`, `group_N_bot…`), GitHub apps
(`[bot]`, `app/`, a `Bot` reviewer) and the connector's `bots` list. A
project that requires no approvals therefore never offers a merge on its
own: with reviewers the MR waits on them (`other·review`), without it is
`user·reviewer`, "no reviewer yet: ask someone". The nordhealth rules
apply the same floor to `merge_mr` and `track_merge_check`.

`state.resolve_mr`, first match:

| relation | resolves to |
|---|---|
| any | merged or closed → `done`; an agent addressing it (nordhealth, 30 min) → `agent·work` |
| linked; mentioned with nothing waiting | `none·linked`: dim, under its ticket, never counted |
| mentioned | `user·reply` |
| reviewer | a thread on the user → `user·reply`; the user approved and is asked again (GitHub) → `user·review`; the user approved and mentioned themself → `other·author`; the user approved → `other·reviewed`; draft → `other·draft`; else `user·review` |
| author, assignee | threads on the user → `user·reply`; changes requested → `user·reply`; pipeline failed → `user·ci`; conflicts → `user·conflict`; merge queued or auto-merge → `agent·merging`; pipeline running → `agent·ci`; approved, with a human approval, and green → `user·merge`; cannot merge → `other·maintainers`; an open nudge → `other·nudge`; an open task → `user·task`; draft → `user·draft`; a manual job → `user·manual`; reviewers set → `other·review`; else `user·reviewer` |

A message of the user's waiting on an agent turns any remote item
`agent·reply` until an agent answers.

### 5.4 Remote tickets

`state.resolve_ticket`, first match:

1. a done status → `done`; not synced yet → `todo`;
2. an agent addressing it → `agent·work`;
3. an open task → `user·task`; an open nudge → `other·nudge`;
4. **open work of the user's under it** (a change request that is not
   `linked`, a child ticket) → no state of its own: it shows the
   roll-up of that work and is not counted, so the same work is never
   counted twice, and someone else's MR under it cannot hide it;
5. not the user's → `other·work`, "with @x" or "unassigned";
6. unstarted (backlog, triage, unstarted) → `todo`;
7. else `user·work`: the user's, started, and no MR of theirs open.

An identity's rules plugin may adjust the result (`rules.adjust`, called
from here only). nordhealth's makes a ticket QA holds `other·qa`.

### 5.5 Roll-ups and the count

A parent with no state of its own (a project, a plan's group, a remote
ticket under rule 4) shows the **roll-up** of its children
(`state.rollup`): a hollow ⭕ when something below is the user's, else
the most pressing live child's dot (`user` > `agent` > `other` > `todo`
> `hold`, ties to the older). It is never counted.

**The count is the number of items whose own state is `user`**, each
once, wherever it sits. A ticket with its own `user` state (a question
on it) shows a solid 🔴 and counts, and so do its red children. So every
tally can be checked by eye: count the solid red dots and the 👁 marks.
NOW lists exactly the counted items, plus what else is live.

A tab's tally reads `🔴3 👁2 🔀1`: the user's items but reviews, reviews,
and merges in flight. The first two are the count; merging is not the
user's to act on. A project's progress bar is done leaf weight over
leaves not `none`, weighted by size; a buried ticket and what is under
it count for nothing, so burying finished work does not inflate it.

### 5.6 Ready for review and merging

| situation | state | shown |
|---|---|---|
| ready for the user's review | `user·review` | 👁 (💋 in private); the first band in NOW; 👁 in the tally; the terminal bell rings once (tmux flags the window; `bell = false` turns it off) |
| merging | `agent·merging` | 🔀; the second band in NOW; 🔀 in the tally; the forge cell says what it waits for |

Ready for review appears inside `track_handoff(next="review")`, which
names the ticket's own range or branch: a mainline (`main`,
`origin/master`) is refused, since linked as the ticket's branch it never
lands. A handoff on a ticket that is done because its pull request
merged only adds its note; the ticket stays done. Merging
appears when an agent runs `gh pr merge --auto` or `glab mr merge`: the
PostToolUse hook starts `track react`, which refetches the PR, and the
adapters read auto-merge and merge trains into `merge_queued`. `react`
then watches what is merging or running (section 12.1), so the merge
shows without anyone at a keyboard. Plain agent work is a bare 🔵;
"approved, merge it yourself" is ⇥.

---

## 6. Projects, trees and owners

### 6.1 Projects and tabs

A **tab is a top-level project**. A project has one parent, so it is
never in two tabs. Projects nest by their row's parent (`track_new
under=`) or by the config's `[project.NAME] under`. Each identity has a
**catch-all tab** for remote items no project claims: `misc` for
private, else the identity's name. A project named like a catch-all
(`misc`) is that catch-all too: one tab holds both its plan and the
loose items.

`[project.NAME]` in the config adds a tab of its own or routes loose
remote items into a project's tab by `match` (a connector and a
repository glob). A tab holds everything in it, todo, live and done; the
fold defaults keep the screen to what is live.

### 6.2 Any depth

Where an item sits is worked out by `tree.Parents` and, like state,
stored by the write that moves it (section 2).
The first rule that names a parent present in the store wins:

1. **placed by hand**: `track_move(id, under=...)` records a `place`
   event; it holds until moved again or cleared (`under="-"`);
2. **a local ticket**: its parent in the plan, else its project;
3. **a remote ticket**: its synced remote parent; else a heading for its
   Linear project (with the target date); else one for its team, read
   from its key (`ENT · no project`);
4. **a change request**: its linked ticket; with several, one linked by
   hand, then a local one, then the deepest, then the lowest id, so it
   never flips;
5. **no ticket**: the project whose `match` claims it, else "No ticket"
   in the catch-all.

A missing parent is skipped: the item climbs to the next ancestor that
exists. Placing under a descendant is refused, and walks give up after
32 steps, so a cycle never hangs a look. A done parent stays visible,
dim, while it has a live descendant. Plans nest to any depth: adding
under a leaf makes it a group.

**Moving across projects.** `track_move(id, under="<project>")` or
`under="<project>/<slug>"` moves a local ticket and everything under it
to another project; its notes, events, decisions and links go along and
its id stays. It is refused when the target project has that id
already.

**Tidying done work.** `b` buries a finished row, local or remote, with
its finished children, and `B` every finished row in sight; a bury sinks
after a week and is deleted for good after 45 days (section 7.2). To turn a long history into a
few headings, an agent adds group tickets and moves the done ones under
them in one `track_bulk`; a group whose children are all done folds to
one dim line.

### 6.3 Owners

A project has an **owner**: an agent name, or empty for the user.
Children inherit it; a nested project takes its parent's. `track_new`
sets it to the calling agent. The owner labels the tab, scopes delivery
on the bus (section 12.2), names whom a dispatched action goes to
(section 13) and breaks ties in `here.resolve`. It is never a lock.

**Owners change hands, never mix.** `track_owner(project, agent)` or `W`
in the live view hands a top-level project and everything under it to
another agent, records the hand-over, and from then on only the new
owner's sessions hear its news. The previous owner's live session is
told once that the project left it. A shared owner would mean two agents
hearing the same reviews and messages; that was the bug of scoping by
repository, which `oth-refactors` and `th04` share.

**Sessions hold tickets.** Owners keep agents apart but cannot tell two
sessions of one agent apart, which all heard every review, answer and
PR of the project and acted on them in parallel. So a session holds a
ticket once it acts on it through track (handoff, set, note, update,
split, a decision) or works on its branch, kept in the `claims` table.
The latest session to act takes the ticket over. While the holder is
alive and active within `CLAIM_HOURS`, the other sessions of its agent
do not hear that ticket's news; tickets nobody holds reach every
session in scope as before (sessions.py, rule 4). `track_release(id)`
lets go of one ticket, `track_release()` of all the session's; the hook
does it, since only the hook knows the session.

### 6.4 Retire and revive

`track_retire(project)` marks the project `none·retired`: its tab, its
items in NOW and its sessions' news go; nothing is deleted. Writes to a
retired project still work, and the answer says it is retired.
`track_revive` brings it back as it was; reviving a project under a
retired one names the ancestor to revive instead. A Linear project is
buried, not retired.

---

## 7. Connectors and sync

### 7.1 Connectors

A connector is one account on one service, tied to one identity, in
`config.toml`:

| field | meaning |
|---|---|
| `kind` | `gitlab`, `github`, `linear` |
| `access` | `read`: track only fetches. `comment`: agents may also post comments and nudges. `write`: also status changes and merges. Always after the user's OK. |
| `token_cmd` | prints a token on stdout when a sync needs one; tokens are never stored, and a `token` key is refused |
| `discover` | what to pull in: `authored`, `assigned`, `review_requested`, `label:NAME` |
| `keys` | a regex for ticket keys, used to link MRs to tickets |
| `host`, `org`, `repos`, `routing` | server; GitHub scope; GitLab code-owner data for reviewer routing |
| `bots` | logins whose approval never counts as a human's (5.3) |

Each adapter (`track/adapters/`) fetches what changed since its cursor
and hands back items in one shape. A change request: `state` (open,
draft, merged, closed), `pipeline`, `approvals`, `approved`,
`threads_open`, `threads_on_me`, `mergeable`, `conflicts`,
`merge_queued`, branches, url, author, reviewers, `approved_by`, `bots`
(the approvers that are bots), `role`,
`me`, and manual jobs. A ticket: status, `status_type`, assignee,
`mine`, labels, project, parent.

### 7.2 Sync

`track sync` is a separate process; nothing waits on it. `sync.kick()`
starts `track sync --run` detached and returns at once; a lockfile keeps
it to one process. The live view kicks it every minute it is open, the
MCP read tools kick it, and so does `track --here`. Without `force` a
kick does nothing when the last sync is younger than 5 minutes
(`MIN_AGE`), or 15 minutes for a view or session that is just starting
(`STARTUP_AGE`), so opening things never resyncs.

A sync runs each connector in turn, in isolation: one whose token
expired records its error in `sync_state` and the rest go on. Each
connector fetches incrementally from its cursor, and each item lands in
its own small transaction, so the live view shows rows as they come.
Then:

- open items the fetch did not return are fetched again once older than
  10 minutes (a pipeline finishing does not touch an MR's update time);
- items that links name but no sync has seen (an MR a Linear attachment
  points at) are fetched by key, a few per run;
- strays, items a connector holds but no longer owns (taken before its
  scope narrowed to an org), go to the connector that owns them, or are
  deleted when that one has its own copy;
- the landed sweep (5.2) stores `done` on tickets whose work is in;
- reviews that died open are closed, and adopted repositories get
  track as their review store (section 10).

Each change a sync sees on an item is an `observe` event; the bus tells
agents about them (section 12). `track_refresh` (`track refresh KEY`) is
the one inline fetch: one item, ten seconds at most; given a URL no
discovery finds, it starts tracking that item.

**Burying.** The user discovers everything assigned to them or authored
by them, which is complete but noisy. An item they bury (`b`,
`track_bury`) stays hidden until something about it changes remotely
(status, a commit, a thread, an approval, the pipeline); then it comes
back by itself. The `bury` event records what the item looked like, so
it is always clear what brought it back. A finished local ticket stays
buried until unburied.

**Sinking and purging.** A bury a week old (`DEEP_DAYS`) sinks: no view
shows the item, buried items shown or not, though it is all still there.
`track dig` and `track_dig` list the sunk items; unburying one digs it
up, and a remote change brings a sunk remote item back as it does a
buried one. A bury 45 days old (`PURGE_DAYS`) is deleted for good: a
local ticket with everything under it, its events, links, threads and
messages. A purged remote item leaves a tombstone in `forgotten`, its key
and what it looked like when buried, so a sync that finds it unchanged
leaves it out; once it changes it comes back as a new item, and `track
refresh KEY` brings it back at once. Sinking is stored as `buried = 2`;
every sync stores what has sunk since and purges what is due
(`graves.tidy`), as time alone changes neither.

**Done reviewing.** A change request the user only reviews (no author
or assignee role) and has approved resolves to `other·reviewed`, which
every view hides as if buried: NOW, the tabs, `track_work_actions`. It
is derived on each read, never stored, so it cannot drift: it comes back
only when the approval goes (a push resets it, or the user unapproves),
a thread waits on the user, or, on GitHub, the user is asked to review
again. A pipeline, another's approval or a note from someone else
changes nothing. `C-b`, `track --buried` and `track_now(everything=True)`
show these rows, dim, with the buried ones.

### 7.3 Read-only to forges, with one exception

Sync only reads remotes and writes the local database. Nothing in track
comments on, changes or merges anything on a forge, except the `run`
actions of section 13: one forge command (merge, retry a pipeline, add a
reviewer, play a manual job), run by the user from the live view after a
`y`, and only through a connector with `access = "write"`. Outward
messages (nudges, comments) stay with the agent, after the user's OK,
under the nordhealth rules' checks.

---

## 8. Links

`links.of(item)` gives an item's links in one order; nothing is stored
twice:

1. its own URL (the Linear issue, the MR);
2. its children with a URL: the change requests linked to it or to a
   group's leaves, live ones first, most pressing first;
3. the tickets it is linked with, its tree parent among them;
4. URLs attached by hand (`via = 'url'`, with a title), and URLs a remote
   links that no sync has seen as an item.

`o` on any row opens the main one: its own URL; else the most pressing
live child; else the first attached; else the newest finished child.
`O` opens a picker of all of them. The notes panel lists the same.

How links are found (`links.via`): `key` (a ticket key in an MR's
branch, title or description, by the connector's `keys` regex; no commit
trailers), `slug` (a local ticket's slug in the branch), `branch` (the
branch `track_handoff` stored, matched against open MRs' source
branches), `remote` (the remote's own link, such as a Linear
attachment), `manual` (`track_link`), `url` (a bare URL attached by
hand) and `unlinked` (`track_link remove=true`: never linked again,
whatever the keys say).

---

## 9. The live view

`track` in a terminal. Once a second it asks the store for its stamp
(`Store.stamp`), which moves with events, links, threads, claims,
connector state and a session's status, but not with what hooks write
on every tool call (a session's last activity, folder, doing). It looks
again when the stamp moved, on a key that changed something, and every
minute for ages, tmux windows and git. Every key's change is one
transaction. Keys are vim-like and the same in every tab.

### 9.1 Tabs and NOW

```
 NOW 🔴3 👁2 │ oth-refactors kuu 👁2 │ th04 koko │ misc │ nordhealth 🔴3
```

- **NOW** is the first tab and the only one that cuts across: what is
  live, the user's first, as a tree of projects and headings. Two bands
  lead: 👁 ready for review, then 🔀 merging; their items sit there, not
  in their groups, so every item shows once. `Enter` jumps to the item
  in its tab.
- **A project tab** shows the owner and progress in the header, and on
  the shown tab its owner's session (`🔵 kuu working 2m`).
- **Focus.** `track NAME...` opens NOW and those tabs, NOW counting
  only what is in them; each NAME is a project or a catch-all tab
  (`track oth-refactors th04`, `track nordhealth`), and `--plain`
  prints each in turn. An unknown name fails before anything shows.
- **A catch-all tab** (`nordhealth`) has one ruled heading per Linear
  project with its target date, red when overdue, in order of due date;
  tickets with no Linear project go under their team's heading; MRs with
  no ticket under "No ticket".
- Switching: `Tab`/`S-Tab` or `gt`/`gT` for next and previous, `{N}gt`
  for the Nth (`1gt` is NOW), `Esc` back to NOW. A bare digit is a
  count, as in vim.

Change requests are drawn with ⑂ before their key so they never read as
tickets. Remote items are read-only: their state changes on the remote,
and `o` opens it.

### 9.2 Folds

`za zo zc zR zM zr zm`, `h l`, `Enter` work at every depth. Folds are
kept per tab in `tui.json`. Defaults: a group with nothing live below
starts folded, and a group drawn dim starts folded whatever was saved
(opening one lasts until the view closes). Finished children of an open
group fold into one line (`… 97 done`); alike rows fold into one
(`+18`).

### 9.3 Sessions strip

NOW ends with one line per agent session: its tmux window, working,
idle or gone, minutes since its last prompt or tool call, the projects
it hears about, and what it is doing (the last prompt or tool, noted at
most every 30 s by the hooks). `⚠` marks a session working with no tool
call for 30 minutes, one with no scope, and a Codex session with no
thread (it cannot be woken). Gone sessions leave after an hour. `Enter`
or `gw` on a strip line selects that session's tmux window. track never
starts, arranges or types into a window; it learns the layout from the
hooks, which run inside each agent's process.

### 9.4 Keys

| keys | what |
|---|---|
| `j k J K gg G zt zz zb / Esc` | move, find |
| `M-t M-w M-d` | claim todo / agent / done |
| `M-h M-n M-u` | hold / none / user, after saying why |
| `C-j C-k` | move a ticket past its sibling |
| `d` then `y` | delete a ticket with its leaves and notes |
| `b U B u` | bury, unbury, bury every finished row, undo the last (one `u` for all of a `B`) |
| `C-b` | show or hide buried rows |
| `e E` | edit the ticket's notes / the project's plan in `$EDITOR` |
| `]r [r` | next / previous row ready for your review (👁) or with a review reply to read (↩), unfolding what hides it |
| `R` | git review the item's range (from its review handoff) |
| `?` | decisions, those waiting on the user first; `c` replies |
| `c` | write a message on any item for its agent |
| `a A` | run the row's recommended action, list them all (section 13) |
| `o O` | open the main link, pick one |
| `W` | hand the tab's project to another agent |
| `n`, `PgUp PgDn` | notes panel, scroll it |
| `:l` `:h` `q` | legend, help (keys and legend), quit |

The footer repeats the common keys. The legend explains every dot,
mark, column (pipeline ✓ ✗ ● ○ ▶, approvals, age) and header element.

### 9.5 Text output

When piped, or with `--plain`, `track` prints terse text: `track
<project> --plain`, `track --json`, `track now` (the user's red items,
one line each), `track --here` (what the SessionStart hook prints),
`track show KEY` (a remote item), `track log PROJECT`.

---

## 10. The review loop

git review stays its own program, the user's most used tool. track
never draws a diff. git review keeps its records behind whatever command
`git config review.store` names; `track review-store` is that command,
so in a repository that uses it, every comment, reply and verdict lands
in track as an event (`review_comment`, `review_reply`, `review_update`,
`review_verdict`, `review_prune`) and a root comment is a `code` thread.
A record belongs to the item its branch belongs to; one on a branch no
item claims is kept under its repository and joins the item later.

**Where track is the store.** `track review` and `R` always use it.
Sync makes it the store of the repositories `[reviews] adopt` names
(`true` for every repository a project lists), after importing each
one's `.git/review.jsonl` once; a repository with a `review.store`
already is left alone. Adoption is off by default: tools such as the
arm-review waiter still read `review.jsonl`.

**Live comments.** A comment or reply the user leaves in git review
reaches the item's agent at once: it is a wake line on the bus (section
12.2), so an idle agent starts on it while the user keeps reviewing. A
verdict alone rides along.

**Open and close.** A `git review <range>` session calls the store's
`open` and `close`. track records `review_opened {pid, range}` and
`review_closed {range, comments, verdicts}` on the leaf ticket whose
review handoff named that range, else on the branch's item. Both are
looked up in every project that lists the repository, since several
can share one. While open, the row shows it. If git review dies
without closing, the next sync or `react` finds the dead pid and
closes it from `git review list --json`; a review closes once, however
many closers race. Only a track store hears open and close.

**Covered** means every commit of the range is approved by git review's
own rule: a commit approval whose per-file diff hashes still match, or
every file approved at its current hash, so an approval survives a
rebase that leaves the change alone. track never judges it; it asks
`git review list --json`. So track and git review cannot disagree.

**On close:**

- any comment, reply or change asked since the open → `agent·reply`
  ("3 comments"); the bundle reaches the item's agent and wakes it;
- no comments, covered, nobody working on it → `agent·land`, and the
  agent is woken to land it;
- no comments, covered, a worker on it (a live session on the item or a
  ticket under it that is working, or one present while the item is
  `agent·work` or `agent·reply`) → the state stays; the working agent is
  told the commits are approved and nothing lands under it;
- otherwise the state stays, and the event lists what is approved.

When work ends with `track_handoff(next="review")`, track asks git
review about the branch first: covered → straight to `agent·land`
("approved earlier, nothing new"); otherwise `user·review`, saying what
is new.

Agents read the threads with `track_review_threads` and answer one with
`track_review_reply` (e.g. "fixed in abc123"). Only the user resolves a
thread.

---

## 11. Decisions and messages

Every question has one home:

| the thing | its home |
|---|---|
| blocks the agent's next step while the user is at the keyboard | chat |
| outlives the session, needs context, or comes up while the user is away | a decision (`track_decision_ask`, or `track_handoff next=ask`) |
| about specific lines or a specific commit | a git review comment |
| "please look at this" | `track_handoff next=review` with the range |
| someone else's comment on an MR | stays on the forge; ↩ marks it, `o` opens it |
| something for an agent to do on an item | a message (`c`, `track message KEY`) |

A **decision** is a thread on a ticket or project (`q12`): a question,
up to six options, the option the agent recommends, and context. The
user answers in the live view (`?`, `c`) or in chat, which the agent
records with `track_decision_answer` (`by: chat`). While open and
waiting on the user it makes the item `user·ask`; while the user's reply
waits on the agent, `agent·reply`.

A **message** is a thread of kind `message` on any item, local or
remote. While the user wrote last, the item is `agent·reply`. The agent
answers in the thread with `track_review_reply(ref="m12")`, which hands
the item back to its usual state.

---

## 12. The bus

The bus is the `events` table, the hooks both harnesses run, and one
waiter per idle session. No daemon, no broker, no polling of forges
beyond `react`'s bounded merge watch. Nothing is ever typed into a
chat: no `tmux send-keys`, no simulated input. Delivery is a hook's
added context, Claude Code's `asyncRewake`, or `codex queue`. Between
agents there is no direct channel: one writes a handoff or a message on
a ticket, and the other hears it through its scope.

### 12.1 Agent → track

`bin/track-bus-hook` runs on PostToolUse for every tool call, in both
harnesses (they send the same shape: `tool_name`, `tool_input`,
`tool_response`, `cwd`). It imports only the standard library, waits at
most 200 ms on the database, swallows its errors into `sync.log`, and
never blocks or fails the call. It does three things:

1. When the call acted on a forge (`gh pr close|merge|create|...`,
   `glab mr ...`, `git push`, a GitLab, GitHub or Linear MCP tool that
   writes), it starts a detached `track react` naming what was touched
   and returns. `react` takes its own lock, refetches each key with
   `sync.refresh`, finds the open MRs of a pushed branch (after a 5 s
   pause for the forge), closes dead reviews, and only when no connector
   owns a key kicks a sync, which respects `MIN_AGE`. Then it watches
   what is merging or whose pipeline runs: one refetch every 20 s for at
   most 30 minutes, one watcher per change request. `gh pr close 12` to
   a redrawn row takes about a second.
2. It marks the session active, so its waiter stops, and notes what the
   call was for the strip.
3. It adds the session's unread news as context (12.2).

`react` and the merge watch never wait on the sync lock, and never
force a full sync.

### 12.2 Which session hears what

**Scope comes from the session's row** (`sessions.scope`):

1. the project of the item its branch belongs to;
2. else the projects that list its repository and whose owner is its
   agent;
3. else the one project that lists its repository, when only one does.

Projects owned by another agent count in none of them, and retired
projects are left out. A repository no project lists keeps a forge
match: the session hears about items whose forge repository one of its
git remotes points at, so a work session still hears messages on its
MRs and tickets.

**What a session hears** (`inbox.unseen`, the one function): the user's
decision answers and replies, git review records, messages on items,
`review_closed` bundles, and, from the session's start on, the user's own
state moves on items (so an agent never asks for what the user already
did) and forge facts sync and `react` saw (merged, closed, pipeline,
conflicts, approvals). A seen file per session is the one record of
what was delivered, whichever hook or waiter delivered it. A gate keeps
it cheap: the newest event id the session looked at sits in its row,
and a hook whose id has not moved stops after one query.

**Which news wakes an idle agent** (`sessions.wakes`):

| wakes at once | rides along to the next turn |
|---|---|
| decision answers and replies; messages on an item; a git review comment or reply; `review_closed`; an item turning `agent·land` or `agent·reply`; an MR merged | verdicts, pipeline passed or failed, approvals, conflicts, other forge facts |

**First look.** SessionStart (or a session's first prompt) marks
everything seen except what still waits on this agent: messages not yet
answered, and items in scope that are `agent·land` or `agent·reply`. A
dispatch or a review sent while the owner had no session reaches her
next one.

### 12.3 How it reaches a session

| the session is | Claude Code | Codex |
|---|---|---|
| mid-turn | the PostToolUse hook adds it as context | the same |
| idle | the Stop hook's waiter exits 2; `asyncRewake` wakes the agent with its stderr | the Stop hook's waiter runs `codex queue` into the session's thread |
| at the user's next prompt | UserPromptSubmit adds what is unread | the same |
| starting | SessionStart prints the first look | the same |

**The waiter** (`track wait`, `waiter.py`) starts every time a turn ends;
the harness runs it, no model starts or re-arms anything. It polls every
2 s (the newest event id, then the unread lines that wake) and stops
when the session is active again (`last_active` moved), when it ended,
when a newer waiter took its place, or when the session is gone: a
Claude session's pid, or a Codex rollout untouched for a day (Codex
hooks may run under its shared daemon, so its pid says nothing). Before
it delivers, it takes the session's delivery lock, which the prompt and
tool hooks also take, and looks at `last_active` again, so a wake never
lands on a turn that has started.

- Claude Code: an async Stop hook with `asyncRewake` and a 24 h timeout.
  On news it writes the lines to stderr and exits 2. An agent idle for
  more than a day is deaf until its next turn; that gap is accepted.
- Codex: its Stop hook runs `track wait --detach`, which returns at once
  and leaves the waiter running. On news it runs `codex -c
  cli_auth_credentials_store="file" queue --thread <uuid> --message ...`
  with the session's `CODEX_HOME`. The thread id is the hook's
  `session_id`; without it, track looks for the rollout whose cwd and
  start time match, and records no thread rather than guess.

**Receipts** (`track/receipts.py`). Printing is not delivering: Claude
Code has dropped a wake now and then, and a hook's context may be lost,
while the lines were already marked seen. So a Claude delivery tags its
head line (`(track inbox #a1b2c3)`) and notes the keys it marked in
`inbox/<session>.sent`. After 20 s the tag must be in the session's
transcript; when it is not, its keys go back to unread and the
session's next look prints them again. The prompt hook, the tool hook
and the waiter settle a session's deliveries before they look; after a
wake, a detached process settles them 25 s later, since an idle
session's next look is the user's next prompt. Codex is not checked:
`codex queue` says whether it delivered.

The `sessions` table holds per session: id (Claude session id or Codex
thread), harness, agent, `CODEX_HOME`, thread, transcript, pid, cwd,
branch, item, tmux pane, status (`working`, `idle`, `ended`), doing,
started, `last_active` and `last_event`.

### 12.4 Hook wiring

`~/.claude/settings.json` and `~/.claude-nh/settings.json` (`TRACK` is
`~/dotfiles/opt/track/bin/track`):

| event | matcher | command | options |
|---|---|---|---|
| SessionStart | | `track --here 2>/dev/null \|\| true` | timeout 10 |
| SessionStart | | `TRACK inbox --session --event SessionStart 2>/dev/null \|\| true` | timeout 10 |
| UserPromptSubmit | | `track inbox --session 2>/dev/null \|\| true` | timeout 10 |
| PreToolUse | `Edit\|Write\|MultiEdit\|NotebookEdit\|Bash` | `python3 .../track-guard.py` | timeout 10 |
| PostToolUse | `.*` | `.../bin/track-bus-hook` | timeout 5 |
| Stop | | `.../bin/track-stop-hook` | timeout 10; blocks |
| Stop | | `TRACK wait` | `async`, `asyncRewake`, timeout 86400; no `2>/dev/null` (stderr is the wake) and no `\|\| true` (exit 2 is the wake) |
| SessionEnd | | `TRACK inbox --session --event SessionEnd 2>/dev/null \|\| true` | timeout 5 |

`~/.codex/hooks.json`, shared by the accounts' symlinks: the same
SessionStart, UserPromptSubmit, PostToolUse and SessionEnd entries; the
guard on `Bash|apply_patch`; and Stop runs `TRACK wait --detach
2>/dev/null || true` with timeout 10. Codex has no blocking Stop hook.
Codex needs `TRACK_AGENT=koko` and `CODEX_HOME` in the hooks'
environment (the account launcher sets both), and asks the user to
approve each new or changed hook once.

---

## 13. Recommended actions

An action is a verb an item's state implies, looked up in one table
(`state.ACTIONS`), plus what the identity's rules add. NOW shows each
row's first runnable verb at its end; `a` runs it after a `y`; `A` lists
all of them with why any cannot run here. Agents read the same list with
`track_actions`.

| state | action | executor |
|---|---|---|
| `user·review` | open git review on the stored range (a remote item: open it on the forge) | open |
| `user·ask` | answer it | open |
| `user·read` | read the replies in git review | open |
| `user·ci` | retry the pipeline; or hand the failed job to the agent | run; dispatch |
| `user·merge` | merge it | run |
| `user·conflict` | hand the rebase to the agent | dispatch |
| `user·reply` | draft a reply to the thread | draft |
| `user·reviewer` | add the reviewer the rules suggest | run |
| `todo` | implement it, when the project has an owner who is not mid-turn | dispatch |
| any remote item | open it in the browser | open |
| nordhealth: the user's open MR with a `start-review-app` manual job | start the review app | run |

- **open**: the live view's own keys (`R`, `?`, `o`).
- **run**: one forge command through the item's connector, only with
  `access = "write"` and only if the adapter has the method (GitLab:
  merge, retry, add reviewer, play a job; GitHub: merge, add reviewer).
  It records an `action` event.
- **dispatch**: a message on the item for its project's owner; the item
  turns `agent·reply` and the bus wakes the owner's idle session. With
  no session, the answer says so and her next session's first look
  prints it.
- **draft**: a dispatch asking the owner to draft a reply and send it
  back as the answer, not to post it.

Agents only list actions; they may do the work an action names
themselves ("hand the rebase to the agent": rebase it).

The nordhealth rules keep dashgpt's own action engine beside this:
`track_work_actions` lists what to do next in dashgpt's order, and the
agent's tasks are `task_flagged` and `task_resolved` events. It only
proposes; outward steps go through the agent after the user's OK.

---

## 14. The MCP surface

`bin/track-mcp` serves the tools over stdio. Every write goes through
`track/changes.py` in one transaction and records events with the
caller's `TRACK_AGENT` as actor. A tool without a project uses the one
the server's folder resolves to.

| group | tools |
|---|---|
| read plans | `track_projects`, `track_list [active]`, `track_show [id]`, `track_next` |
| state | `track_set id state [reason]`, `track_handoff id text next` |
| notes | `track_note text [id] [kind]` (note, decision, open, status) |
| plan shape | `track_add`, `track_split`, `track_update`, `track_move` (where, under), `track_bulk` |
| projects | `track_new name [repos] [under]`, `track_owner`, `track_retire`, `track_revive`, `track_rename_project` |
| decisions | `track_decision_ask`, `track_decisions`, `track_decision_answer`, `track_decision_reply`, `track_decision_withdraw` |
| remote cache | `track_now`, `track_items`, `track_item`, `track_sync`, `track_refresh` |
| links, burial | `track_link a b [title] [remove]`, `track_bury`, `track_unbury`, `track_dig` |
| review, messages | `track_review_threads`, `track_review_reply` |
| actions | `track_actions [id]` |
| nordhealth rules | `track_work_actions`, `track_tasks`, `track_action_propose`, `track_action_status`, `track_item_note`, `track_may_nudge`, `track_nudge`, `track_addressing`, `track_reviewers`, `track_rotation`, `track_rotation_cache`, `track_reviewer_available`, `track_merge_check` |
| ask the user first | `track_delete`, `track_delete_project` |

**Agents plan freely.** There is no wip limit, no start order, no
proposal step, no split budget and no replan approval: agents add,
split, reorder and finish work as it needs. Only `track_delete` and
`track_delete_project` ask the user, through MCP elicitation, to approve
the exact change; a client that cannot ask changes nothing. Agents
create projects only when the user asked.

`track_handoff` ends a step, writing the note and saying whose move it
is in one call: `review` (with a range or branch) → `user·review`, or
`agent·land` when git review already covers it; `continue` →
`agent·work`; `blocked` (with a reason) → `hold`; `ask` (with a
question) → a decision, `user·ask`. `track_note kind=handoff` is refused,
so a handoff always moves the state. `track_set` takes the seven words;
`hold`, `none`, `user` and `other` need a reason, a listed word or a
line for people.

Reads never fetch: they answer from the cache and kick a background sync
when the last one is older than 5 minutes.

---

## 15. The guard and the stop hook

**The guard** (`track-guard.py`, PreToolUse in both Claude config dirs
and in Codex): the database changes only through track. It denies
Edit, Write, MultiEdit, NotebookEdit and Codex's `apply_patch` on
`inbox.sqlite` and its `-wal`, `-shm` and `-journal` files, and shell
commands that name them (or run in their folder) and look like a write:
`sqlite3` without `-readonly`, `rm`, `mv`, `cp`, redirects, `tee`,
`python` and the like. `track` itself and `sqlite3 -readonly` pass. It
also denies setting `TRACK_ADMIN` in a command or in a file outside
track's own source: a session the user starts with `TRACK_ADMIN=1` gets
everything through, for one-off repairs, so only the user sets it.

**The stop hook** (`bin/track-stop-hook`, Claude Code only) keeps the
board from drifting. When the agent ends a turn, it finds the session's
item (folder → identity → project → branch) and blocks the stop once
when the item is the agent's, the turn made commits on its branch or
wrote a note, and no claim event (handoff, status, ask, answer) came
after them. The agent then has to say whose move it is. With
`stop_hook_active` set it lets go; anything unexpected lets the stop
through. It is one forced tool call, and only when the agent forgot.

It also guards against compaction. Claude Code compacts a session at
about 180k tokens of context (`autoCompactWindow` 200k), and whatever
lived only in the context is then gone. The hook reads the context of
the session's requests from the transcript's usage; once it has grown
past 150k (`CONTEXT_NOTE_AT`) and nothing was written to the item since
(a status line, a note or a claim), it blocks the stop once and asks for
the item's status and what a fresh session needs. A compaction brings
the context back under the mark, so this happens at most once per fill.
After the compaction, the SessionStart hook prints the item with its
status again, and the work goes on from the board.

---

## 16. What stays out

- **No daemon and no forge polling** beyond `react`'s 30-minute merge
  watch. Sync runs when something kicks it.
- **No starting or steering agents.** track never starts a session,
  arranges windows or types into a harness. A dispatched action is a
  message the owner's session hears.
- **No remote editing UI.** No changing Linear status, assignees
  or labels. The only outward commands are the `run` actions, behind `y`
  and `access = "write"`.
- **No mirroring of forge discussions.** Only whose move it is and a
  one-line excerpt; the text stays on the forge, and ↩ with `o` gets
  there.
- **No custom workflows or fields.** The words and reasons are fixed;
  per identity, states can only be turned off.
- **No grouping of remote tickets under local projects by default.** A
  remote item's grouping comes from its source (its Linear project or
  parent). The user or an agent may place one by hand (`track_move
  under=`), and that placement is an event.
- **No dependency or deadline scheduling.** Due dates are shown and
  sort the headings; nothing more.
- **No rebuilding git review.** track is a store behind it and asks it
  what is approved.
- **Reviewer rotation and the code-owner gate stay in the nordhealth
  plugin** (`rules/nordhealth.py`, `rules/routing.py`). Deleting the
  plugin breaks nothing else.
- **No markdown or git mirror** of the store. Use the daily snapshots
  and `track <project> --plain`.

### Not built yet

- The draft action dispatches the request; posting the drafted reply on
  `y` is not built.
- GitHub adapters cannot retry a pipeline.
- The sessions strip does not count an agent's subagents.
