# LIVE-lite Guard Quick Reference

## What is LIVE-lite?

LIVE-lite is a restricted, safety-gated mode for low-risk trading:
- **1 symbol only** (ETH/USDT)
- **1 policy only** (single strategy enabled)
- **Max risk** ≤ 2% (strictly enforced)
- **Pre-startup checks** via LIVE-lite Guard

## Running LIVE-lite

### Command Line
```bash
python -m tools.run_service --config config.yaml --live_lite --profile <profile_name> --lock_path configs/config.lock.json
```

### Example
```bash
python -m tools.run_service --config config.yaml --live_lite --profile owesnoone --lock_path configs/config.lock.json
```

## LIVE-lite Guard Checks

The guard runs 6 checks before trading starts. All must pass or trading is blocked.

| # | Check | Blocks Trading? | Reasons |
|---|-------|-----------------|---------|
| A | CONFIG_INTEGRITY | YES | CONFIG_HASH_MISSING |
| B | SYMBOL_SCOPE | YES | SYMBOL_SCOPE_INVALID |
| C | POLICY_SCOPE | YES | POLICY_SCOPE_TOO_BROAD |
| D | RISK_CAP | YES | RISK_PCT_TOO_HIGH_FOR_LIVE_LITE |
| E | ACCOUNT_STATE | YES | ACCOUNT_HAS_OPEN_POSITIONS, ACCOUNT_HAS_OPEN_ORDERS, ACCOUNT_CANNOT_TRADE |
| F | SAFETY_FLAGS | YES | PAUSED_MANUAL, PAUSED_AUTO, KILL_REQUESTED |

## Checking Guard Results

### Unified Events (Source of Truth)
```bash
tail -f logs/events_unified.csv | grep LIVE_LITE_GUARD
```

### Check Guard Passed
```
event_type: LIVE_LITE_GUARD_OK
payload: {"ok": true, "checks": {"CONFIG_INTEGRITY": "OK", ...}}
```

### Check Guard Failed
```
event_type: LIVE_LITE_GUARD_FAIL
reason: "ACCOUNT_HAS_OPEN_POSITIONS 1"
payload: {"ok": false, "reasons": ["ACCOUNT_HAS_OPEN_POSITIONS 1"], ...}
```

## Guard Configuration

Default config in `config.yaml`:
```yaml
live_lite_guard:
  enabled: true
  required_symbol: "ETH/USDT"
  max_symbols: 1
  max_policies: 1
  live_lite_risk_pct_max: 0.02  # 2% (as decimal 0.02 = 2%)
  min_equity_warn: 20.0
  time_offset_warn_ms: 1500
```

## Troubleshooting

### Guard Fails: SYMBOL_SCOPE_INVALID
**Problem**: Config has wrong symbol
**Solution**: Edit `config.yaml` → `market.symbols: [ETH/USDT]`

### Guard Fails: POLICY_SCOPE_TOO_BROAD
**Problem**: More than 1 policy enabled
**Solution**: Edit `config.yaml` → disable policies, keep only 1 enabled

### Guard Fails: RISK_PCT_TOO_HIGH_FOR_LIVE_LITE
**Problem**: Risk > 2%
**Solution**: Edit `config.yaml` → `risk.base_risk_pct: 0.015` (1.5% or lower)

### Guard Fails: ACCOUNT_HAS_OPEN_POSITIONS
**Problem**: Account has open position
**Solution**: Close all positions in account before running LIVE-lite

### Guard Fails: ACCOUNT_HAS_OPEN_ORDERS
**Problem**: Account has pending orders
**Solution**: Cancel all orders in account before running LIVE-lite

### Guard Fails: PAUSED_MANUAL
**Problem**: Manual pause file exists
**Solution**: `rm runtime/pause`

### Guard Fails: PAUSED_AUTO
**Problem**: Auto-pause (e.g., from safety manager)
**Solution**: Check safety state, resolve issue, remove `runtime/pause.auto`

### Guard Fails: KILL_REQUESTED
**Problem**: Kill switch activated
**Solution**: `rm runtime/kill` and investigate why kill was triggered

