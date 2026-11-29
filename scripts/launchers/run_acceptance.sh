#!/bin/bash
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." || exit 2
source .venv/bin/activate
python -m tools.msectl acceptance --ini launcher/launcher.ini
