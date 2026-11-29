@echo off
REM ==========================================
REM START_MSE.cmd - One-click launcher for MSE LIVE-lite
REM ==========================================
REM
REM This script:
REM 1. Launches WSL Ubuntu 22.04
REM 2. Runs preflight checks (structure, env, lock, guard, snapshot)
REM 3. Starts LIVE-lite service in tmux (detached, survives shell close)
REM 4. Returns control immediately with status message
REM
REM Config is read from: launcher/launcher.ini (one-time setup)
REM
REM Requirements:
REM - WSL installed with Ubuntu-22.04 distro
REM - Python 3.10+ with venv and dependencies
REM - tmux installed in Ubuntu
REM

setlocal DisableDelayedExpansion

set DISTRO=Ubuntu-22.04

REM Verify WSL distro exists
wsl -d %DISTRO% -- ls . >nul 2>&1
if errorlevel 1 (
    echo.
    echo [ERROR] WSL distro '%DISTRO%' not found or WSL not installed
    echo.
    echo To install WSL:
    echo   1. Open PowerShell as Administrator
    echo   2. Run: wsl --install -d Ubuntu-22.04
    echo   3. Set up username/password
    echo.
    pause
    exit /b 2
)

echo.
echo [INFO] Launching MSE in WSL Ubuntu...
echo.

REM Run msectl start in WSL
pushd "%~dp0..\.." || exit /b 2
wsl -d %DISTRO% -- bash -lc "source .venv/bin/activate && python -m tools.msectl start --ini launcher/launcher.ini"

set EXIT_CODE=%errorlevel%
popd

if %EXIT_CODE% equ 0 (
    echo.
    echo [OK] MSE started successfully in tmux
    echo.
    echo Next steps:
    echo   - View logs: STATUS_MSE.cmd
    echo   - Stop: STOP_MSE.cmd
    echo   - Attach directly: wsl -d %DISTRO% -- tmux attach -t mse_live
    echo.
) else if %EXIT_CODE% equ 1 (
    echo.
    echo [INFO] MSE already running
    echo.
) else (
    echo.
    echo [ERROR] Preflight checks failed - see output above
    echo.
    echo To debug:
    echo   1. Check launcher/launcher.ini configuration
    echo   2. Run: python -m tools.msectl doctor
    echo   3. Check logs/launcher.log for detailed error messages
    echo.
)

pause
exit /b %EXIT_CODE%
