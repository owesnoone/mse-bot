@echo off
REM ========================================================================
REM MSE Stack Acceptance Test Launcher
REM ========================================================================
REM Runs automated A/B/C/D acceptance tests for the stack launcher
REM Verifies: START, PARTIAL, RECOVERY, NEW SESSION, TG alerts
REM
REM Usage:
REM   ACCEPTANCE_MSE.cmd
REM
REM Exit codes:
REM   0 = All tests PASS
REM   2 = One or more tests FAIL
REM ========================================================================

echo.
echo ========================================================================
echo MSE STACK ACCEPTANCE TEST
echo ========================================================================
echo.
echo This will run automated acceptance tests:
echo   [A] START -^> STATUS (RUNNING)
echo   [B] PARTIAL (kill TG) -^> STATUS
echo   [C] PARTIAL -^> START (recovery)
echo   [D] STOP -^> START (new run_id)
echo   [D2] TG alert run_id resolution
echo.
echo WARNING: This will START/STOP the stack multiple times.
echo          Ensure no real trading is active.
echo.
pause

cd /d "%~dp0"

echo.
echo Activating Python venv...
call .venv\Scripts\activate.bat
if errorlevel 1 (
    echo [ERROR] Failed to activate venv
    pause
    exit /b 1
)

echo.
echo Running acceptance tests via WSL...
echo.

wsl bash -c "cd /mnt/c/mse_tg_bot && source .venv/bin/activate && python -m tools.msectl acceptance --ini launcher/launcher.ini"

set RESULT=%errorlevel%

echo.
echo ========================================================================
if %RESULT%==0 (
    echo [RESULT] ALL TESTS PASSED
) else (
    echo [RESULT] SOME TESTS FAILED
    echo.
    echo Check artifacts in: artifacts/stack_acceptance_*
)
echo ========================================================================
echo.

pause
exit /b %RESULT%
