# YOUR PATH TO FIRST TRADE ✅

Print this page. Check off as you go.

---

## PHASE 1: PREPARATION (5 minutes)

- [ ] Read QUICK_REFERENCE.md
- [ ] Open LIVE_lite_BOOTSTRAP_GUIDE.md in new tab
- [ ] Copy one-liner command from QUICK_REFERENCE.md

---

## PHASE 2: UNBLOCK LOCK FILE (5 minutes)

**Current state**: `configs/config.lock.json` missing in WSL

**Step 1a: Start WSL**
```bash
# Windows PowerShell
wsl
cd /mnt/c/mse_tg_bot
```

**Step 1b: Generate lock**
```bash
python app.py --config config.yaml --profile owesnoone \
    --profiles_dir configs/profiles --prefer_file_secrets \
    --update --verify --dry_run
```

Expected output:
```
CONFIG_HASH: 395132d5...
Lock file READY: configs/config.lock.json
Pre-live check: GO
```

- [ ] Lock created (verify: `cat configs/config.lock.json | jq .`)

---

## PHASE 3: ALIGN SECRETS FLAG (2 minutes)

**Current state**: Secrets source misaligned

**Step 2: Add to WSL ~/.bashrc**
```bash
echo 'export MSE_PREFER_FILE_SECRETS=1' >> ~/.bashrc
source ~/.bashrc
```

- [ ] Flag set in environment

---

## PHASE 4: DEPOSIT MINIMUM (5-10 minutes)

**Current state**: Equity 7.48 USDT < 150 USDT minimum

**Step 3a: Check balance**
```bash
python -c "
import exchange_client
client = exchange_client.create_binance_client('owesnoone', 'configs/profiles')
snapshot = client.get_account_snapshot()
print(f'Current: {snapshot[\"free\"]:.2f} USDT')
print(f'Needed: 150.00 USDT')
"
```

**Step 3b: If balance < 150:**
- Log into Binance (owesnoone account)
- Navigate to Wallet > Fiat Deposit
- Deposit 200 USDT to spot wallet (USDT, not futures)
- Wait for confirmation (< 1 minute usually)

**Step 3c: Verify deposit arrived**
```bash
python -c "
import exchange_client
client = exchange_client.create_binance_client('owesnoone', 'configs/profiles')
snapshot = client.get_account_snapshot()
equity = snapshot['free'] + snapshot['used']
print(f'Equity: {equity:.2f} USDT')
if equity >= 150:
    print('✅ READY TO TRADE')
else:
    print('❌ Still below 150 - check Binance')
"
```

- [ ] Balance >= 150 USDT confirmed

---

## PHASE 5: VALIDATE SYSTEM (3 minutes)

**Current state**: System ready, need final validation

**Step 4a: Run integration suite**
```bash
python tools/integration_suite.py --config config.yaml --profile owesnoone \
    --profiles_dir configs/profiles --prefer_file_secrets --ignore_freshness
```

Expected output:
```
🟢 INTEGRATION_SUITE PASS stageA=PASS stageB=PASS stageC=PASS
```

- [ ] Integration suite PASS

**Step 4b: Run tests (optional but recommended)**
```bash
python -m pytest tests/test_integration_suite.py -v
```

Expected output:
```
5/5 PASSED
```

- [ ] All tests PASS

**Step 4c: Check report**
```bash
cat logs/integration_suite.json | jq .verdict
```

Should output: `"PASS"`

- [ ] Report shows PASS verdict

---

## PHASE 6: LAUNCH LIVE-LITE (start trading!)

**Current state**: All checks passed, system ready

**Step 5a: Terminal 1 - Main trading loop**
```bash
cd /mnt/c/mse_tg_bot

python app.py --config config.yaml --profile owesnoone \
    --profiles_dir configs/profiles --prefer_file_secrets \
    --mode live_lite --symbols ETH/USDT --policy mainline \
    --risk_pct 2
```

Expected startup:
```
[TIME] Initializing LIVE-lite...
[TIME] CONFIG_INTEGRITY check... PASS ✓
[TIME] LIVE-lite guard (6 checks)... PASS ✓
[TIME] Starting main loop...
[TIME] Waiting for trading signals...
```

- [ ] Main loop started and waiting for signals

**Step 5b: Terminal 2 - Monitor logs (in parallel, same directory)**
```bash
# Watch real-time events
tail -f logs/events_unified.csv
```

