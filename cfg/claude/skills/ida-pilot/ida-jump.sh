#!/bin/bash
# Jumps the open IDA database to a function or address, copies its pseudocode,
# and gives focus back. Every step is checked; on anything unexpected it stops
# without typing, so no keystroke lands in another window.
#
# usage: ida-jump.sh <name-or-address> <out-file> [wait-seconds]

set -u
target=$1
out=$2
wait=${3:-4}

W=$(xdotool search --name '^IDA - ' | head -1)
if [ -z "$W" ]; then
    echo "abort: no IDA database window"
    exit 1
fi
if ! xwininfo -id "$W" | grep -q 'IsViewable'; then
    echo "abort: IDA is not visible on this desktop"
    exit 1
fi

prev=$(xdotool getactivewindow)
desk=$(xdotool get_desktop)
# Gives focus back without moving the user to another desktop: activating a
# window on another desktop switches to it.
back() {
    if [ "$(xdotool get_desktop_for_window "$prev" 2>/dev/null)" = "$desk" ]; then
        xdotool windowactivate "$prev"
    fi
    xdotool set_desktop "$desk"
}

xdotool windowactivate --sync "$W"
sleep 0.3
if [ "$(xdotool getactivewindow)" != "$W" ]; then
    echo "abort: IDA did not take focus"
    back
    exit 1
fi

# The click puts focus in the pseudocode pane, not the output pane.
xdotool mousemove --window "$W" 1000 700 click 1
sleep 0.3
xdotool key --clearmodifiers g

D=""
for _ in $(seq 1 15); do
    sleep 0.2
    D=$(xdotool search --name 'Jump to address' | head -1)
    [ -n "$D" ] && break
done
if [ -z "$D" ] || [ "$(xdotool getactivewindow)" != "$D" ]; then
    echo "abort: the jump dialog did not open"
    back
    exit 1
fi
sleep 0.3

xdotool key --clearmodifiers ctrl+a
xdotool type --delay 20 "$target"
sleep 0.5

# The first Return accepts the name completion; the second jumps.
for _ in 1 2; do
    D=$(xdotool search --name 'Jump to address' | head -1)
    if [ -n "$D" ] && [ "$(xdotool getactivewindow)" = "$D" ]; then
        xdotool key --clearmodifiers Return
        sleep 1
    fi
done
if [ -n "$(xdotool search --name 'Jump to address' | head -1)" ]; then
    echo "abort: the jump dialog is still open; close it by hand"
    back
    exit 1
fi

sleep "$wait"
if [ "$(xdotool getactivewindow)" != "$W" ]; then
    echo "abort: focus left IDA"
    back
    exit 1
fi

xdotool mousemove --window "$W" 1000 700 click 1
sleep 0.3
xdotool key --clearmodifiers ctrl+a ctrl+c
sleep 0.3
back

xclip -o -selection clipboard > "$out"
echo "$target: $(wc -l < "$out") lines, first: $(head -1 "$out")"
