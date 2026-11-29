@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0..\.." || exit /b 2
wsl -- bash scripts/launchers/run_acceptance.sh
set "EXIT_CODE=%errorlevel%"
popd
exit /b %EXIT_CODE%
