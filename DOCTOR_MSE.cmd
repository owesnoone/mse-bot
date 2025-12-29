@echo off
REM ==========================================
REM DOCTOR_MSE.cmd - Diagnostic checks (no launch)
REM ==========================================
REM
REM Run all preflight checks without starting service
REM Useful for debugging configuration or environment issues
REM

setlocal enabledelayedexpansion

set DISTRO=Ubuntu-22.04

echo.
wsl -d %DISTRO% -- bash -lc "cd /mnt/c/mse_tg_bot && source .venv/bin/activate && python -m tools.msectl doctor --ini launcher/launcher.ini"
echo.

pause
