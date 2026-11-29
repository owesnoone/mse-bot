# 🚀 One-Click MSE Launcher (Windows + WSL)

**Complete setup for launching MSE LIVE-lite with one click from Windows Desktop**

---

## 📋 Quick Start

### 1. **Initial Setup** (One-time)

The launcher reads all config from `launcher/launcher.ini`. Edit it once:

```bash
# In WSL or directly:
cat launcher/launcher.ini
```

Key settings:
- `project_dir`: Path to MSE in WSL (default: `/mnt/c/mse_tg_bot`)
- `live_lite`: Enable LIVE-lite mode (default: `true`)
- `tmux_session`: Tmux session name (default: `mse_live`)
- `force_clear_runtime`: Auto-clear pause/kill flags (default: `true`)
- `require_fresh_snapshot`: Wait for fresh account snapshot (default: `false`)

### 2. **Create Windows Shortcuts** (One-time)

Create shortcuts to these files on your Desktop:

1. **START_MSE.cmd** → `c:\mse_tg_bot\START_MSE.cmd`
   - Double-click to start LIVE-lite
   - Runs all preflight checks automatically
   - Launches service in tmux (survives shell close)

2. **STATUS_MSE.cmd** → `c:\mse_tg_bot\STATUS_MSE.cmd`
   - Shows: Running status, equity, uptime, pause/kill flags
   - Read-only (no changes)

3. **STOP_MSE.cmd** → `c:\mse_tg_bot\STOP_MSE.cmd`
   - Graceful shutdown with kill flag
   - Waits up to 10 seconds for clean exit

4. **DOCTOR_MSE.cmd** (optional)
   - Run all preflight checks without starting
   - Useful for debugging configuration issues

5. **TAIL_MSE.cmd** (optional)
   - Show last launcher and service events
   - Useful for monitoring

---

## ✅ What "One Click" Does

### START_MSE.cmd:

```
┌─────────────────────────────────────────┐
│   PREFLIGHT CHECKS (auto-verify):       │
├─────────────────────────────────────────┤
│ ✓ Project structure (files exist)       │
│ ✓ Python env (imports available)        │
│ ✓ Runtime flags (pause/kill cleared)    │
│ ✓ Config integrity (lock hash valid)    │
│ ✓ Guard check (exchange API OK)         │
│ ✓ Snapshot freshness (if required)      │
├─────────────────────────────────────────┤
│   LAUNCH:                               │
├─────────────────────────────────────────┤
│ • Start tmux session (mse_live)         │
│ • Run python -m tools.run_service       │
│ • Save launcher_status.json             │
│ • Return control immediately            │
└─────────────────────────────────────────┘
```

**Output:**
- ✅ STARTED OK: service runs 24/7 in tmux
- ⚪ ALREADY RUNNING: dedup protection
- ❌ FAIL: detailed reason + recommendation in launcher.log

### STATUS_MSE.cmd:

Reads from runtime files and shows human format:

```
==================================================
MSE STATUS
==================================================
Running:           🟢 YES / ❌ NO
Mode:              LIVE_LITE
Run ID:            LIVE_20251229_170317
Tmux session:      mse_live
Uptime:            03:12:44
Equity:            317.23
Free margin:       300.00
Paused:            ❌ NO / ⏸️  YES
Kill flag:         ❌ NO / 🛑 YES
Last snapshot age: 8s
==================================================
```

### STOP_MSE.cmd:

```
1. Create runtime/kill flag
2. Wait 5-10 seconds
3. Service sees kill flag and exits gracefully
4. Clear kill flag
5. Done
```

---

## 🔍 Files & Directories

```
c:\mse_tg_bot\
├── launcher/
│   └── launcher.ini              ← ALL CONFIG HERE
├── START_MSE.cmd                 ← Create shortcut to this
├── STOP_MSE.cmd                  ← Create shortcut to this
├── STATUS_MSE.cmd                ← Create shortcut to this
├── DOCTOR_MSE.cmd                ← Create shortcut to this
├── TAIL_MSE.cmd                  ← Create shortcut to this
│
├── tools/
│   ├── msectl.py                 ← Main launcher CLI
│   └── run_service.py            ← Service that actually runs
│
├── logs/
│   └── launcher.log              ← All launcher events go here
│
└── runtime/
    ├── launcher_status.json      ← Current run metadata
    ├── pause                     ← Flag: service paused
    ├── kill                      ← Flag: service should stop
    └── account_snapshot.json     ← Latest account state
```

---

## 🛠️ msectl Commands

All commands available via CLI:

