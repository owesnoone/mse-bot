$ErrorActionPreference = "Stop"

$taskName = "MSE_TG_BOT"
$workdir = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$scriptPath = Join-Path $workdir "tools\windows\run_mse.cmd"
$logDir = Join-Path $workdir "logs\service"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

if (-Not (Test-Path $scriptPath)) {
    Write-Error "Launcher not found: $scriptPath"
    exit 1
}

$action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$scriptPath`""
$triggerBoot = New-ScheduledTaskTrigger -AtStartup
$triggerLogon = New-ScheduledTaskTrigger -AtLogOn
$settings = New-ScheduledTaskSettingsSet -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit (New-TimeSpan -Hours 24)

if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
}

Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $triggerBoot, $triggerLogon -Settings $settings -RunLevel Highest -Description "MSE TG Bot 24/7"

Write-Output "Installed task $taskName (workdir=$workdir)"
