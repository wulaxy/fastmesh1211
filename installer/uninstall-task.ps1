# Remove the logon scheduled task and stop the service process.
schtasks /end /tn muse-agent 2>$null
Unregister-ScheduledTask -TaskName "muse-agent" -Confirm:$false -ErrorAction SilentlyContinue
Write-Host "Scheduled task 'muse-agent' removed (config/data kept)."
