# Install MSE as Windows service using NSSM
param(
    [string]$ConfigPath = "config.yaml",
    [string]$Mode = "LIVE",
    [switch]$Armed,
    [switch]$DryRun
)

$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$nssmPath = Join-Path $PSScriptRoot "..\..\tools\nssm.exe"
if (-not (Test-Path $nssmPath)) {
    Write-Host "ERROR: NSSM not found at $nssmPath"
    Write-Host "Download NSSM from https://nssm.cc/download and place nssm.exe in tools\ folder"
    exit 1
}

$pythonPath = Join-Path $projectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $pythonPath)) {
    $pythonPath = (Get-Command python).Source
    if (-not $pythonPath) {
        Write-Host "ERROR: Python not found"
        exit 1
    }
}

$serviceName = "MSE"
$args = "-m tools.run_service --config $ConfigPath --mode $Mode"
if ($Armed) { $args += " --armed" }
if ($DryRun) { $args += " --dry_run" }

# Install service
& $nssmPath install $serviceName $pythonPath $args
& $nssmPath set $serviceName AppDirectory $projectRoot
& $nssmPath set $serviceName AppStdout (Join-Path $projectRoot "logs\service_stdout.log")
& $nssmPath set $serviceName AppStderr (Join-Path $projectRoot "logs\service_stderr.log")
& $nssmPath set $serviceName AppRestartDelay 5000

# Start service
& $nssmPath start $serviceName

Write-Host "MSE service installed and started."