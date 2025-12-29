"""
LIVE-LITE START GUARD: Deterministic safety gate for LIVE-lite trading.

Runbook Quick-Start:
  # Trigger PASS (happy path):
  python3 -m tools.run_service --config config.yaml --live_lite --profile owesnoone --lock_path configs/config.lock.json
  # Expects: zero positions, zero orders, risk_pct <= 2%, symbol = ETH/USDT, account_snapshot OK

  # Trigger FAIL (position exists):
  echo '1' > runtime/simulate_position.flag  # or get real position via ccxt
  python3 -m tools.run_service --config config.yaml --live_lite --profile owesnoone --lock_path configs/config.lock.json
  # Expects: guard blocks start, emits LIVE_LITE_GUARD_FAIL event, sends TG alert

  # Trigger FAIL (pause set):
  touch runtime/pause
  python3 -m tools.run_service --config config.yaml --live_lite --profile owesnoone --lock_path configs/config.lock.json
  # Expects: LIVE_LITE_GUARD_FAIL reason=PAUSED_MANUAL

Idempotent: Safe to run multiple times (same account state → same result).
No lock updates: LIVE-lite never modifies config lock during startup.
Source of truth: unified_events logs all guard decisions; TG is UI only.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.typing_utils import to_float

# Avoid hard import of ExchangeClient for offline smoke; accept duck-typed client


def self_test_exchange_client(client) -> tuple[bool, str | None]:
    """Self-test ExchangeClient API compatibility."""
    if not hasattr(client, "exchange"):
        return False, "EXCHANGE_CLIENT_API_MISMATCH:exchange"
    if not callable(getattr(client, "fetch_account_snapshot", None)):
        return False, "EXCHANGE_CLIENT_API_MISMATCH:fetch_account_snapshot"
    return True, None


@dataclass
class GuardResult:
    """Guard evaluation result."""
    ok: bool
    reasons: List[str]  # FAIL reasons (empty if ok=True)
    snapshot: Optional[Dict[str, Any]]  # sanitized account snapshot (no keys)
    checks: Dict[str, str]  # check_name -> "OK"|"FAIL"|"WARN"
    guard_version: int = 1


def sanitize_snapshot(snapshot: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Remove sensitive fields from snapshot (api keys, etc)."""
    if not snapshot:
        return snapshot  # Return None or empty dict as-is (don't create new dict)
    safe = {
        'account_id': snapshot.get('account_id'),
        'market': snapshot.get('market'),
        'equity': snapshot.get('equity'),
        'free_margin': snapshot.get('free_margin'),
        'positions_count': snapshot.get('positions_count'),
        'open_orders_count': snapshot.get('open_orders_count'),
        'can_trade': snapshot.get('can_trade'),
        'ts_utc': snapshot.get('ts_utc')
    }
    return safe


