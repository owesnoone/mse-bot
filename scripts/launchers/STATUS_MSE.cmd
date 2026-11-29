@echo off
REM ==========================================
REM STATUS_MSE.cmd - Check status of MSE
REM ==========================================
REM
REM This script:
REM 1. Queries running service state
REM 2. Reads run_meta.json, account_snapshot.json
REM 3. Shows uptime, equity, paused/kill flags
REM

setlocal DisableDelayedExpansion

set DISTRO=Ubuntu-22.04

echo.
pushd "%~dp0..\.." || exit /b 2
wsl -d %DISTRO% -- bash -lc "source .venv/bin/activate && python -m tools.msectl status --ini launcher/launcher.ini"
set "EXIT_CODE=%errorlevel%"
popd
echo.

pause
exit /b %EXIT_CODE%
