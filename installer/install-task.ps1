# Register the logon scheduled task: tray shell + background service
# (normal privileges, interactive session).
# Usage: powershell -ExecutionPolicy Bypass -File install-task.ps1 [-InstallDir <path>]
param([string]$InstallDir = "$env:LOCALAPPDATA\Programs\FastMesh")
$exe = Join-Path $InstallDir "FastMesh.exe"
$appPy = Join-Path $InstallDir "scripts\app.py"
$pythonw = Join-Path $InstallDir ".venv\Scripts\pythonw.exe"
if (Test-Path $exe) {
    $action = New-ScheduledTaskAction -Execute $exe -Argument "--tray" -WorkingDirectory $InstallDir
} elseif ((Test-Path $pythonw) -and (Test-Path $appPy)) {
    $action = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$appPy`" --tray" -WorkingDirectory $InstallDir
} else {
    throw "Neither FastMesh.exe nor .venv\Scripts\pythonw.exe + app.py found in $InstallDir"
}
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
# MultipleInstances Parallel: schtasks /run must spawn a second --tray
# instance (ensure-service flag) even while the tray shell is running,
# so SSH recovery can revive a dead service.
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances Parallel -ExecutionTimeLimit (New-TimeSpan -Seconds 0)
Register-ScheduledTask -TaskName "FastMesh1211" -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Write-Host "Scheduled task 'FastMesh1211' registered for $InstallDir"
