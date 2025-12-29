# Quick acceptance test runner
$wslPath = "C:\Windows\System32\wsl.exe"
$scriptPath = "/mnt/c/mse_tg_bot/run_acceptance.sh"

Write-Host "Running acceptance tests..." -ForegroundColor Cyan
& $wslPath bash $scriptPath
Write-Host ""
Write-Host "Exit code: $LASTEXITCODE" -ForegroundColor $(if ($LASTEXITCODE -eq 0) { "Green" } else { "Red" })
