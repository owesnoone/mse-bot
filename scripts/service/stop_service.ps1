# Stop MSE service
$nssmPath = Join-Path $PSScriptRoot "..\..\tools\nssm.exe"
$serviceName = "MSE"

& $nssmPath stop $serviceName
Write-Host "MSE service stopped."