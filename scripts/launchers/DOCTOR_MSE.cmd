@echo off
REM ==========================================
REM DOCTOR_MSE.cmd - Diagnostic checks (no launch)
REM ==========================================
REM
REM Run all preflight checks without starting service
REM Useful for debugging configuration or environment issues
REM

setlocal DisableDelayedExpansion

set DISTRO=Ubuntu-22.04

echo.
pushd "%~dp0..\.." || exit /b 2
wsl -d %DISTRO% -- bash -lc "source .venv/bin/activate && python -m tools.msectl doctor --ini launcher/launcher.ini"
set "EXIT_CODE=%errorlevel%"
popd
echo.

pause
exit /b %EXIT_CODE%
