# Register the logon scheduled task (normal privileges, interactive session).
# Usage: powershell -ExecutionPolicy Bypass -File install-task.ps1 [-InstallDir <path>]
param([string]$InstallDir = "$env:LOCALAPPDATA\Programs\muse-agent")
$exe = Join-Path $InstallDir "muse-agent.exe"
$appPy = Join-Path $InstallDir "app.py"
$pythonw = Join-Path $InstallDir ".venv\Scripts\pythonw.exe"
if (Test-Path $exe) {
    $action = New-ScheduledTaskAction -Execute $exe -WorkingDirectory $InstallDir
} elseif ((Test-Path $pythonw) -and (Test-Path $appPy)) {
    $action = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$appPy`"" -WorkingDirectory $InstallDir
} else {
    throw "Neither muse-agent.exe nor .venv\Scripts\pythonw.exe + app.py found in $InstallDir"
}
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Seconds 0)
Register-ScheduledTask -TaskName "muse-agent" -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Write-Host "Scheduled task 'muse-agent' registered for $InstallDir"
