# Remove the logon scheduled task (and the pre-rename muse-agent task).
foreach ($name in @("FastMesh1211", "muse-agent")) {
    schtasks /end /tn $name 2>$null
    Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue
}
Write-Host "Scheduled tasks removed (config/data kept)."
