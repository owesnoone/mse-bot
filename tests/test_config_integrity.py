#!/usr/bin/env python3
"""
Unit tests for config integrity functionality.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from tools.config_integrity import (
    canonicalize_config,
    compute_resolved_config_hash,
    sanitize_config_for_hash,
    compute_config_diff,
    load_lock,
    save_lock,
    create_resolved_summary
)


class TestConfigIntegrity(unittest.TestCase):

    def test_canonicalize_config(self):
        """Test canonical JSON serialization."""
        obj1 = {'b': 2, 'a': 1}
        obj2 = {'a': 1, 'b': 2}
        self.assertEqual(canonicalize_config(obj1), canonicalize_config(obj2))

    def test_compute_resolved_config_hash(self):
        """Test hash computation is deterministic."""
        config1 = {'a': 1, 'b': {'c': 2}}
        config2 = {'b': {'c': 2}, 'a': 1}  # Different key order

        hash1 = compute_resolved_config_hash(config1)
        hash2 = compute_resolved_config_hash(config2)
        self.assertEqual(hash1, hash2)

    def test_sanitize_config_for_hash(self):
        """Test secrets are redacted."""
        config = {
            'api_key': 'secret123',
            'normal': 'value',
            'nested': {'token': 'abc', 'public': 'visible'}
        }
        sanitized = sanitize_config_for_hash(config)

        self.assertEqual(sanitized['api_key'], '<REDACTED>')
        self.assertEqual(sanitized['normal'], 'value')
        self.assertEqual(sanitized['nested']['token'], '<REDACTED>')
        self.assertEqual(sanitized['nested']['public'], 'visible')

    def test_compute_config_diff(self):
        """Test config diff computation."""
        old_cfg = {'a': 1, 'b': 2}
        new_cfg = {'a': 1, 'b': 3, 'c': 4}

        diffs = compute_config_diff(old_cfg, new_cfg)
        self.assertIn('b: 2 -> 3', diffs)
        self.assertIn('c: missing in old', diffs)

    def test_lock_file_operations(self):
        """Test lock file save/load."""
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / 'test.lock.json'
            hash_value = 'test_hash'
            config_paths = ['config.yaml']

            # Save lock
            save_lock(str(lock_path), hash_value, config_paths, 'test', {'test': 'config'})

            # Load lock
            lock = load_lock(str(lock_path))
            self.assertIsNotNone(lock)
            self.assertEqual(lock['resolved_config_hash'], hash_value)
            self.assertEqual(lock['config_paths'], config_paths)
            self.assertEqual(lock['sanitized_config'], {'test': 'config'})

    def test_mismatch_diff_contains_risk_pct(self):
        """Test that diff shows risk_pct change."""
        old_cfg = {'execution': {'risk_pct': 0.01}}
        new_cfg = {'execution': {'risk_pct': 0.02}}

        diffs = compute_config_diff(old_cfg, new_cfg)
        self.assertIn('execution.risk_pct: 0.01 -> 0.02', diffs)


if __name__ == '__main__':
    unittest.main()