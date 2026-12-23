---
name: psx-pilot
description: Consult the PlayStation versions of TR1-TR4 - play them in the user's DuckStation and take screenshots, or pull the executable off the disc and disassemble it. Use when the PS1 original is the reference, such as for a feature the PC original lacks.
---

# Skill: psx-pilot

## Files

- Emulator: `~/lab/tools/duckstation/DuckStation-x64.AppImage`
- Discs: `~/lab/tools/duckstation/*.cue` (TR1 SLUS-00152, TR2
  SLUS-00437 and others, TR3 USA v1.2, TR4 USA v1.0).
- Settings, save states, memory cards: `~/.local/share/duckstation/`.
  Treat them as the user's; read them, never edit them.

## Playing

Launch in the background, windowed, on the disc wanted:

    ~/lab/tools/duckstation/DuckStation-x64.AppImage -nofullscreen -fastboot -- "<disc>.cue" > <scratchpad>/ds.log 2>&1

Then drive it with `~/.claude/skills/psx-pilot/ds.sh`:

    ds.sh key <keysym> [hold]    # press a pad button (0.4s by default; shorter presses can be dropped)
    ds.sh chord Up j -t 0.6      # hold several together (a standing jump)
    ds.sh combo q 1 e 3 Up -- i  # hold some, then tap others (cheats)
    ds.sh down|up <keysym>       # hold or release one
    ds.sh shot <out.png> [50]    # screenshot, scaled

DuckStation reads the keyboard only while focused, so every press is a
focus burst; focus and the current desktop are restored after it. The window
must be visible on the current desktop; if it is not, ask the user to bring
it over rather than switching desktops.

Pad 1 (from settings.ini): arrows = d-pad, K = Cross, L = Circle,
J = Square, I = Triangle, Return = Start, BackSpace = Select, Q/E = L1/R1,
1/3 = L2/R2. Hotkeys: F1 load state, F2 save state, F3/F4 slot, Tab fast
forward, space pause, Escape pause menu.

An "Automatic Updater" dialog can come up at launch and take focus, so
every burst aborts with "did not take focus". Click its "Remind Me Later";
never "Download and Install".

Look at a screenshot after every few inputs; a menu or a load screen
swallows input otherwise unnoticed. Shrink screenshots before reading them.

## Reading the code

    python3 ~/.claude/skills/psx-pilot/isoex.py "<disc>.bin" <scratchpad>/tr4.exe

`psxdis.py` disassembles it with capstone (install it in a scratchpad venv):

    from psxdis import Exe
    e = Exe('<scratchpad>/tr4.exe')
    e.dis(0x80012345, 40)        # disassemble n instructions
    e.refs(lo, hi)               # lui/addiu pairs that point into [lo, hi)

The executables carry no symbols. Find a routine by its constants (a life
of 512 and a mask of 0x1F, a colour of 0x70) or by the data it touches, then
follow its callers.

## Patching memory

DuckStation keeps the emulated RAM in a memfd of its emulator process (the
`AppRun.wrapped` child, not the AppImage launcher): RAM is at offset 0, so
PS1 address `0x80xxxxxx` is file offset `addr & 0x1FFFFF`; the BIOS follows
at 0x800000. Read and write it as an ordinary file, without ptrace:

    ps -eo pid,args | grep AppRun.wrapped          # the emulator PID
    ls -l /proc/<pid>/fd | grep memfd              # usually fd 7, ~105 MB
    fd = os.open('/proc/<pid>/fd/7', os.O_RDWR)
    os.pread(fd, n, off); os.pwrite(fd, data, off)

Freeze the emulator with `kill -STOP <pid>` around a write that spans many
structures, and `kill -CONT <pid>` straight after; small writes do not need
it. Find structures by values known from the PC level of the same game: an
item or room is where its int32 x, y, z sit next to each other.

### TR4 (USA v1.0)

Addresses below are from Burial Chambers; the arrays move per level, so find
them again by position. Item and room indices follow the PC level, except
where the PS1 level drops items (Burial Chambers items from 151 up are 5
lower on the PS1).

- Items: 0x90 bytes each. Relative to the int32 position x (then y, z):
  object id at -0x34, room number at -0x28. Lara has object id 0; find her
  by walking the table. Teleport her by writing the room number and x, y, z;
  write y above the floor and she drops to it. A spot inside geometry pushes
  her out. Floor triggers fire when she lands, so teleporting onto a trigger
  sector runs it.
- Rooms: 0x50 bytes each. Offsets: x, y (ceiling), z at 0x14, 0x18, 0x1C,
  floor at 0x20, FlipNumber at 0x35, item_number at 0x48, fx_number at
  0x4A, flipped_room at 0x4C.
- Flipmap: copy retail TR4's `FlipMap` (`../tr04/src/control.c`). For
  each room with flipped_room >= 0 and the wanted FlipNumber, swap it with
  its flipped room, put the old flipped_room back on the base slot and -1 on
  the other, and keep the base slot's item_number and fx_number. Freeze the
  emulator during the swap. flip_stats is not located yet, so a trigger that
  tests the flip state still sees it off.

## Rules

- Close DuckStation when done only if this session launched it.
- Never overwrite a save state slot the user may be using; save to a slot
  confirmed empty, or not at all.

## TR4 cheats

In TR4, Select (BackSpace) opens the inventory and Start (Return) the pause
menu; the inventory opens on Load with the compass on the left. At the start
of a new game, Select also skips the intro FMV.

Lara must face north: in the inventory the compass needle turns transparent.
Snap her heading by grabbing a ledge or pushing against a wall; turning by
hand rarely lands in the window. A needle that only looks close to N can
still pass, so try the cheat before fiddling more. Then, with the item
highlighted, hold L1 + L2 + R1 + R2 and the direction, then tap Triangle
(Triangle also leaves the inventory):

- Level skip, on Load: `ds.sh combo q 1 e 3 Up -- i`
- All weapons, infinite ammo and medipacks, on the small medipack:
  `ds.sh combo q 1 e 3 Up -- i`
- All items, on the large medipack: `ds.sh combo q 1 e 3 Down -- i`
- All special items (keys, artefacts), on the large medipack:
  `ds.sh combo q 1 e 3 Down -- j i l` (Square, Triangle, Circle)

The skip goes to the next level in order, cutscene levels included. The
USA order starts Angkor Wat, Race for the Iris, Tomb of Seth, Burial
Chambers.

Source: https://tombraiderwiki.org/index.php/The_Last_Revelation_Cheats
