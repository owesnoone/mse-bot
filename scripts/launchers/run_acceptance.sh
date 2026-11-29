#!/bin/bash
cd /mnt/c/mse_tg_bot
source .venv/bin/activate
python -m tools.msectl acceptance --ini launcher/launcher.ini
