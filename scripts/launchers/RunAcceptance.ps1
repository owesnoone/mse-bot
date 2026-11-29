# Run the stack acceptance suite from this checkout.
$root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
Push-Location $root
try {
    & wsl.exe -- bash scripts/launchers/run_acceptance.sh
    $result = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $result
