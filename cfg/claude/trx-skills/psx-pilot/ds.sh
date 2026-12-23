#!/bin/bash
# Drives a running DuckStation through the pad keys in settings.ini.
#
# usage: ds.sh key <keysym> [hold-seconds]   press and release one key
#        ds.sh chord <keysym> <keysym>... [-t hold-seconds]
#                                            hold several keys together
#        ds.sh combo <held>... -- <tapped>...  hold some keys, tap others
#        ds.sh down|up <keysym>              hold or release a key
#        ds.sh shot <out.png> [scale%]       screenshot, without focus
#
# DuckStation reads the keyboard only while it has focus, so each key press
# is a focus burst: DuckStation takes focus for the press, and the window
# that had focus gets it back straight after. Screenshots need no focus.

set -u
pids=$(pgrep -i -f 'duckstation')
if [ -z "$pids" ]; then
    echo "abort: DuckStation is not running"
    exit 1
fi

# The largest window of the process is the main one; its render surface
# is the child that takes the keys.
top="" ; best=0
for w in $(for p in $pids; do xdotool search --pid "$p" 2>/dev/null; done); do
    xwininfo -id "$w" 2>/dev/null | grep -q IsViewable || continue
    a=$(xwininfo -id "$w" 2>/dev/null | awk '/Width:/{w=$2} /Height:/{h=$2} END{print w*h+0}')
    a=${a:-0}
    if [ "$a" -gt "$best" ]; then best=$a; top=$w; fi
done
if [ -z "$top" ]; then
    echo "abort: no visible DuckStation window on this desktop"
    exit 1
fi

# Presses keys with DuckStation focused, then gives focus back. Stops without
# pressing anything when DuckStation does not take focus, so no key reaches
# another window.
# Gives focus back to the window that had it, and leaves the user on the
# desktop they were on: activating a window on another desktop switches to
# that desktop.
restore() {
    if [ "$(xdotool get_desktop_for_window "$prev" 2>/dev/null)" = "$desk" ]; then
        xdotool windowactivate "$prev"
    fi
    xdotool set_desktop "$desk"
}

burst() {
    prev=$(xdotool getactivewindow)
    desk=$(xdotool get_desktop)
    xdotool windowactivate --sync "$top"
    sleep 0.2
    if [ "$(xdotool getactivewindow)" != "$top" ]; then
        echo "abort: DuckStation did not take focus"
        restore
        exit 1
    fi
    "$@"
    restore
}

press() {
    xdotool keydown "$1"
    sleep "$2"
    xdotool keyup "$1"
}

chord() {
    hold=0.6
    keys=()
    while [ $# -gt 0 ]; do
        if [ "$1" = "-t" ]; then hold=$2; shift 2; else keys+=("$1"); shift; fi
    done
    xdotool keydown "${keys[@]}"
    sleep "$hold"
    xdotool keyup "${keys[@]}"
}

# Holds the keys before "--", then taps the keys after it, as cheats need.
combo() {
    held=()
    while [ $# -gt 0 ] && [ "$1" != "--" ]; do held+=("$1"); shift; done
    shift
    xdotool keydown "${held[@]}"
    sleep 0.6
    for k in "$@"; do press "$k" 0.4; done
    sleep 0.2
    xdotool keyup "${held[@]}"
}

case $1 in
combo) shift; burst combo "$@" ;;
key) burst press "$2" "${3:-0.4}" ;;
chord) shift; burst chord "$@" ;;
down) burst xdotool keydown "$2" ;;
up) burst xdotool keyup "$2" ;;
shot) import -window "$top" ${3:+-resize $3%} "$2" ;;
*) echo "unknown command: $1"; exit 1 ;;
esac
