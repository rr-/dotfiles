# Sets up the agents folders on the desktop and registers the daily sweep.
# Run on the desktop from C:\Users\laura\agents-cold\sweep, where this script
# and sweep.ps1 live:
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
    -ExecutionTimeLimit (New-TimeSpan -Hours 1)
Register-ScheduledTask -TaskName 'agents-temp sweep' -Action $action `
    -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
Get-ScheduledTask -TaskName 'agents-temp sweep' | Select-Object TaskName, State
