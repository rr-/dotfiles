# Review of REDESIGN.md against the 17 use cases (round 3, final)

Reviewed 6 Dec 2026 against the working tree (HEAD 545459e3, only `track/bus.py`
uncommitted), the live DB read with `sqlite3 -readonly`, `~/dotfiles/cfg/zsh/zshenv`
as it is now, `track-guard.py`, `~/.codex/config.toml`, the Codex 0.174.0 native
binary's strings, and Claude Code 2.1.337. Line numbers refer to REDESIGN.md.
New user decisions applied: Koko always runs at full access (`c-web` →
`danger-full-access`), and a Codex DB guard is required.

## Verdict in one paragraph

Round 2's points are all answered. Delivery is scoped per session, not per
repository. Wake and ride-along lines are separated. The newest-event gate is
kept (in `sessions.last_event`). The thread-id fallback refuses to guess. A
delivery lock and a pid check are added, and the 24 h gap is accepted in
writing. diffview's real names (`FileDiff.digest`, `Session.verdict`,
`git review list --json`) are used, `gdp` is excluded, and owners are set for
the existing projects. Every slice now ends with a concrete "how you'll know",
which is what a user who likes it "in theory" needs. Three practical problems
remain:

1. The new scope rules leave every **nordhealth** session with an empty scope.
   Messages on nordhealth MRs and tickets, which reach Kuu today through the
   forge-remote match, would stop.
2. Slice 4's scope rule 2 depends on `items.owner`, which arrives in slice 5.
3. The Codex launch facts are now wrong. `zshenv` already starts `c-web` at
   full access, while `c-nh` and `c-api` stay at `workspace-write`. The design
   says it "still says workspace-write" and that slice 1a should put every
   account at full access. That goes past your decision.

Slice 1a is close to buildable; it needs three small changes (section 7).
**8.5/10.**

## 1. Use case coverage

| # | use case | verdict | where (section · slice) | judgement |
|---|---|---|---|---|
| 1 | Linear project headings with due date, one nordhealth tab; private per plan | covered | 5.2 · 5 | Team headings for loose tickets; due-date order. Rechecked: 6 live project-less tickets under ENT, QA, REPORT. |
| 2 | Workstreams apart; never in two tabs | covered | 5.1, 7.2 · 5, 4 | Kuu's and Koko's opentouhou work separated on screen and on the bus. That holds once rule 2 has owners (3a). |
| 3 | Any depth | covered | 5.4 · 8 | Unchanged, sound. |
| 4 | One state; others' MRs never mine | covered | 4.3 · 3 | Rule 5 now counts only non-`linked` MRs, so a teammate's MR can't hide your ticket. The facts behind it check out: REPORT-2573 does reach mcp!45 through a Linear attachment link (`via = remote`, stored on the ticket). My round-2 review said it had no MR; I missed that link type. VFOUND-286 has 20 attachment links to synced MRs: 19 without a role, 1 where you review. |
| 5 | Merging and review visible at once | covered | 4.5 · 3 | Unchanged. The bell and 🔀 → 🟢 are in slice 3's "how you'll know". |
| 6 | Never stale after an agent acts | covered | 7.1 · 1a | 1a stands alone (section 7). Measurable through `react:` lines in `sync.log`. |
| 7 | Count matches the red dots | covered | 4.4 · 3 | The "on today's data" paragraph (l.247-251) is now right. |
| 8 | What each LLM is doing | covered | 9 · 4, 9 | `⚠` for no scope and for an unwakeable Codex session is a good touch. |
| 9 | Links, `o` anywhere | covered | 6 · 7 | Unchanged. |
| 10 | No resync when recent | covered | 7.6 | Unchanged. |
| 11 | git review loop | covered | 8 · 6 | Real diffview names, `list --json` on the existing command, `gdp` explicitly never opens or closes an item. The "how you'll know" includes the worker exception. Good. |
| 12 | Recommended actions | covered, late | 10 · 11 | Unchanged. |
| 13 | Respond per ticket, back and forth | **partly** | 7.2 · 4 | Fine for local projects. For nordhealth, messages on items stop reaching Kuu's session once repository and forge-remote matching go (3a). That's a regression of da28c455. |
| 14 | Agent commands | covered | 5.1, 5.5, 5.6 · 5, 10 | Owners set once; `tr05` → koko left as an open question. Fine. |
| 15 | Max agent power; only deletes ask | covered | 11.2 · 2 | Unchanged; keeps `TRACK_ADMIN`. |
| 16 | Mechanical bus | **partly** | 7 · 1a, 4 | The opentouhou mechanics are now well thought out. The scope holes (3a) leave nordhealth sessions deaf and opentouhou sessions on `main` scope-less until slice 5. |
| 17 | Thin slices, each provable | covered | 12 | "How you'll know" on every slice, with "stop and rethink" if it doesn't show (l.802-804). Exactly the practicality test the user asked for. |

