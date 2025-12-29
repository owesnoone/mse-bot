#!/usr/bin/env python3
"""Quick test to verify msectl imports correctly."""
import sys
sys.path.insert(0, '/mnt/c/mse_tg_bot')

try:
    from tools.msectl import read_run_meta, read_stack_meta
    print("✅ Import successful")
    print(f"read_run_meta: {read_run_meta}")
    print(f"read_stack_meta: {read_stack_meta}")
except Exception as e:
    print(f"❌ Import failed: {e}")
    sys.exit(1)
