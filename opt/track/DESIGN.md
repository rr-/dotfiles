# track: one board for all of your work, kept small

A proposal for merging track, dashgpt and the plans repo into one tool, and rebuilding git review's storage underneath it. It should take about 10 minutes to read.

**In short:** one sqlite file, three identities, and four nouns (identity, item, event, thread). The colours mean "whose move it is" and are worked out from events, never typed in. Sync runs in a background process and nothing waits on it. git review keeps its screen and keys. The colours come with one "why" mark, so you can see *what* your move is.

---

## 1. What each tool is really for

| tool | what it really is | keep | drop |
|---|---|---|---|
| **track** (`~/work/priv/track`) | A **planner with rules for agents** on big local work. It keeps two-level plans, sizes, a wip limit of 3, growth caps, proposals, and replans that need your approval. The MCP tools are a contract that stops agents from bloating your plans (`opt/track/skill/SKILL.md`, rules section). Decisions (`track/decisions.py`) are threads, and each has a "who spoke last" ball. | The plan rules, the vim-style live view, decisions as threads, the inbox. | Markdown and git as the store. |
| **plans repo** | track's storage. It has 8,455 commits. In the last week, `status` made 1,087 commits, `handoff` 826, and `decision` + `reply` + `ask` about 400. **Every one of those is an event, not a version of a document.** Git is the wrong tool for an event log. | Its content, imported once. | The repo as a live store, and the GitHub mirror. |
| **dashgpt** (`~/work/nordhealth/dashgpt`) | A **cache of remote state plus a ball calculator** for work at your employer. Its best idea is that the colour is *derived* from an append-only `history_items` log (nudged, nudge_cleared, addressing…; see README "Work queue" and `work_queue.py:history_status`). Everything else is GitLab and Linear plumbing (`ticket_status.py`, 2.7k lines), plus rules that only Nordhealth has (`reviewer_routing.py`: code-owner gate, the Slack rotation). | The derived ball, MR state (pipeline, approvals, threads waiting on you), the GitLab and Linear fetch code, nudge records. | STATUS.md, the PANIC level, blocking `sync` (`mcp_server.py:621`, a subprocess with a 180 s timeout), the sqlite file committed to git, and the "advance/orchestrator" idea (`ORCHESTRATOR_PROPOSAL.md`). |
| **git review** (`bin/util/git-review`, `opt/diffview`) | A **code-anchored conversation** with whoever fixes the commits. Comments survive a rebase because they are anchored by title, path and line text. Verdicts are per commit and per file. The `review_inbox.py` hook feeds your comments to the agent. | **The whole UI and its keys, unchanged** (your call, and the right one). | Only the private JSONL file, eventually (see §5). |
| **Claude Code chat** | The quickest place to ask and answer, and the only place where it is gone afterwards. | Chat for questions that block the current session. | — |

### Where they overlap or clash

1. **Two "blue"s.** In track, blue means `landing` (merging). In dashgpt, blue means `addressing` ("I'm on it", lasts 30 minutes). Both actually mean *no human needs to act, something is moving*. That is one concept, so it gets one colour (§3).
2. **Three places hold questions, with no rule for which one to use.** Chat, track decisions, and review.jsonl each have their own inbox mechanism: chat itself, `bin/decisions-inbox`, and `claude-hooks/review_inbox.py`. All three are the same thing: *a thread whose ball is with you or the agent.*
3. **Two "attention" mechanisms.** track has `attention` ⚠️ plus `review` 💋. dashgpt has red and "Actions for us". Both mean "red, and here is why".
4. **Two SessionStart hooks** (`~/.claude/settings.json`): `track --here`, and `ticket_status.py` running synchronously with a 30 s timeout on *every* session start.
5. **Identity is implicit in three ways.** It comes from the directory (git `includeIf`), from env tokens in `scripts/.env`, and from hardcoded names (`DRI_LABEL = "DRI: Laura"`, `laura_username`).

---

## 2. Core concepts (four of them)

```
Identity ──< Connector            config only, in ~/.config/track/
   │
   └──< Item ──< Event            sqlite: what happened, append-only
          │  └──< Thread ──< Message    questions and comments, each with a ball
          └── parent (an epic), links (ticket <-> MR)
```

