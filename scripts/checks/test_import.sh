#!/bin/bash
# Test that msectl imports correctly
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." || exit 2
source .venv/bin/activate
python scripts/checks/test_import.py
