# MSE Stack Acceptance Testing

## Overview

The **Stack Acceptance Test Suite** automatically validates the MSE stack launcher (service + TG) through comprehensive end-to-end scenarios. It ensures that:

- Stack lifecycle (START/STOP/STATUS) works correctly
- Run ID tracking provides proper traceability for 24/7 operations
- Partial recovery restores only failed processes
- Metadata persistence survives process restarts
- TG alerts always have valid run_id

## Quick Start

### Windows

```cmd
ACCEPTANCE_MSE.cmd
```

### Linux/WSL

```bash
cd /mnt/c/mse_tg_bot
source .venv/bin/activate
python -m tools.msectl acceptance --ini launcher/launcher.ini
```

## Test Scenarios

### Test A: START → STATUS (RUNNING)

**Purpose:** Verify clean start establishes RUNNING state with valid metadata

**Steps:**
1. Stop any existing session
2. Execute `msectl start`
3. Verify:
   - Tmux session exists
   - Service window alive
   - TG window alive
   - `runtime/stack_meta.json` exists and valid
   - Run ID format: `LIVE_YYYYMMDD_HHMMSS`
   - Uptime calculable from `started_at_utc`

**Expected Result:** `✅ PASS`

**Common Failures:**
- Session does not exist → Check tmux installation, WSL distro config
- stack_meta.json missing → Verify `write_stack_meta()` is called after session creation
- Invalid run_id → Check `generate_run_id()` implementation
- Uptime parse error → Verify `started_at_utc` ISO-8601 format

---

### Test B: PARTIAL (kill TG) → STATUS

**Purpose:** Verify PARTIAL state detection when TG dies

**Steps:**
1. Kill TG window: `tmux kill-window -t mse_live:tg`
2. Check status
3. Verify:
   - Service window still alive
   - TG window dead (PARTIAL state)
   - Run ID unchanged from Test A
   - Uptime continues counting

**Expected Result:** `✅ PASS`

**Common Failures:**
- Service died → Check if service is robust (not coupled to TG lifecycle)
- TG still alive → Verify tmux kill-window command executed
- Run ID changed → Check status command doesn't rewrite stack_meta

---

### Test C: PARTIAL → START (recovery)

**Purpose:** Verify partial recovery restarts only dead process

**Steps:**
1. Execute `msectl start` while in PARTIAL state
2. Verify:
   - TG window restored
   - Service window not restarted (same PID or no restart)
   - Run ID unchanged
   - `started_at_utc` unchanged (proves service not restarted)

**Expected Result:** `✅ PASS`

**Common Failures:**
- TG not restored → Check partial recovery logic in `cmd_start()`
- Service restarted → Verify recovery path only creates missing windows
- Run ID changed → Ensure `cmd_start()` reuses existing run_id from stack_meta
- started_at_utc changed → Check partial recovery preserves timestamp

---

### Test D: STOP → START (new run_id)

**Purpose:** Verify new session generates new run_id

**Steps:**
1. Execute `msectl stop`
2. Verify session terminated
3. Execute `msectl start`
4. Verify:
   - New tmux session created
   - Both windows alive
   - Run ID is NEW (different from previous tests)
   - New `started_at_utc` timestamp

**Expected Result:** `✅ PASS`

**Common Failures:**
- Session persists after stop → Check `cmd_stop()` tmux kill-session logic
- Run ID not regenerated → Verify `cmd_start()` detects new vs recovery correctly
- Invalid run_id → Check `generate_run_id()` called in new session path

---

### Test D2: TG Alert run_id Resolution

**Purpose:** Verify TG alerts always have valid run_id

**Steps:**
1. Check `tg/tg_notify.py` exists
2. Verify `stack_meta.json` contains run_id
3. Confirm fallback chain: `stack_meta.json` → `run_meta.json` → `UNKNOWN`

**Expected Result:** `✅ PASS`

**Common Failures:**
- tg_notify.py missing → Check file exists
- stack_meta.json missing run_id → Verify `write_stack_meta()` includes run_id
- Alerts return UNKNOWN → Check `_get_run_id_from_runtime()` implementation

