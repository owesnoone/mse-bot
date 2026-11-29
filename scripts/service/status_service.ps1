# Check MSE service status
$nssmPath = Join-Path $PSScriptRoot "..\..\tools\nssm.exe"
$serviceName = "MSE"

& $nssmPath status $serviceName