# Integration Suite Quick Reference

## One-Liner Launch

```bash
python tools/integration_suite.py --config config.yaml --profile owesnoone \
    --profiles_dir configs/profiles --prefer_file_secrets --ignore_freshness
```

---

## Expected Output

```
🟢 INTEGRATION_SUITE PASS stageA=PASS stageB=PASS stageC=PASS
```

---

## Exit Codes

| Code | Meaning | Action |
|------|---------|--------|
| 0 | PASS | Safe to trade |
| 1 | FAIL | Debug logs, don't trade |
| 2 | ERROR | Contact support |

---

## Report Location

`logs/integration_suite.json`

---

## Stages at a Glance

### Stage A: Pre-Start Gate
✓ CONFIG_INTEGRITY (lock file exists)  
✓ SYMBOL_SCOPE (≤1 symbol)  
✓ POLICY_SCOPE (≤1 policy)  
✓ RISK_CAP (≤2%)  
✓ ACCOUNT_STATE (equity OK)  
✓ SAFETY_FLAGS (guard config)  

### Stage B: Runtime Health
✓ Heartbeat fresh  
✓ Account accessible  
✓ Kill flags absent  
✓ Ledger clean  

### Stage C: Forensics
✓ No phantoms  
✓ Valid sequences  
✓ No duplicates  
✓ Max 1 position/symbol  

### Shadow
✓ Policy deterministic  
✓ No side effects  

---

## Practical Blockers → Fixes

**Lock missing in WSL**
```bash
# Generate in WSL
python app.py --config config.yaml --profile owesnoone \
    --profiles_dir configs/profiles --prefer_file_secrets \
    --update --verify --dry_run
```

**Balance insufficient (7.48 USDT < 150 USDT)**
```bash
# Check current balance
python -c "
import exchange_client
client = exchange_client.create_binance_client('owesnoone', 'configs/profiles')
print(client.get_account_snapshot()['total'])
"
# If < 150, deposit via Binance UI
```

**Secrets flag misaligned**
```bash
# Always use this flag
--prefer_file_secrets
```

---

## Tests

```bash
# Run all integration tests
python -m pytest tests/test_integration_suite.py -v

# Expected: 5/5 passing
```

---

## Before Trading: Checklist

- [ ] Lock created in WSL (`configs/config.lock.json` exists)
- [ ] `--prefer_file_secrets` flag ready to use
- [ ] Balance ≥ 150 USDT in Binance spot wallet
- [ ] integration_suite.py returns PASS
- [ ] All tests pass (5/5)

---

## Emergency Stop

```bash
# Pause trading immediately
touch runtime/kill

# Check what went wrong
tail -100 logs/execution_log.csv
tail -100 logs/events_unified.csv

# Resume (remove kill flag)
rm runtime/kill
```

---

## Key Files

| File | Purpose |
|------|---------|
| tools/integration_suite.py | Main validator |
| tests/test_integration_suite.py | Unit tests |
| logs/integration_suite.json | Full report |
| docs/LIVE_lite_BOOTSTRAP_GUIDE.md | Step-by-step setup |
| docs/INTEGRATION_SUITE_FINAL_DELIVERY.md | Architecture overview |

---

## Troubleshooting

**Stage A fails**: Check `logs/audit_all.json` and `logs/pre_live_check.json`

**Stage B fails**: Kill flag set? Remove `runtime/pause` and `runtime/kill`

**Stage C fails**: Check `logs/forensics_report.json` for violation details

**Tests fail**: Ensure all dependencies installed (`pip install -r requirements.txt`)

---

**Ready to trade? Follow LIVE_lite_BOOTSTRAP_GUIDE.md step-by-step. 🚀**