```bash
# From WSL:
cd /mnt/c/mse_tg_bot
source .venv/bin/activate

# Start preflight checks + launch
python -m tools.msectl start --ini launcher/launcher.ini

# Check current status
python -m tools.msectl status --ini launcher/launcher.ini

# Stop service gracefully
python -m tools.msectl stop --ini launcher/launcher.ini

# Run checks without launching
python -m tools.msectl doctor --ini launcher/launcher.ini

# View last events
python -m tools.msectl tail --ini launcher/launcher.ini

# Get help
python -m tools.msectl help
```

---

## 📋 Preflight Checks Explained

### A) **Project Structure**
- Verifies: `config.yaml`, `tools/run_service.py`, `configs/config.lock.json` exist
- Fails if: Core files missing
- Action: None (fail only)

### B) **Environment**
- Verifies: Python can import: `yaml`, `psutil`, `aiogram`, `ccxt`
- Fails if: Missing packages
- Action: `pip install -r requirements.txt`

### C) **Runtime Flags**
- Reads: `runtime/pause`, `runtime/kill`, etc.
- If `force_clear_runtime=true`: Auto-deletes stale flags
- If `force_clear_runtime=false`: Fails if any found
- Action: Set `force_clear_runtime=true` in launcher.ini

### D) **Config Integrity**
- Reads: `configs/config.lock.json`
- Verifies: JSON valid + contains `resolved_config_hash` field
- Fails if: Hash field missing or file corrupted
- Action: Run `python -m tools.config_integrity --update_lock` in REPLAY mode

### E) **Guard Check**
- Runs: `python -m tools.live_lite_guard --config config.yaml --profile owesnoone`
- Verifies: Exchange API reachable, keys valid, markets available
- Fails if: API error or timeout
- Action: Check internet, API keys, Binance status

### F) **Snapshot Freshness** (if enabled)
- Reads: `runtime/account_snapshot.json`
- Checks: Timestamp <= `max_snapshot_staleness_sec` (default 300s)
- Fails if: Snapshot stale or missing
- Action: Wait for LIVE to run and capture snapshot, or disable this check

---

## ⚙️ Configuration (launcher.ini)

Edit once, then forget:

```ini
[mse]
project_dir=/mnt/c/mse_tg_bot              # WSL path to project
venv_activate=.venv/bin/activate           # Venv activation script
python=python                               # Python executable
config=config.yaml                          # Main config file
profile=owesnoone                           # Profile for secrets
profiles_dir=configs/profiles               # Profiles directory
lock_path=configs/config.lock.json          # Lock file
prefer_file_secrets=true                    # Use file-based API keys

[mode]
live_lite=true                              # Enable LIVE-lite
tmux_session=mse_live                       # Tmux session name
force_clear_runtime=true                    # Auto-clear pause/kill

[checks]
require_lock=true                           # Require valid lock
run_guard=true                              # Run guard check
run_pre_live_check=true                     # (reserved)
require_fresh_snapshot=false                # Require fresh snapshot
run_smoke=false                             # (reserved)
run_tests=false                             # (reserved)

[paths]
runtime_dir=runtime                         # Runtime directory
events_csv=logs/events_unified.csv          # Events log
service_log=logs/service.log                # Service log
launcher_log=logs/launcher.log              # Launcher log
launcher_status=runtime/launcher_status.json # Status tracking

[safety]
max_snapshot_staleness_sec=300              # Max snapshot age
max_heartbeat_staleness_sec=60              # Max heartbeat age
```

---

## 🔒 Safety Features

### Dedup Protection
- If tmux session already exists: `msectl start` returns ALREADY RUNNING
- No accidental second instance

### Graceful Shutdown
- `msectl stop` creates `runtime/kill` flag
- Service monitoring sees flag and exits cleanly (no SIGKILL)
- Waits up to 10 seconds
- Clears flag after

### Force Clear Runtime
- If `force_clear_runtime=true`: Auto-deletes old pause/kill flags on start
- Prevents stale flags blocking launches
- If `force_clear_runtime=false`: Requires manual cleanup

### No Auto-Updates
- Launcher **never** auto-updates lock
- Never auto-changes risk or mode
- Only reads config, never modifies it

---

## 📊 Logging & Debugging

### logs/launcher.log

Every action logged with timestamp and recommendation:

```
2025-12-29T17:50:53+00:00Z INFO START: === PREFLIGHT CHECKS ===
2025-12-29T17:50:53+00:00Z INFO PROJECT_STRUCT: checking...
2025-12-29T17:50:53+00:00Z INFO PROJECT_STRUCT: OK
2025-12-29T17:51:01+00:00Z INFO GUARD: running live_lite_guard...
2025-12-29T17:51:01+00:00Z INFO GUARD: OK
2025-12-29T17:51:01+00:00Z INFO START: === LAUNCHING IN TMUX ===
2025-12-29T17:51:01+00:00Z INFO START: OK - service started in tmux
```

