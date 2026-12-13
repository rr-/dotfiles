#!/bin/bash
# Drives an IDA that runs on its own Xvfb display, so no key can reach the
# user's desktop and their clipboard is never touched (each X display has its
# own focus and selections).
#
#   ida-xvfb.sh start <display> <binary-or-idb>   start Xvfb + IDA, analyze
#   ida-xvfb.sh jump  <display> <name-or-address> <out-file> [wait-seconds]
#   ida-xvfb.sh shot  <display> <png>             screenshot (half size)
#   ida-xvfb.sh stop  <display>                   kill that IDA and Xvfb
#
# IDA Free has no idat and no IDAPython, and its cloud decompiler refuses
# "Produce C file", so pseudocode comes one function at a time through F5.
set -u
cmd=$1
export DISPLAY=$2
nap() { python3 -c "import time; time.sleep($1)"; }
mainwin() { xdotool search --name '^IDA - ' 2>/dev/null | head -1; }

case $cmd in
start)
    file=$3
    pgrep -f "Xvfb $DISPLAY " >/dev/null || { Xvfb "$DISPLAY" -screen 0 1600x1000x24 -nolisten tcp & nap 1; }
    (cd "$(dirname "$file")" && exec /opt/ida-free/ida64 "$(basename "$file")") >/dev/null 2>&1 &
    # Accept the loader dialog, cancel "Select file for module" (ordinal
    # imports), wait until the title no longer ends in "Loading" and the
    # "Please wait" box is gone.
    for _ in $(seq 1 120); do
        nap 2
        D=$(xdotool search --name '^Load a new file$' 2>/dev/null | head -1)
        [ -n "$D" ] && { xdotool windowfocus --sync "$D"; xdotool key Return; continue; }
        D=$(xdotool search --name '^Select file for module' 2>/dev/null | head -1)
        [ -n "$D" ] && { xdotool windowfocus --sync "$D"; xdotool key Escape; continue; }
        W=$(mainwin)
        if [ -n "$W" ] && ! xdotool getwindowname "$W" | grep -q 'Loading$' \
           && [ -z "$(xdotool search --onlyvisible --name '^Please wait' 2>/dev/null)" ]; then
            echo "ready: $(xdotool getwindowname "$W")"
            exit 0
        fi
    done
    echo "abort: IDA not ready after 4 minutes; look with: $0 shot $DISPLAY x.png"
    exit 1
    ;;
jump)
    target=$3 out=$4 wait=${5:-8}
    W=$(mainwin)
    [ -z "$W" ] && { echo "abort: no IDA database window on $DISPLAY"; exit 1; }
    for t in Information Warning; do
        [ -n "$(xdotool search --name "^$t\$" 2>/dev/null)" ] && { echo "abort: a '$t' dialog is open"; exit 1; }
    done
    xdotool windowfocus --sync "$W"
    xdotool mousemove --window "$W" 900 500 click 1
    nap 0.3
    xdotool key g
    J=""
    for _ in $(seq 1 15); do nap 0.2; J=$(xdotool search --name 'Jump to address' 2>/dev/null | head -1); [ -n "$J" ] && break; done
    [ -z "$J" ] && { echo "abort: the jump dialog did not open"; exit 1; }
    xdotool windowfocus --sync "$J"
    xdotool key ctrl+a
    xdotool type --delay 20 "$target"
    # The first Return may only accept a name completion.
    for _ in 1 2; do
        J=$(xdotool search --name 'Jump to address' 2>/dev/null | head -1)
        [ -n "$J" ] && { xdotool windowfocus --sync "$J"; xdotool key Return; nap 1; }
    done
    [ -n "$(xdotool search --name 'Jump to address' 2>/dev/null)" ] && { echo "abort: jump dialog still open (bad name?)"; exit 1; }
    xdotool windowfocus --sync "$W"
    xdotool key F5
    nap "$wait"
    [ -n "$(xdotool search --onlyvisible --name '^Please wait' 2>/dev/null)" ] && { echo "abort: still decompiling; retry with a longer wait"; exit 1; }
    xdotool windowfocus --sync "$W"
    xdotool mousemove --window "$W" 900 500 click 1
    nap 0.3
    xdotool key ctrl+a ctrl+c
    nap 0.5
    xclip -o -selection clipboard > "$out"
    echo "$target: $(wc -l < "$out") lines, first: $(head -1 "$out")"
    ;;
shot)
    import -window root -resize 50% "$3"
    ;;
stop)
    for p in $(pgrep -f '/opt/ida-free/ida64'); do
        [ "$(tr '\0' '\n' < /proc/$p/environ | grep '^DISPLAY=')" = "DISPLAY=$DISPLAY" ] && kill "$p"
    done
    pkill -f "Xvfb $DISPLAY "
    ;;
*)
    sed -n 2,13p "$0"; exit 1 ;;
esac
