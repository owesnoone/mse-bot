import os
import json
import time
import random
from datetime import datetime, timezone
from pathlib import Path
import configparser

try:
    from tools.executed_stats import compute_stats
except Exception:
    compute_stats = None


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

    def __init__(self, project_dir: str, run_id: str | None = None, ini_path: str = None, autonomy_cfg: dict | None = None,
                 emit_event_fn=None, tg_notifier=None):
        self.project_dir = project_dir
        self.run_id = run_id or self._resolve_run_id()
        self.emit_event = emit_event_fn
        self.tg = tg_notifier
        self.ini_path = ini_path or os.path.join(project_dir, 'launcher', 'launcher.ini')
        self.autonomy_cfg = autonomy_cfg or {}
        self.stats_interval_sec = max(60, int(self.autonomy_cfg.get('stats_interval_sec', 300)))
        self.stats_min_interval_sec = max(60, int(self.autonomy_cfg.get('stats_min_interval_sec', 60)))
        self.stats_jitter_sec = int(self.autonomy_cfg.get('stats_jitter_sec', 0))
        self.stats_no_data_backoff_sec = int(self.autonomy_cfg.get('stats_no_data_backoff_sec', 900))
        self.stats_error_backoff_sec = int(self.autonomy_cfg.get('stats_error_backoff_sec', 900))
        self.error_rate_limit_sec = int(self.autonomy_cfg.get('error_rate_limit_sec', 600))
        self.next_due_ts = time.time()  # run soon after start
        self.last_error_emit_ts = 0.0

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
        """Run stats when due. O(1) if not due."""
        now_ts = now_ts or time.time()
        if now_ts < self.next_due_ts:
            return
        self._run_stats()

    def _run_stats(self):
        start_ts = time.time()
        try:
            if compute_stats is None:
                raise RuntimeError('compute_stats not available')

            summary = compute_stats(
                project_dir=self.project_dir,
                ledger_path=self.stats_paths.get('ledger_path'),
                events_path=self.stats_paths.get('events_path'),
                equity_path=self.stats_paths.get('equity_path'),
            )

            # Build latest runtime snapshot per contract
            latest = {
                'version': 1,
                'updated_at_utc': datetime.now(timezone.utc).isoformat(),
                'state': summary.get('status', 'ERROR'),
                'n_closed': summary.get('n_closed', 0),
                'window_n': summary.get('window_n', summary.get('n_closed', 0)),
                'expectancy_r': summary.get('expectancy_r'),
                'avg_win_r': summary.get('avg_win_r'),
                'avg_loss_r': summary.get('avg_loss_r'),
                'win_rate': summary.get('win_rate'),
                'avg_win_loss_ratio': summary.get('avg_win_over_avg_loss'),
                'max_dd': summary.get('max_dd'),
                'loss_streak_max': summary.get('max_loss_streak'),
                'fees_total': summary.get('total_fees'),
                'slippage_total': summary.get('total_slippage'),
                'source': {
                    'ledger_path': summary.get('meta', {}).get('ledger_path'),
                    'events_path': summary.get('meta', {}).get('events_path'),
                    'equity_path': summary.get('meta', {}).get('equity_path'),
                    'autodetect_used': summary.get('meta', {}).get('autodetect_used', False)
                },
                'notes': summary.get('notes'),
                'run_id': self.run_id or 'UNKNOWN'
            }

            # Atomically write
            _atomic_write_json(self.stats_latest_path, latest)

            # Emit STATS_COMPUTED (no TG in Phase 1)
            if callable(self.emit_event):
                payload = {
                    'state': latest['state'],
                    'n_closed': latest['n_closed'],
                    'expectancy_r': latest['expectancy_r'],
                    'max_dd': latest['max_dd'],
                    'window_n': latest['window_n'],
                    'source': latest['source'],
                    'run_id': latest['run_id'],
                }
                self.emit_event({
                    'ts_utc': datetime.now(timezone.utc).isoformat(),
                    'run_id': self.run_id,
                    'event_type': 'STATS_COMPUTED',
                    'source': 'AUTONOMY/STATS',
                    'payload': json.dumps(payload, separators=(',', ':')),
                })

            # Schedule next run based on state with backoff and jitter
            state = latest['state']
            base = self.stats_interval_sec
            if state == 'NO_DATA':
                base = max(base, self.stats_no_data_backoff_sec)
            elif state == 'ERROR':
                base = max(base, self.stats_error_backoff_sec)
            # Apply jitter
            jitter = random.uniform(0, max(0, self.stats_jitter_sec))
            gap = max(self.stats_min_interval_sec, base + jitter)
            self.next_due_ts = time.time() + gap

        except Exception as e:
            # Emit AUTONOMY_ERROR (rate-limited)
            now = time.time()
            backoff = max(self.stats_interval_sec, self.stats_error_backoff_sec)
            if (now - self.last_error_emit_ts) >= self.error_rate_limit_sec and callable(self.emit_event):
                msg = str(e)
                if len(msg) > 300:
                    msg = msg[:300]
                self.emit_event({
                    'ts_utc': datetime.now(timezone.utc).isoformat(),
                    'run_id': self.run_id or 'UNKNOWN',
                    'event_type': 'AUTONOMY_ERROR',
                    'source': 'AUTONOMY/STATS',
                    'reason': 'stats_loop_exception',
                    'payload': json.dumps({
                        'component': 'stats_loop',
                        'error_type': type(e).__name__,
                        'error_message': msg,
                        'backoff_sec': backoff
                    }, separators=(',', ':'))
                })
                self.last_error_emit_ts = now
            # Schedule next due with backoff
            jitter = random.uniform(0, max(0, self.stats_jitter_sec))
            gap = max(self.stats_min_interval_sec, backoff + jitter)
            self.next_due_ts = time.time() + gap

        finally:
            # Duration measurement for diagnostics
            duration = (time.time() - start_ts) * 1000.0
            # No logging here to avoid spam; could emit WARN event if >1000ms in future phases

    def _resolve_run_id(self) -> str:
        # Try stack_meta then run_meta
        try:
            stack_meta = os.path.join(self.project_dir, 'runtime', 'stack_meta.json')
            if os.path.exists(stack_meta):
                with open(stack_meta) as f:
                    data = json.load(f)
                    rid = data.get('run_id')
                    if rid:
                        return rid
        except Exception:
            pass
        try:
            run_meta = os.path.join(self.project_dir, 'runtime', 'run_meta.json')
            if os.path.exists(run_meta):
                with open(run_meta) as f:
                    data = json.load(f)
                    rid = data.get('run_id')
                    if rid:
                        return rid
        except Exception:
            pass
        return 'UNKNOWN'
