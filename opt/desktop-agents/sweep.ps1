# Deletes agents' scratch on the desktop that has sat unused for 3 days:
# C:\Users\laura\agents-temp on Windows, /home/dash/agents-temp in WSL.
# agents-cold is never touched. install.ps1 runs this daily; the WSL side
# is sweep.sh, which cron in WSL also runs every 6 hours.
#
# Each top-level entry of agents-temp (a job folder, or a loose file) goes
# whole, never piecemeal, once both hold:
#   - the sweep first saw it there 3 or more days ago, and
#   - nothing inside it was written in the last 3 days.
# The first rule is why there is a ledger: files moved or unpacked into
# agents-temp keep their old timestamps, and those alone would delete them
# on the next run. Links (junctions, symlinks) are removed as links; the
# sweep never walks into them.

param(
    [int]$Days = 3,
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

# whether anything in a tree was written after $cutoff; stops at the first
# such file and never follows links
function Test-Recent($item) {
    if ($item.LastWriteTime -gt $cutoff) { return $true }
    if ($item.PSIsContainer -and -not (Test-Link $item)) {
        foreach ($child in (Get-ChildItem -LiteralPath $item.FullName -Force -ErrorAction SilentlyContinue)) {
            if (Test-Recent $child) { return $true }
        }
    }
    $false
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
        if (Test-Recent $item) { continue }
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

# WSL: the same rules in sweep.sh, next to this script; starts the distro
# if it is down
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$wslHere = '/mnt/' + $here.Substring(0, 1).ToLower() + ($here.Substring(2) -replace '\\', '/')
$wslArgs = @("$wslHere/sweep.sh", '--days', $Days, '--root', $WslRoot, '--ledger', $WslLedger)
if ($DryRun) { $wslArgs += '--dry-run' }
$out = wsl.exe -d Ubuntu -u dash -- bash @wslArgs 2>&1
Write-Log ($out -join ' ')
