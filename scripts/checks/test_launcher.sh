#!/bin/bash
# Quick test of launcher - runs doctor check
cd /mnt/c/mse_tg_bot
source .venv/bin/activate
echo "Running msectl doctor..."
python -m tools.msectl doctor --ini launcher/launcher.ini