Failures include recommendations:

```
2025-12-29T17:50:18+00:00Z FAIL SNAPSHOT: snapshot stale (age=1201s max=300s) 
  | Fix: check if LIVE is running and heartbeating
```

### runtime/launcher_status.json

Metadata about current run:

```json
{
  "ts_start_utc": "2025-12-29T17:51:01Z",
  "mode": "LIVE_LITE",
  "tmux_session": "mse_live",
  "config": "config.yaml",
  "profile": "owesnoone"
}
```

Used by `STATUS` command to show uptime and run info.

---

## 🎯 Common Scenarios

### Scenario 1: Fresh Start

```powershell
# Windows Desktop
Double-click START_MSE.cmd

# You'll see:
# ✅ STARTED OK: tmux attach -t mse_live
# 💾 Check status with: python -m tools.msectl status
# 🛑 Stop with: python -m tools.msectl stop

# Done! Service runs in background.
```

### Scenario 2: Check Status Without Stopping

```powershell
# Windows Desktop
Double-click STATUS_MSE.cmd

# You'll see:
# Running: 🟢 YES
# Uptime: 03:12:44
# Equity: 317.23
# ... etc
```

### Scenario 3: Service Won't Start

```powershell
# Windows Desktop
Double-click DOCTOR_MSE.cmd

# Check output:
# ❌ Failed checks:
#    - Config integrity
#    - Snapshot freshness

# Fix recommendations shown.
# Or check: logs/launcher.log
```

### Scenario 4: Debug Config Issues

```bash
# In WSL:
tail -50 /mnt/c/mse_tg_bot/logs/launcher.log

# Shows exactly where check failed and how to fix
```

---

## 🚨 Troubleshooting

### "WSL distro not found"
- WSL not installed or Ubuntu-22.04 missing
- Fix: `wsl --install -d Ubuntu-22.04` in PowerShell (admin)

### "Project structure check failed"
- Missing core files
- Fix: Verify `config.yaml`, `tools/run_service.py` exist in `/mnt/c/mse_tg_bot/`

### "Guard check failed"
- Exchange API unreachable or invalid keys
- Fix: Check internet, API keys in `configs/profiles/owesnoone.yaml`

### "Config integrity failed"
- Lock file corrupted or outdated
- Fix (in WSL):
  ```bash
  cd /mnt/c/mse_tg_bot
  source .venv/bin/activate
  python -m tools.config_integrity --update_lock --config config.yaml
  ```

### "Snapshot stale"
- Last account snapshot too old (> 300s by default)
- Fix: Either:
  1. Disable in launcher.ini: `require_fresh_snapshot=false`
  2. Let LIVE run first to generate fresh snapshot
  3. Increase timeout: `max_snapshot_staleness_sec=600`

### "Service runs but doesn't do anything"
- Service may be waiting for Telegram or other config
- Check: `wsl -- tmux attach -t mse_live` to see actual output
- Or: Check `logs/service.log` for errors

---

## 📞 Advanced Usage

### Attach to Tmux Session (for debugging)

```bash
# From Windows PowerShell:
wsl -- tmux attach -t mse_live

# In tmux, you'll see live service output
# Ctrl-C to exit (won't kill service, just detach)
```

### View Last Service Logs

```bash
# From Windows PowerShell:
wsl -- bash -lc "tail -100 /mnt/c/mse_tg_bot/logs/service.log"
```

### Manually Stop (if STOP_MSE.cmd fails)

```bash
# From Windows PowerShell:
wsl -- bash -lc "kill -9 \$(pgrep -f 'run_service') 2>/dev/null || true"
```

### Check Running Process

```bash
# From Windows PowerShell:
wsl -- bash -lc "ps aux | grep run_service | grep -v grep"
```

---

## ✨ Summary

| Action | Command | When |
|--------|---------|------|
| Start LIVE-lite | `START_MSE.cmd` | Morning or after config change |
| Check status | `STATUS_MSE.cmd` | Anytime (no changes) |
| Stop service | `STOP_MSE.cmd` | Need to pause trading |
| Debug issues | `DOCTOR_MSE.cmd` | Service won't start |
| View logs | `TAIL_MSE.cmd` | See recent events |

**That's it!** Everything else is automatic. 🎉

---

*Version: 1.0 | Updated: 2025-12-29 | For MSE LIVE-lite with WSL Ubuntu 22.04*
