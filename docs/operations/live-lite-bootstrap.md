# LIVE-lite Bootstrap Guide
## Practical Steps to First Trade

**Target**: Deploy and execute first LIVE-lite trade safely using the MSE Integrity Suite as validation gate.

---

## Overview: What's Blocking First Trade?

Your system is **architecturally complete** (all safety gates built). Three practical blockers remain:

| Blocker | Status | Solution | Impact |
|---------|--------|----------|--------|
| **Lock file missing in WSL** | 🔴 BLOCKING | Generate in WSL env | CONFIG_INTEGRITY_FAIL |
| **Account balance insufficient** | 🔴 BLOCKING | Deposit 150-250 USDT | min-notional unmet |
| **--prefer_file_secrets misaligned** | 🟡 WARNING | Pass flag to start command | Secrets source confusion |

---

## Step 1: Generate Config Lock in WSL

### Why?
- LIVE-lite guard requires `configs/config.lock.json`
- Currently only exists in Windows env
- WSL runs in separate filesystem (must generate there)

### How?

**1.1 Start WSL and navigate to project:**
```bash
# Windows PowerShell
wsl
cd /mnt/c/mse_tg_bot  # Adjust path as needed
```

**1.2 Verify config exists:**
```bash
ls -la config.yaml
```

**1.3 Generate lock with verification:**
```bash
python app.py --config config.yaml --profile owesnoone \
    --profiles_dir configs/profiles --prefer_file_secrets \
    --update --verify --dry_run
```

**Expected output:**
```
CONFIG_HASH: 395132d5004b16fa5ab8a573c8fa77d01f1ca87858dd7bac6522e1a8a7c2dc43
Lock file READY: configs/config.lock.json (new)
Pre-live check: GO
```

**1.4 Verify lock was created:**
```bash
cat configs/config.lock.json | jq .
```

**Expected structure:**
```json
{
  "config_hash": "395132d5004b16fa5ab8a573c8fa77d01f1ca87858dd7bac6522e1a8a7c2dc43",
  "ts_created_utc": "2025-12-29T...",
  "symbols": ["ETH/USDT"],
  "locked": true
}
```

**If lock creation fails**: Check `logs/pre_live_check.json` for details.

---

## Step 2: Align --prefer_file_secrets Flag

### Why?
- Different modules source secrets from different places (env vars vs files)
- Inconsistent sourcing causes config integrity errors
- Flag ensures unified behavior

### How?

**2.1 Update WSL shell alias or create startup script:**

Create `~/.bashrc` entry (or add to your startup):
```bash
# Add to ~/.bashrc
export MSE_PREFER_FILE_SECRETS=1

# Verify
echo $MSE_PREFER_FILE_SECRETS
```

**2.2 When running app.py, always pass flag:**
```bash
python app.py --config config.yaml --profile owesnoone \
    --profiles_dir configs/profiles --prefer_file_secrets
```

**2.3 When running integration_suite.py, same:**
```bash
python tools/integration_suite.py --config config.yaml --profile owesnoone \
    --profiles_dir configs/profiles --prefer_file_secrets \
    --ignore_freshness  # Dev flag (remove for prod)
```

**2.4 Verify flag is working:**
```bash
# Should see file-based secrets loaded, not env-based
python -c "import account_manager; print(account_manager.get_secrets_source())"
# Output: "file" (if --prefer_file_secrets)
```

---

## Step 3: Deposit Minimum Notional

### Current Account State
```
Profile: owesnoone
Exchange: Binance
Equity: $7.48 USDT
Min-notional (ETH/USDT): ~100-150 USDT
Required: 150-250 USDT minimum for safe trading
```

### Why?
- Binance minimum order: 10 USDT notional
- Risk management wants buffer: 10× minimum
- LIVE-lite uses max 2% risk = 3-5 USDT per trade
- Safe buffer = 150 USDT = 30 trades worth

### How?

**3.1 Calculate required deposit:**
```
Desired balance: 250 USDT
Current balance: 7.48 USDT
Required deposit: 242.52 USDT
```

**3.2 Deposit via your bank/payment method:**
- Log into Binance (owesnoone account)
- Navigate to Wallet > Fiat Deposit
- Deposit 250 USDT to USDT spot wallet (NOT futures)
- Wait for confirmation (usually < 1 minute for ACH)

**3.3 Verify deposit in WSL:**
```bash
python -c "
import exchange_client
client = exchange_client.create_binance_client('owesnoone', 'configs/profiles')
snapshot = client.get_account_snapshot()
print(f\"Equity: {snapshot['free'] + snapshot['used']} USDT\")
"
```

**Expected output:**
```
Equity: 250.00 USDT
```

**If deposit not showing:**
- Wait 5-10 minutes
- Check Binance UI to confirm it arrived
- Verify you're checking the right account (owesnoone)

---

## Step 4: Validate System with Integration Suite

