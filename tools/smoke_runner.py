import os
import json
from datetime import datetime, timezone
from pathlib import Path

from tools.live_lite_guard import run_live_lite_guard
from core.equity import EquityManager
import os
import json
from datetime import datetime, timezone
from pathlib import Path

from tools.live_lite_guard import run_live_lite_guard
from core.equity import EquityManager


def _read_yaml(path: str) -> dict:
    try:
        import yaml
        with open(path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except Exception:
        # Fallback: if PyYAML is not available, return empty config
        return {}


def emit_event(event: dict, events_file: str = 'logs/events_unified.csv') -> None:
    import csv
    Path('logs').mkdir(exist_ok=True)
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
    exists = Path(events_file).exists()
    with open(events_file, 'a', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=header)
        if not exists:
            writer.writeheader()
        out = {k: event.get(k, "") for k in header}
        if 'payload' in event and isinstance(event['payload'], (dict, list)):
            out['payload'] = json.dumps(event['payload'])
        writer.writerow(out)


def smoke_guard(config_path: str, profile: str, mock_snapshot_path: str | None = None):
    cfg = _read_yaml(config_path)
    risk_raw = cfg.get('risk', {}).get('base_risk_pct', 0.01)
    # Interpret values > 1 as percent (2.0 -> 0.02) for guard compatibility
    if isinstance(risk_raw, (int, float)) and risk_raw > 1:
        risk_raw = risk_raw / 100.0
    resolved_config = {
        'symbols': cfg.get('market', {}).get('symbols', []) or ['ETH/USDT'],
        'policy_toggles': cfg.get('policy', {}).get('toggles', {}),
        # risk fraction for guard (<= 0.02 recommended)
        'risk_pct': risk_raw
    }
    guard_cfg = cfg.get('live_lite_guard', {})

    # Emit start
    run_id = f"SMOKE_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    emit_event({
        'ts_utc': datetime.now(timezone.utc).isoformat(),
        'run_id': run_id,
        'event_type': 'LIVE_LITE_GUARD_START',
        'payload': {'checks': {}, 'ok': False}
    })

    # Optional mock snapshot
    if mock_snapshot_path:
        os.environ['MSE_MOCK_SNAPSHOT_PATH'] = mock_snapshot_path
    else:
        os.environ.pop('MSE_MOCK_SNAPSHOT_PATH', None)

    # Build a minimal fake exchange_client with get_account_snapshot returning None (guard can use mock)
    class _DummyClient:
        def __init__(self):
            self.exchange = "mock_exchange"  # For self-test
        
        def get_account_snapshot(self, *_args, **_kwargs):
            return None
        
        def fetch_account_snapshot(self, *_args, **_kwargs):
            return None

    guard_result = run_live_lite_guard(
        resolved_config=resolved_config,
        account_id=profile or 'owesnoone',
        exchange_client=_DummyClient(),
        config_hash='SMOKE_HASH',
        now_utc=datetime.now(timezone.utc),
        cfg_guard=guard_cfg
    )

    if guard_result.ok:
        emit_event({
            'ts_utc': datetime.now(timezone.utc).isoformat(),
            'run_id': run_id,
            'event_type': 'LIVE_LITE_GUARD_OK',
            'payload': {'checks': guard_result.checks, 'snapshot': guard_result.snapshot}
        })
    else:
        emit_event({
            'ts_utc': datetime.now(timezone.utc).isoformat(),
            'run_id': run_id,
            'event_type': 'LIVE_LITE_GUARD_FAIL',
            'reason': ' | '.join(guard_result.reasons),
            'payload': {'checks': guard_result.checks, 'snapshot': guard_result.snapshot}
        })


def smoke_equity_update(config_path: str):
    cfg = _read_yaml(config_path)
    eq_cfg = cfg.get('equity', {}) or {}
    eq_mgr = EquityManager(
        snapshot_path=Path(eq_cfg.get('snapshot_path', 'runtime/account_snapshot.json')),
        equity_curve_path=Path(eq_cfg.get('equity_curve_path', 'logs/equity_curve.csv')),
        require_snapshot_for_live_lite=bool(eq_cfg.get('require_snapshot_for_live_lite', True)),
        max_staleness_sec=int(eq_cfg.get('max_staleness_sec', 120)),
        max_upside_buffer_usdt=float(eq_cfg.get('max_upside_buffer_usdt', 0.0)),
        on_error=emit_event
    )
    # Provide a reasonable default config balance for fallback path
    cfg_account = cfg.get('account', {}) or {}
    config_balance = float(cfg_account.get('balance_usd', 317.23))
    eq_now = eq_mgr.get_equity_now(config_balance=config_balance)
    run_id = f"SMOKE_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    emit_event({
        'ts_utc': datetime.now(timezone.utc).isoformat(),
        'run_id': run_id,
        'event_type': 'EQUITY_UPDATE',
        'source': eq_now.source,
        'payload': {
            'equity_value': eq_now.equity,
            'source': eq_now.source,
            'staleness_sec': eq_now.staleness_sec,
            'fallback_used': eq_now.fallback_used,
            'reconcile_status': eq_now.reconcile_status,
            'equity_floor': eq_now.equity_floor,
            'dd_pct': (eq_now.meta or {}).get('dd_current')
        }
    })


def smoke_guard_bad(config_path: str, profile: str, mode: str):
    # Create bad mock snapshot
    now = datetime.now(timezone.utc).isoformat()
    base_snapshot = {
        "account_id": profile,
        "market": "USD-M Futures",
        "equity": 317.23,
        "free_margin": 300,
        "positions_count": 0,
        "open_orders_count": 0,
        "can_trade": True,
        "ts_utc": now
    }
    if mode == 'equity_alpha':
        base_snapshot['equity'] = "abc"
    elif mode == 'equity_comma':
        base_snapshot['equity'] = "317,23"
    elif mode == 'free_margin_alpha':
        base_snapshot['free_margin'] = "xyz"
    
    bad_path = 'runtime/account_snapshot.json'
    Path('runtime').mkdir(exist_ok=True)
    with open(bad_path, 'w', encoding='utf-8') as f:
        json.dump(base_snapshot, f)
    
    smoke_guard(config_path, profile, bad_path)
    # Also trigger equity update to test normalization
    smoke_equity_update(config_path)


if __name__ == '__main__':
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument('--config', default='config.yaml')
    p.add_argument('--profile', default='owesnoone')
    p.add_argument('--guard_pass', action='store_true')
    p.add_argument('--guard_fail', action='store_true')
    p.add_argument('--mock_snapshot', default='')
    p.add_argument('--equity_update', action='store_true')
    p.add_argument('--bad_snapshot', action='store_true')
    p.add_argument('--bad_snapshot_mode', choices=['equity_alpha', 'equity_comma', 'free_margin_alpha'], default='equity_alpha')
    args = p.parse_args()

    if args.guard_pass:
        path = args.mock_snapshot or 'runtime/mock_snapshot.json'
        smoke_guard(args.config, args.profile, path)
    if args.guard_fail:
        smoke_guard(args.config, args.profile, None)
    if args.equity_update:
        smoke_equity_update(args.config)
    if args.bad_snapshot:
        smoke_guard_bad(args.config, args.profile, args.bad_snapshot_mode)
    if not (args.guard_pass or args.guard_fail or args.equity_update or args.bad_snapshot):
        print('No action selected. Use --guard_pass or --guard_fail or --equity_update or --bad_snapshot')
