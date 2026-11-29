import argparse
import asyncio
import os
import signal
import subprocess
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import time
import tempfile
import hashlib
import json
import csv
from datetime import datetime, timezone
from utils.single_instance import acquire_lock, release_lock
from runtime.safety import SafetyManager, SafetyState
from runtime.heartbeat import Heartbeat
from runtime.log_manager import rotate_logs, check_disk_space
from core.health_monitor import HealthMonitor
import pathlib
from pathlib import Path
import tg_notify
import account_manager
import exchange_client
import ledger_manager
from utils.api_resolver import build_key_candidates
from core.account_snapshot import AccountSnapshot, AccountHealthState
from accounting.ledger import Ledger, LedgerEntry
from accounting.equity_curve import EquityCurve
from accounting.reconcile import reconcile_snapshot
from core.typing_utils import normalize_account_snapshot, NumericParseError, to_float
from tools.live_lite_guard import run_live_lite_guard
from core.equity import EquityManager
import threading
from core.autonomy import AutonomyManager

class AccountSnapshotScheduler:
    def __init__(self, account_id, account_config, interval_sec=300, max_consecutive_failures=3):
        self.account_id = account_id
        self.account_config = account_config
        self.interval_sec = interval_sec
        self.max_consecutive_failures = max_consecutive_failures
        self.consecutive_failures = 0
        self.last_health = AccountHealthState.UNKNOWN
        self.running = False
        self.thread = None
        self.client = exchange_client.ExchangeClient(account_id, account_config)

    def start(self):
        self.running = True
        # Take initial snapshot
        self._take_snapshot()
        # Start periodic thread
        self.thread = threading.Thread(target=self._run)
        self.thread.daemon = True
        self.thread.start()

    def stop(self):
        self.running = False
        if self.thread:
            self.thread.join()

    def _run(self):
        while self.running:
            time.sleep(self.interval_sec)
            if self.running:
                self._take_snapshot()

    def _take_snapshot(self):
        try:
            snapshot = self.client.fetch_account_snapshot('SCHEDULER', None)
            if snapshot:
                self.consecutive_failures = 0
                new_health = AccountHealthState.HEALTHY
                if new_health != self.last_health:
                    if self.last_health == AccountHealthState.UNHEALTHY:
                        # Recovery
                        emit_event({
                            'event_type': 'ACCOUNT_RECOVERED',
                            'reason': 'snapshot_success',
                            'source': 'SNAPSHOT_SCHEDULER',
                            'payload': {'account_id': self.account_id}
                        })
                        # Auto-resume if pause.auto
                        if Path('runtime/pause.auto').exists():
                            Path('runtime/pause.auto').unlink()
                            Path('runtime/pause').unlink(missing_ok=True)
                    self.last_health = new_health
                # Update heartbeat with snapshot data
                # (placeholder)
            else:
                self.consecutive_failures += 1
                if self.consecutive_failures >= self.max_consecutive_failures:
                    new_health = AccountHealthState.UNHEALTHY
                    if new_health != self.last_health:
                        emit_event({
                            'event_type': 'ACCOUNT_LOST',
                            'reason': f'{self.consecutive_failures}_consecutive_failures',
                            'source': 'SNAPSHOT_SCHEDULER',
                            'payload': {'account_id': self.account_id}
                        })
                        # Auto-pause
                        Path('runtime/pause.auto').touch()
                        Path('runtime/pause').touch()
                    self.last_health = new_health
        except Exception as e:
            print(f"AccountSnapshotScheduler error: {e}")


def emit_event(event, events_file='logs/events_unified.csv'):
    pathlib.Path('logs').mkdir(exist_ok=True)
    header = [
        "ts_utc",
        "run_id",
        "symbol",
        "decision_id",
        "action_id",
        "event_type",
        "side",
        "price",
        "qty",
        "r_multiple",
        "equity",
        "confidence_final",
        "market_state",
        "fsm_state",
        "reason",
        "source",
        "payload",
    ]
    exists = pathlib.Path(events_file).exists()
    with open(events_file, 'a', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=header)
        if not exists:
            writer.writeheader()
        out = {k: event.get(k, "") for k in header}
        if 'payload' in event:
            out['payload'] = event['payload']  # Add payload if present
        writer.writerow(out)

def _read_yaml(path: str) -> dict:
    import yaml
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}

def perform_account_snapshot(account_id: str, client: exchange_client.ExchangeClient, health: AccountHealthState, cfg: dict, notifier: tg_notify.TGNotifier, run_id: str, account_mgr: account_manager.AccountManager):
    """Perform account snapshot and handle success/failure."""
    acc_cfg = account_mgr.get_account_config(account_id)
    source = acc_cfg['api_source']
    profile = acc_cfg.get('api_profile_name')

    snapshot = client.fetch_account_snapshot(source, profile)
    now = datetime.now(timezone.utc)

    if snapshot:
        # Success
        prev_status = health.status
        health.consecutive_fail = 0
        health.last_ok_ts_utc = now
        health.status = "OK"
        health.last_reason = None

        # Emit event
        emit_event({
            'ts_utc': now.isoformat(),
            'run_id': run_id,
            'account_id': account_id,
            'event_type': 'ACCOUNT_SNAPSHOT',
            'payload': json.dumps({
                'equity': snapshot.equity,
                'free_margin': snapshot.free_margin,
                'positions': snapshot.positions,
                'can_trade': snapshot.can_trade,
                'source': snapshot.source,
                'profile': snapshot.profile
            })
        })

        try:
            snap_path = pathlib.Path('runtime/account_snapshot.json')
            snap_path.parent.mkdir(exist_ok=True)
            snap_path.write_text(json.dumps({
                'account_id': account_id,
                'equity': snapshot.equity,
                'free_margin': snapshot.free_margin,
                'positions': snapshot.positions,
                'positions_count': snapshot.positions,
                'open_orders_count': snapshot.open_orders_count,
                'market': snapshot.market,
                'can_trade': snapshot.can_trade,
                'source': snapshot.source,
                'profile': snapshot.profile,
                'ts_utc': snapshot.ts_utc.isoformat(),
            }, ensure_ascii=False, indent=2), encoding='utf-8')
        except Exception:
            pass

        # Check if recovered
        if prev_status == "LOST":
            # Recovered
            emit_event({
                'ts_utc': now.isoformat(),
                'run_id': run_id,
                'account_id': account_id,
                'event_type': 'ACCOUNT_RECOVERED',
                'payload': json.dumps({'reason': 'snapshot_success'})
            })
            if health.last_alert_ts is None or (now - health.last_alert_ts).total_seconds() > cfg.get('tg_dedupe_sec', 600):
                notifier.send_alert({
                    "type": "ACCOUNT",
                    "reason": "RECOVERED",
                    "account_id": account_id,
                    "details": f"equity={snapshot.equity:.2f} positions={snapshot.positions}"
                })
                health.last_alert_ts = now

            # Auto-resume if configured
            if cfg.get('recover_resume', True):
                pause_file = pathlib.Path('runtime/pause')
                auto_pause_file = pathlib.Path('runtime/pause.auto')
                if auto_pause_file.exists():
                    try:
                        pause_file.unlink()
                        auto_pause_file.unlink()
                        emit_event({
                            'ts_utc': now.isoformat(),
                            'run_id': run_id,
                            'event_type': 'CONTROL',
                            'action': 'RESUME',
                            'reason': 'ACCOUNT_RECOVERED'
                        })
                    except Exception as e:
                        print(f"Failed to remove auto-pause: {e}")

    else:
        # Failure
        health.consecutive_fail += 1
        health.last_snapshot_ts_utc = now
        reason = client.api_reason or "NETWORK_ERROR"
        health.last_reason = reason

        if health.consecutive_fail >= cfg.get('max_consecutive_fail', 2):
            if health.status != "LOST":
                health.status = "LOST"
                emit_event({
                    'ts_utc': now.isoformat(),
                    'run_id': run_id,
                    'account_id': account_id,
                    'event_type': 'ACCOUNT_LOST',
                    'payload': json.dumps({'reason': reason})
                })
                if health.last_alert_ts is None or (now - health.last_alert_ts).total_seconds() > cfg.get('tg_dedupe_sec', 600):
                    notifier.send_alert({
                        "type": "ACCOUNT",
                        "reason": "LOST",
                        "account_id": account_id,
                        "details": f"reason={reason}"
                    })
                    health.last_alert_ts = now

                # Auto-pause
                if cfg.get('fail_pause', True):
                    pause_file = pathlib.Path('runtime/pause')
                    auto_pause_file = pathlib.Path('runtime/pause.auto')
                    if not pause_file.exists():
                        try:
                            pause_file.touch()
                            auto_pause_file.touch()
                            emit_event({
                                'ts_utc': now.isoformat(),
                                'run_id': run_id,
                                'event_type': 'CONTROL',
                                'action': 'PAUSE',
                                'reason': 'ACCOUNT_LOST'
                            })
                        except Exception as e:
                            print(f"Failed to create auto-pause: {e}")
        else:
            # Single fail
            emit_event({
                'ts_utc': now.isoformat(),
                'run_id': run_id,
                'account_id': account_id,
                'event_type': 'ACCOUNT_SNAPSHOT_FAIL',
                'payload': json.dumps({'reason': reason})
            })

