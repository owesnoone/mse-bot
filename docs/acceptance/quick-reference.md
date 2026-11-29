# Acceptance Test Suite - Quick Reference

## Summary

**Commit:** 5f0d7f7  
**Feature:** Automated acceptance test suite (A/B/C/D) with diagnostics

## What Was Implemented

### 1. `tools/msectl.py` - New Command: `acceptance`

Added comprehensive test orchestration with 5 test scenarios:

- **Test A:** START → STATUS (RUNNING)
  - Verifies: session exists, processes alive, run_id valid, uptime calculable
  
- **Test B:** PARTIAL (kill TG) → STATUS
  - Verifies: service alive, TG dead, run_id unchanged
  
- **Test C:** PARTIAL → START (recovery)
  - Verifies: TG restored, service not restarted, run_id preserved
  
- **Test D:** STOP → START (new run_id)
  - Verifies: new session, new run_id different from previous
  
- **Test D2:** TG alert run_id resolution
  - Verifies: stack_meta.json has run_id, tg_notify.py can resolve

### 2. Artifact Collection

Each test run creates timestamped directory:
```
artifacts/stack_acceptance_YYYYMMDD_HHMMSS/
├── summary.json
├── test_a_stack_meta.json
├── test_a_tmux_windows.txt
├── test_b_stack_meta.json
├── test_c_stack_meta.json
└── test_d_stack_meta.json
```

### 3. Auto-Diagnostics

When tests fail, provides:
- **Diagnosis:** Root cause explanation
- **Artifacts:** Files to inspect
- **Fix Suggestions:** Minimal patches to resolve

### 4. Windows Launcher

**ACCEPTANCE_MSE.cmd**
- One-click execution from Windows
- Shows PASS/FAIL summary
- Exit code: 0=PASS, 2=FAIL

### 5. Documentation

**docs/acceptance/stack-acceptance.md**
- Test scenario details
- Troubleshooting guide
- Artifact structure
- Development notes

## Usage

### Run Tests

```cmd
REM Windows
ACCEPTANCE_MSE.cmd

REM WSL
python -m tools.msectl acceptance --ini launcher/launcher.ini
```

### Expected Output

```
======================================================================
MSE STACK ACCEPTANCE - Automated Tests
======================================================================

[TEST A] START → STATUS (RUNNING)
----------------------------------------------------------------------
  Executing: msectl start
  Result: ✅ PASS

[TEST B] PARTIAL (kill TG window)
----------------------------------------------------------------------
  Killing TG window: tg
  Result: ✅ PASS

[TEST C] PARTIAL → START (recovery)
----------------------------------------------------------------------
  Executing: msectl start (recovery)
  Result: ✅ PASS

[TEST D] STOP → START (new run_id)
----------------------------------------------------------------------
  Executing: msectl stop
  Executing: msectl start (new session)
  Result: ✅ PASS

[TEST D2] TG alert run_id resolution
----------------------------------------------------------------------
  ✓ stack_meta.json contains run_id: LIVE_20251229_185510
  Result: ✅ PASS

======================================================================
ACCEPTANCE TEST SUMMARY
======================================================================
  [A] ✅ PASS
  [B] ✅ PASS
  [C] ✅ PASS
  [D] ✅ PASS
  [D2] ✅ PASS

======================================================================
✅ ALL TESTS PASSED

Artifacts saved to: artifacts/stack_acceptance_20251229_185432
======================================================================
```

### On Failure

```
[TEST A] ❌ FAIL
    - Invalid run_id: N/A (expected LIVE_YYYYMMDD_HHMMSS)
    - started_at_utc missing in stack_meta

======================================================================
DIAGNOSTICS & FIX SUGGESTIONS
======================================================================

[Test A] START command did not establish RUNNING state
  Artifacts: test_a_stack_meta.json, test_a_tmux_windows.txt
  Suggested Fixes:
    - Check write_stack_meta() is called after tmux session creation
    - Verify run_id is generated with generate_run_id()
    - Ensure started_at_utc uses proper ISO format
    - Check tmux session/window names match launcher.ini
```

## Implementation Details

### Key Functions

**cmd_acceptance(cfg, logger)** - Main test orchestrator
- Creates artifact directory
- Executes A/B/C/D/D2 tests
- Collects artifacts
- Generates diagnostics
- Always cleans up (stops stack)

**Helper Functions:**
- `save_artifact(name, content)` - Write to artifact dir
- `get_stack_state()` - Snapshot current state
- `is_valid_run_id(run_id)` - Validate format
- `get_uptime_seconds(started_at)` - Parse uptime

### Safety Features

1. **Idempotent** - Can run multiple times safely
2. **No network** - No external API calls
3. **No trading** - Only OPS layer tested
4. **Cleanup** - Always stops stack at end
5. **Artifacts** - Full diagnostic trail

## Integration Points

### Modified Files

- [tools/msectl.py](../../tools/msectl.py) - Added `cmd_acceptance()`, updated argparse
- [ACCEPTANCE_MSE.cmd](../../scripts/launchers/ACCEPTANCE_MSE.cmd) - NEW Windows launcher
- [docs/acceptance/stack-acceptance.md](stack-acceptance.md) - NEW comprehensive docs

### Not Modified (by design)

- Trading logic: `core/*`
- Risk management: `core/risk.py`
- Execution: `core/execution/*`
- Data layer: `data/*`
- Exchange: `exchanges/*`

## Constraints

### What is Tested
✅ OPS layer lifecycle  
✅ Metadata persistence  
✅ Run ID generation  
✅ Partial recovery  
✅ Tmux session management  

### What is NOT Tested
❌ Trading logic  
❌ Network connectivity  
❌ Telegram API  
❌ Binance API  
❌ Strategy performance  

## Next Steps

### To Run Acceptance Tests

1. Ensure stack is stopped: `msectl stop`
2. Run: `ACCEPTANCE_MSE.cmd`
3. Check results: artifacts/stack_acceptance_*/summary.json

### If Tests Fail

1. Read diagnostics output
2. Inspect artifacts in artifacts/stack_acceptance_*
3. Check suggested fixes
4. Apply minimal patches to OPS layer only
5. Rerun tests

### CI/CD Integration

Add to GitHub Actions:
```yaml
- name: Stack Acceptance Tests
  run: |
    source .venv/bin/activate
    python -m tools.msectl acceptance --ini launcher/launcher.ini
  timeout-minutes: 10
```

## FAQ

**Q: How long does it take?**  
A: ~20-30 seconds

**Q: Can I run on live trading?**  
A: **NO** - Only dev/test environments

**Q: What if one test fails?**  
A: Subsequent tests may skip (B/C depend on A)

**Q: Where are artifacts?**  
A: `artifacts/stack_acceptance_YYYYMMDD_HHMMSS/`

**Q: Can I debug a specific test?**  
A: Not currently - all tests run as suite

## Related Commits

- **b1bb8fb** - FIX: Run ID generation and stack_meta tracking
- **37e3aa6** - FIX: Status detection using tmux-native pane_pid
- **bf79068** - FEATURE: Stack-aware launcher (service + TG)
- **b3153ef** - FEATURE: One-click launcher baseline

## Tags

```bash
git tag -a acceptance-suite-v1 5f0d7f7 -m "Automated acceptance test suite"
```

---

**Status:** ✅ COMPLETE  
**Ready for:** Validation testing, CI/CD integration  
**Safe for:** Dev, test, staging environments  
**Not safe for:** Production, live trading  
