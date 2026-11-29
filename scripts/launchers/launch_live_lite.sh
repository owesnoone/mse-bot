#!/bin/bash
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." || exit 2
python -m tools.run_service --config config.yaml --live_lite --profile owesnoone --profiles_dir configs/profiles --prefer_file_secrets --lock_path configs/config.lock.json
