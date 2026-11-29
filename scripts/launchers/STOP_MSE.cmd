@echo off
REM ==========================================
REM STOP_MSE.cmd - Graceful shutdown of MSE
REM ==========================================
REM
REM This script:
REM 1. Sends kill flag to running MSE service
REM 2. Waits for graceful shutdown (up to 10 seconds)
REM 3. Reports status
REM

setlocal DisableDelayedExpansion

set DISTRO=Ubuntu-22.04

echo.
echo [INFO] Stopping MSE service...
echo.

pushd "%~dp0..\.." || exit /b 2
wsl -d %DISTRO% -- bash -lc "source .venv/bin/activate && python -m tools.msectl stop --ini launcher/launcher.ini"

set EXIT_CODE=%errorlevel%
popd

if %EXIT_CODE% equ 0 (
    echo.
    echo [OK] MSE stopped
    echo.
) else (
    echo.
    echo [WARNING] MSE may still be running
    echo.
    echo To stop manually, attach to tmux:
    echo   wsl -d %DISTRO% -- tmux attach -t mse_live
    echo   (Ctrl-C to kill)
    echo.
)

pause
exit /b %EXIT_CODE%