---

## Artifacts

All test runs create timestamped artifact directories:

```
artifacts/stack_acceptance_YYYYMMDD_HHMMSS/
├── summary.json               # Overall results
├── test_a_stack_meta.json     # State after Test A
├── test_a_tmux_windows.txt    # Tmux state after Test A
├── test_b_stack_meta.json     # State after Test B
├── test_c_stack_meta.json     # State after Test C
└── test_d_stack_meta.json     # State after Test D
```

### Artifact Structure

**summary.json:**
```json
{
  "timestamp": "20251229_185432",
  "profile": "owesnoone",
  "session": "mse_live",
  "results": {
    "A": {"pass": true, "issues": [], "run_id": "LIVE_20251229_185432"},
    "B": {"pass": true, "issues": [], "run_id": "LIVE_20251229_185432"},
    "C": {"pass": true, "issues": [], "run_id": "LIVE_20251229_185432"},
    "D": {"pass": true, "issues": [], "run_id": "LIVE_20251229_185510"},
    "D2": {"pass": true, "issues": [], "run_id": "LIVE_20251229_185510"}
  },
  "all_pass": true
}
```

**test_*_stack_meta.json:**
```json
{
  "run_id": "LIVE_20251229_185432",
  "started_at_utc": "2025-12-29T18:54:32Z",
  "tmux_session": "mse_live",
  "service_window": "mse",
  "tg_window": "tg",
  "profile": "owesnoone",
  "config_hash": "390e9050",
  "service_pane_pids": [432],
  "tg_pane_pids": [435]
}
```

---

## Diagnostics

When tests fail, the runner provides:

1. **Test ID** - Which scenario failed (A/B/C/D/D2)
2. **Diagnosis** - Root cause explanation
3. **Artifacts** - Files to inspect
4. **Fix Suggestions** - Minimal patches to resolve

### Example Diagnostic Output

```
[Test A] START command did not establish RUNNING state
  Artifacts: test_a_stack_meta.json, test_a_tmux_windows.txt
  Suggested Fixes:
    - Check write_stack_meta() is called after tmux session creation
    - Verify run_id is generated with generate_run_id()
    - Ensure started_at_utc uses proper ISO format
    - Check tmux session/window names match launcher.ini
```

---

## Exit Codes

- **0** - All tests PASS
- **2** - One or more tests FAIL

---

## Integration with CI/CD

### GitHub Actions Example

```yaml
- name: Run Acceptance Tests
  run: |
    source .venv/bin/activate
    python -m tools.msectl acceptance --ini launcher/launcher.ini
  timeout-minutes: 10
```

### Local Pre-Commit Hook

```bash
#!/bin/bash
# .git/hooks/pre-push

cd /mnt/c/mse_tg_bot
source .venv/bin/activate
python -m tools.msectl acceptance --ini launcher/launcher.ini

if [ $? -ne 0 ]; then
    echo "Acceptance tests failed. Fix before pushing."
    exit 1
fi
```

---

## Constraints

### What is Tested
- OPS layer: `tools/msectl.py`, launcher.ini, .cmd files
- UI layer: `tg/tg_notify.py` metadata resolution
- Metadata: `runtime/stack_meta.json`, `runtime/run_meta.json`
- Tmux lifecycle: session/window/pane management

### What is NOT Tested
- Trading logic (risk, execution, ledger, equity)
- Network connectivity (Binance API, Telegram API)
- Actual trading operations
- Data feed correctness
- Strategy performance

### Safety
- All tests are **idempotent** and **safe**
- No real orders placed
- No network calls required
- Cleans up after completion (stops stack)

---

## Troubleshooting

### "Session does not exist after start"

**Cause:** Tmux session creation failed

**Fix:**
1. Check tmux is installed: `tmux -V`
2. Verify WSL distro in launcher.ini matches active distro
3. Check disk space: `df -h`
4. Review launcher log: `runtime/logs/launcher.log`