def check_config_integrity(config_path, lock_path, profile, profiles_dir, prefer_file_secrets, allow_update, mode):
    from tools.config_integrity import check_integrity
    ok, cfg_hash = check_integrity(
        config_path,
        lock_path,
        profile,
        profiles_dir,
        prefer_file_secrets,
        allow_update,
        mode
    )
    return ok, cfg_hash

def load_trade_state(state_file):
    if pathlib.Path(state_file).exists():
        with open(state_file, 'r') as f:
            return json.load(f)
    return {}

def check_control_commands():
    kill_file = pathlib.Path('runtime/kill')
    pause_file = pathlib.Path('runtime/pause')
    if kill_file.exists():
        kill_file.unlink()
        return 'kill'
    if pause_file.exists():
        pause_file.unlink()
        return 'pause'
    return None

def emit_event(event, events_file='logs/events_unified.csv'):
    pathlib.Path('logs').mkdir(exist_ok=True)
    header = [
        "ts_utc",
        "run_id",
        "symbol",
        "decision_id",
        "action_id",
        "event_type",
        "side",
        "price",
        "qty",
        "r_multiple",
        "equity",
        "confidence_final",
        "market_state",
        "fsm_state",
        "reason",
        "source",
        "payload",
    ]
    exists = pathlib.Path(events_file).exists()
    with open(events_file, 'a', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=header)
        if not exists:
            writer.writeheader()
        out = {k: event.get(k, "") for k in header}
        if 'payload' in event:
            out['payload'] = event['payload']  # Add payload if present
        writer.writerow(out)

def do_account_probe(args, config, notifier, suppress_startup_alerts=False):
    """Perform account probe: integrity check, snapshot, unified events."""
    # Config integrity verify (already done above, but ensure no update)
    # Load account manager
    account_mgr = account_manager.AccountManager(
        'config/accounts.yaml',
        args.profile,
        args.profiles_dir,
        args.prefer_file_secrets
    )

    active_accounts = account_mgr.get_active_accounts()
    if not active_accounts:
        print("ACCOUNT_PROBE_FAIL no_active_accounts")
        emit_event({
            'event_type': 'ACCOUNT_NO_API',
            'reason': 'no_active_accounts',
            'source': 'ACCOUNT_PROBE'
        })
        if not suppress_startup_alerts:
            notifier.send_alert({"type": "ACCOUNT", "reason": "NO_ACTIVE_ACCOUNTS"})
        return False

    account_id = active_accounts[0]  # Assume single account
    acc_cfg = account_mgr.get_account_config(account_id)
    client = exchange_client.ExchangeClient(account_id, acc_cfg)

    try:
        # Fetch account snapshot
        snapshot_obj = client.fetch_account_snapshot('ACCOUNT_PROBE', args.profile)
        if not snapshot_obj:
            print("ACCOUNT_PROBE_FAIL snapshot_failed")
            emit_event({
                'event_type': 'ACCOUNT_SNAPSHOT_FAIL',
                'reason': 'snapshot_failed',
                'source': 'ACCOUNT_PROBE',
                'payload': json.dumps({'account_id': account_id})
            })
            if not suppress_startup_alerts:
                notifier.send_alert({"type": "ACCOUNT", "reason": "SNAPSHOT_FAILED"})
            return False

        snapshot_raw = {
            'account_id': getattr(snapshot_obj, 'account_id', account_id),
            'market': getattr(snapshot_obj, 'market', 'UNKNOWN'),
            'equity': getattr(snapshot_obj, 'equity', 0),
            'free_margin': getattr(snapshot_obj, 'free_margin', 0),
            'positions_count': getattr(snapshot_obj, 'positions', 0),
            'open_orders_count': getattr(snapshot_obj, 'open_orders_count', 0),
            'can_trade': getattr(snapshot_obj, 'can_trade', False),
            'ts_utc': snapshot_obj.ts_utc.isoformat(),
            'source': getattr(snapshot_obj, 'source', 'ACCOUNT_PROBE'),
            'profile': getattr(snapshot_obj, 'profile', args.profile)
        }
        try:
            snapshot = normalize_account_snapshot(snapshot_raw)
        except NumericParseError as exc:
            emit_event({
                'event_type': 'ACCOUNT_SNAPSHOT_INVALID',
                'reason': f"NUMERIC_PARSE_ERROR:{exc.field}",
                'source': 'ACCOUNT_PROBE',
                'payload': json.dumps({'field': exc.field, 'raw_value': exc.raw})
            })
            if not suppress_startup_alerts:
                notifier.send_alert({"type": "ACCOUNT", "reason": "SNAPSHOT_PARSE_ERROR", "details": f"field={exc.field}"})
            return False

        # Validate snapshot
        market = snapshot.get('market', 'UNKNOWN')
        equity = snapshot.get('equity', 0)
        free_margin = snapshot.get('free_margin', 0)
        positions_count = snapshot.get('positions_count', 0)
        open_orders_count = snapshot_raw['open_orders_count']
        snapshot['open_orders_count'] = open_orders_count
        can_trade = snapshot.get('can_trade', False)

        if args.snapshot_out:
            destination = args.snapshot_out.resolve()
            destination.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                dir=destination.parent, mode="w", encoding="utf-8", delete=False
            ) as file:
                temporary = Path(file.name)
            try:
                temporary.write_text(json.dumps(snapshot, indent=2) + "\n", encoding="utf-8")
                temporary.replace(destination)
            finally:
                temporary.unlink(missing_ok=True)

        print(f"ACCOUNT_PROBE_OK account={account_id} market={market} equity={equity} free_margin={free_margin} positions={positions_count} orders={open_orders_count} can_trade={can_trade}")

        # Emit unified event
        emit_event({
            'event_type': 'ACCOUNT_SNAPSHOT',
            'equity': equity,
            'reason': 'account_probe',
            'source': 'ACCOUNT_PROBE',
            'payload': json.dumps(snapshot)
        })

        # Send TG alert with summary (no secrets) - suppress if after LIVE_SESSION_STARTED
        if not suppress_startup_alerts:
            notifier.send_alert({
                "type": "ACCOUNT_SNAPSHOT",
                "account_id": account_id,
                "market": market,
                "equity": equity,
                "can_trade": can_trade,
                "positions": positions_count,
                "orders": open_orders_count
            })

        return True

    except Exception as e:
        print(f"ACCOUNT_PROBE_EXCEPTION {str(e)}")
        emit_event({
            'event_type': 'ACCOUNT_SNAPSHOT_FAIL',
            'reason': 'exception',
            'source': 'ACCOUNT_PROBE',
            'payload': json.dumps({'exception': str(e)})
        })
        if not suppress_startup_alerts:
            notifier.send_alert({"type": "ACCOUNT", "reason": "EXCEPTION", "details": str(e)})
        return False


