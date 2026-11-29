# MSE INTEGRITY SUITE 🛡️

**Zero-Hole Guarantee System**: No assumptions, no silent failures, one source of truth.

---

## OVERVIEW

The MSE Integrity Suite is a **3-level defense system** that ensures MSE trading infrastructure has **NO HOLES**:

```
┌─────────────────────────────────────────────────────┐
│ Level A: PRE-START GATE (GO/NO_GO)                 │
│ ▸ Must PASS before LIVE/LIVE-lite starts           │
│ ▸ audit_all.py + pre_live_check + guard            │
└─────────────────────────────────────────────────────┘
                      │ PASS ✅
                      ▼
┌─────────────────────────────────────────────────────┐
│ Level B: RUNTIME HEALTH LOOP (PASS/WARN/FAIL)      │
│ ▸ Monitors system every 300s                        │
│ ▸ Auto-pause on FAIL                                │
│ ▸ health_monitor.py                                 │
└─────────────────────────────────────────────────────┘
                      │ (continuous)
                      ▼
┌─────────────────────────────────────────────────────┐
│ Level C: POST-RUN FORENSICS (PASS/FAIL)            │
│ ▸ Validates historical log integrity               │
│ ▸ Detects phantom trades, duplicates, drifts       │
│ ▸ forensics_check.py                                │
└─────────────────────────────────────────────────────┘
```

---

## ARCHITECTURE

### Components

#### 1. **audit_all.py** - Unified Orchestrator ✅

**Purpose**: Single entry point that aggregates all critical checks.

**Checks Performed**:
- PRE_LIVE_CHECK (ops, account, ledger, risk, replay, execution, control)
- LIVE_LITE_GUARD_SELFTEST (config integrity, symbol/policy/risk scope, account state, safety flags)
- ACCOUNT_SNAPSHOT (freshness, can_trade, equity)
- LEDGER_SANITY (exists, recent entries)
- RECONCILE_DRIFT (no HARD drifts)
- PACK_AUDIT (verdict from replay packs)
- REPLAY_AUDIT (verdict from policy replays)
- EXECUTION_INVARIANTS (no duplicate action_ids)
- OPS_SANITY (lock, heartbeat, kill flags)

**Outputs**:
- `logs/audit_all.json` - Full report with all check results
- Unified event: `AUDIT_ALL` (verdict + reasons)
- TG alert (dedupe by verdict)
- Exit code: 0=PASS, 1=FAIL, 2=ERROR

**Usage**:
```bash
python tools/audit_all.py --config config.yaml \
    --profile owesnoone \
    --profiles_dir configs/profiles \
    --prefer_file_secrets \
    --lock_path configs/config.lock.json
```

**Verdict Logic**:
- **PASS**: All critical checks = PASS
- **FAIL**: Any critical check = FAIL or ERROR
- **NO_DATA**: Critical data missing (e.g., pack_audit.json not found)

**Critical Checks** (must PASS):
- PRE_LIVE_CHECK
- LIVE_LITE_GUARD_SELFTEST
- ACCOUNT_SNAPSHOT
- RECONCILE_DRIFT
- EXECUTION_INVARIANTS
- OPS_SANITY

