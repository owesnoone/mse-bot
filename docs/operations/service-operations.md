# MSE 24/7 Ops (Stage 11)

## Overview
MSE Stage 11 adds 24/7 hardening and autonomous execution capabilities. The system can run continuously with crash recovery, safety guards, and operational monitoring.

## Startup
Run the service:
```bash
python -m tools.run_service --config config.yaml --mode LIVE
```

For dry-run:
```bash
python -m tools.run_service --config config.yaml --mode LIVE --dry_run
```

## States
- **RUNNING**: Normal operation, trades can open
- **PAUSED**: No new trades, monitoring continues (e.g., on errors)
- **KILLED**: Full stop, requires manual reset

## Reset from KILLED
Delete `runtime/runtime_state.json` or edit to set state to "RUNNING".

## Heartbeat
Read `runtime/heartbeat.json` for current status:
- ts, mode, armed, symbol, policies, open_positions, risk_pct, dd_pct, uptime_sec, config_hash

## Config Integrity
Config hash is computed and saved on first run. Subsequent runs check for changes and prevent start if modified.

## Single Instance
Prevents multiple instances via `mse.lock`.

## Emergency Commands
Create files to trigger:
- `runtime/kill`: Close position, disarm, exit
- `runtime/pause`: Hold, no new opens

## Restart Safety
On restart, rehydrates trade state, validates no phantom positions.

## Log Rotation
Automatically rotates logs in `logs/replay_pack/`, `logs/shadow/`, `logs/runtime/` keeping last 10.

## Disk Guard
Pauses if free disk < 1GB.

## Event Completeness
All LIVE actions emit unified events in `logs/events_unified.csv`.

## Rollback Integration
Auto-rollback triggers pause if performance degrades post-merge.