Score: 15 covered, 2 partly (UC13 and UC16, same cause), 0 missing, 0
contradicted.

## 2. Gaps

- **Scope for repos no local project lists** (nordhealth, wpp, any one-off
  repo). See 3a. One rule fixes it: keep the forge-remote match when the
  session's repo is listed by **no** local project.
- **Owner before scope.** Move `items.owner` and the one-time owner setting
  from slice 5 into slice 4 (a column plus three updates). Otherwise rule 2 is
  empty in slice 4.
- **Wake vs. delivered.** The waiter marks lines seen when it exits 2 or runs
  `codex queue`. If the harness then drops or delays the wake (the rewake
  arrived 15 s later in the test; you may type in between), the lines are
  marked delivered but were never seen. Make the wake a pointer ("track: 2 new
  for you"), and leave the lines unseen until the next hook prints them as
  context. Delivery then happens at least once, and the lock no longer has to
  be perfect.
- **"merged" wakes for which items?** Limit wake facts to items whose
  relation is author/assignee or whose ticket is owned by the session's agent.
  Otherwise a teammate's linked MR merging wakes Kuu.

## 3. Contradictions and risks

### 3a. Scope rules (7.2, l.490-504)

Checked against the code. Remote items carry a pseudo-project (`@nh-gitlab`,
`@nh-linear`, …). Messages on them are written with `project: ""`, `projects`
(linked local projects) and `repos` (forge URLs) (messages.py:225-246).
`here.resolve` (here.py:61-69) only finds a local project and a local ticket by
branch. So:

- **nordhealth:** a Kuu session in a nordhealth repo has no `sessions.item`
  (rule 1), owns no project there (rule 2), and no local project lists the repo
  (rule 3). The scope is empty. Today `inbox.scope`'s forge-remote match is
  exactly how a message you leave on a nordhealth MR reaches that session. The
  design removes it (l.503-504, l.788) and calls an empty scope a rare risk
  (l.933-935). For nordhealth it is every session.
- **opentouhou before slice 5:** rule 1 works only on a ticket's branch. Kuu
  orchestrating on `main` or a worktree without a ticket branch falls to rule
  2, which needs `items.owner` from slice 5. Rule 3 then fails (two projects
  list the repo), so the session is deaf through all of slice 4.

Fix: rule 2 lands in slice 4 with owners; add rule 4, "a repo that no local
project lists: lines whose `repos` share a forge remote with it" (today's
behaviour, kept where it can't mix workstreams). The strip's `⚠ no scope` stays
for what is left.

### 3b. Codex facts and the 1a groundwork

| claim | line | reality |
|---|---|---|
| "today it still says `workspace-write`, which you overrode in each session" | 75 | `zshenv` now passes the sandbox per account: `c-web` → `danger-full-access`, `c-nh` and `c-api` → `workspace-write` (zshenv:136-139). |
| "`_codex-account` (so `c-web`, `c-nh` and `c-api`) launches with `--sandbox danger-full-access`" | 473-474 | Only `c-web`. Your decision covers Koko, not the nh and api accounts. Slice 1a's "full-access launch in `_codex-account`" (l.812) would widen all three. Drop it; it's done for Koko. |
| "`react` and the waiter then have the network and the DB without anything else" | 474-475 | True for `c-web` only. `config.toml` (and a shared `hooks.json`) is symlinked into every account, so the hooks also run in `c-nh`/`c-api` sessions under `workspace-write`, possibly with no network and no DB access. They must fail silently there (7.6 already swallows errors), and the guard must still deny. Say so. |
| "1 has several (mcp!45)" | 100 | Counted from the MR side, the MR with two links is `Cirno-Labs/opentouhou#431` (TIDY-3 and a local slug). mcp!45 is reached from two tickets through Linear attachment links on the ticket side. Both are true; name the right one. |

Guard on Codex, checked against the binary: Codex PreToolUse accepts a
`permissionDecision` of `deny` and rejects `allow` ("PreToolUse hook returned
unsupported permissionDecision:allow"). `track-guard.py` only ever emits
`deny` (l.95), so its output works. But it returns early for any tool other
than `Bash` (track-guard.py:158). Codex's tools are `exec_command`,
`apply_patch` and MCP calls (strings in the binary), so the "small payload
adapter" is the whole job: map `exec_command`'s command and `apply_patch`'s
file list onto the existing checks. Test it with a recorded payload and a
deliberate `sqlite3 ~/.config/track/inbox.sqlite 'select 1'` in a Koko session
before any other Koko hook is wired.

### 3c. Design risks

- **Delivery lock** (l.547-550): good for the waiter vs. UserPromptSubmit
  race. It can't cover the harness's own latency after exit 2, hence the
  pointer-style wake in Gaps.
- **24 h waiter:** accepted in writing and renewed at every Stop. Fine. The
  slice-4 lifetime test covers `/exit` and stuck tasks.
- **Thread fallback** (l.560-564): matching `session_meta.cwd` and start time,
  refusing on a tie, `⚠` in the strip. Good. Note it can't work before the
  `sessions` row exists (slice 4), so 1a's Codex hooks must not need it.
- **Koko at full access** (l.925-926): honest. The guard covers the DB only,
  and that is what you decided.

## 4. Overreach

None new. The one thing to cut is the all-accounts full-access change in 1a
(3b). The plan is otherwise as small as the 17 use cases allow.

## 5. Step order

Right. Two moves:

1. `items.owner` and the owner setting go from slice 5 to slice 4 (3a).
2. In 1a, the news half of `bus.main` stays off (section 7). Mid-turn news
   arrives with slice 4's scope, not before.

On practicality: every slice now names an observable change, and 1a has a
measurable one (`grep -c react: sync.log` against the "update track" prompts
you still type). Slices 3, 4 and 6 have the clearest tests. Slice 2's ("no
agent reports a refusal") is only negative evidence, but it is a deletion, so
that's acceptable.

## 6. Rating: 8.5/10

It stays at 8.5 because round 2's problems are fixed but the fix to scope
opened a new hole of about the same size. What would make it 9.5:

1. **Scope that works outside opentouhou:** keep the forge-remote match for
   repos no local project lists, and land owners with slice 4. (+0.5)
2. **Correct the Codex launch facts** and drop the all-accounts full-access
   change; say the hooks run in `c-nh`/`c-api` too and must fail quietly
   there. (+0.25)
3. **Pointer-style wakes** (at-least-once), and "merged" wakes only for your
   own or your agent's items. (+0.25)

## 7. Ready to build slice 1a?

**Yes, once three things change in the text.**

1. **Ship 1a with the news half of `bus.main` off.** The hook script as
   written also prints `bus.news` through today's `inbox.hook`, which uses
   repository scope. Wired into Codex in 1a, it would start feeding Kuu's
   opentouhou review records into Koko's turns, before slice 4's scope
   exists. 1a is `react` only.
2. **Remove "full-access launch in `_codex-account`"** from 1a. It's already
   done for `c-web`, and `c-nh`/`c-api` should stay as they are. State that
   the hooks also run under `workspace-write` there and must exit 0 silently.
3. **Specify the Codex guard adapter** as 1a's first deliverable: the
   `exec_command` and `apply_patch` payload mapping, `deny` only, tested with a
   recorded payload and one blocked write, then the hook-location marker test,
   then `react`.

With those, 1a is ~300 lines and stands alone. Nothing in it needs undoing if
you stop there, and it is measurable within days.
