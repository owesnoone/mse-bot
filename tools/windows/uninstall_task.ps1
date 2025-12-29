$ErrorActionPreference = "Stop"
$taskName = "MSE_TG_BOT"
if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
    Write-Output "Uninstalled task $taskName"
} else {
    Write-Output "Task $taskName not found"
}