### Pre-Flight Checklist
- [ ] WSL lock file created: `configs/config.lock.json` exists
- [ ] `--prefer_file_secrets` flag ready to use
- [ ] Balance >= 150 USDT in Binance spot wallet
- [ ] `tools/integration_suite.py` exists
- [ ] `tests/test_integration_suite.py` exists

### Run Integration Suite

**4.1 Run full end-to-end validation:**
```bash
cd /mnt/c/mse_tg_bot
python tools/integration_suite.py --config config.yaml --profile owesnoone \
    --profiles_dir configs/profiles --prefer_file_secrets \
    --ignore_freshness
```

**Expected output:**
```
============================================================
MSE INTEGRATION SUITE - Full System Integrity Check
============================================================

[Stage A] Running pre-start gate...
  [1/3] audit_all...
  [2/3] freshness gate...
  [3/3] guard selftest...
  Result: PASS

[Stage B] Running runtime health simulation...
  [1/3] HEALTH_CHECK_ONCE...
  Result: PASS

[Stage C] Running forensics...
  Result: PASS

[Shadow] Checking policy/shadow sanity...
  Result: PASS

============================================================
🟢 INTEGRATION SUITE PASS
   All 4 stages passed
============================================================

INTEGRATION_SUITE verdict=PASS stageA=PASS stageB=PASS stageC=PASS reasons=OK
```

**Exit code 0 = SUCCESS**

**4.2 If any stage fails:**
- Check `logs/integration_suite.json` for details
- Refer to troubleshooting section below
- Do NOT proceed to Step 5

**4.3 Run unit tests to verify no regressions:**
```bash
python -m pytest tests/test_integration_suite.py -v
```

Expected: 5/5 passing (happy path, phantom path, components)

---

## Step 5: Launch LIVE-lite for First Trade

### Prerequisites Met?
- [ ] Step 1 complete (lock in WSL)
- [ ] Step 2 complete (--prefer_file_secrets flag ready)
- [ ] Step 3 complete (balance >= 150 USDT)
- [ ] Step 4 complete (integration suite PASS)

### Launch Command

**5.1 Start LIVE-lite with all safeties:**
```bash
cd /mnt/c/mse_tg_bot

# Production launch (with all guards)
python app.py --config config.yaml --profile owesnoone \
    --profiles_dir configs/profiles --prefer_file_secrets \
    --mode live_lite --symbols ETH/USDT --policy mainline \
    --risk_pct 2
```

**Expected startup sequence:**
```
[09:15:00] Initializing LIVE-lite...
[09:15:01] Loading config: config.yaml
[09:15:01] Profile: owesnoone
[09:15:02] CONFIG_INTEGRITY check... PASS ✓
[09:15:03] Pre-live gate... GO ✓
[09:15:03] Freshness gate (audit < 2h)... PASS ✓
[09:15:04] LIVE-lite guard (6 checks)... PASS ✓
[09:15:04]   - SYMBOL_SCOPE: 1/1 allowed ✓
[09:15:04]   - POLICY_SCOPE: 1/1 allowed ✓
[09:15:04]   - RISK_CAP: 2% <= max 2% ✓
[09:15:04]   - ACCOUNT_STATE: equity $250 OK ✓
[09:15:04]   - KILL_FLAGS: none set ✓
[09:15:04]   - SAFETY_FLAGS: required set ✓
[09:15:04] Starting main loop...
[09:15:05] Market data: ETH/USDT latest=$2450.00
[09:15:05] Waiting for trading signals...
```

**5.2 Health monitor runs every 5 minutes:**
```
[09:20:00] ⚕️ HEALTH_CHECK: heartbeat=OK equity=$250 drift=0% flags=OK verdict=PASS
[09:25:00] ⚕️ HEALTH_CHECK: heartbeat=OK equity=$250 drift=0.1% flags=OK verdict=PASS
```

**5.3 First signal triggers decision loop:**
```
[09:30:15] SIGNAL: ETH/USDT buy-long candidate at $2450
[09:30:15] DECISION: mainline policy suggests BUY (shadow_score=85%)
[09:30:15] EXECUTION: placing BUY 1.0 ETH @ $2450 limit (LIVE mode)
[09:30:20] FILL: order filled at $2449.99
[09:30:20] ACTION_OPEN: act_001 OPEN 1.0 ETH equity=$250->$245 (LIVE)
```

**5.4 Position management:**
```
[09:45:00] MONITORING: 1.0 ETH position, entry=$2449.99, current=$2451.00
[09:45:00] FORENSICS_CHECK: 1 open position, 0 orphans, config_hash match ✓
[10:00:00] SIGNAL: TP trigger at $2451
[10:00:00] EXECUTION: selling 1.0 ETH @ $2451 limit
[10:00:05] FILL: order filled at $2450.95
[10:00:05] ACTION_CLOSE: act_001 CLOSE 1.0 ETH profit=$1.01 (LIVE)
[10:00:05] OUTCOME: result=+0.04% equity=$250.25
```

