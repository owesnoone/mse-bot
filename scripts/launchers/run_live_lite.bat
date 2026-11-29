@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0..\.." || exit /b 2
python -m tools.run_service --config config.yaml --live_lite --profile owesnoone --profiles_dir configs/profiles --prefer_file_secrets --lock_path configs/config.lock.json
set "EXIT_CODE=%errorlevel%"
popd
exit /b %EXIT_CODE%