- **Identity**: `private`, `nordhealth`, `wpp`. It owns directories, connectors, which states apply, the glyphs, and outward-action rules (weekends, comms ban). **A company is an identity**, not a project.
- **Item**: anything with a status. It has a `kind` (`ticket` or `mr`) and a `source` (`local`, `linear:nordhealth`, `jira:wpp`, `gitlab:nordhealth`, `github:private`…).
  - **Remote items are a cache.** The remote is the source of truth, and track never edits remote fields locally.
  - **Local items are owned.** track is their source of truth.
  - **An epic is just a top-level item** with children. opentouhou or tomb raider is an epic under `private`, and a Linear project is an epic under `nordhealth`. That settles "projects vs companies": companies are identities, projects are epics.
  - Keep the two-level rule (epic → leaves), plus MRs that hang off leaves.
- **Event**: dashgpt's history log, generalised. Status set, note, handoff, nudge, nudge cleared, agent started or stopped, sync observation. **Ball and colour are computed from events plus the cached remote state, never stored.** This also replaces the git history: one row per tool call costs nothing.
- **Thread**: a question or comment, with messages and a ball (whoever wrote last hands the ball over). Its anchor is one of these:
  - an item: this is today's track *decision*;
  - code (commit title + path + line text): this is today's *git review comment*;
  - a forge MR discussion: **mirrored only as a ball**, never as content. Its text stays on GitLab or GitHub.

That's all. No "boards", "workflows", custom fields, sprints, assignees or labels. Those are what turn a tool into the Jira in a TUI you're worried about.

### Ball, colour and the "why" mark

The ball has four values. Each item shows its colour plus at most one mark:

| colour | ball | marks (why) |
|---|---|---|
| 🔴 red | **me** | `❓` answer a question · `👁` review something (work glyph; `💋` stays for `private`) · `↩` reply to a forge thread · `✗` fix a pipeline · `⇥` merge it · `!` a plain todo of yours |
| 🟡 yellow | **others** | waiting on a reviewer, QA, a colleague, or a nudge you sent (shows how long) |
| 🔵 blue | **machine/agent** | an agent session is implementing, CI is running, or the MR is in a merge train or queue |
| 🟢 green | nobody | done, merged, closed |

⏸ hold, ⚪ todo-not-started and 💡 proposed stay as track's *states*. They are not balls, and they show grey.

**Per identity, the states and marks that never apply are switched off in config.** `private` has no `qa` and no other-person code review, so no yellow "waiting on reviewer". `nordhealth` has QA. The kiss is simply the `private` identity's glyph for `review`.

### How the ball works in agent sessions

This needs no manual bookkeeping. You already have Claude Code hooks, and they work out the session's item from the cwd (repo + branch → item):

- `UserPromptSubmit` → event `agent_working` → 🔵.
- `Stop` → event `agent_idle`. If the agent's last turn asked something, it opens a thread, and the item goes 🔴❓. Otherwise it goes 🔴 with the mark `chat` ("session waiting on you"), but only if the item was blue a moment ago.
- **Your own question for the agent** is a thread you write, so the ball goes to the agent (🔵, or grey if no session is running). The next session's inbox hook brings it up.

---

## 3. Every question has one home

This is the routing rule. Put it in the skill, and everything else follows from it.

| the thing | its home | why |
|---|---|---|
| A question that blocks the agent's **next step while you're at the keyboard** | **chat** | Fastest, and nothing to keep. |
| A choice that **outlives the session**, needs context to decide, or comes up while you're away (unattended, overnight) | **track thread on the item** (today's decision) | You read it cold, hours later. The decision-writing rules in SKILL.md already cover this. |
| Anything about **specific lines or a specific commit** | **git review thread** (code-anchored) | The diff is the context. |
| "**Please look at this**" (not a question) | an item state of `review` → 🔴👁, plus a pointer to the range | Enter on the item opens `git review <range>` in that repo. |
| Someone else's MR comment | **stays on the forge** | track shows ↩ and opens the URL. |

Two rules join chat and track:

- When a chat question goes unanswered at session end, or you say "later", the agent files it as a thread.
- When you answer a filed thread *in chat*, the agent records it with `answered_by: chat`. That path already exists in `decisions.py`.

