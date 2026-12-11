# Register the logon scheduled task (normal privileges, interactive session).
# Usage: powershell -ExecutionPolicy Bypass -File install-task.ps1 [-InstallDir <path>]
param([string]$InstallDir = "$env:LOCALAPPDATA\Programs\FastMesh1211")
$exe = Join-Path $InstallDir "fastmesh1211.exe"
$appPy = Join-Path $InstallDir "app.py"
$pythonw = Join-Path $InstallDir ".venv\Scripts\pythonw.exe"
if (Test-Path $exe) {
    $action = New-ScheduledTaskAction -Execute $exe -WorkingDirectory $InstallDir
} elseif ((Test-Path $pythonw) -and (Test-Path $appPy)) {
    $action = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$appPy`"" -WorkingDirectory $InstallDir
} else {
    throw "Neither fastmesh1211.exe nor .venv\Scripts\pythonw.exe + app.py found in $InstallDir"
}
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Seconds 0)
Register-ScheduledTask -TaskName "FastMesh1211" -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Write-Host "Scheduled task 'FastMesh1211' registered for $InstallDir"
