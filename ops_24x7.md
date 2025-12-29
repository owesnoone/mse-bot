# MSE Autonomous Ops Pack

## Overview
Windows service for 24/7 MSE trading with Telegram notifications.

## Manual Proof (No NSSM)

### Prerequisites
- `config.yaml` with `telegram.token` and `telegram.chat_id`
- Virtual env activated

### Test TG Notifications
```powershell
cd C:\mse_tg_bot
python -m tools.run_service --config config.yaml --mode LIVE --dry_run --armed --tg_test
```
Expected: TG receives STARTED + HEARTBEAT, exits 0.

### Full Manual Run
```powershell
cd C:\mse_tg_bot
Remove-Item .\runtime\kill -Force -ErrorAction SilentlyContinue
Remove-Item .\runtime\pause -Force -ErrorAction SilentlyContinue
python -m tools.run_service --config config.yaml --mode LIVE --dry_run --armed
```
- TG: STARTED
- In another terminal: `New-Item .\runtime\pause` -> TG: PAUSE
- `Remove-Item .\runtime\pause` -> TG: RESUME
- `New-Item .\runtime\kill` -> TG: KILL_REQUESTED + STOPPED

### Config Heartbeat Interval
- `ops.tg_heartbeat_sec: 60` in config.yaml (default 3600)
- Or env: `MSE_TG_HEARTBEAT_SEC=60`

## NSSM Service Install

### Download NSSM
Download `nssm.exe` from https://nssm.cc/download and place in `tools\nssm.exe`

### Install
```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_service.ps1
```

### Manage
- Start: `.\scripts\start_service.ps1`
- Stop: `.\scripts\stop_service.ps1`
- Status: `.\scripts\status_service.ps1`
- Uninstall: `.\scripts\uninstall_service.ps1`