# Uninstall MSE service
$nssmPath = Join-Path $PSScriptRoot "..\..\tools\nssm.exe"
$serviceName = "MSE"

& $nssmPath stop $serviceName
& $nssmPath remove $serviceName confirm
Write-Host "MSE service uninstalled."