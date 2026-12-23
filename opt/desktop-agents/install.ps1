# Sets up the agents folders on the desktop, registers the daily sweep and
# the WSL cron entry that runs sweep.sh every 6 hours. Run on the desktop
# from C:\Users\laura\agents-cold\sweep, where this script, sweep.ps1 and
# sweep.sh live:
#   powershell -NoProfile -ExecutionPolicy Bypass -File install.ps1

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
foreach ($dir in 'agents-temp', 'agents-cold') {
    New-Item -ItemType Directory -Force -Path "C:\Users\laura\$dir" | Out-Null
}
wsl.exe -d Ubuntu -u dash -- mkdir -p /home/dash/agents-temp /home/dash/agents-cold

$action = New-ScheduledTaskAction -Execute 'powershell.exe' `
    -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$here\sweep.ps1`""
$trigger = New-ScheduledTaskTrigger -Daily -At 4:30am
# S4U like the other agent tasks: runs whether or not anyone is logged on
$principal = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType S4U
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 6)
Register-ScheduledTask -TaskName 'agents-temp sweep' -Action $action `
    -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
Get-ScheduledTask -TaskName 'agents-temp sweep' | Select-Object TaskName, State

# cron in WSL: the same sweep every 6 hours while the distro is up
$wslHere = '/mnt/' + $here.Substring(0, 1).ToLower() + ($here.Substring(2) -replace '\\', '/')
$line = "15 */6 * * * bash $wslHere/sweep.sh >> /home/dash/agents-cold/sweep-wsl.log 2>&1"
$cron = "(crontab -l 2>/dev/null | grep -v 'agents-cold/sweep/sweep.sh'; echo '$line') | crontab - && crontab -l"
wsl.exe -d Ubuntu -u dash -- bash -c $cron
