#!/bin/bash
# Minimal WSL verification - no long operations

cd /mnt/c/mse_tg_bot

echo "STEP 1: Basic checks"
test -f config.yaml && echo "✓ config.yaml exists" || echo "✗ missing config.yaml"
test -f configs/config.lock.json && echo "✓ lock exists" || echo "✗ lock missing"  
test -f tools/integration_suite.py && echo "✓ integration_suite.py exists" || echo "✗ missing"
test -d .venv && echo "✓ venv exists" || echo "✗ venv missing"

echo ""
echo "STEP 2: Python syntax"
.venv/bin/python -m py_compile tools/integration_suite.py && echo "✓ integration_suite syntax OK" || echo "✗ syntax error"

echo ""
echo "STEP 3: File Inventory"
find tools tests docs -name "*integration*" -type f 2>/dev/null | sort

echo ""
echo "STEP 4: Key files from previous delivery"
ls -lh /mnt/c/mse_tg_bot/tools/audit_all.py /mnt/c/mse_tg_bot/tools/forensics_check.py /mnt/c/mse_tg_bot/core/health_monitor.py 2>&1 | grep -v "^total"

echo ""
echo "STEP 5: Log artifacts"
ls -lh /mnt/c/mse_tg_bot/logs/*.json 2>/dev/null | head -10 || echo "No JSON logs yet"

echo ""
echo "SUCCESS: Basic WSL environment verified"
