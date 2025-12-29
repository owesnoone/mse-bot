import os
import json
import time
from datetime import datetime, timezone
from pathlib import Path
import configparser

try:
    from tools.executed_stats import generate_reports
except Exception:
    generate_reports = None


def _atomic_write_json(path: str, obj: dict):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    with open(tmp, 'w') as f:
        json.dump(obj, f, indent=2)
    os.replace(tmp, p)


class AutonomyManager:
    """Phase 1: Stats loop inside service

    Computes executed-only metrics on a cadence and writes runtime/stats_latest.json,
    emits STATS_COMPUTED events. Future phases add edge/risk/heartbeat.
    """

    def __init__(self, project_dir: str, run_id: str, ini_path: str = None, autonomy_cfg: dict | None = None,
                 emit_event_fn=None, tg_notifier=None):
        self.project_dir = project_dir
        self.run_id = run_id
        self.emit_event = emit_event_fn
        self.tg = tg_notifier
        self.ini_path = ini_path or os.path.join(project_dir, 'launcher', 'launcher.ini')
        self.autonomy_cfg = autonomy_cfg or {}
        self.last_stats_ts = 0.0
        self.stats_interval_sec = int(self.autonomy_cfg.get('stats_interval_sec', 300))

        # Resolve [stats] overrides from ini
        self.stats_paths = {
            'ledger_path': None,
            'events_path': None,
            'equity_path': None,
            'output_dir': 'reports',
        }
        try:
            cp = configparser.ConfigParser()
            cp.read(self.ini_path)
            if cp.has_section('stats'):
                for k in ['ledger_path', 'events_path', 'equity_path', 'output_dir']:
                    v = cp.get('stats', k, fallback=None)
                    if v and v.strip():
                        self.stats_paths[k] = v.strip()
        except Exception:
            pass

        self.stats_latest_path = self.autonomy_cfg.get('stats_latest_path', os.path.join(project_dir, 'runtime', 'stats_latest.json'))

    def tick(self, now_ts: float | None = None):
        now_ts = now_ts or time.time()
        if now_ts - self.last_stats_ts >= self.stats_interval_sec:
            self._run_stats()
            self.last_stats_ts = now_ts

    def _run_stats(self):
        if generate_reports is None:
            return
        # Generate summary (does not crash on NO_DATA or NO_EXECUTED)
        result = generate_reports(
            self.project_dir,
            ledger_path=self.stats_paths.get('ledger_path'),
            events_path=self.stats_paths.get('events_path'),
            equity_path=self.stats_paths.get('equity_path'),
            output_dir=self.stats_paths.get('output_dir') or 'reports',
        )

        status = result.get('status')
        # Build latest runtime snapshot
        latest = {
            'status': status,
            'updated_at_utc': datetime.now(timezone.utc).isoformat(),
            'meta': result.get('used_paths', {}),
        }
        # If OK, read the JSON report to include metrics snapshot
        json_path = result.get('json_path')
        try:
            if json_path and os.path.exists(json_path):
                with open(json_path) as f:
                    summary = json.load(f)
                latest['summary'] = summary
        except Exception:
            pass

        # Write runtime/stats_latest.json atomically
        _atomic_write_json(self.stats_latest_path, latest)

        # Emit unified event STATS_COMPUTED
        if callable(self.emit_event):
            payload = latest.copy()
            try:
                payload_json = json.dumps(payload, separators=(',', ':'))
            except Exception:
                payload_json = '{}'
            self.emit_event({
                'ts_utc': datetime.now(timezone.utc).isoformat(),
                'run_id': self.run_id,
                'event_type': 'STATS_COMPUTED',
                'source': 'AUTONOMY/STATS',
                'payload': payload_json,
            })
