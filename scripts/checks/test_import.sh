#!/bin/bash
# Test that msectl imports correctly
cd /mnt/c/mse_tg_bot
source .venv/bin/activate
python scripts/checks/test_import.py