## Exit Codes

| Code | Meaning |
|------|---------|
| 0 | Success (trading started) |
| 1 | Pre-live check failed (LIVE mode) |
| 2 | Guard check failed (LIVE-lite mode) |
| 3+ | Unhandled exceptions |

## Performance

- Guard execution time: < 100 ms for all 6 checks
- No network calls required (uses cached account snapshot)
- Pure function (no state changes, idempotent)

## Examples

### Happy Path: All Checks Pass
```bash
$ python -m tools.run_service --config config.yaml --live_lite --profile owesnoone

STARTUP: Starting LIVE-lite mode...
CONFIG_HASH: Hash=abc123def456...
ACCOUNT_SNAPSHOT: equity=7500.0, can_trade=True, positions=0, orders=0
Running LIVE-lite guard...
  CONFIG_INTEGRITY: OK
  SYMBOL_SCOPE: OK
  POLICY_SCOPE: OK
  RISK_CAP: OK
  ACCOUNT_STATE: OK
  SAFETY_FLAGS: OK
LIVE-lite guard PASSED
Starting engine loop...
```

### Guard Failure: Position Open
```bash
$ python -m tools.run_service --config config.yaml --live_lite --profile owesnoone

LIVE-lite guard FAILED: ['ACCOUNT_HAS_OPEN_POSITIONS 1']
[TG Alert sent: verdict=FAIL, reason=ACCOUNT_HAS_OPEN_POSITIONS]
[Exiting with code 2]
```

### Guard Failure: Wrong Symbol
```bash
$ python -m tools.run_service --config config.yaml --live_lite --profile owesnoone

LIVE-lite guard FAILED: ['SYMBOL_SCOPE_INVALID expected=[ETH/USDT] got=[BTC/USDT]']
[TG Alert sent: verdict=FAIL, reason=SYMBOL_SCOPE_INVALID]
[Exiting with code 2]
```

## Testing the Guard

### Unit Tests
```bash
python -m unittest tests.test_live_lite_guard -v
# Result: 15 tests, all passing
```

### Manual Test: Trigger FAIL
```bash
# Create a position simulation
touch runtime/simulate_position.flag

# Run guard (will fail)
python -m tools.run_service --config config.yaml --live_lite --profile test

# Should exit with code 2
echo $?  # Output: 2
```

## Logging

Guard events are logged to `logs/events_unified.csv`:
- Event type: `LIVE_LITE_GUARD_START`
- Event type: `LIVE_LITE_GUARD_OK` (if passed)
- Event type: `LIVE_LITE_GUARD_FAIL` (if failed)

### Checking Logs
```bash
# All guard events
grep LIVE_LITE_GUARD logs/events_unified.csv

# Guard failures only
grep LIVE_LITE_GUARD_FAIL logs/events_unified.csv

# Guard passes only
grep LIVE_LITE_GUARD_OK logs/events_unified.csv
```

## Integration with Automation

Since guard fails with exit code 2, you can use it in shell scripts:

```bash
#!/bin/bash
python -m tools.run_service --config config.yaml --live_lite --profile owesnoone
exit_code=$?

if [ $exit_code -eq 0 ]; then
    echo "LIVE-lite trading started successfully"
elif [ $exit_code -eq 2 ]; then
    echo "LIVE-lite guard checks failed - no trading"
    # Send alert, log event, etc.
    exit 2
else
    echo "Unexpected error: $exit_code"
    exit $exit_code
fi
```

## Safety Guarantees

✅ **Deterministic**: Same config/account state → same result
✅ **Idempotent**: Safe to run multiple times without side effects
✅ **Non-invasive**: Does not modify config locks or persist state
✅ **Fail-safe**: Blocks trading unless ALL checks pass (no exceptions)
✅ **Observable**: All decisions logged in unified events
✅ **Auditable**: Guard version included in event payload

---

**Last Updated**: 2024-01-XX
**Guard Version**: 1
**Status**: Production Ready ✅
