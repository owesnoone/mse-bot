@echo off
REM ==========================================
REM TAIL_MSE.cmd - View recent logs
REM ==========================================
REM
REM Show last launcher events and service log lines
REM Useful for monitoring what's happening
REM

setlocal DisableDelayedExpansion

set DISTRO=Ubuntu-22.04

echo.
pushd "%~dp0..\.." || exit /b 2
wsl -d %DISTRO% -- bash -lc "source .venv/bin/activate && python -m tools.msectl tail --ini launcher/launcher.ini"
set "EXIT_CODE=%errorlevel%"
popd
echo.

pause
exit /b %EXIT_CODE%
