#!/usr/bin/env python3
"""
Unit tests for pre_live_check replay/pack audit enforcement.
"""
import json
import tempfile
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent.parent))

from tools.pre_live_check import check_replay


def write_json(path, obj):
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(obj, f, indent=2)


def test_missing_replay_audit():
    with tempfile.TemporaryDirectory() as tmp:
        cfg = {'replay': {'out_dir': tmp}, 'pre_live_check': {'require_pack_audit': False}}
        ok, reasons, details = check_replay(cfg)
        assert ok is False
        assert 'LAST_REPLAY_AUDIT_MISSING' in reasons
        assert details.get('replay_audit_path') is None


def test_replay_audit_not_go():
    with tempfile.TemporaryDirectory() as tmp:
        tmpd = Path(tmp)
        # create a run dir
        run_dir = tmpd / 'run1'
        run_dir.mkdir()
        audit = {'verdict': 'NO_GO'}
        write_json(run_dir / 'replay_audit.json', audit)

        cfg = {'replay': {'out_dir': tmp}, 'pre_live_check': {'require_pack_audit': False}}
        ok, reasons, details = check_replay(cfg)
        assert ok is False
        assert 'LAST_REPLAY_AUDIT_NOT_GO' in reasons
        assert details.get('replay_verdict') == 'NO_GO'
        assert details.get('replay_audit_path') is not None


def test_replay_and_pack_go():
    with tempfile.TemporaryDirectory() as tmp:
        tmpd = Path(tmp)
        run_dir = tmpd / 'run1'
        run_dir.mkdir()
        write_json(run_dir / 'replay_audit.json', {'verdict': 'GO'})
        # create pack folder inside run_dir
        pack_dir = run_dir / 'pack'
        pack_dir.mkdir()
        write_json(pack_dir / 'pack_audit_summary.json', {'verdict': 'GO'})

        cfg = {'replay': {'out_dir': tmp}, 'pre_live_check': {'require_pack_audit': True}}
        ok, reasons, details = check_replay(cfg)
        assert ok is True
        assert 'LAST_REPLAY_AUDIT_NOT_GO' not in reasons
        assert details.get('replay_verdict') == 'GO'
        assert details.get('pack_verdict') == 'GO'


if __name__ == '__main__':
    test_missing_replay_audit()
    test_replay_audit_not_go()
    test_replay_and_pack_go()
    print('OK')