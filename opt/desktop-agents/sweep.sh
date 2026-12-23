#!/bin/bash
# Deletes agents' scratch in WSL's /home/dash/agents-temp that has sat unused
# for 3 days. Run by cron in WSL every 6 hours and by sweep.ps1 daily (which
# starts the distro if it is down); a lock keeps the two apart.
#
# Each top-level entry (a job folder, or a loose file) goes whole once both
# hold:
#   - the sweep first saw it there DAYS or more days ago (the ledger: files
#     moved or unpacked in keep their old timestamps), and
#   - nothing inside it was written in the last DAYS days.
#
#   sweep.sh [--dry-run] [--days N] [--root DIR] [--ledger FILE]
set -u
days=3 dry=0
root=/home/dash/agents-temp
ledger=/home/dash/agents-cold/.sweep-seen
while [ $# -gt 0 ]; do
    case $1 in
    --dry-run) dry=1 ;;
    --days) days=$2; shift ;;
    --root) root=$2; shift ;;
    --ledger) ledger=$2; shift ;;
    *) echo "usage: sweep.sh [--dry-run] [--days N] [--root DIR] [--ledger FILE]" >&2; exit 2 ;;
    esac
    shift
done
[ -d "$root" ] || exit 0
exec 9>"$ledger.lock"
flock -n 9 || { echo "wsl: sweep already running"; exit 0; }

now=$(date +%s)
cutoff=$((now - days * 86400))
touch "$ledger"
new=$(mktemp)
removed=""
for e in "$root"/* "$root"/.[!.]* "$root"/..?*; do
    [ -e "$e" ] || [ -L "$e" ] || continue
    name=${e#"$root"/}
    seen=$(awk -F '\t' -v n="$name" '$2 == n { print $1; exit }' "$ledger")
    [ -n "$seen" ] || seen=$now
    keep=1
    # stops at the first recent file, so a live job costs one look
    if [ "$seen" -le "$cutoff" ] && [ -z "$(find "$e" -newermt "@$cutoff" -print -quit 2>/dev/null)" ]; then
        keep=0
    fi
    if [ $keep = 0 ]; then
        removed="$removed $name"
        if [ $dry = 1 ]; then printf '%s\t%s\n' "$seen" "$name" >> "$new"; else rm -rf -- "$e"; fi
    else
        printf '%s\t%s\n' "$seen" "$name" >> "$new"
    fi
done
if [ $dry = 1 ]; then rm -f "$new"; mode="dry run: would remove"; else mv "$new" "$ledger"; mode=removed; fi
echo "$(date '+%F %T') wsl: $mode${removed:- nothing}"
