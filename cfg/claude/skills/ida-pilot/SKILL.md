---
name: ida-pilot
description: Read decompiled functions from the user's running IDA (the retail tomb4.exe database) by driving its window with xdotool. Use only when retail TR4 behaviour has to be checked and the matching decompilation in ../tr04 does not yet cover the function.
---

# Skill: ida-pilot

The user keeps IDA open on the retail `tomb4.exe` database. Retail is the
reference for TR4; `src/tomb4` is a modified decomp and differs in places.

Read `../tr04/src` first (and `../tr01`-`../tr03` for the earlier games).
These are matching decompilations of the retail PC releases, almost
completely matched, so their code is what retail runs. Use IDA only for a
function that `../tr04` has not matched yet.

## Reading a function

    ~/.claude/skills/ida-pilot/ida-jump.sh <name-or-address> <out-file>

It focuses IDA, opens Jump to address (`g`), types the target, presses Return
twice (the first only accepts the name completion), copies the pseudocode,
and gives focus back to the window that had it. Each step is checked; on
anything unexpected it stops and says why. Write the output to the session
scratchpad, for example `<scratchpad>/ida/<name>.c`.

A function with no name in the database is reached by its address, or
found through a named caller by reading the call there.

## Headless: IDA on its own Xvfb display

For any other binary (link.exe, a game exe), run a private IDA instead of
touching the user's window:

    ~/.claude/skills/ida-pilot/ida-xvfb.sh start :118 <scratchpad>/ida/link.exe
    ~/.claude/skills/ida-pilot/ida-xvfb.sh jump  :118 <name-or-address> <out.c>
    ~/.claude/skills/ida-pilot/ida-xvfb.sh shot  :118 <png>
    ~/.claude/skills/ida-pilot/ida-xvfb.sh stop  :118

Work on a copy of the binary in the scratchpad (IDA writes its .i64 next
to it). On a private display focus and clipboard are IDA's alone, so the
focus rules below don't apply there; never use a display number the user
or another session already runs (`pgrep -af Xvfb`; :117 is tomb4's).
IDA Free has no IDAPython and its cloud decompiler refuses Produce C file
(Ctrl+F5), so decompile one function per `jump`. IDA's names can differ
from other tools' (an address inside a function decompiles the whole
function, named sub_<start>).

## Rules

- One jump per burst, and focus goes back after it. Do not loop or poll
  against the IDA window.
- Never send keys unless the window meant to receive them is verified as the
  active one. A key sent while the check failed lands in whatever has focus,
  which is usually the user's terminal.
- Never type into the pseudocode view itself. Letters there are hotkeys
  (rename, set type, ...) that change the database.
- When a step aborts, look before retrying: `import -window <id> <png>` takes
  a screenshot without taking focus. Shrink it before reading it.
- If IDA is on another desktop or minimised, the script aborts. Ask the user
  to bring it over; do not switch desktops.
- If a dialog is left open, say so and let the user close it.
- Qt ignores synthetic events, so `xdotool key --window` does not work; keys
  have to go to the focused window.
