# Registers a free Windows Scheduled Task that runs the radar every day at 08:00.
# Run once from PowerShell:  powershell -ExecutionPolicy Bypass -File .\schedule_task.ps1

$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$script = Join-Path $dir 'airdrop_radar.py'
$action = New-ScheduledTaskAction -Execute 'python.exe' -Argument "`"$script`"" -WorkingDirectory $dir
$trigger = New-ScheduledTaskTrigger -Daily -At '08:00'
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 30)

Unregister-ScheduledTask -TaskName 'AirdropRadar' -Confirm:$false -ErrorAction SilentlyContinue
Register-ScheduledTask -TaskName 'AirdropRadar' -Action $action -Trigger $trigger -Settings $settings -Description 'Daily Persian crypto airdrop digest' | Out-Null

Write-Host 'Registered: AirdropRadar (daily at 08:00).'
Write-Host 'Test it with:  python airdrop_radar.py --dry-run'
