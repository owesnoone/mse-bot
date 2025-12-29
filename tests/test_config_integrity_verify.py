#!/usr/bin/env python3
"""
Test that config_integrity --verify does not modify lock file when --update is not provided.
"""

import sys
import tempfile
import json
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from tools.config_integrity import compute_resolved_config_hash, sanitize_config_for_hash, save_lock, load_lock, check_integrity


def test_verify_does_not_update_lock():
    with tempfile.TemporaryDirectory() as tmp:
        cfg_path = Path(tmp) / 'cfg.yaml'
        lock_path = Path(tmp) / 'cfg.lock.json'
        # create a simple config
        cfg = {'execution': {'risk_pct': 0.01}}
        with open(cfg_path, 'w') as f:
            f.write('execution:\n  risk_pct: 0.01\n')

        resolved = sanitize_config_for_hash(cfg)
        h = compute_resolved_config_hash(resolved)
        save_lock(str(lock_path), h, [str(cfg_path)], 'test', resolved)

        # Modify config to change risk_pct
        with open(cfg_path, 'w') as f:
            f.write('execution:\n  risk_pct: 0.02\n')

        # Run check_integrity with allow_update=False
        ok = check_integrity(str(cfg_path), str(lock_path), None, 'configs/profiles', False, False, 'REPLAY')
        # Should be False due to mismatch
        assert ok is False
        # Lock file should remain unchanged
        lock = load_lock(str(lock_path))
        assert lock['resolved_config_hash'] == h
