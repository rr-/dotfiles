# Deletes agents' scratch on the desktop that has sat unused for 7 days:
# C:\Users\laura\agents-temp on Windows, /home/dash/agents-temp in WSL.
# agents-cold is never touched. install.ps1 runs this daily.
#
# Each top-level entry of agents-temp (a job folder, or a loose file) goes
# whole, never piecemeal, once both hold:
#   - the sweep first saw it there 7 or more days ago, and
#   - nothing inside it was written in the last 7 days.
# The first rule is why there is a ledger: files moved or unpacked into
# agents-temp keep their old timestamps, and those alone would delete them
# on the next run. Links (junctions, symlinks) are removed as links; the
# sweep never walks into them.

param(
    [int]$Days = 7,
    [switch]$DryRun,
    # only for testing the sweep on a throwaway tree
    [string]$Root = 'C:\Users\laura\agents-temp',
    [string]$WslRoot = '/home/dash/agents-temp',
    [string]$State = 'C:\Users\laura\agents-cold\sweep',
    [string]$WslLedger = '/home/dash/agents-cold/.sweep-seen'
)

$ErrorActionPreference = 'Continue'
$root = $Root
$state = $State
$log = Join-Path $state 'sweep.log'
$ledgerPath = Join-Path $state 'seen-windows.json'
$now = Get-Date
$cutoff = $now.AddDays(-$Days)
$mode = if ($DryRun) { 'dry run: would remove' } else { 'removed' }

function Write-Log($text) {
    Add-Content -LiteralPath $log -Value ("{0:yyyy-MM-dd HH:mm:ss} {1}" -f (Get-Date), $text)
}

function Test-Link($item) {
    [bool]($item.Attributes -band [IO.FileAttributes]::ReparsePoint)
}

# the newest write time in a tree, without following links
function Get-Newest($item) {
    $newest = $item.LastWriteTime
    if ($item.PSIsContainer -and -not (Test-Link $item)) {
        foreach ($child in (Get-ChildItem -LiteralPath $item.FullName -Force -ErrorAction SilentlyContinue)) {
            $t = Get-Newest $child
            if ($t -gt $newest) { $newest = $t }
        }
    }
    $newest
}

$ledger = @{}
if (Test-Path -LiteralPath $ledgerPath) {
    $saved = Get-Content -LiteralPath $ledgerPath -Raw | ConvertFrom-Json
    foreach ($p in $saved.PSObject.Properties) { $ledger[$p.Name] = [datetime]$p.Value }
}

$removed = @(); $failed = 0; $present = @{}
if (Test-Path -LiteralPath $root) {
    foreach ($item in (Get-ChildItem -LiteralPath $root -Force)) {
        $name = $item.Name
        $present[$name] = $true
        if (-not $ledger.ContainsKey($name)) { $ledger[$name] = $now; continue }
        if ($ledger[$name] -gt $cutoff) { continue }
        if ((Get-Newest $item) -gt $cutoff) { continue }
        if ($DryRun) { $removed += $name; continue }
        try {
            if ($item.PSIsContainer -and -not (Test-Link $item)) {
                # rmdir /s removes junctions inside as links, not their targets
                cmd.exe /c rmdir /s /q "`"$($item.FullName)`""
                if (Test-Path -LiteralPath $item.FullName) { throw 'still there' }
            } elseif ($item.PSIsContainer) {
                [IO.Directory]::Delete($item.FullName, $false)
            } else {
                $item.Attributes = 'Normal'
                [IO.File]::Delete($item.FullName)
            }
            $removed += $name
            $present.Remove($name)
        } catch {
            $failed++
            Write-Log "windows: keep $name ($($_.Exception.Message))"
        }
    }
}
# forget what is gone, so a new entry by the same name starts fresh
foreach ($name in @($ledger.Keys)) { if (-not $present.ContainsKey($name)) { $ledger.Remove($name) } }
if (-not $DryRun) {
    $out = [ordered]@{}
    foreach ($k in ($ledger.Keys | Sort-Object)) { $out[$k] = $ledger[$k].ToString('o') }
    [pscustomobject]$out | ConvertTo-Json | Set-Content -LiteralPath $ledgerPath
}
Write-Log ("windows: $mode {0} entries, {1} failed: {2}" -f $removed.Count, $failed, ($removed -join ', '))

# WSL: the same rules; starts the distro if it is down
$sh = @'
root='WSLROOT'
ledger='WSLLEDGER'
dry=DRY
[ -d "$root" ] || exit 0
now=$(date +%s)
cutoff=$((now - DAYS * 86400))
touch "$ledger"
new=$(mktemp)
removed=""
for e in "$root"/* "$root"/.[!.]* "$root"/..?*; do
    [ -e "$e" ] || [ -L "$e" ] || continue
    name=${e#"$root"/}
    seen=$(awk -F '\t' -v n="$name" '$2 == n { print $1; exit }' "$ledger")
    [ -n "$seen" ] || seen=$now
    keep=1
    if [ "$seen" -le "$cutoff" ]; then
        newest=$(find "$e" -printf '%T@\n' 2>/dev/null | sort -n | tail -n 1)
        newest=${newest%.*}
        if [ "${newest:-$now}" -le "$cutoff" ]; then keep=0; fi
    fi
    if [ $keep = 0 ]; then
        removed="$removed $name"
        if [ "$dry" = 1 ]; then printf '%s\t%s\n' "$seen" "$name" >> "$new"; else rm -rf -- "$e"; fi
    else
        printf '%s\t%s\n' "$seen" "$name" >> "$new"
    fi
done
[ "$dry" = 1 ] && rm -f "$new" || mv "$new" "$ledger"
echo "wsl: MODE${removed:- nothing}"
'@
$sh = $sh.Replace('WSLROOT', $WslRoot).Replace('WSLLEDGER', $WslLedger).Replace('DAYS', $Days.ToString()).Replace('DRY', [string][int][bool]$DryRun)
$sh = $sh.Replace('MODE', "$mode").Replace("`r", '')
$out = $sh | wsl.exe -d Ubuntu -u dash -- bash -s 2>&1
Write-Log ($out -join ' ')
