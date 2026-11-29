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

setlocal enabledelayedexpansion

set DISTRO=Ubuntu-22.04

echo.
wsl -d %DISTRO% -- bash -lc "cd /mnt/c/mse_tg_bot && source .venv/bin/activate && python -m tools.msectl status --ini launcher/launcher.ini"
echo.

pause
