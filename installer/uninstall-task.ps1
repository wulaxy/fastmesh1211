# Stop FastMesh1211 (shell + service) and remove the logon task.
foreach ($name in @("FastMesh1211", "muse-agent")) {
    schtasks /end /tn $name 2>$null
    Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue
}
# Packaged exe processes (window, tray and service share the name).
Get-Process -Name "fastmesh1211" -ErrorAction SilentlyContinue |
    Stop-Process -Force -ErrorAction SilentlyContinue
# Source-mode processes: pythonw running this app's app.py.
Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
    Where-Object {
        $_.Name -eq "pythonw.exe" -and $_.CommandLine -match "app\.py" -and
        $_.CommandLine -match "--(tray|service)"
    } | ForEach-Object {
        Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
    }
Write-Host "FastMesh1211 stopped; scheduled tasks removed (config/data kept)."
