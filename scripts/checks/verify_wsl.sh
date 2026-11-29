#!/bin/bash
set -e

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." || exit 2

echo "=== STEP 1: Environment ==="
echo "CWD: $(pwd)"
echo "Python: $(python3 --version)"
echo "Venv: $VIRTUAL_ENV"

echo ""
echo "=== STEP 2: Install Dependencies ==="
source .venv/bin/activate
pip install -q -r requirements.txt
echo "Dependencies installed"

echo ""
echo "=== STEP 3: Verify Core Imports ==="
python3 -c "import ccxt, yaml, pydantic; print('✓ Core deps OK')"

echo ""
echo "=== STEP 4: Syntax Check ==="
python3 -m py_compile tools/integration_suite.py tests/test_integration_suite.py
echo "✓ Syntax OK"

echo ""
echo "=== STEP 5: Import Integration Suite ==="
python3 -c "import sys; sys.path.insert(0, '.'); from tools import integration_suite; print('✓ Integration suite importable')"

echo ""
echo "=== STEP 6: Run Integration Suite ==="
python3 tools/integration_suite.py \
  --config config.yaml \
  --profile owesnoone \
  --profiles_dir configs/profiles \
  --prefer_file_secrets \
  --ignore_freshness 2>&1 | tee /tmp/integration_output.txt

echo ""
echo "=== STEP 7: Check Verdict ==="
if grep -q "INTEGRATION_SUITE verdict=PASS" /tmp/integration_output.txt; then
  echo "✓ Integration suite PASSED"
  exit 0
else
  echo "✗ Integration suite FAILED or unclear"
  cat /tmp/integration_output.txt
  exit 1
fi
