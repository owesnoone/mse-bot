Push-Location (Join-Path $PSScriptRoot "..\..")
try {
    & python -m tools.run_service --config config.yaml --live_lite --profile owesnoone --profiles_dir configs/profiles --prefer_file_secrets --lock_path configs/config.lock.json
    $result = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $result
