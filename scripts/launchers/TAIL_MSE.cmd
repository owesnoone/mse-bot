@echo off
REM ==========================================
REM TAIL_MSE.cmd - View recent logs
REM ==========================================
REM
REM Show last launcher events and service log lines
REM Useful for monitoring what's happening
REM

setlocal enabledelayedexpansion

set DISTRO=Ubuntu-22.04

echo.
wsl -d %DISTRO% -- bash -lc "cd /mnt/c/mse_tg_bot && source .venv/bin/activate && python -m tools.msectl tail --ini launcher/launcher.ini"
echo.

pause