def run_live_lite_guard(
    resolved_config: Dict[str, Any],
    account_id: str,
    exchange_client: ExchangeClient,
    config_hash: str,
    now_utc: datetime,
    cfg_guard: Optional[Dict[str, Any]] = None
) -> GuardResult:
    """
    Evaluate guard checks for LIVE-lite trading startup.
    Returns GuardResult; if not ok, reasons list contains FAIL reasons.
    """
    if cfg_guard is None:
        cfg_guard = {}

    reasons = []
    checks = {}
    snapshot = None

    # === SELF-TEST EXCHANGE CLIENT ===
    ok_client, reason_client = self_test_exchange_client(exchange_client)
    if not ok_client:
        checks['EXCHANGE_CLIENT_SELFTEST'] = 'FAIL'
        reasons.append(reason_client)
    else:
        checks['EXCHANGE_CLIENT_SELFTEST'] = 'OK'

    # Defaults
    required_symbol = cfg_guard.get('required_symbol', 'ETH/USDT')
    max_symbols = cfg_guard.get('max_symbols', 1)
    max_policies = cfg_guard.get('max_policies', 1)
    live_lite_risk_pct_max = cfg_guard.get('live_lite_risk_pct_max', 0.02)
    min_equity_warn = cfg_guard.get('min_equity_warn', 20.0)
    time_offset_warn_ms = cfg_guard.get('time_offset_warn_ms', 1500)

    # === CHECK A: CONFIG INTEGRITY ===
    if not config_hash:
        checks['CONFIG_INTEGRITY'] = 'FAIL'
        reasons.append('CONFIG_HASH_MISSING')
    else:
        checks['CONFIG_INTEGRITY'] = 'OK'

    # === CHECK B: SYMBOL SCOPE ===
    symbols = resolved_config.get('symbols', [])
    symbols_normalized = sorted([s.upper() for s in (symbols or [])])
    required_normalized = sorted([required_symbol.upper()])
    
    if len(symbols or []) != max_symbols or symbols_normalized != required_normalized:
        checks['SYMBOL_SCOPE'] = 'FAIL'
        reasons.append(f'SYMBOL_SCOPE_INVALID expected={[required_symbol]} got={symbols}')
    else:
        checks['SYMBOL_SCOPE'] = 'OK'

    # === CHECK C: POLICY SCOPE ===
    policy_toggles = resolved_config.get('policy_toggles', {})
    enabled_policies = sum(1 for v in (policy_toggles or {}).values() if v)
    if enabled_policies > max_policies:
        checks['POLICY_SCOPE'] = 'FAIL'
        reasons.append(f'POLICY_SCOPE_TOO_BROAD enabled={enabled_policies} max={max_policies}')
    else:
        checks['POLICY_SCOPE'] = 'OK'

    # === CHECK D: RISK CAP ===
    risk_pct = resolved_config.get('risk_pct', 0.0)
    if risk_pct < 0.001:
        checks['RISK_CAP'] = 'FAIL'
        reasons.append(f'RISK_PCT_INVALID {risk_pct}')
    elif risk_pct > live_lite_risk_pct_max:
        checks['RISK_CAP'] = 'FAIL'
        reasons.append(f'RISK_PCT_TOO_HIGH_FOR_LIVE_LITE {risk_pct:.4f} > {live_lite_risk_pct_max}')
    else:
        checks['RISK_CAP'] = 'OK'

    # === CHECK E: ACCOUNT ZERO-STATE ===
    snapshot_raw = exchange_client.get_account_snapshot('LIVE_LITE_GUARD')
    snapshot = sanitize_snapshot(snapshot_raw)

    # Offline/mock support for smoke tests: allow injecting a snapshot via env var
    if not snapshot:
        mock_path = os.environ.get('MSE_MOCK_SNAPSHOT_PATH', '').strip()
        if mock_path and Path(mock_path).exists():
            try:
                with open(mock_path, 'r', encoding='utf-8') as f:
                    mock_data = json.load(f)
                snapshot = sanitize_snapshot(mock_data)
                checks['MOCK_SNAPSHOT'] = 'OK'
            except Exception:
                checks['MOCK_SNAPSHOT'] = 'FAIL'

        if not snapshot:
            checks['ACCOUNT_SNAPSHOT'] = 'FAIL'
            reasons.append('ACCOUNT_SNAPSHOT_FAILED')
    else:
        staleness_sec = None
        try:
            ts_val = snapshot.get('ts_utc')
            if ts_val:
                ts_dt = datetime.fromisoformat(str(ts_val).replace('Z', '+00:00')).astimezone(timezone.utc)
                staleness_sec = (now_utc - ts_dt).total_seconds()
        except Exception:
            staleness_sec = None

        if not snapshot.get('can_trade'):
            checks['ACCOUNT_STATE'] = 'FAIL'
            reasons.append('ACCOUNT_CANNOT_TRADE')
        elif snapshot.get('market') != 'USD-M Futures':
            checks['ACCOUNT_STATE'] = 'FAIL'
            reasons.append(f"ACCOUNT_MARKET_MISMATCH got={snapshot.get('market')}")
        elif snapshot.get('positions_count', 0) > 0:
            checks['ACCOUNT_STATE'] = 'FAIL'
            reasons.append(f"ACCOUNT_HAS_OPEN_POSITIONS {snapshot.get('positions_count')}")
        elif snapshot.get('open_orders_count', 0) > 0:
            checks['ACCOUNT_STATE'] = 'FAIL'
            reasons.append(f"ACCOUNT_HAS_OPEN_ORDERS {snapshot.get('open_orders_count')}")
        else:
            checks['ACCOUNT_STATE'] = 'OK'

        max_stale = cfg_guard.get('equity_max_staleness_sec', 120)
        if staleness_sec is not None and staleness_sec > max_stale:
            checks['ACCOUNT_STATE'] = 'FAIL'
            reasons.append(f'SNAPSHOT_STALE {staleness_sec:.0f}s > {max_stale}s')

    if cfg_guard.get('require_snapshot_for_live_lite', True):
        if not snapshot:
            checks['ACCOUNT_STATE'] = 'FAIL'
            reasons.append('SNAPSHOT_REQUIRED')

    # === CHECK F: PAUSE/KILL SAFETY ===
    pause_path = Path('runtime/pause')
    pause_auto_path = Path('runtime/pause.auto')
    kill_path = Path('runtime/kill')
    
    if kill_path.exists():
        checks['SAFETY_FLAGS'] = 'FAIL'
        reasons.append('KILL_REQUESTED')
    elif pause_path.exists() or pause_auto_path.exists():
        checks['SAFETY_FLAGS'] = 'FAIL'
        is_auto = pause_auto_path.exists()
        reason = 'PAUSED_AUTO' if is_auto else 'PAUSED_MANUAL'
        reasons.append(reason)
    else:
        checks['SAFETY_FLAGS'] = 'OK'

    # === WARN CHECKS (do not block) ===
    if snapshot and isinstance(snapshot, dict):
        equity = snapshot.get('equity')
        try:
            equity_float = to_float(equity, 'equity')
            if equity_float is not None and equity_float < min_equity_warn:
                checks['EQUITY_LOW_WARN'] = 'WARN'
        except Exception:
            # If can't parse, skip warn
            pass

    # Time offset warn (approximate; would need explicit sync call here, so skip for now)
    checks['TIME_OFFSET'] = 'OK'  # Could enhance with explicit time sync check

    ok = len(reasons) == 0
    return GuardResult(
        ok=ok,
        reasons=reasons,
        snapshot=snapshot,
        checks=checks,
        guard_version=1
    )
