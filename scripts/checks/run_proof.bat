@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0..\.." || exit /b 2
python tools/run_service.py --config config.yaml --mode LIVE --dry_run --armed
set "EXIT_CODE=%errorlevel%"
popd
exit /b %EXIT_CODE%