**Non-Critical Checks** (ERROR blocks, but FAIL/WARN don't):
- PACK_AUDIT
- REPLAY_AUDIT
- LEDGER_SANITY

---

#### 2. **forensics_check.py** - Log Integrity Validator 🔍

**Purpose**: Post-run forensic analysis of historical logs.

**Checks Performed**:
1. **Phantom Trades**: TP/SL/MFE/MAE without OPEN_EXECUTED
2. **Sequence Validity**: OPEN → CLOSE ordering
3. **Dedup Validity**: No duplicate action_ids in EXECUTED events
4. **One-Position Rule**: No overlapping positions on same symbol
5. **Ledger Integrity**: Append-only, no backdated entries
6. **Equity Monotonic Time**: ts_utc strictly increasing
7. **Config Hash Consistency**: No config_hash changes during LIVE run

**Outputs**:
- `logs/forensics_report.json` - Violation details
- Unified event: `FORENSICS_REPORT`
- Exit code: 0=PASS, 1=FAIL, 2=ERROR

**Usage**:
```bash
python tools/forensics_check.py \
    --events logs/events_unified.csv \
    --ledger logs/ledger.csv \
    --equity logs/equity_curve.csv \
    --run_id LIVE_20251229_150144
```

**Violation Format**:
```json
{
  "category": "PHANTOM_TRADE",
  "description": "Event TP_HIT references action_id=abc without OPEN_EXECUTED",
  "context": {"event": {...}},
  "ts_utc": "2025-12-29T13:00:00+00:00"
}
```

---

#### 3. **health_monitor.py** - Runtime Health Checker 🫀

**Purpose**: Continuous health monitoring during live operation.

**Checks Performed** (every 300s):
1. **Heartbeat Freshness**: Not stale (< 900s)
2. **Account Snapshot**: Fresh (< 300s) + can_trade=True
3. **Reconcile Drift**: No HARD drifts
4. **Ledger/Equity Freshness**: Not stale (< 24h)
5. **Events Growth**: File updated recently (< 1h)
6. **Time Offset**: Server time sync (< 5s)
7. **Control Flags**: No kill flags set
8. **Dedupe Sentinel**: No duplicate OPEN_EXECUTED action_ids

**Verdict**:
- **PASS**: All checks OK
- **WARN**: Non-critical issues (stale ledger, time offset)
- **FAIL**: Critical issues (heartbeat stale, cannot trade, duplicate opens, kill flag)

**Actions on FAIL**:
1. Emit `HEALTH_FAIL` event
2. Send TG alert (dedupe)
3. Auto-pause:
   - Create `runtime/pause.auto`
   - Create `runtime/pause`
   - Call `safety.pause("Health check failed")`

**Integration** (run_service.py):
```python
from core.health_monitor import HealthMonitor

# Initialize
health_monitor = HealthMonitor(config, clients, ledgers, equity_curves)

# In main loop (every 300s)
verdict, reasons, metrics = health_monitor.check()
if verdict == "FAIL":
    # Auto-pause + alert
    emit_event({'event_type': 'HEALTH_FAIL', 'reason': ' | '.join(reasons), ...})
    notifier.send_alert({'type': 'HEALTH', 'verdict': 'FAIL', 'reasons': reasons})
    pathlib.Path('runtime/pause.auto').touch()
    safety.pause("Health check failed")
elif verdict == "WARN":
    # Alert only (dedupe)
    emit_event({'event_type': 'HEALTH_WARN', 'reason': ' | '.join(reasons), ...})
    notifier.send_alert({'type': 'HEALTH', 'verdict': 'WARN', 'reasons': reasons})
```

---

#### 4. **Freshness Gate** - Audit_All 2-Hour Rule ⏱️

**Purpose**: Ensure audit_all is recent and PASS before LIVE-lite starts.

**Rules**:
- `logs/audit_all.json` must exist
- `verdict` must be `"PASS"`
- `ts_utc` must be < 2 hours old

**Integration** (run_service.py, before guard):
```python
if args.live_lite:
    # Check audit_all freshness
    audit_all_path = Path('logs/audit_all.json')
    if audit_all_path.exists():
        with open(audit_all_path, 'r') as f:
            audit_data = json.load(f)
        
        audit_verdict = audit_data.get('verdict', 'UNKNOWN')
        audit_ts_str = audit_data.get('ts_utc', '')
        audit_ts = datetime.fromisoformat(audit_ts_str)
        audit_age = (datetime.now(timezone.utc) - audit_ts).total_seconds()
        
        if audit_verdict != 'PASS' or audit_age > 7200:
            # BLOCK START
            emit_event({'event_type': 'LIVE_LITE_FRESHNESS_GATE_FAIL', ...})
            notifier.send_alert({'type': 'FRESHNESS_GATE', 'verdict': 'FAIL', ...})
            sys.exit(2)
```

**Recommended Workflow**:
```bash
# 1. Run audit_all
python tools/audit_all.py --config config.yaml --profile owesnoone ...
# Verify: PASS

# 2. Launch LIVE-lite (within 2 hours)
python -m tools.run_service --config config.yaml --live_lite --profile owesnoone ...
# Freshness gate → PASS
# Guard → PASS
# Main loop starts
```

---

## EVENT CATALOG

### Critical Events (Must Emit)

| Event Type | When | Payload |
|------------|------|---------|
| `AUDIT_ALL` | audit_all.py completes | `verdict`, `reasons`, `critical_checks` |
| `LIVE_LITE_FRESHNESS_GATE_FAIL` | audit_all too old or not PASS | `audit_verdict`, `audit_age_sec` |
| `LIVE_LITE_GUARD_START` | Guard starts checking | `config_hash`, `symbol_scope`, `risk_pct`, `checks` |
| `LIVE_LITE_GUARD_OK` | Guard passes | `config_hash`, `checks`, `snapshot` |
| `LIVE_LITE_GUARD_FAIL` | Guard fails | `config_hash`, `reasons`, `checks`, `snapshot` |
| `HEALTH_WARN` | Health check warning | `verdict`, `reasons`, `metrics` |
| `HEALTH_FAIL` | Health check failure | `verdict`, `reasons`, `metrics` |
| `FORENSICS_REPORT` | Forensics completes | `verdict`, `violation_count` |
| `CONFIG_HASH` | Config resolved | `hash`, `sanitized_config` |
| `PRE_LIVE_CHECK` | Pre-live check completes | `verdict`, `reasons` |

---

## TELEGRAM ALERTS

### 3 Alert Types (Dedupe)

#### 🟢 PASS
```
🟢 SYSTEM PASS | All integrity checks OK
```

**Triggers**:
- `audit_all` verdict = PASS

**Dedupe Key**: `audit_all_PASS`

---

#### 🟠 WARN
```
🟠 SYSTEM WARN | reason=LEDGER_STALE | action=monitor
```

**Triggers**:
- `audit_all` verdict = NO_DATA
- `health_monitor` verdict = WARN

**Dedupe Keys**:
- `audit_all_NO_DATA`
- `health_warn`

---

#### 🚨 FAIL
```
🚨 SYSTEM FAIL | reason=HEARTBEAT_STALE | action=auto-pause
```

**Triggers**:
- `audit_all` verdict = FAIL
- `health_monitor` verdict = FAIL
- `freshness_gate` fail
- `live_lite_guard` fail

**Dedupe Keys**:
- `audit_all_FAIL`
- `health_fail`
- No dedupe for gate/guard (always alert)

---

## ACCEPTANCE CRITERIA 🏁

The system has **NO HOLES** if:

### ✅ Level A (Pre-Start)

1. **Config Integrity**: Lock file hash verified
2. **Freshness Gate**: audit_all PASS + < 2h old
3. **Guard Gate**: All 6 checks (+ 2 warnings) PASS
4. **Pre-Live Gate**: All 7 modules OK

**Result**: Cannot start LIVE/LIVE-lite without all PASS.

---

### ✅ Level B (Runtime)

1. **Health Loop**: Checks every 300s
2. **Auto-Pause**: FAIL triggers pause + alert
3. **Dedupe Sentinel**: Duplicate OPEN_EXECUTED → immediate FAIL

**Result**: System self-monitors and auto-pauses on critical issues.

---

### ✅ Level C (Post-Run)

1. **Forensics**: Detects all 7 violation types
2. **No Phantom Trades**: Every outcome has OPEN_EXECUTED
3. **No Duplicates**: action_id unique in EXECUTED events
4. **Append-Only**: Ledger/equity timestamps monotonic
5. **Config Stability**: config_hash unchanging during LIVE

**Result**: Historical logs provably valid, no hidden corruption.

---

## ARTIFACTS (Standard Locations)

| Artifact | Path | Format | When |
|----------|------|--------|------|
| Audit Report | `logs/audit_all.json` | JSON | After audit_all |
| Forensics Report | `logs/forensics_report.json` | JSON | After forensics_check |
| Pre-Live Check | `logs/pre_live_check.json` | JSON | After pre_live_check |
| Pack Audit | `logs/pack_audit_summary.json` | JSON | After replay pack audit |
| Replay Audit | `logs/replay_audit.json` | JSON | After policy replay audit |
| Config Lock | `configs/config.lock.json` | JSON | After config_integrity --update |

**Write Rules**:
- Atomic: temp file + `os.replace()`
- Encoding: UTF-8, no BOM
- Format: JSON with 2-space indent

---

## USAGE EXAMPLES

### Example 1: Daily Pre-LIVE Checklist

```bash
# 1. Verify zero-state
python check_zero_state.py
# ✅ positions=0, orders=0, can_trade=True

# 2. Run full audit
python tools/audit_all.py --config config.yaml --profile owesnoone ...
# ✅ SYSTEM PASS | All 9 checks OK

# 3. (Optional) Run forensics on yesterday's logs
python tools/forensics_check.py --run_id LIVE_20251228_100000
# ✅ FORENSICS PASS | 0 violations

# 4. Launch LIVE-lite
python -m tools.run_service --config config.yaml --live_lite --profile owesnoone ...
# ✅ Freshness gate PASS
# ✅ Guard PASS
# ✅ Main loop starts
```

---

### Example 2: Investigate HEALTH_FAIL Alert

```text
TG Alert: 🚨 SYSTEM FAIL | reason=HEARTBEAT_STALE | action=auto-pause
```

**Steps**:
1. Check `logs/events_unified.csv` for `HEALTH_FAIL` event
2. Read `payload` → `reasons` + `metrics`
3. Inspect `logs/heartbeat_log.csv` last entry age
4. If stale: check if service crashed / network issue
5. Fix issue → remove `runtime/pause` → service resumes

---

### Example 3: Forensics Detects Phantom Trade

```bash
python tools/forensics_check.py --run_id LIVE_20251229_150144
```

**Output**:
```
🚨 FORENSICS FAIL
   1 violations detected:
   - PHANTOM_TRADE: Event TP_HIT references action_id=action_123 without OPEN_EXECUTED
```

**Investigation**:
1. Open `logs/forensics_report.json`
2. Find violation `context` → event details
3. Search `events_unified.csv` for `action_123`
4. Determine:
   - Restart interrupted OPEN_EXECUTED?
   - Logic bug created TP without open?
   - Dedup failure?
5. Fix root cause → re-run forensics → verify PASS

---

## TROUBLESHOOTING

### Problem: audit_all FAIL with "HEARTBEAT_STALE"

**Cause**: Heartbeat file not updated recently (> 15 min).

**Fix**:
1. Check if service running: `tasklist | findstr python`
2. Check heartbeat file: `Get-Content logs\heartbeat_log.csv -Tail 1`
3. If service not running: restart
4. If service running but heartbeat stale: investigate hang (check CPU, disk I/O)

---

### Problem: FRESHNESS_GATE blocks LIVE-lite start

**Cause**: `audit_all.json` is > 2 hours old or verdict != PASS.

**Fix**:
```bash
# Re-run audit_all
python tools/audit_all.py --config config.yaml --profile owesnoone ...
# If PASS, retry LIVE-lite launch
```

---

### Problem: HEALTH_FAIL triggers auto-pause repeatedly

**Cause**: Underlying issue not resolved (e.g., account suspended, network down).

**Fix**:
1. Read `HEALTH_FAIL` event payload → identify failing check
2. Fix root cause (e.g., restore network, contact exchange)
3. Remove `runtime/pause.auto` + `runtime/pause`
4. Service resumes → health check PASS

---

### Problem: Forensics detects DUPLICATE_ACTION_ID

**Cause**: Restart created new OPEN_EXECUTED with same action_id.

**Fix**:
1. Review dedup logic in `execution.py`
2. Ensure action_id includes run_id or restart counter
3. Add unit test to verify action_id uniqueness across restarts
4. Re-deploy + verify forensics PASS

---

## DEVELOPMENT NOTES

### Adding New Check to audit_all

1. Create check function:
   ```python
   def check_my_module() -> Dict[str, Any]:
       try:
           # Perform check
           reasons = []
           if bad_condition:
               reasons.append("MY_ERROR")
           verdict = "PASS" if not reasons else "FAIL"
           return check_result("MY_MODULE", verdict, reasons)
       except Exception as e:
           return check_result("MY_MODULE", "ERROR", [f"Exception: {str(e)}"])
   ```

2. Add to `main()`:
   ```python
   checks.append(check_my_module())
   ```

3. Update `aggregate_verdict()` critical_checks list if needed

4. Write unit test in `tests/test_audit_all.py`

---

### Adding New Forensics Check

1. Add method to `ForensicsChecker`:
   ```python
   def check_my_invariant(self) -> None:
       for event in self.events:
           if violation_detected:
               self.add_violation(
                   "MY_INVARIANT",
                   "Description of violation",
                   {"event": event}
               )
   ```

2. Call in `run_all_checks()`:
   ```python
   self.check_my_invariant()
   ```

3. Write unit test in `tests/test_forensics.py`

---

### Adding New Health Check

1. Add method to `HealthMonitor`:
   ```python
   def _check_my_resource(self) -> Tuple[bool, List[str], Dict[str, Any]]:
       reasons = []
       metrics = {}
       # Perform check
       if bad:
           reasons.append("MY_RESOURCE_FAIL")
       return len(reasons) == 0, reasons, metrics
   ```

2. Call in `check()`:
   ```python
   my_ok, my_reasons, my_metrics = self._check_my_resource()
   reasons.extend(my_reasons)
   metrics['my_resource'] = my_metrics
   ```

3. Update `critical_checks` or `warn_checks` list

4. Write unit test in `tests/test_health_monitor.py`

---

## REFERENCES

- [LIVE-lite Guard Status](../history/operations/guard-status.md)
- [LIVE-lite Guard Integration](../history/operations/guard-integration.md)
- [LIVE-lite Guard Usage](../history/operations/guard-reference.md)
- [Acceptance Testing](README.md)

---

## SUMMARY

**MSE Integrity Suite = 3-Level Zero-Hole Defense:**

1. **Level A (Pre-Start)**: Gate blocks start unless PASS
2. **Level B (Runtime)**: Auto-pause on FAIL
3. **Level C (Post-Run)**: Forensics proves historical validity

**One Truth for Human:**
- 🟢 `SYSTEM PASS` → All OK
- 🟠 `SYSTEM WARN` → Monitor
- 🚨 `SYSTEM FAIL` → Auto-pause

**No Assumptions. No Silent Failures. One Source of Truth.** ✅
