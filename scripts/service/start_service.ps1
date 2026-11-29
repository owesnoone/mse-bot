# Start MSE service
$nssmPath = Join-Path $PSScriptRoot "..\..\tools\nssm.exe"
$serviceName = "MSE"

& $nssmPath start $serviceName
Write-Host "MSE service started."