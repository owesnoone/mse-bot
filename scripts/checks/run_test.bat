@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0..\.." || exit /b 2
".venv\Scripts\python.exe" tools\run_service.py --config config.yaml --mode REPLAY --dry_run
set "EXIT_CODE=%errorlevel%"
popd
exit /b %EXIT_CODE%