- [ ] New events appearing (should see heartbeats at minimum)

**Step 5c: Let it run for 30 minutes**
- Monitor health checks (every 5 minutes): `⚕️ HEALTH_CHECK...`
- Watch for any signals and trades
- Verify equity displayed in logs

- [ ] 30 minutes elapsed without errors

---

## PHASE 7: VERIFY FIRST TRADE (5 minutes)

**After 30 minutes of running**

**Step 6a: Check decision log**
```bash
tail -20 logs/decision_log.csv
```

Should show:
```
...,DECISION_STATE,BUY,...  or similar
```

- [ ] Decision log has entries

**Step 6b: Check execution log**
```bash
tail -20 logs/execution_log.csv
```

Should show:
```
...,EXECUTION,BUY,FILL,...
```

- [ ] Execution log has fills

**Step 6c: Check outcome log**
```bash
tail -10 logs/outcome_log.csv
```

Should show:
```
...,CLOSE,result_pct=+0.05,...  or similar
```

- [ ] Outcome log shows completed trades

**Step 6d: Run final forensics**
```bash
python tools/forensics_check.py --events_path logs/events_unified.csv --run_id $(tail -1 logs/outcome_log.csv | cut -d',' -f1)
```

Expected:
```
🟢 FORENSICS PASS (no violations detected)
```

- [ ] Forensics PASS (no data corruption)

**Step 6e: Final verification**
```bash
python tools/integration_suite.py --config config.yaml --profile owesnoone \
    --profiles_dir configs/profiles --prefer_file_secrets --ignore_freshness
```

Should still show:
```
🟢 INTEGRATION_SUITE PASS
```

- [ ] Integration suite still PASS

---

## ✅ SUCCESS CHECKLIST

If all of the above are checked:

```
[✅] Lock created in WSL
[✅] --prefer_file_secrets flag set
[✅] Balance >= 150 USDT
[✅] Integration suite PASS
[✅] All tests PASS
[✅] LIVE-lite launched successfully
[✅] Main loop running 30 minutes
[✅] At least 1 trade executed
[✅] Forensics PASS (no corruption)
[✅] Final integration suite still PASS
```

**YOU HAVE SUCCESSFULLY EXECUTED YOUR FIRST LIVE TRADE! 🎉**

---

## 🆘 If Something Goes Wrong

**At ANY step, if you see 🔴 errors:**

1. **Pause immediately**
   ```bash
   touch runtime/kill
   ```

2. **Check logs**
   ```bash
   tail -100 logs/integration_suite.json
   tail -100 logs/execution_log.csv
   ```

3. **Review troubleshooting**
   - See LIVE_lite_BOOTSTRAP_GUIDE.md > Troubleshooting section
   - See logs/audit_all.json for specific failures

4. **Resume when ready**
   ```bash
   rm runtime/kill
   python tools/integration_suite.py --config config.yaml ...
   ```

---

## 📞 Quick Reference Commands

```bash
# Check balance
python -c "import exchange_client; c=exchange_client.create_binance_client('owesnoone','configs/profiles'); print(c.get_account_snapshot()['total'])"

# Run integration suite
python tools/integration_suite.py --config config.yaml --profile owesnoone --profiles_dir configs/profiles --prefer_file_secrets --ignore_freshness

# Pause trading
touch runtime/kill

# Resume trading
rm runtime/kill

# Check events
tail -20 logs/events_unified.csv

# Run forensics
python tools/forensics_check.py --events_path logs/events_unified.csv

# Run tests
python -m pytest tests/test_integration_suite.py -v
```

---

## ⏱️ Time Estimate

- Phase 1: 5 minutes
- Phase 2: 5 minutes
- Phase 3: 2 minutes
- Phase 4: 5-10 minutes (depends on Binance)
- Phase 5: 3 minutes
- **Phase 6: 30 minutes** (actual trading)
- Phase 7: 5 minutes

**Total: ~60 minutes from now to verified first trade**

---

## 🚀 Ready? Start with Phase 1 Now!

Good luck trading! Remember:
- MSE Integrity Suite protects you at all stages
- 3-level defense: pre-start + runtime + post-run
- Always run integration suite before trading
- Check logs frequently
- Pause if anything looks wrong

**You've got this! 🎯**

---