### "Run ID changed during recovery"

**Cause:** Partial recovery logic regenerates run_id

**Fix:**
1. In `cmd_start()`, verify partial recovery path reads `existing_meta = read_stack_meta(cfg)`
2. Ensure `run_id = existing_meta.get('run_id')` is used when session exists
3. Only generate new run_id when `tmux_session_exists()` returns False

### "Uptime parse error"

**Cause:** Invalid `started_at_utc` format

**Fix:**
1. Check `started_at_utc` in stack_meta.json
2. Should be ISO-8601: `2025-12-29T18:54:32Z`
3. Verify `cmd_start()` uses: `datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')`
4. NOT: `.isoformat() + 'Z'` (creates invalid `+00:00Z` format)

### "TG window not restored"

**Cause:** Partial recovery doesn't recreate TG window

**Fix:**
1. In `cmd_start()`, check `if not tg_alive:` creates TG window
2. Verify tmux command: `tmux new-window -t {session}:{tg_window} -n {tg_window}`
3. Ensure tmux send-keys executed for TG start command

---

## Development Notes

### Adding New Tests

To add a new test scenario:

1. Add test function in `cmd_acceptance()` after Test D2
2. Follow pattern:
   ```python
   print(f"[TEST E] Description")
   print(f"{'-'*70}")
   
   # Execute actions
   # ...
   
   # Verify conditions
   test_e_pass = True
   test_e_issues = []
   
   if condition_failed:
       test_e_pass = False
       test_e_issues.append("Description")
   
   results['E'] = {
       'pass': test_e_pass,
       'issues': test_e_issues,
       'run_id': current_run_id
   }
   
   # Save artifacts
   save_artifact('test_e_state.json', ...)
   ```

3. Add diagnostic entry if needed:
   ```python
   if not test_e_pass:
       diagnostics.append({
           'test': 'E',
           'diagnosis': 'What went wrong',
           'artifacts': ['test_e_state.json'],
           'fixes': ['Suggestion 1', 'Suggestion 2']
       })
   ```

4. Update summary loop to include 'E'

### Modifying Artifact Collection

Artifacts are saved via `save_artifact(name, content)` helper. To add new artifacts:

```python
# JSON data
save_artifact('new_state.json', json.dumps(data, indent=2))

# Text output
save_artifact('new_output.txt', stdout_content)

# Tmux state
tmux_output = subprocess.run(['tmux', 'list-panes', '-t', session], 
                            capture_output=True, text=True)
save_artifact('tmux_panes.txt', tmux_output.stdout)
```

---

## FAQ

**Q: How long does the test suite take?**  
A: ~20-30 seconds (depends on preflight checks, process startup time)

**Q: Can I run this on a live trading system?**  
A: **NO.** This will START/STOP the stack multiple times. Only run in dev/test environments.

**Q: What if I only want to run one test?**  
A: Currently not supported. Tests are sequential and depend on each other (B depends on A, C depends on B).

**Q: Can I skip cleanup?**  
A: No. The runner always executes `cmd_stop()` at the end to leave a clean state.

**Q: Where are old artifacts stored?**  
A: All artifacts accumulate in `artifacts/stack_acceptance_*`. Delete old runs manually to save space.

---

## Related Documentation

- [One-click launcher](../history/launcher/overview.md) - One-click launcher specification
- [Stack-aware launcher](../history/launcher/phase-2-stack-aware-launcher.md) - Stack-aware multi-process spec
- [acceptance.md](README.md) - Manual acceptance criteria

---

## Change Log

### 2025-12-29 - Initial Release
- Implemented Tests A/B/C/D/D2
- Added artifact collection
- Added auto-diagnosis and fix suggestions
- Created Windows launcher: ACCEPTANCE_MSE.cmd

---

## Support

For issues or suggestions:
1. Check artifacts in `artifacts/stack_acceptance_*`
2. Review diagnostics output
3. Inspect `runtime/stack_meta.json` and `runtime/run_meta.json`
4. Check launcher log: `runtime/logs/launcher.log`