**5.5 Monitor for 30 minutes, then graceful shutdown:**
```
# After 30 minutes of successful trading:
[10:30:00] HEALTH_CHECK: verdict=PASS, heartbeat fresh, no kill flags
[10:30:00] Shutting down gracefully...
[10:30:01] Closing remaining positions... none
[10:30:02] AUDIT_POST: checks passed, no phantom trades detected
[10:30:02] Exit with status=0 SUCCESS
```

---

## Troubleshooting

### Issue 1: CONFIG_INTEGRITY_FAIL (Lock Missing)

**Symptom:**
```
[ERROR] CONFIG_INTEGRITY_FAIL: configs/config.lock.json not found
[ERROR] Stage A FAIL
```

**Fix:**
- Re-run Step 1 (lock generation in WSL)
- Verify running in WSL, not Windows cmd
- Check `logs/pre_live_check.json` for specific error

### Issue 2: GUARD_FAIL - ACCOUNT_STATE

**Symptom:**
```
[ERROR] ACCOUNT_STATE_FAIL: equity $7.48 < min_notional $100
```

**Fix:**
- Verify deposit arrived in Binance (check UI)
- Re-run `python -c "import exchange_client; ..."`
- If balance still low, wait 10 minutes then re-check
- If still missing, check Binance deposit history for errors

### Issue 3: GUARD_FAIL - SAFETY_FLAGS

**Symptom:**
```
[ERROR] SAFETY_FLAGS_FAIL: required flags not set in config
```

**Fix:**
- Edit `config.yaml`, ensure `live_lite_guard` section exists:
```yaml
live_lite_guard:
  enabled: true
  symbols: ["ETH/USDT"]
  max_policies: 1
  max_risk_pct: 2
```

- Regenerate lock:
```bash
python app.py --config config.yaml --profile owesnoone \
    --profiles_dir configs/profiles --prefer_file_secrets \
    --update --verify --dry_run
```

### Issue 4: HEALTH_CHECK_FAIL - Kill Flags Set

**Symptom:**
```
[ERROR] HEALTH_FAIL: kill flag runtime/pause or runtime/kill set
```

**Fix:**
- Check if any prior shutdown left pause flags:
```bash
ls -la runtime/pause runtime/kill 2>/dev/null || echo "Clean"
```

- If they exist, remove:
```bash
rm -f runtime/pause runtime/kill
```

- Restart app

### Issue 5: Secrets Loading from Wrong Source

**Symptom:**
```
[WARN] Secrets loaded from ENV, expected FILE
```

**Fix:**
- Ensure `--prefer_file_secrets` flag is present in command
- Verify `configs/profiles/owesnoone.env` exists
- Check that file has correct contents:
```bash
cat configs/profiles/owesnoone.env | grep -i key
```

---

## Success Criteria: First Trade Complete

After launching with all steps above, verify success with:

```bash
# 1. Check decision log (should have entries)
tail -10 logs/decision_log.csv

# 2. Check execution log (should have BUY/SELL fills)
tail -10 logs/execution_log.csv

# 3. Check outcome log (should show trade PnL)
tail -10 logs/outcome_log.csv

# 4. Run post-trade forensics
python tools/forensics_check.py --events_path logs/events_unified.csv

# 5. Verify integrity suite still passes
python tools/integration_suite.py --config config.yaml --profile owesnoone \
    --profiles_dir configs/profiles --prefer_file_secrets --ignore_freshness
```

**Expected results:**
- ✅ decision_log has ≥ 1 BUY entry
- ✅ execution_log has ≥ 1 fill (BUY and SELL)
- ✅ outcome_log has ≥ 1 trade outcome
- ✅ forensics_check returns PASS (no phantoms/dups)
- ✅ integration_suite returns PASS

---

## Next: Scale to Multiple Symbols

Once first trade succeeds:

1. **Run 3+ days of LIVE-lite** (gather outcome data)
2. **Collect shadow discoveries** via policy_matrix
3. **Re-run forensics + integration suite** (validate no degradation)
4. **Expand to 2-3 symbols** (modify config.yaml)
5. **Increase risk to 1-2%** (gradual)
6. **Graduate to LIVE** (when ready)

---

## Emergency Shutdown

If anything goes wrong at any step:

```bash
# Immediately stop trading
touch runtime/kill

# Check logs
tail -100 logs/execution_log.csv

# Restore to safe state
rm -f runtime/kill runtime/pause
rm -f logs/decision_log.csv  # Clear decisions only
```

---

## Support

For issues not covered above:
1. Check `logs/integration_suite.json` for detailed failure info
2. Review relevant audit/forensics logs in `logs/`
3. Re-run integration suite with `--allow_runtime_side_effects` if you want to simulate real pause logic
4. Open issue with full logs

---

**You are now ready to trade safely. Good luck! 🚀**
