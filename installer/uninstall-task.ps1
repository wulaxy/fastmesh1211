# Stop FastMesh1211 (shell + service) and remove its logon task.
# Never kill by process name: only processes whose executable or
# command line is tied to THIS install directory are stopped.
$InstallDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$TaskName = "FastMesh1211"
schtasks /end /tn $TaskName 2>$null
Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue

$escapedDir = [regex]::Escape($InstallDir)
Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
    $exe = $_.ExecutablePath
    $cmd = $_.CommandLine
    if (-not $exe -and -not $cmd) { return $false }
    # Packaged exe launched from this install directory only.
    $packaged = $exe -and ($exe -eq (Join-Path $InstallDir "fastmesh1211.exe"))
    # Source-mode pythonw running this install's app.py with --tray/--service.
    $source = $cmd -and ($_.Name -eq "pythonw.exe") -and
        ($cmd -match [regex]::Escape((Join-Path $InstallDir "scripts\app.py"))) -and
        ($cmd -match "--(tray|service)")
    $packaged -or $source
} | ForEach-Object {
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
}
Write-Host "FastMesh1211 stopped; scheduled task removed (config/data kept)."