The agent never asks the same thing in both places.

**One inbox for the agent:** `track inbox --session <id>` prints everything you wrote since the session last looked, as JSON lines: decision answers, thread replies, review comments and verdicts. This one hook replaces both `decisions-inbox` and `review_inbox.py`.

---

## 3b. Status that can't drift from reality

**What happened today:** an agent on `oth-refactors/scene-driver` (branch `pr/scene-driver`) finished. It wrote a `track_note` and told you in chat "you can review", but it never called `track_set review`, so the ticket stayed 🟡 wip. Today, status depends on the agent remembering a *second* call. The only reminders are SessionStart and the skill text, and nothing checks at the end of a turn.

The fix has three layers. Each catches what the previous one misses.

1. **Derive what is a fact, don't ask for it.** These transitions come from git, git review and the forge, not from the agent:
   - **landing / done:** the MR is merge-queued, merged or closed (from sync).
   - **review → wip:** you left comments or "changes requested" in git review. **wip/review → landing:** you approved every commit of the range.
   - **"agent is idle on a wip item":** the session `Stop` event (§2). Even with nothing else, today's case would have shown 🔴 *session waiting on you* instead of a stale 🟡.

   Stored status is then only what no fact can tell: todo, wip, hold, none, and "ready for review".
2. **Make the handoff atomic.** Fold `track_set` into the handoff. `track_handoff(id, text, next=…)` requires `next`, one of `review` (with a range or branch), `continue`, `blocked: reason`, or `ask` (opens a thread). It writes the note *and* moves the ball in one event. `track_note kind=handoff` goes away, so you can't hand off without saying whose move it is. `next=review` also stores the range, so Enter → `git review` opens the right commits.
3. **Check at the end of the turn, with teeth.** A `Stop` hook (the same one that records `agent_idle`) checks the session's item (cwd → repo + branch → item).
   - **When it blocks:** the item is wip, *and* this turn produced new commits on its branch or a note, *and* no ball-moving event (handoff, set, ask) came after them. Then the hook returns `{"decision": "block", "reason": "scene-driver is still wip; you committed and wrote a note. Call track_handoff with next=review|continue|blocked|ask."}`. Claude Code's Stop hook can do this: the agent cannot end its turn until it makes the call. That's one forced extra tool call, and only when it actually forgot.
   - **Loop guard:** it blocks once per turn (via the hook's `stop_hook_active` flag). After that, it falls back to layer 1's 🔴 session mark.

Layers 1 and 3 work without the agent's cooperation. Layer 2 makes the right call the easy one. Together they turn status from "something the agent reports" into "something track knows, or forces the agent to say".

---

## 4. Day-to-day UX

### What you type

```
track                  live view, all identities (default)
track -i nh            start filtered to nordhealth (wpp, priv)
track --here           what the SessionStart hook prints (cwd → identity → item)
track now              plain text: your red items, one line each (replaces STATUS.md)
track ENT-4391         jump to the item (any key works: ENT-4391, !19174, oth/stg-ecl, q43)
track sync [-i nh]     kick off a background sync, return at once
git review [range]     exactly as today
```

### Live view (sketch)

```
 all │ priv │ nordhealth │ wpp          synced 2m ago · wpp jira: auth expired ⚠
 ─────────────────────────────────────────────────────────────────────────────
 NOW  (7 on you)
 🔴❓ priv  oth/scene-driver   Keep the pause child inside the title scene?   q42  3h
 🔴👁 nh    REPORT-2573 !45    review the agent's fix for token scope        12m
 🔴↩ nh    REPORT-1721 !71    coderabbit thread on test_reporting_scope.py   1d
 🔴✗ wpp   CMS-118  #212      pipeline failed: e2e                          40m
 🔴⇥ nh    QA-19617 !19174    approved, green: merge                         2h
 🔵  priv  oth/stg-rate-6     agent implementing (session 4f2a)              5m
 🟡  nh    ENT-4311 !19980    waiting on @heikki, nudged 1d ago               1d
 ─────────────────────────────────────────────────────────────────────────────
 BOARD
 ▾ priv  oth-refactors      [████████████████████████████░░] 94%
 ▸ priv  tr05               [█░░░░░░░░░░░░░░░░░░░░░░░░░░░░░]  5%
 ▾ nh    VepaLabs (Linear project, due 2027-03-31)
     🔴! VETTECH-405  Technical breakdown: build tickets            no MR yet
```

- **Switching role:** use `Tab` / `S-Tab` or `1 2 3 0` to cycle the identity filter (`0` = all). It is a filter, not a mode. Nothing else changes, so the keys and layout stay the same everywhere.
- **NOW** is the only list that is sorted for you: red first (by mark priority, then oldest wait), then blue, then yellow. `n` cycles through the reds the way dashgpt's `n` does.
- **BOARD** is today's track tree with the same keys (j/k, J/K, zR/zM, M-t/M-w/M-d, p, d, e/E). Remote items show read-only and have no M-keys. Remote status changes happen on the remote, and `o` opens the URL.
- **Enter** on an item opens the side panel: status, notes, threads, linked MRs (pipeline, approvals, threads waiting on you).
  - `c` replies, as in git review and decisions today.
  - `R` opens `git review` for a linked MR's range in its worktree.
  - The panel also shows the last-seen age of the cache.
- `?` lists threads with the ball on you, just as decisions do today. Code threads show there too, and Enter on one opens git review at that thread.

### git review

The screen, the keys, the comment flow, the anchoring and the verdicts all stay as they are. Two additions:

- In the header, the item the branch belongs to (`oth/stg-rate-6`).
- When you finish (`q`) with comments or a verdict, the item's ball moves: approve all → `landing`/merge, comments → 🔵 back to the agent.

That's all.

---

## 5. Storage, sync, connectors

### Storage

`~/.local/share/track/track.db` (sqlite in WAL mode; one writer at a time with short transactions; many readers).

```
items(id, identity, kind, source, ext_key, parent, title, state, size, pos,
      body, remote json, synced_at)             -- body = notes/plan prose, edited in $EDITOR
links(item, other, via)                         -- ticket<->MR; via = key|branch|manual
events(id, item, kind, at, actor, payload json)  -- append-only
threads(id, item, anchor json, question, options json, pick, status, answer, ...)
messages(thread, author, text, at)
sync_state(connector, cursor, last_ok, last_error)
```

- **Backups:** the first `track` run each day runs `VACUUM INTO backups/track-YYYY-MM-DD.db` and deletes snapshots older than 14 days. No cron, no git. (For an off-machine copy, rsync that folder; see Q5.)
- **git review threads:** move them into `threads` with `anchor = {repo, branch, commit_title, path, side, line_text, before, after, hunk, line}`. These are exactly today's fields (`review.py` docstring). Verdicts become events. diffview gets a `ReviewStore` interface with two implementations, the JSONL one (today) and a track one. Switching is one line, and you can switch back. `git review list` keeps printing text for agents.
- **Guard hook:** it shrinks to "no writes to track.db outside the track CLI or MCP", plus the existing `TRACK_UNATTENDED` rule.

### Sync (never blocks)

- `track sync` is a **separate process**. A lockfile keeps it to one at a time. It is started detached by the TUI on launch, by MCP tools when data is older than about 5 minutes, and by the SessionStart hook (which then returns at once). Each connector syncs **incrementally**: GitLab `updated_after`, GitHub search `updated:>`, Linear `updatedAt` filter, Jira `updated >=`. Each item is written in its own small transaction.
- The TUI **watches the db file** (diffview's `watch.py` already does this for review.jsonl) and redraws as rows land. The header shows the sync age and per-connector errors. One expired token never blocks the rest.
- MCP: `track_sync` returns `{started: true, last_ok: …}` immediately. `track_refresh key` refetches one item inline with a 10 s cap, which is the only synchronous fetch. Reads never fetch.
- **Sync never writes outward.** Nudges, comments and merges go only through explicit agent tools, under your comms ban (draft → your OK → send → `nudged` event).

### Connectors and the config shape

`~/.config/track/config.toml`. The header comments *are* the documentation you asked for.

```toml
# track identities and connectors.
# An identity is who you are in a directory tree (mirrors ~/.config/git/config-*).
# A connector is one account on one service. access: read | comment | write.
#   read     track only fetches
#   comment  agents may post comments/nudges through track (after your OK)
#   write    agents may also change status / merge (after your OK)
# Tokens are never stored here: `token_cmd` prints one on stdout.

[identity.private]
dirs   = ["~/work/priv", "~/work/ext", "~/dotfiles", "~/srv", "~/oc"]
states = ["todo", "wip", "review", "landing", "done", "hold", "none", "proposed"]
glyphs = { review = "💋" }
weekend_pings = true

[identity.nordhealth]
dirs   = ["~/work/nordhealth"]
states = ["todo", "wip", "review", "qa", "landing", "done", "hold"]
glyphs = { review = "👁" }
weekend_pings = false
rules  = "nordhealth"          # optional plugin: reviewer routing, DRI label

[identity.wpp]
dirs   = ["~/work/wpp"]
states = ["todo", "wip", "review", "qa", "landing", "done", "hold"]
glyphs = { review = "👁" }
weekend_pings = false

[connector.nh-gitlab]
identity = "nordhealth"
kind = "gitlab"; host = "gitlab.com"; access = "comment"
token_cmd = "pass nordhealth/gitlab-token"
discover = ["authored", "review_requested"]

[connector.nh-github]
identity = "nordhealth"; kind = "github"; access = "read"
token_cmd = "gh auth token --user laura-kurczewska_nordh"
discover = ["authored", "review_requested"]

[connector.nh-linear]
identity = "nordhealth"; kind = "linear"; access = "comment"
token_cmd = "pass nordhealth/linear-key"
discover = ["assigned", "label:DRI: Laura"]
keys = '[A-Z]+-\d+'

[connector.priv-github]
identity = "private"; kind = "github"; access = "write"
token_cmd = "gh auth token --user rr-"
repos = ["rr-/opentouhou", "..."]

[connector.wpp-github]
identity = "wpp"; kind = "github"; access = "read"
token_cmd = "gh auth token --user laura-kurczewska-wppes"

[connector.wpp-jira]
identity = "wpp"; kind = "jira"; host = "…atlassian.net"; access = "read"
token_cmd = "pass wpp/jira-token"
discover = ["assignee = currentUser()"]
keys = '[A-Z]+-\d+'
```

**Linking MRs to tickets** works by pluggable keys, the same for every forge. Each identity has an ordered list of extractors that run over the branch name, the MR title and the description:

- the tracker key regex, from that identity's ticket connector (`ENT-4391`, `CMS-118`);
- local slugs (`oth/stg-rate-6`, or the bare `stg-rate-6` inside a repo the epic lists);
- manual links (`L` in the TUI, or `track_link`).

No commit trailers are involved, so this fits your no-trailer rule. **MR state is normalised** into one shape: `{state: open|draft|merged|closed, pipeline, approvals x/y, threads_on_me, mergeable, merge_queued}`. Each forge adapter is about 200 lines (dashgpt's GitLab code is mostly reusable).

**Code size estimate:** core + TUI + MCP about 3–4k lines (track today is about 3.5k without tests), connectors about 200–300 lines each, and the nordhealth rules plugin about 400 lines (`reviewer_routing.py` as it is). That's a bit bigger than track alone, and **much smaller than track + dashgpt** (about 9.4k without tests).

---

## 6. What NOT to build

- **No action engine.** Track derives "what's next" (the red marks above) and never executes anything. `ORCHESTRATOR_PROPOSAL.md` already learned this lesson; don't repeat it.
- **No remote editing UI.** No changing Linear or Jira status, assignees or labels from the TUI. Press `o` and use the web, or ask the agent. Remote items are read-only mirrors.
- **No mirroring of forge discussions or ticket comments.** Mirror only the ball and a one-line excerpt.
- **No STATUS.md, PANIC level, or dependency/deadline scheduling** (dashgpt's inherited deadlines and unblock-count ordering). Show the due date and stop. Bring the rest back only if you miss it after a month.
- **No custom workflows or fields.** States are a fixed list, and per identity you can only *turn them off*.
- **Reviewer rotation and the code-owner gate stay out of core.** They are a `nordhealth` rules plugin with one hook: `suggest_reviewers(mr) -> [names]`. If it gets annoying to maintain, delete it and nothing else breaks.
- **No git-backed or markdown export as a live mirror.** Use daily sqlite snapshots, plus `track show --plain` for when you want text.
- **Don't merge the plan rules into work tickets.** Sizes, wip limits, growth caps and replans apply to **local** epics only, where agents plan. Linear and Jira have their own owners.
- **Don't rebuild git review.** Swap its store, add a header line, and leave the rest alone.

---

## 7. Migration, in small steps (each one usable alone)

1. **sqlite behind today's track.** Add `SqliteStore` next to `FileStore`; `store.py` already promises "another store can stand in". Write a one-off importer for plans/notes/decisions. Keep the same MCP tool names and skill. Make the plans repo a read-only archive. Add daily snapshots. *This alone stops the 560 commits a day.* Move the code to `~/dotfiles/opt/track`.
1b. **Stop the drift now** (§3b layers 2 and 3). Add `track_handoff` with a required `next`, plus the Stop-hook check. These don't depend on sqlite and fix today's scene-driver failure first.
2. **Identities and config.** Add `~/.config/track/config.toml` with `private` only, plus `dirs`. `track --here` resolves through it, and the TUI gets the identity filter bar.
3. **MRs as items, with GitHub for `private`.** `landing` and `done` now come from PR state instead of hand-set statuses. This brings in branch and slug linking.
4. **Background sync and live redraw.** Add the sync process, lockfile, db watch, and the non-blocking MCP `track_sync`. Remove the synchronous `ticket_status.py` SessionStart hook.
5. **Port dashgpt.** Add the GitLab and Linear connectors. Import `history_items` as events. Port the colour derivation and the nordhealth rules plugin. Run dashgpt read-only next to it for about a week, compare the NOW list against dashgpt's red list, then retire dashgpt's MCP server.
6. **WPP.** Add the GitHub and Jira connectors (the Jira scope depends on Q1).
7. **Threads unified.** Give git review the track `ReviewStore`, add one inbox hook for the agent, and update the skill's routing table (§3). Delete `decisions-inbox` and `review_inbox.py`.
8. **Session ball hooks** (UserPromptSubmit/Stop → 🔵/🔴). These come last because they're the easiest to get wrong and to find noisy, so you can turn them off with a single config line. (The enforcing Stop check from step 1b is separate and stays on.)

---

## 8. Open questions only you can answer

1. **WPP Jira:** can you get an API token there, or only browser or Atlassian-MCP access? Without a token, Jira is "link by key, open in browser" only, and track can't show whose move it is on those tickets.
2. **Nordhealth reviewer routing:** keep it as a plugin, or drop it and pick reviewers yourself? It's the most Nordhealth-specific code (Slack rotation cache, code-owner gate), and the most likely to rot.
3. **Discovery at work:** should track show *everything* assigned to you or authored by you, or only what you or an agent pull in (pin) plus the `DRI` label? The first is complete but noisy. The second is quiet but can miss things.
4. **Can a local epic group remote tickets?** For example, a private "Zoetis integration" epic holding three Linear tickets and their MRs. That's cheap to allow (parents are just items), but it blurs "remote is the source of truth" for grouping.
5. **Backups:** are local daily snapshots enough, or do you want a copy off this machine (rsync somewhere private)? The GitHub mirror goes away either way.

---

## 9. Decisions (5 Dec 2026)

These override the sections above where they disagree.

- **Action engine: keep it for nordhealth.** It works well there. It moves into the `nordhealth` rules plugin together with reviewer routing (§6's "no action engine" now applies to core and the other identities only). The plugin proposes actions; outward ones still go through draft → your OK → send.
- **Q1 WPP Jira:** decided when we get to the wpp step (§7 step 6).
- **Q2 reviewer routing:** kept, as the `nordhealth` plugin.
- **Q3 discovery at work:** everything assigned to you or authored by you. An item you **bury** by hand stays hidden until something about it changes remotely (new status, new commit, new thread, new approval, and so on); then it resurfaces. Burying and resurfacing are events in the sync ledger: the `bury` event records what the item looked like, and the sync that resurfaces it records which change did it, so it is always clear why something came back.
- **Q4 local epics grouping remote tickets:** no. A remote item's grouping comes from its source (a Linear project, a Jira epic), and that source is the truth. Local epics hold local items only.
- **Q5 backups:** local daily snapshots, kept 14 days. No off-machine copy.
