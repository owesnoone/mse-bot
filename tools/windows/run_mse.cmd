@echo off
setlocal
set WORKDIR=%~dp0\..\..
cd /d "%WORKDIR%"
echo [%date% %time%] Starting mse_tg_bot from %WORKDIR%
python app.py 1>>"%WORKDIR%\logs\service\stdout.log" 2>>"%WORKDIR%\logs\service\stderr.log"