def main():
    print("Starting MSE service")
    parser = argparse.ArgumentParser(description='MSE 24/7 Service Runner')
    parser.add_argument('--config', required=True, help='Config YAML path')
    parser.add_argument('--mode', choices=['REPLAY', 'LIVE'], default='REPLAY', help='Run mode')
    parser.add_argument('--lock_file', default='mse.lock', help='Lock file path')
    parser.add_argument('--runtime_state_file', default='runtime/runtime_state.json', help='Runtime state file')
    parser.add_argument('--heartbeat_file', default='runtime/heartbeat.json', help='Heartbeat file')
    parser.add_argument('--lock_path', default='configs/config.lock.json', help='Config lock file path')
    parser.add_argument('--trade_state_file', default='logs/trade_state.json', help='Trade state file')
    parser.add_argument('--dry_run', action='store_true', help='Dry run mode')
    parser.add_argument('--armed', action='store_true', help='Armed for execution')
    parser.add_argument('--tg_test', action='store_true', help='Send TG test messages and exit')
    parser.add_argument('--account_probe', action='store_true', help='Read account inventory and exit')
    parser.add_argument('--snapshot-out', type=Path, help='Save a private JSON snapshot from --account_probe')
    parser.add_argument('--profile', help='Profile name for secrets')
    parser.add_argument('--profiles_dir', default='configs/profiles', help='Profiles directory')
    parser.add_argument('--prefer_file_secrets', action='store_true', help='Prefer file secrets over env')
    parser.add_argument('--live_lite', action='store_true', help='LIVE-lite mode: 1 symbol, 1 policy, low risk')
    parser.add_argument('--update_lock', action='store_true', help='Explicitly allow updating config lock (non-LIVE modes only)')
    args = parser.parse_args()
    if args.snapshot_out and not args.account_probe:
        parser.error("--snapshot-out requires --account_probe")
    if args.snapshot_out and args.snapshot_out.resolve() in (Path(args.config).resolve(), Path(args.lock_path).resolve()):
        parser.error("--snapshot-out must differ from the configuration and lock paths")
    if args.account_probe and (args.live_lite or args.armed):
        parser.error("--account_probe cannot be combined with an armed launch")
    print(f"Args parsed: mode={args.mode}, armed={args.armed}, dry_run={args.dry_run}")

    # ACCOUNT PROBE = VERIFY ONLY
    if args.account_probe:
        args.mode = 'PROBE'
        args.armed = False
        args.dry_run = True
        print("ACCOUNT_PROBE forced: mode=PROBE armed=False dry_run=True")

    # Load config EARLY
    config = _read_yaml(args.config)
    account_snapshot_cfg = config.get('account_snapshot', {})

    # LIVE-lite mode override
    if args.live_lite:
        args.mode = 'LIVE'
        args.armed = True
        args.dry_run = False
        print("LIVE-lite mode: overriding to LIVE, armed=True, dry_run=False")

        # LIVE-lite gates
        symbols = config.get('market', {}).get('symbols', [])
        if len(symbols) != 1:
            print("LIVE-lite FAIL: must have exactly 1 symbol")
            sys.exit(1)
        if not config.get('policy', {}).get('enabled', False):
            print("LIVE-lite FAIL: policy must be enabled")
            sys.exit(1)
        # base_risk_pct интерпретируется как ПРОЦЕНТ (1.0 = 1%)
        risk_pct = config.get('risk', {}).get('base_risk_pct', 1.0)
        if risk_pct > 2.0:
            print("LIVE-lite FAIL: risk must be <= 2%")
            sys.exit(1)

    notifier = tg_notify.TGNotifier(args.config)

    # Ensure runtime dir
    pathlib.Path('runtime').mkdir(exist_ok=True)

    # Config integrity (after config load, before lock acquire)
    # Compute allow_update strictly per policy
    allow_update = (
        bool(args.update_lock)
        and args.mode in {"REPLAY", "PRE_LIVE", "PROBE"}
        and (not args.live_lite)
        and (not args.account_probe)
    )
    ok, config_hash = check_config_integrity(
        args.config,
        args.lock_path,
        args.profile,
        args.profiles_dir,
        args.prefer_file_secrets,
        allow_update,
        args.mode
    )
    if not ok or not config_hash:
        notifier.send_alert({"type": "CONFIG", "reason": "INTEGRITY_FAIL"})
        print("Config integrity failed")
        sys.exit(1)

    # Pre-launch gate for LIVE (only after integrity)
    if args.mode == 'LIVE' and not os.getenv('MSE_SKIP_PRELIVE'):
        print("Running pre-live check...")
        result = subprocess.run([sys.executable, 'tools/pre_live_check.py', '--config', args.config, '--profile', args.profile or '', '--profiles_dir', args.profiles_dir, '--lock_path', args.lock_path] + (['--prefer_file_secrets'] if args.prefer_file_secrets else []), capture_output=True, text=True)
        if result.returncode != 0:
            print("PRE_LIVE_CHECK FAIL")
            print(result.stdout)
            print(result.stderr)
            sys.exit(1)
        print("Pre-live check GO")

    # Account probe mode
    if args.account_probe:
        passed = do_account_probe(args, config, notifier, suppress_startup_alerts=args.snapshot_out is not None)
        sys.exit(0 if passed else 1)

    # Acquire lock
    print("Acquiring lock")
    locked, msg = acquire_lock(args.lock_file)
    if not locked:
        notifier.send_alert({"type": "LOCK", "reason": msg})
        print(f"Failed to acquire lock: {msg}")
        sys.exit(1)
    print("Lock acquired")

    # Initialize safety
    safety = SafetyManager(args.runtime_state_file)
    safety.state = SafetyState.RUNNING  # Reset to running on startup
    safety.reason = ""
    safety.save_state()

    # Load trade state for restart safety
    trade_state = load_trade_state(args.trade_state_file)
    open_position = bool(trade_state.get('open_position'))

    # Determine armed and execution_enabled
    armed = args.armed
    execution_enabled = (args.mode == 'LIVE') and armed and (not args.dry_run)

    # Track if LIVE_SESSION_STARTED was sent
    live_session_started_sent = False

    # Initialize heartbeat
    heartbeat = Heartbeat(args.heartbeat_file, interval=30)  # Back to 30s
    heartbeat.update_payload(
        mode=args.mode,
        armed=armed,
        dry_run=args.dry_run,
        config_hash=config_hash,
        execution_enabled=execution_enabled,
        symbol='BTCUSDT',  # Placeholder
        policy_count=1,
        open_positions=1 if open_position else 0,
        risk_pct=1.0,  # Placeholder
        dd_pct=0.0,  # Placeholder
    )
    heartbeat.start()

    # Create run_meta
    run_meta = {
        'ts_start': datetime.now(timezone.utc).isoformat(),
        'mode': args.mode,
        'armed': armed,
        'dry_run': args.dry_run,
        'config_path': str(args.config),
        'config_hash': config_hash,
        'run_id': f"{args.mode}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}",
        'symbols': ['BTCUSDT'],  # Placeholder
        'policy_count': 1  # Placeholder
    }

    if args.mode == 'LIVE' and armed and args.dry_run:
        notifier.send_alert({"type": "SANITY", "reason": "LIVE is in DRY_RUN", "run_id": run_meta['run_id']})

    run_meta_file = pathlib.Path('logs/run_meta.json')
    run_meta_file.parent.mkdir(exist_ok=True)
    with open(run_meta_file, 'w') as f:
        json.dump(run_meta, f, indent=2)

    # Emit CONFIG_HASH event
    config_event = {
        'ts_utc': datetime.now(timezone.utc).isoformat(),
        'run_id': run_meta['run_id'],
        'symbol': '',
        'decision_id': '',
        'action_id': '',
        'event_type': 'CONFIG_HASH',
        'side': '',
        'price': '',
        'qty': '',
        'r_multiple': '',
        'equity': '',
        'confidence_final': '',
        'market_state': '',
        'fsm_state': '',
        'reason': 'Startup config hash',
        'source': 'RUN_SERVICE',
        'payload': json.dumps({
            'config_hash': config_hash,
            'config_path': str(args.config),
            'mode': args.mode,
            'armed': armed,
            'dry_run': args.dry_run
        })
    }
    emit_event(config_event)

    # Load accounts
    account_mgr = account_manager.AccountManager('config/accounts.yaml', args.profile, args.profiles_dir, args.prefer_file_secrets)
    clients = {}
    ledgers = {}
    new_ledgers = {}
    equity_curves = {}
    for acc_id in account_mgr.get_active_accounts():
        acc_cfg = account_mgr.get_account_config(acc_id)
        client = exchange_client.ExchangeClient(acc_id, acc_cfg)
        clients[acc_id] = client
        ledgers[acc_id] = ledger_manager.LedgerManager(acc_id, client)
        new_ledgers[acc_id] = Ledger(on_error=lambda payload, acc=acc_id: emit_event({
            'ts_utc': datetime.now(timezone.utc).isoformat(),
            'run_id': run_meta['run_id'],
            'account_id': acc,
            'event_type': 'LEDGER_PARSE_INVALID',
            'reason': f"NUMERIC_PARSE_ERROR:{payload.get('field', 'unknown')}",
            'payload': json.dumps({
                'field': payload.get('field'),
                'raw_value': payload.get('raw_value'),
                'hint': payload.get('hint', '')
            })
        }))
        equity_curves[acc_id] = EquityCurve(ledger=new_ledgers[acc_id])
        # Rebuild equity curve from any existing ledger entries so pre-live has data rows
        equity_curves[acc_id].update_from_ledger()
        
        # Diagnostics print
        if client.api_reason != 'SUCCESS':
            if acc_cfg['api_source'] == 'ENV':
                candidates = build_key_candidates(acc_id)
                present = []
                missing = []
                for key_env, secret_env in candidates:
                    key_present = bool(os.getenv(key_env, '').strip())
                    secret_present = bool(os.getenv(secret_env, '').strip())
                    if key_present and secret_present:
                        present.append(f"{key_env}/{secret_env}")
                    else:
                        missing.append(f"{key_env}/{secret_env}")
                print(f"API_LOOKUP account_id={acc_id} source=ENV reason={client.api_reason} candidates={candidates}; found={','.join(present)} missing={','.join(missing)}")
            else:
                print(f"API_LOOKUP account_id={acc_id} source=FILE profile={acc_cfg['api_profile_name']} path={acc_cfg['api_profile_path']} reason={client.api_reason}")
        
        # Emit ACCOUNT_SNAPSHOT or NO_API
        if client.api_reason == 'SUCCESS':
            snapshot = client.get_account_snapshot()
            try:
                snapshot = normalize_account_snapshot(snapshot)
            except NumericParseError as exc:
                emit_event({
                    'ts_utc': datetime.now(timezone.utc).isoformat(),
                    'run_id': run_meta['run_id'],
                    'account_id': acc_id,
                    'event_type': 'ACCOUNT_SNAPSHOT_INVALID',
                    'reason': f"NUMERIC_PARSE_ERROR:{exc.field}",
                    'payload': json.dumps({'field': exc.field, 'raw_value': exc.raw})
                })
                continue
            emit_event({
                'ts_utc': datetime.now(timezone.utc).isoformat(),
                'run_id': run_meta['run_id'],
                'account_id': acc_id,
                'event_type': 'ACCOUNT_SNAPSHOT',
                'payload': json.dumps(snapshot)
            })
            # Send ACCOUNT OK alert only in non-LIVE modes (per OPS/UX spec 2.3)
            if args.mode != 'LIVE':
                notifier.send_alert({
                    "type": "ACCOUNT", 
                    "reason": "OK", 
                    "account_id": acc_id, 
                    "alias": acc_cfg.get('alias', acc_id),
                    "market": "USD-M Futures",
                    "can_trade": 1 if not acc_cfg.get('read_only', False) else 0,
                    "equity": snapshot.get('equity', 0),
                    "free": snapshot.get('free_margin', snapshot.get('free', 0)),
                    "positions": snapshot.get('positions_count', 0),
                    "source": acc_cfg['api_source'],
                    "profile": acc_cfg['api_profile_name'],
                    "path": acc_cfg['api_profile_path'],
                    "run_id": run_meta['run_id']
                })
        elif client.api_reason == 'CLOCK_SKEW':
            # Clock skew handled, send warning alert
            snapshot = client.get_account_snapshot()
            try:
                snapshot = normalize_account_snapshot(snapshot)
            except NumericParseError as exc:
                emit_event({
                    'ts_utc': datetime.now(timezone.utc).isoformat(),
                    'run_id': run_meta['run_id'],
                    'account_id': acc_id,
                    'event_type': 'ACCOUNT_SNAPSHOT_INVALID',
                    'reason': f"NUMERIC_PARSE_ERROR:{exc.field}",
                    'payload': json.dumps({'field': exc.field, 'raw_value': exc.raw})
                })
                continue
            emit_event({
                'ts_utc': datetime.now(timezone.utc).isoformat(),
                'run_id': run_meta['run_id'],
                'account_id': acc_id,
                'event_type': 'ACCOUNT_SNAPSHOT',
                'payload': json.dumps(snapshot)
            })
            notifier.send_alert({
                "type": "ACCOUNT", 
                "reason": "CLOCK_SKEW", 
                "account_id": acc_id, 
                "alias": acc_cfg.get('alias', acc_id),
                "market": "USD-M Futures",
                "can_trade": 1 if not acc_cfg.get('read_only', False) else 0,
                "equity": snapshot.get('equity', 0),
                "free": snapshot.get('free_margin', snapshot.get('free', 0)),
                "positions": snapshot.get('positions_count', 0),
                "offset_ms": client.time_offset_ms,
                "source": acc_cfg['api_source'],
                "profile": acc_cfg['api_profile_name'],
                "path": acc_cfg['api_profile_path'],
                "run_id": run_meta['run_id']
            })
        else:
            emit_event({
                'ts_utc': datetime.now(timezone.utc).isoformat(),
                'run_id': run_meta['run_id'],
                'account_id': acc_id,
                'event_type': 'ACCOUNT_NO_API',
                'payload': json.dumps({'reason': client.api_reason, 'source': acc_cfg['api_source'], 'profile': acc_cfg['api_profile_name'], 'path': acc_cfg['api_profile_path']})
            })
            # Alert with details
            details = f"reason={client.api_reason} source={acc_cfg['api_source']}"
            if acc_cfg['api_profile_name']:
                details += f" profile={acc_cfg['api_profile_name']}"
            if acc_cfg['api_profile_path']:
                details += f" path={acc_cfg['api_profile_path']}"
            notifier.send_alert({
                "type": "ACCOUNT", 
                "reason": "NO_API", 
                "account_id": acc_id, 
                "details": details,
                "run_id": run_meta['run_id']
            })

    # Emit initial EQUITY_UPDATE based on EquityManager (contract observability)
    try:
        eq_cfg = config.get('equity', {}) or {}
        eq_mgr = EquityManager(
            snapshot_path=Path(eq_cfg.get('snapshot_path', 'runtime/account_snapshot.json')),
            equity_curve_path=Path(eq_cfg.get('equity_curve_path', 'logs/equity_curve.csv')),
            require_snapshot_for_live_lite=bool(eq_cfg.get('require_snapshot_for_live_lite', True)),
            max_staleness_sec=int(eq_cfg.get('max_staleness_sec', 120)),
            max_upside_buffer_usdt=float(eq_cfg.get('max_upside_buffer_usdt', 0.0))
        )
        eq_now = eq_mgr.get_equity_now()
        emit_event({
            'ts_utc': datetime.now(timezone.utc).isoformat(),
            'run_id': run_meta['run_id'],
            'event_type': 'EQUITY_UPDATE',
            'reason': '',
            'source': eq_now.source,
            'payload': json.dumps({
                'equity_value': eq_now.equity,
                'source': eq_now.source,
                'stale': bool(eq_now.is_stale),
                'fallback': bool(eq_now.is_fallback),
                'dd_pct': eq_now.dd_pct,
                'risk_pct_effective': eq_now.risk_pct_effective,
                'risk_block_reason': eq_now.risk_block_reason
            })
        })
    except Exception as _:
        # Non-fatal: continue service
        pass

    if args.account_probe:
        print("Account probe completed")
        sys.exit(0)

    # Initialize account snapshot scheduler
    if account_snapshot_cfg.get('enabled', False):
        health_states = {}
        for acc_id in clients:
            health_states[acc_id] = AccountHealthState(
                last_ok_ts_utc=None,
                last_snapshot_ts_utc=None,
                consecutive_fail=0,
                status="UNKNOWN",
                last_reason=None,
                last_alert_ts=None
            )

        # First snapshot
        for acc_id, client in clients.items():
            perform_account_snapshot(acc_id, client, health_states[acc_id], account_snapshot_cfg, notifier, run_meta['run_id'], account_mgr)

        # Start scheduler
        def snapshot_scheduler():
            while True:
                time.sleep(account_snapshot_cfg.get('interval_sec', 300))
                for acc_id, client in clients.items():
                    perform_account_snapshot(acc_id, client, health_states[acc_id], account_snapshot_cfg, notifier, run_meta['run_id'], account_mgr)

        scheduler_thread = threading.Thread(target=snapshot_scheduler, daemon=True)
        scheduler_thread.start()

    # Send STARTUP alert only in non-LIVE modes (per OPS/UX spec 2.3: suppress noise after LIVE_SESSION_STARTED)
    if args.mode != 'LIVE':
        notifier.send_alert({"type": "STARTUP", "reason": "STARTED", "run_id": run_meta['run_id']})

    # LIVE-lite guard: Deterministic safety gate before trading
    if args.live_lite:
        # FRESHNESS GATE: audit_all must be PASS and not older than 2 hours
        print("Checking audit_all freshness gate...")
        audit_all_path = Path('logs/audit_all.json')
        if audit_all_path.exists():
            with open(audit_all_path, 'r') as f:
                audit_data = json.load(f)
            
            audit_verdict = audit_data.get('verdict', 'UNKNOWN')
            audit_ts_str = audit_data.get('ts_utc', '')
            
            if audit_ts_str:
                audit_ts = datetime.fromisoformat(audit_ts_str)
                audit_age = (datetime.now(timezone.utc) - audit_ts).total_seconds()
                
                freshness_fail_reasons = []
                if audit_verdict != 'PASS':
                    freshness_fail_reasons.append(f"AUDIT_ALL_NOT_PASS verdict={audit_verdict}")
                
                if audit_age > 7200:  # 2 hours
                    freshness_fail_reasons.append(f"AUDIT_ALL_STALE age={audit_age:.0f}s")
                
                if freshness_fail_reasons:
                    print(f"FRESHNESS GATE FAIL: {' | '.join(freshness_fail_reasons)}")
                    emit_event({
                        'ts_utc': datetime.now(timezone.utc).isoformat(),
                        'run_id': run_meta['run_id'],
                        'event_type': 'LIVE_LITE_FRESHNESS_GATE_FAIL',
                        'reason': ' | '.join(freshness_fail_reasons),
                        'payload': json.dumps({
                            'audit_verdict': audit_verdict,
                            'audit_age_sec': audit_age
                        })
                    })
                    notifier.send_alert({
                        "type": "FRESHNESS_GATE",
                        "verdict": "FAIL",
                        "reasons": freshness_fail_reasons
                    })
                    print("Exiting (freshness gate blocked start)")
                    release_lock(args.lock_file)
                    sys.exit(2)
                
                print(f"Freshness gate PASS (audit_all age={audit_age:.0f}s)")
        else:
            print("WARNING: audit_all.json not found, skipping freshness gate")
        
        print("Running LIVE-lite guard...")
        
        # Get primary account (first active)
        primary_account_id = next(iter(account_mgr.get_active_accounts()))
        primary_client = clients[primary_account_id]
        
        # Build resolved config from config + policy overrides
        resolved_config = {
            'symbols': config.get('market', {}).get('symbols', []),
            'policy_toggles': config.get('policy', {}).get('toggles', {}),
            'risk_pct': config.get('risk', {}).get('base_risk_pct', 1.0)
        }
        
        guard_cfg = config.get('live_lite_guard', {})
        guard_result = run_live_lite_guard(
            resolved_config=resolved_config,
            account_id=primary_account_id,
            exchange_client=primary_client,
            config_hash=config_hash,
            now_utc=None,
            cfg_guard=guard_cfg
        )
        
        # Emit LIVE_LITE_GUARD_START event
        emit_event({
            'ts_utc': datetime.now(timezone.utc).isoformat(),
            'run_id': run_meta['run_id'],
            'account_id': primary_account_id,
            'event_type': 'LIVE_LITE_GUARD_START',
            'payload': json.dumps({
                'config_hash': config_hash,
                'symbol_scope': config.get('market', {}).get('symbols', []),
                'risk_pct': config.get('risk', {}).get('base_risk_pct', 1.0),
                'checks': guard_result.checks,
                'ok': guard_result.ok
            })
        })
        
        if not guard_result.ok:
            # FAIL: Emit event + alert, exit
            emit_event({
                'ts_utc': datetime.now(timezone.utc).isoformat(),
                'run_id': run_meta['run_id'],
                'account_id': primary_account_id,
                'event_type': 'LIVE_LITE_GUARD_FAIL',
                'reason': ' | '.join(guard_result.reasons),
                'payload': json.dumps({
                    'config_hash': config_hash,
                    'reasons': guard_result.reasons,
                    'checks': guard_result.checks,
                    'snapshot': guard_result.snapshot
                })
            })
            
            notifier.send_alert({
                "type": "LIVE_LITE_GUARD",
                "verdict": "FAIL",
                "account_id": primary_account_id,
                "reasons": guard_result.reasons,
                "checks": guard_result.checks,
                "run_id": run_meta['run_id']
            })
            
            print(f"LIVE-lite guard FAILED: {guard_result.reasons}")
            sys.exit(2)
        
        else:
            # PASS: Emit event + info alert
            emit_event({
                'ts_utc': datetime.now(timezone.utc).isoformat(),
                'run_id': run_meta['run_id'],
                'account_id': primary_account_id,
                'event_type': 'LIVE_LITE_GUARD_OK',
                'payload': json.dumps({
                    'config_hash': config_hash,
                    'checks': guard_result.checks,
                    'snapshot': guard_result.snapshot
                })
            })
            
            notifier.send_alert({
                "type": "LIVE_LITE_GUARD",
                "verdict": "OK",
                "account_id": primary_account_id,
                "checks": guard_result.checks,
                "run_id": run_meta['run_id']
            })
            
            print("LIVE-lite guard PASSED")
            
            # Send startup notification to Telegram
            notifier.send_alert({
                "type": "SYSTEM",
                "reason": "LIVE_LITE_START",
                "run_id": run_meta['run_id'],
                "symbol": config.get('market', {}).get('symbols', ['ETH/USDT'])[0],
                "details": f"Guard passed, system armed and ready"
            })

    # Emit LIVE_SESSION_STARTED for LIVE modes (after guard check, with full snapshot data)
    # Per OPS/UX spec 1.0: anchor event emitted once per run, AFTER CONFIG_INTEGRITY + ACCOUNT_OK + FRESHNESS_GATE
    # Includes: run_id, mode, symbols, equity, free_margin, risk_pct, pin=True (pinned message)
    if args.mode == 'LIVE' and not live_session_started_sent:
        # Get first account's snapshot data
        first_account = next(iter(clients.keys())) if clients else None
        equity = 0.0
        free_margin = 0.0
        if first_account:
            snapshot = clients[first_account].get_account_snapshot()
            if snapshot:
                equity = snapshot.get('equity', 0.0)
                free_margin = snapshot.get('free_margin', 0.0)
        
        live_session_event = {
            'ts_utc': datetime.now(timezone.utc).isoformat(),
            'run_id': run_meta['run_id'],
            'symbol': '',
            'decision_id': '',
            'action_id': '',
            'event_type': 'LIVE_SESSION_STARTED',
            'side': '',
            'price': '',
            'qty': '',
            'r_multiple': '',
            'equity': str(equity),
            'confidence_final': '',
            'market_state': '',
            'fsm_state': '',
            'reason': 'Live session started',
            'source': 'RUN_SERVICE',
            'payload': json.dumps({
                'run_id': run_meta['run_id'],
                'mode': 'LIVE_LITE' if args.live_lite else 'LIVE',
                'profile': args.profile,
                'ts_utc': run_meta['ts_start'],
                'config_hash': config_hash,
                'account_id': args.profile,
                'symbols': config.get('market', {}).get('symbols', []),
                'equity': equity,
                'free_margin': free_margin
            })
        }
        emit_event(live_session_event)
        notifier.send_alert({
            "type": "LIVE_SESSION_STARTED",
            "run_id": run_meta['run_id'],
            "mode": 'LIVE_LITE' if args.live_lite else 'LIVE',
            "symbols": config.get('market', {}).get('symbols', []),
            "risk_pct": config.get('risk', {}).get('base_risk_pct', 0.0),
            "ts": run_meta['ts_start'],
            "equity": equity,
            "free_margin": free_margin,
            "pin": True
        })
        live_session_started_sent = True  # Mark that LIVE_SESSION_STARTED has been sent

    if args.tg_test:
        payload = heartbeat.payload.copy()
        payload['run_id'] = run_meta['run_id']
        notifier.send_heartbeat(payload)
        print("TG test completed")
        sys.exit(0)

    # Log rotation
    log_dirs = ['logs/replay_pack', 'logs/shadow', 'logs/runtime']
    rotate_logs(log_dirs)

    # Disk check
    if not check_disk_space('.'):
        safety.pause("Disk space low")
        print("Paused due to low disk space")

    start_time = time.time()

    # Main loop
    def signal_handler(sig, frame):
        print("Shutting down...")
        heartbeat.stop()
        release_lock(args.lock_file)
        sys.exit(0)

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    try:
        previous_pause = False
        kill_emitted = False
        last_ledger_poll = 0
        last_tg_heartbeat = time.time()
        last_snapshot = time.time()
        last_ledger_sync = time.time()
        last_health_check = time.time()
        # Autonomy manager (Phase 1: stats loop)
        # Load [autonomy] config from launcher.ini if available
        autonomy_cfg = {}
        try:
            import configparser
            cp = configparser.ConfigParser()
            ini_path = os.path.join(Path('.').absolute(), 'launcher', 'launcher.ini')
            cp.read(ini_path)
            if cp.has_section('autonomy'):
                for k, v in cp.items('autonomy'):
                    autonomy_cfg[k] = v
        except Exception:
            autonomy_cfg = {}
        # Normalize numeric intervals
        for k in ['stats_interval_sec']:
            if k in autonomy_cfg:
                try:
                    autonomy_cfg[k] = int(autonomy_cfg[k])
                except Exception:
                    autonomy_cfg[k] = 300
        autonomy_enabled = str(autonomy_cfg.get('enabled', 'true')).lower() in ['1', 'true', 'yes']
        autonomy_stats_enabled = str(autonomy_cfg.get('stats_enabled', 'true')).lower() in ['1', 'true', 'yes']

        autonomy_mgr = None
        if autonomy_enabled and autonomy_stats_enabled:
            autonomy_mgr = AutonomyManager(
                project_dir=Path('.').absolute().as_posix(),
                run_id=run_meta['run_id'],
                ini_path=os.path.join(Path('.').absolute(), 'launcher', 'launcher.ini'),
                autonomy_cfg=autonomy_cfg,
                emit_event_fn=lambda e: emit_event(e),
                tg_notifier=notifier,
            )
        
        # Initialize health monitor
        health_monitor = HealthMonitor(config, clients, ledgers, equity_curves)
        
        while safety.state != safety.state.KILLED:
            cmd = check_control_commands()
            if cmd == 'pause' and not previous_pause:
                emit_event({
                    'ts_utc': datetime.now(timezone.utc).isoformat(),
                    'run_id': run_meta['run_id'],
                    'symbol': '',
                    'decision_id': '',
                    'action_id': '',
                    'event_type': 'PAUSE',
                    'side': '',
                    'price': '',
                    'qty': '',
                    'r_multiple': '',
                    'equity': '',
                    'confidence_final': '',
                    'market_state': '',
                    'fsm_state': '',
                    'reason': 'runtime_pause_file',
                    'source': 'CONTROL',
                    'payload': json.dumps({
                        'mode': args.mode,
                        'armed': armed,
                        'dry_run': args.dry_run,
                        'execution_enabled': execution_enabled,
                        'config_hash': config_hash,
                        'pause_file': 'runtime/pause'
                    })
                })
                notifier.send_alert({"type": "CONTROL", "reason": "PAUSE", "run_id": run_meta['run_id']})
                previous_pause = True
            elif cmd != 'pause' and previous_pause:
                emit_event({
                    'ts_utc': datetime.now(timezone.utc).isoformat(),
                    'run_id': run_meta['run_id'],
                    'symbol': '',
                    'decision_id': '',
                    'action_id': '',
                    'event_type': 'RESUME',
                    'side': '',
                    'price': '',
                    'qty': '',
                    'r_multiple': '',
                    'equity': '',
                    'confidence_final': '',
                    'market_state': '',
                    'fsm_state': '',
                    'reason': 'runtime_pause_cleared',
                    'source': 'CONTROL',
                    'payload': json.dumps({
                        'mode': args.mode,
                        'armed': armed,
                        'dry_run': args.dry_run,
                        'execution_enabled': execution_enabled,
                        'config_hash': config_hash,
                        'pause_file': 'runtime/pause'
                    })
                })
                notifier.send_alert({"type": "CONTROL", "reason": "RESUME", "run_id": run_meta['run_id']})
                previous_pause = False
            if cmd == 'kill' and not kill_emitted:
                emit_event({
                    'ts_utc': datetime.now(timezone.utc).isoformat(),
                    'run_id': run_meta['run_id'],
                    'symbol': '',
                    'decision_id': '',
                    'action_id': '',
                    'event_type': 'KILL_REQUESTED',
                    'side': '',
                    'price': '',
                    'qty': '',
                    'r_multiple': '',
                    'equity': '',
                    'confidence_final': '',
                    'market_state': '',
                    'fsm_state': '',
                    'reason': 'runtime_kill_file',
                    'source': 'CONTROL',
                    'payload': json.dumps({
                        'mode': args.mode,
                        'armed': armed,
                        'dry_run': args.dry_run,
                        'execution_enabled': execution_enabled,
                        'config_hash': config_hash,
                        'kill_file': 'runtime/kill'
                    })
                })
                notifier.send_alert({"type": "CONTROL", "reason": "KILL_REQUESTED", "run_id": run_meta['run_id']})
                kill_emitted = True
                print("Kill command received")
                # Close position if open (placeholder)
                safety.kill("Manual kill")
                break
            elif cmd == 'pause':
                print("Pause command received")
                safety.pause("Manual pause")
                notifier.send_alert({
                    "type": "CONTROL",
                    "reason": "PAUSE",
                    "run_id": run_meta['run_id'],
                    "symbol": config.get('market', {}).get('symbols', ['ETH/USDT'])[0],
                    "details": "System paused by user"
                })

            if safety.should_open_trade() and execution_enabled and not open_position:
                # Open trade (placeholder)
                print("Would open trade (dry-run disabled)")
                open_position = True
                heartbeat.update_payload(open_positions=1)

            time.sleep(1)
            safety.report_ok()
            # Autonomy tick
            if autonomy_mgr is not None:
                try:
                    autonomy_mgr.tick()
                except Exception as e:
                    emit_event({
                        'ts_utc': datetime.now(timezone.utc).isoformat(),
                        'run_id': run_meta['run_id'],
                        'event_type': 'AUTONOMY_ERROR',
                        'reason': type(e).__name__,
                        'source': 'AUTONOMY/MGR',
                        'payload': json.dumps({'details': str(e)})
                    })
            
            # Health check (every 300s)
            if time.time() - last_health_check >= 300:
                verdict, reasons, metrics = health_monitor.check()
                
                if verdict == "FAIL":
                    # CRITICAL: auto-pause + alert
                    emit_event({
                        'ts_utc': datetime.now(timezone.utc).isoformat(),
                        'run_id': run_meta['run_id'],
                        'event_type': 'HEALTH_FAIL',
                        'reason': ' | '.join(reasons),
                        'payload': json.dumps({
                            'verdict': verdict,
                            'reasons': reasons,
                            'metrics': metrics
                        })
                    })
                    
                    notifier.send_alert({
                        "type": "HEALTH",
                        "verdict": "FAIL",
                        "reasons": reasons,
                        "run_id": run_meta['run_id']
                    })
                    
                    print(f"HEALTH FAIL: {' | '.join(reasons)}")
                    print("Auto-pausing...")
                    
                    # Create pause flags
                    pathlib.Path('runtime/pause.auto').touch()
                    pathlib.Path('runtime/pause').touch()
                    
                    safety.pause("Health check failed")
                
                elif verdict == "WARN":
                    # WARNING: emit + alert (dedupe)
                    emit_event({
                        'ts_utc': datetime.now(timezone.utc).isoformat(),
                        'run_id': run_meta['run_id'],
                        'event_type': 'HEALTH_WARN',
                        'reason': ' | '.join(reasons),
                        'payload': json.dumps({
                            'verdict': verdict,
                            'reasons': reasons,
                            'metrics': metrics
                        })
                    })
                    
                    notifier.send_alert({
                        "type": "HEALTH",
                        "verdict": "WARN",
                        "reasons": reasons,
                        "run_id": run_meta['run_id']
                    })
                
                last_health_check = time.time()
            
            if time.time() - last_tg_heartbeat >= 3600:
                payload = heartbeat.payload.copy()
                payload['run_id'] = run_meta['run_id']
                notifier.send_heartbeat(payload)
                last_tg_heartbeat = time.time()
            
            ledger_cfg = config.get('ledger', {})
            if time.time() - last_ledger_poll >= 300:  # Poll ledger every 5 minutes
                for acc_id, ledger_mgr in ledgers.items():
                    try:
                        ledger_mgr.poll_deposits()
                        ledger_mgr.poll_withdrawals()
                        ledger_mgr.poll_funding_fees()
                        # Update equity curve if needed
                        equity_curves[acc_id].update_from_ledger()
                    except Exception as e:
                        print(f"Ledger poll failed for {acc_id}: {e}")
                last_ledger_poll = time.time()
                for acc_id, client in clients.items():
                    snapshot = client.get_account_snapshot()
                    try:
                        snapshot = normalize_account_snapshot(snapshot)
                    except NumericParseError as exc:
                        emit_event({
                            'ts_utc': datetime.now(timezone.utc).isoformat(),
                            'run_id': run_meta['run_id'],
                            'account_id': acc_id,
                            'event_type': 'ACCOUNT_SNAPSHOT_INVALID',
                            'reason': f"NUMERIC_PARSE_ERROR:{exc.field}",
                            'payload': json.dumps({'field': exc.field, 'raw_value': exc.raw})
                        })
                        emit_event({
                            'ts_utc': datetime.now(timezone.utc).isoformat(),
                            'run_id': run_meta['run_id'],
                            'account_id': acc_id,
                            'event_type': 'RECONCILE_BLOCKED',
                            'reason': f"NUMERIC_PARSE_ERROR:{exc.field}",
                            'payload': json.dumps({'field': exc.field, 'raw_value': exc.raw})
                        })
                        continue
                    emit_event({
                        'ts_utc': datetime.now(timezone.utc).isoformat(),
                        'run_id': run_meta['run_id'],
                        'account_id': acc_id,
                        'event_type': 'ACCOUNT_SNAPSHOT',
                        'payload': json.dumps(snapshot)
                    })
                    # Reconcile
                    from accounting.reconcile import reconcile_snapshot
                    from core.account_snapshot import AccountSnapshot
                    snap_obj = AccountSnapshot(
                        account_id=acc_id,
                        market="USD-M Futures",
                        equity=snapshot.get('equity', 0.0),
                        free_margin=snapshot.get('free_margin', 0.0),
                        positions=snapshot.get('positions_count', 0),
                        can_trade=snapshot.get('can_trade', False),
                        ts_utc=datetime.fromisoformat(snapshot.get('ts_utc', datetime.now(timezone.utc).isoformat())),
                        source=snapshot.get('source', 'RECONCILE'),
                        profile=snapshot.get('profile')
                    )
                    result, status = reconcile_snapshot(snap_obj, equity_curves[acc_id], ledger_cfg)
                    if status == "HARD":
                        emit_event({
                            'ts_utc': datetime.now(timezone.utc).isoformat(),
                            'run_id': run_meta['run_id'],
                            'event_type': 'RECONCILE_DRIFT_HARD',
                            'payload': json.dumps({'drift_usd': result.drift_usd, 'drift_pct': result.drift_pct})
                        })
                        # Auto-pause
                        pathlib.Path('runtime/pause.auto').touch()
                        pathlib.Path('runtime/pause').touch()
                for ledger in ledgers.values():
                    ledger.poll_and_emit(lambda e: emit_event({**e, 'run_id': run_meta['run_id']}))
                last_snapshot = time.time()
            
            reconcile_interval = ledger_cfg.get('reconcile_interval_sec', 300)
            if time.time() - last_ledger_sync >= reconcile_interval:
                for acc_id, client in clients.items():
                    try:
                        # Fetch and add to ledger
                        deposits = client.fetch_deposits()
                        for d in deposits:
                            try:
                                amount = to_float(d.get('amount', 0), 'amount', default=0.0)
                                ts_raw = to_float(d.get('insertTime', 0), 'insertTime', default=0.0)
                            except NumericParseError as exc:
                                emit_event({
                                    'ts_utc': datetime.now(timezone.utc).isoformat(),
                                    'run_id': run_meta['run_id'],
                                    'account_id': acc_id,
                                    'event_type': 'LEDGER_PARSE_INVALID',
                                    'reason': f"NUMERIC_PARSE_ERROR:{exc.field}",
                                    'payload': json.dumps({'field': exc.field, 'raw_value': exc.raw})
                                })
                                continue
                            asset = d.get('asset', 'USDT')
                            txid = d.get('txId', '')
                            ts = datetime.fromtimestamp(ts_raw / 1000, tz=timezone.utc)
                            amount_usd = amount if asset == 'USDT' else 0  # placeholder
                            entry = LedgerEntry(
                                ts_utc=ts,
                                type='DEPOSIT',
                                account_id=acc_id,
                                symbol='',
                                amount_usd=amount_usd,
                                currency=asset,
                                ref_id=txid,
                                source='EXCHANGE',
                                meta_json=json.dumps(d)
                            )
                            new_ledgers[acc_id].add_entry(entry)
                            emit_event({
                                'ts_utc': entry.ts_utc.isoformat(),
                                'run_id': run_meta['run_id'],
                                'account_id': acc_id,
                                'event_type': 'LEDGER_ENTRY',
                                'payload': json.dumps({
                                    'type': entry.type,
                                    'amount_usd': entry.amount_usd,
                                    'ref_id': entry.ref_id
                                })
                            })

                        withdrawals = client.fetch_withdrawals()
                        for w in withdrawals:
                            try:
                                amount = to_float(w.get('amount', 0), 'amount', default=0.0)
                                ts_raw = to_float(w.get('applyTime', 0), 'applyTime', default=0.0)
                            except NumericParseError as exc:
                                emit_event({
                                    'ts_utc': datetime.now(timezone.utc).isoformat(),
                                    'run_id': run_meta['run_id'],
                                    'account_id': acc_id,
                                    'event_type': 'LEDGER_PARSE_INVALID',
                                    'reason': f"NUMERIC_PARSE_ERROR:{exc.field}",
                                    'payload': json.dumps({'field': exc.field, 'raw_value': exc.raw})
                                })
                                continue
                            asset = w.get('asset', 'USDT')
                            txid = w.get('id', '')
                            ts = datetime.fromtimestamp(ts_raw / 1000, tz=timezone.utc)
                            amount_usd = -amount if asset == 'USDT' else 0  # negative for withdrawal
                            entry = LedgerEntry(
                                ts_utc=ts,
                                type='WITHDRAW',
                                account_id=acc_id,
                                symbol='',
                                amount_usd=amount_usd,
                                currency=asset,
                                ref_id=txid,
                                source='EXCHANGE',
                                meta_json=json.dumps(w)
                            )
                            new_ledgers[acc_id].add_entry(entry)
                            emit_event({
                                'ts_utc': entry.ts_utc.isoformat(),
                                'run_id': run_meta['run_id'],
                                'account_id': acc_id,
                                'event_type': 'LEDGER_ENTRY',
                                'payload': json.dumps({
                                    'type': entry.type,
                                    'amount_usd': entry.amount_usd,
                                    'ref_id': entry.ref_id
                                })
                            })

                        funding = client.fetch_funding()
                        for f in funding:
                            try:
                                amount = to_float(f.get('income', 0), 'income', default=0.0)
                                ts_raw = to_float(f.get('time', 0), 'time', default=0.0)
                            except NumericParseError as exc:
                                emit_event({
                                    'ts_utc': datetime.now(timezone.utc).isoformat(),
                                    'run_id': run_meta['run_id'],
                                    'account_id': acc_id,
                                    'event_type': 'LEDGER_PARSE_INVALID',
                                    'reason': f"NUMERIC_PARSE_ERROR:{exc.field}",
                                    'payload': json.dumps({'field': exc.field, 'raw_value': exc.raw})
                                })
                                continue
                            asset = f.get('asset', 'USDT')
                            txid = f.get('tranId', '')
                            ts = datetime.fromtimestamp(ts_raw, tz=timezone.utc)
                            amount_usd = amount if asset == 'USDT' else 0
                            entry = LedgerEntry(
                                ts_utc=ts,
                                type='FUNDING',
                                account_id=acc_id,
                                symbol=f.get('symbol', ''),
                                amount_usd=amount_usd,
                                currency=asset,
                                ref_id=txid,
                                source='EXCHANGE',
                                meta_json=json.dumps(f)
                            )
                            new_ledgers[acc_id].add_entry(entry)
                            emit_event({
                                'ts_utc': entry.ts_utc.isoformat(),
                                'run_id': run_meta['run_id'],
                                'account_id': acc_id,
                                'event_type': 'LEDGER_ENTRY',
                                'payload': json.dumps({
                                    'type': entry.type,
                                    'amount_usd': entry.amount_usd,
                                    'ref_id': entry.ref_id
                                })
                            })

                        # Update equity curve
                        equity_curves[acc_id].update_curve(acc_id)

                        # Get snapshot for reconcile
                        snapshot_data = client.get_account_snapshot()
                        if snapshot_data:
                            try:
                                snapshot_data = normalize_account_snapshot(snapshot_data)
                            except NumericParseError as exc:
                                emit_event({
                                    'ts_utc': datetime.now(timezone.utc).isoformat(),
                                    'run_id': run_meta['run_id'],
                                    'account_id': acc_id,
                                    'event_type': 'ACCOUNT_SNAPSHOT_INVALID',
                                    'reason': f"NUMERIC_PARSE_ERROR:{exc.field}",
                                    'payload': json.dumps({'field': exc.field, 'raw_value': exc.raw})
                                })
                                emit_event({
                                    'ts_utc': datetime.now(timezone.utc).isoformat(),
                                    'run_id': run_meta['run_id'],
                                    'account_id': acc_id,
                                    'event_type': 'RECONCILE_BLOCKED',
                                    'reason': f"NUMERIC_PARSE_ERROR:{exc.field}",
                                    'payload': json.dumps({'field': exc.field, 'raw_value': exc.raw})
                                })
                                continue
                            account_snapshot = AccountSnapshot(
                                account_id=acc_id,
                                market="USD-M Futures",
                                equity=snapshot_data.get('equity', 0.0),
                                free_margin=snapshot_data.get('free_margin', 0.0),
                                positions=snapshot_data.get('positions_count', 0),
                                can_trade=snapshot_data.get('can_trade', True),
                                ts_utc=datetime.now(timezone.utc),
                                source="SERVICE",
                                profile=None
                            )
                            result, status = reconcile_snapshot(account_snapshot, equity_curves[acc_id], ledger_cfg)
                            if status in ['WARN', 'HARD']:
                                emit_event({
                                    'ts_utc': datetime.now(timezone.utc).isoformat(),
                                    'run_id': run_meta['run_id'],
                                    'account_id': acc_id,
                                    'event_type': 'LEDGER_RECONCILE',
                                    'payload': json.dumps({
                                        'status': status,
                                        'drift_usd': result.drift_usd,
                                        'drift_pct': result.drift_pct
                                    })
                                })
                                notifier.send_alert({
                                    "type": "LEDGER_RECONCILE",
                                    "reason": f"{status} drift",
                                    "account_id": acc_id,
                                    "drift_usd": result.drift_usd,
                                    "drift_pct": result.drift_pct,
                                    "run_id": run_meta['run_id']
                                })
                    except Exception as e:
                        print(f"Ledger sync error for {acc_id}: {e}")
                last_ledger_sync = time.time()
    except Exception as e:
        notifier.send_alert({"type": "EXCEPTION", "reason": type(e).__name__, "details": str(e), "run_id": run_meta['run_id']})
        safety.report_error()
        print(f"Error: {e}")
    finally:
        if kill_emitted:
            emit_event({
                'ts_utc': datetime.now(timezone.utc).isoformat(),
                'run_id': run_meta['run_id'],
                'symbol': '',
                'decision_id': '',
                'action_id': '',
                'event_type': 'KILL_EXECUTED',
                'side': '',
                'price': '',
                'qty': '',
                'r_multiple': '',
                'equity': '',
                'confidence_final': '',
                'market_state': '',
                'fsm_state': '',
                'reason': 'shutdown_complete',
                'source': 'CONTROL',
                'payload': json.dumps({
                    'exit_code': 0
                })
            })
            notifier.send_alert({"type": "SHUTDOWN", "reason": "STOPPED", "run_id": run_meta['run_id']})
        # Update run_meta with ts_end
        run_meta['ts_end'] = datetime.now(timezone.utc).isoformat()
        with open(run_meta_file, 'w') as f:
            json.dump(run_meta, f, indent=2)
        heartbeat.stop()
        release_lock(args.lock_file)

if __name__ == '__main__':
    try:
        main()
    except Exception as e:
        print(f"Error: {e}")
        import traceback
        traceback.print_exc()