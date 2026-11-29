#!/bin/bash
# Quick test of launcher - runs doctor check
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." || exit 2
source .venv/bin/activate
echo "Running msectl doctor..."
python -m tools.msectl doctor --ini launcher/launcher.ini
