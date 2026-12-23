"""The legend and the keys, as :legend and :h show them. The legend is
built from the tables the rows are drawn with, so it cannot drift."""

from ..state import GLYPH, HOLLOW, MARKS, MERGING, Word

WORDS = {
    Word.TODO: "todo    nobody's move yet",
    Word.AGENT: "agent   an agent's move: working, landing, replying",
    Word.USER: 'user    your move (counted in "need you now")',
    Word.OTHER: "other   someone else's move",
    Word.HOLD: "hold    parked",
    Word.DONE: "done",
    Word.NONE: "none    not yours, or out of scope",
}
REASONS = {
    "ask": "a question for you",
    "read": "an agent answered your review comment",
    "reply": "a reply waits on you",
    "ci": "its pipeline failed",
    "merge": "ready for you to merge",
}


def legend() -> str:
    lines = ["dots"]
    lines += [f"  {GLYPH[word]}  {said}" for word, said in WORDS.items()]
    lines.append(f"  {GLYPH[Word.USER]}! any other reason of yours")
    lines += [
        f"  {GLYPH[Word.USER]}{MARKS[r]} {said}"
        for r, said in REASONS.items()
        if r in MARKS
    ]
    lines += [
        "  👁   ready for your review (💋 in private work)",
        f"  {MERGING}   merging: the forge is landing it",
        f"  {HOLLOW}   something below it is yours; it is not counted itself",
        "",
        "columns",
        "  State    ✓ passed  ✗ failed  ● running  ○ pending  ▶ manual",
        "  Appr     approvals given / required",
        "  Age      since the state last changed",
        "  +18      18 more alike rows folded into this one (Enter)",
        "  … 9 done finished rows folded (Enter)",
        "",
        "header",
        '  🔴4 👁1  your moves and your reviews: what "need you now" counts',
        "  kuu koko the agent that owns the tab; its news goes only to her",
        "  🔵 kuu working 2m  on the shown tab: its owner's session (⚪ idle, ➖ gone)",
        "",
    ]
    return "\n".join(lines) + "\n"


LEGEND = legend()

HELP = """\
movement
  j k ↓ ↑          ticket down / up (takes a count)
  J K              next / previous sibling, or the parent's when
                   there is none (takes a count)
  gg G             first / last ticket, or ticket N with a count
  zt zz zb         selected ticket to the top / middle / bottom
  l →              unfold the group, or step into it
  h ←              fold the group, or go up to it
  / Esc            find by id or title, clear the search

folds
  Enter space      fold or unfold the group
  za zo zc         toggle / open / close the group's fold
  zR zM            unfold / fold everything; folds are kept per tab
  zr zm            one level more / less

status (the selected leaf)
  M-t M-w M-d      todo / agent / done (Alt+t, w, d)
  M-h M-n M-u      hold / none / user, after saying why
  in the prompt    Enter sets it, Esc drops it

plan
  C-j C-k          move the ticket past its next / previous sibling
  d                delete the ticket, its leaves and notes (y to confirm)
  b U              bury a finished row and its finished children /
                   unbury it
  B                bury every finished row in the tab (u unburies
                   them all)
  C-b              show or hide buried rows (and MRs you approved as
                   a reviewer); a bury a week old sinks: no view shows
                   it (track dig finds it), and 45 days on it is
                   deleted for good
  u                undo the last bury or unbury (again for the one
                   before)
  e E              edit the ticket's notes / the project's plan
  ]r [r            next / previous row ready for your review (👁)
                   or with a review reply to read (↩),
                   unfolding what hides it; wraps round
  R                git review the item's range (from its review
                   handoff); comments send it back to the agent,
                   approving every commit lands it

decisions (❓ counts those waiting on you)
  ?                show them, those waiting on you first; ? Esc go back
  j k              next / previous decision
  PgUp PgDn        scroll back through the messages / to their end
  c                reply: an option's number or prose; the decision
                   greys until Kuu replies; Enter sends, Esc drops

messages (on any item, in any tab)
  c                write a message for an agent in the editor; the
                   item turns blue until an agent answers, and the
                   next session in its repository gets it

actions (on any row, in any tab; the row's verb shows at its end)
  a                do the row's recommended action, after y: open its
                   review, answer it, retry or merge on the forge (a
                   connector with write access), or hand it to the
                   project's owner as a message that wakes her
  A                list all of the row's actions, with why any can't
                   run: j k, then a digit or Enter, then y

links (on any row, in any tab; the notes panel lists them)
  o                open the row's main link: its own URL, else its most
                   pressing open PR or MR, else one attached by hand,
                   else its newest finished PR or MR
  O                pick one of its links: j k, then a digit or Enter

tabs (NOW, each top-level project, each identity's catch-all)
  Tab S-Tab gt gT  next / previous tab
  {N}gt            the Nth tab; 1gt is NOW (a bare digit is a count)
  W                hand the project tab and all under it to another
                   agent (type its name; empty for you)
  Esc ⌫            back to NOW

NOW (the items whose move it is, yours first)
  j k              through NOW
  Enter l          jump to the item in its tab
  b                bury it (a remote item until it changes remotely,
                   a finished local ticket until unburied); b again
                   or U unburies it; u undoes the last one
  B                bury every finished line in NOW (u unburies them
                   all)
  C-b              show or hide buried items and MRs you approved as
                   a reviewer (track --buried starts with them shown)
                   the header says when sync last ran, and which
                   connector failed; sync runs in the background

sessions (the strip at NOW's end: one line per agent session)
  Enter gw         go to the session's tmux window (selects it only)
                   each line: window, working / idle / gone, minutes
                   since its last prompt or tool call, the projects it
                   hears about, what it is doing; ⚠ working with no
                   tool call for 30m, no scope, or a Codex session with
                   no thread (it cannot be woken); gone ones go after 1h

other
  n                show or hide the notes panel
  PgDn PgUp        scroll the notes
  r                read the database again
  :h :help         this list
  q :q             quit
"""
