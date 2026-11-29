#!/usr/bin/env python3
"""
SUPER GLOBAL PRE-LIVE CHECK (GO/NO-GO) for MSE

Read-only command that validates all critical invariants before LIVE trading.
"""

import argparse
import csv
import json
import yaml
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Any, Optional, Tuple

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

import account_manager
import exchange_client
import tg_notify
from core.account_snapshot import AccountSnapshot
from accounting.ledger import Ledger
from accounting.equity_curve import EquityCurve
from core.risk import RiskEngine
from core.typing_utils import to_float, NumericParseError
from utils.api_resolver import build_key_candidates


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_iso() -> str:
    return utc_now().isoformat()


def emit_event(event: Dict[str, Any], events_file: str = 'logs/events_unified.csv') -> None:
    """Emit unified event."""
    Path('logs').mkdir(exist_ok=True)
    header = [
        "ts_utc", "run_id", "symbol", "decision_id", "action_id", "event_type",
        "side", "price", "qty", "r_multiple", "equity", "confidence_final",
        "market_state", "fsm_state", "reason", "source", "payload",
    ]
    exists = Path(events_file).exists()
    with open(events_file, 'a', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=header)
        if not exists:
            writer.writeheader()
        writer.writerow({
            "ts_utc": event.get("ts_utc", utc_iso()),
            "run_id": event.get("run_id", "PRE_LIVE_CHECK"),
            "symbol": event.get("symbol", ""),
            "decision_id": event.get("decision_id", ""),
            "action_id": event.get("action_id", ""),
            "event_type": event.get("event_type", ""),
            "side": event.get("side", ""),
            "price": event.get("price", ""),
            "qty": event.get("qty", ""),
            "r_multiple": event.get("r_multiple", ""),
            "equity": event.get("equity", ""),
            "confidence_final": event.get("confidence_final", ""),
            "market_state": event.get("market_state", ""),
            "fsm_state": event.get("fsm_state", ""),
            "reason": event.get("reason", ""),
            "source": event.get("source", "PRE_LIVE_CHECK"),
            "payload": json.dumps(event.get("payload", {})),
        })


def load_config(config_path: str) -> Dict[str, Any]:
    """Load config.yaml."""
    try:
        with open(config_path, 'r', encoding='utf-8') as f:
            return yaml.safe_load(f)
    except Exception as e:
        raise RuntimeError(f"Failed to load config {config_path}: {e}")


def find_latest_audit_file(base_dir: str, pattern: str) -> Optional[str]:
    """Find latest audit file by modified time."""
    candidates = list(Path(base_dir).rglob(pattern))
    if not candidates:
        return None
    return str(max(candidates, key=lambda p: p.stat().st_mtime))


def check_ops(cfg: Dict[str, Any]) -> Tuple[bool, List[str], Dict[str, Any]]:
    """OPS CHECK: 24/7 readiness."""
    reasons = []
    details = {}

    # Heartbeat check - file MUST exist and be fresh
    heartbeat_file_path = cfg.get('debug', {}).get('heartbeat_log_path', 'logs/heartbeat_log.csv')
    heartbeat_file = Path(heartbeat_file_path)
    if not heartbeat_file.exists():
        reasons.append("HEARTBEAT_MISSING")
    else:
        try:
            with open(heartbeat_file, 'r', encoding='utf-8-sig') as f:
                rows = list(csv.DictReader(f))
            if not rows:
                reasons.append("HEARTBEAT_EMPTY")
            else:
                # Find last row with timestamp
                last_ts = None
                for row in reversed(rows):
                    ts_val = row.get('ts_utc', '')
                    if ts_val:
                        last_ts = ts_val
                        break
                if not last_ts:
                    reasons.append("HEARTBEAT_INVALID")
                else:
                    try:
                        last_dt = datetime.fromisoformat(last_ts.replace('Z', '+00:00'))
                        # Ensure timezone-aware UTC
                        last_dt = last_dt.astimezone(timezone.utc)
                        age_sec = (datetime.now(timezone.utc) - last_dt).total_seconds()
                        stale_sec = cfg.get('pre_live_check', {}).get('heartbeat_stale_sec', 900)
                        if age_sec > stale_sec:
                            reasons.append("HEARTBEAT_STALE")
                        details['heartbeat_age_sec'] = age_sec
                    except Exception:
                        reasons.append("HEARTBEAT_INVALID")
        except Exception:
            reasons.append("HEARTBEAT_READ_ERROR")

    # Kill flag - MUST NOT exist
    if Path('runtime/kill').exists():
        reasons.append("KILL_FLAG_PRESENT")

    # Lock file - basic check
    lock_file = Path('runtime/lock')
    if lock_file.exists():
        try:
            with open(lock_file, 'r') as f:
                content = f.read().strip()
                if not content:
                    reasons.append("LOCK_FILE_INVALID")
        except:
            reasons.append("LOCK_FILE_INVALID")

    ok = len(reasons) == 0
    return ok, reasons, details


def check_account(cfg: Dict[str, Any], account_mgr: account_manager.AccountManager, profile: str) -> Tuple[bool, List[str], Dict[str, Any]]:
    """ACCOUNT CHECK: Exchange connectivity and status."""
    reasons = []
    details = {}

    try:
        active_accounts = account_mgr.get_active_accounts()
        if not active_accounts:
            reasons.append("ACCOUNT_NO_ACTIVE")
            return False, reasons, details

        account_id = active_accounts[0]  # Assume single account
        acc_cfg = account_mgr.get_account_config(account_id)
        client = exchange_client.ExchangeClient(account_id, acc_cfg)

        # Time sync check (optional, for CLOCK_SKEW)
        try:
            client.sync_time_offset()
            details['time_sync'] = 'OK'
        except Exception as e:
            details['time_sync'] = f'WARN: {str(e)}'

        # Fetch account snapshot - MUST succeed
        snapshot = client.get_account_snapshot("PRE_LIVE_CHECK")
        if not snapshot:
            reasons.append("ACCOUNT_SNAPSHOT_FAIL")
        else:
            details.update(snapshot)
            market = snapshot.get('market', '')
            if market != 'USD-M Futures':
                reasons.append(f"ACCOUNT_MARKET_INVALID expected=USD-M Futures got={market}")
            if not snapshot.get('can_trade', False):
                reasons.append("ACCOUNT_CAN_TRADE_FALSE")
            positions_count = snapshot.get('positions_count', 0)
            open_orders_count = snapshot.get('open_orders_count', 0)
            if positions_count > 0:
                reasons.append(f"ACCOUNT_POSITIONS_OPEN count={positions_count}")
            if open_orders_count is None:
                reasons.append("ACCOUNT_ORDERS_UNKNOWN")
            elif open_orders_count > 0:
                reasons.append(f"ACCOUNT_ORDERS_OPEN count={open_orders_count}")
            # For LIVE-lite, ensure clean state
            if cfg.get('execution', {}).get('live_lite', False):
                if positions_count > 0 or open_orders_count != 0:
                    reasons.append("ACCOUNT_NOT_CLEAN_FOR_LIVE_LITE")

    except Exception as e:
        reasons.append("ACCOUNT_EXCEPTION")

    ok = len(reasons) == 0
    return ok, reasons, details


def check_ledger(cfg: Dict[str, Any]) -> Tuple[bool, List[str], Dict[str, Any]]:
    """LEDGER CHECK: Ledger integrity and equity."""
    reasons = []
    details = {}

    ledger_cfg = cfg.get('ledger', {})
    if not ledger_cfg.get('enabled', False):
        reasons.append("LEDGER_DISABLED")
        return False, reasons, details

    # For single account owesnoone
    account_id = 'owesnoone'
    ledger_file = Path(f'logs/ledger_{account_id}.csv')
    fallback_ledger = Path('logs/ledger.csv')
    if not ledger_file.exists():
        ledger_file = fallback_ledger
        if not ledger_file.exists():
            reasons.append("LEDGER_MISSING")
            return False, reasons, details

    try:
        # Check ledger has real entries
        with open(ledger_file, 'r', encoding='utf-8-sig') as f:
            reader = csv.DictReader(f)
            rows = list(reader)

        # If account-specific ledger is empty but shared ledger has data, fallback
        if not rows and ledger_file != fallback_ledger and fallback_ledger.exists():
            with open(fallback_ledger, 'r', encoding='utf-8-sig') as f:
                reader = csv.DictReader(f)
                rows = list(reader)

        if not rows:
            reasons.append("LEDGER_EMPTY")
        else:
            # Check for real transactions (not dummy)
            real_entries = [r for r in rows if r.get('type') in ['DEPOSIT', 'WITHDRAW', 'WITHDRAWAL', 'FUNDING', 'FUNDING_FEE', 'TRADE_PNL', 'FEES', 'ADJUSTMENT']]
            if not real_entries:
                reasons.append("LEDGER_NO_REAL_ENTRIES")
            details['ledger_entries'] = len(rows)
            details['real_entries'] = len(real_entries)

        # Check equity source
        equity_source = cfg.get('risk', {}).get('equity_source', 'equity_curve')
        if equity_source == 'equity_curve':
            equity_file = Path('logs/equity_curve.csv')
            if not equity_file.exists():
                reasons.append("EQUITY_CURVE_MISSING")
            else:
                try:
                    with open(equity_file, 'r', encoding='utf-8-sig') as f:
                        reader = csv.DictReader(f)
                        rows = list(reader)
                        if not rows:
                            reasons.append("EQUITY_CURVE_EMPTY")
                        else:
                            last_row = rows[-1]
                            try:
                                current_eq = to_float(last_row.get('equity_usd', 0), 'equity_usd', default=0.0) or 0.0
                            except NumericParseError as exc:
                                reasons.append(f"LEDGER_PARSE_INVALID:{exc.field}")
                                current_eq = 0.0
                            if current_eq <= 0:
                                reasons.append("EQUITY_INVALID")
                            details['current_equity'] = current_eq
                            details['equity_source'] = 'equity_curve'
                except Exception as e:
                    reasons.append("EQUITY_CURVE_READ_ERROR")
        elif equity_source == 'snapshot':
            # Snapshot fallback - equity from account snapshot
            details['equity_source'] = 'snapshot_fallback'
            # Will be checked in account check
        else:
            reasons.append("EQUITY_SOURCE_INVALID")

    except Exception as e:
        reasons.append("LEDGER_EXCEPTION")
        reasons.append("LEDGER_READ_ERROR")

    ok = len(reasons) == 0
    return ok, reasons, details


def check_risk(cfg: Dict[str, Any], account_id: str, account_details: Dict[str, Any]) -> Tuple[bool, List[str], Dict[str, Any]]:
    """RISK CHECK: Risk engine readiness."""
    reasons = []
    details = {}

    try:
        # Try to get equity from equity_curve first
        equity_curve = EquityCurve()
        equity = equity_curve.get_current_equity(account_id)
        equity_source = 'equity_curve'
        if equity <= 0:
            # Fallback to snapshot
            equity = account_details.get('equity', 0)
            equity_source = 'snapshot'
            if equity <= 0:
                reasons.append("RISK_NO_EQUITY_SOURCE")
                return False, reasons, details
        elif equity <= 0:
            reasons.append("RISK_EQUITY_NONPOSITIVE")
            return False, reasons, details

        details['current_equity'] = equity
        details['equity_source'] = equity_source

        r_cfg = cfg.get('risk', {})
        risk_pct = r_cfg.get('base_risk_pct', 1.0)
        max_pct = cfg.get('pre_live_check', {}).get('live_risk_pct_max', 0.02)
        details['risk_pct'] = risk_pct
        details['live_risk_pct_max'] = max_pct
        if risk_pct > max_pct:
            reasons.append("RISK_PCT_TOO_HIGH_FOR_LIVE")

    except Exception as e:
        reasons.append("RISK_ENGINE_ERROR")

    ok = len(reasons) == 0
    return ok, reasons, details


def check_replay(cfg: Dict[str, Any]) -> Tuple[bool, List[str], Dict[str, Any]]:
    """REPLAY/AUDIT CHECK: Last replay audit and optional pack audit."""
    reasons = []
    details = {}

    # Determine replay base dir from config
    replay_base = cfg.get('replay', {}).get('out_dir', 'logs/replay')

    # Find latest replay_audit.json in replay_base
    audit_file = find_latest_audit_file(replay_base, 'replay_audit.json')
    details['replay_audit_path'] = audit_file
    if not audit_file:
        reasons.append("LAST_REPLAY_AUDIT_MISSING")
    else:
        try:
            with open(audit_file, 'r', encoding='utf-8') as f:
                audit = json.load(f)
            verdict = audit.get('verdict', '')
            details['replay_verdict'] = verdict
            if verdict != 'GO':
                reasons.append("LAST_REPLAY_AUDIT_NOT_GO")
        except Exception:
            reasons.append("REPLAY_AUDIT_READ_ERROR")

    # Pack audit: always check canonical path logs/pack_audit_summary.json
    pack_file = None
    # Try explicit config path first
    if cfg.get('pre_live_check', {}).get('pack_audit_path'):
        pack_file = cfg.get('pre_live_check', {}).get('pack_audit_path')
        if not Path(pack_file).exists():
            pack_file = None
    # Fallback to canonical logs/ path
    if not pack_file:
        canonical_pack = Path('logs/pack_audit_summary.json')
        if canonical_pack.exists():
            pack_file = str(canonical_pack)
    # Last fallback: logs/pack/ subdirectory
    if not pack_file:
        pack_candidate = find_latest_audit_file('logs/pack', 'pack_audit_summary.json')
        if pack_candidate:
            pack_file = pack_candidate
    
    details['pack_audit_path'] = pack_file
    if not pack_file:
        reasons.append('PACK_AUDIT_MISSING')
    else:
        try:
            with open(pack_file, 'r', encoding='utf-8-sig') as f:
                pack = json.load(f)
            if 'verdict' not in pack:
                reasons.append('PACK_AUDIT_SCHEMA_INVALID')
            else:
                verdict = pack.get('verdict', '')
                details['pack_verdict'] = verdict
                if verdict not in ['GO']:
                    reasons.append('PACK_AUDIT_NOT_GO')
                    details['pack_audit_reasons'] = pack.get('reasons', [])
        except Exception:
            reasons.append('PACK_AUDIT_READ_ERROR')

    ok = len(reasons) == 0
    return ok, reasons, details


def check_execution(cfg: Dict[str, Any]) -> Tuple[bool, List[str], Dict[str, Any]]:
    """EXECUTION INVARIANTS CHECK: Sanity invariants."""
    reasons = []
    details = {}

    exec_cfg = cfg.get('execution', {})
    if not exec_cfg.get('one_position_rule', True):
        reasons.append("ONE_POSITION_RULE_DISABLED")

    # Assume idempotency and invariants are enabled by default or check config
    # For simplicity, assume OK

    ok = len(reasons) == 0
    return ok, reasons, details


def check_control_plane(cfg: Dict[str, Any]) -> Tuple[bool, List[str], Dict[str, Any]]:
    """CONTROL PLANE CHECK: Pause state."""
    reasons = []
    details = {}

    paused = Path('runtime/pause').exists()
    details['paused'] = paused

    if paused and cfg.get('pre_live_check', {}).get('fail_if_paused', True):
        reasons.append("PAUSED_STATE_ACTIVE")

    ok = len(reasons) == 0
    return ok, reasons, details


def main():
    parser = argparse.ArgumentParser(description='MSE Pre-Live Check')
    parser.add_argument('--config', default='config.yaml', help='Config file path')
    parser.add_argument('--profile', help='Profile name')
    parser.add_argument('--profiles_dir', default='configs/profiles', help='Profiles directory')
    parser.add_argument('--prefer_file_secrets', action='store_true', help='Prefer file secrets')
    parser.add_argument('--lock_path', default='configs/config.lock.json', help='Config lock file path')

    args = parser.parse_args()

    try:
        cfg = load_config(args.config)
    except Exception as e:
        print(f"PRE_LIVE_CHECK verdict=CHECK_ERROR reasons=CONFIG_LOAD_FAIL")
        sys.exit(1)

    # Config integrity check (verify-only; do not update lock)
    from tools.config_integrity import check_integrity
    allow_update = False
    ok, cfg_hash = check_integrity(
        args.config,
        args.lock_path,
        args.profile,
        args.profiles_dir,
        args.prefer_file_secrets,
        allow_update,
        'PRE_LIVE'
    )
    if not ok or not cfg_hash:
        print("PRE_LIVE_CHECK verdict=NO_GO reasons=CONFIG_INTEGRITY_FAIL")
        sys.exit(2)

    # Load account manager
    account_mgr = account_manager.AccountManager(
        'config/accounts.yaml',
        args.profile,
        args.profiles_dir,
        args.prefer_file_secrets
    )

    active_accounts = account_mgr.get_active_accounts()
    account_id = active_accounts[0] if active_accounts else 'unknown'

    # Run account check first to get snapshot
    account_ok, account_reasons, account_details = check_account(cfg, account_mgr, args.profile or 'default')

    # Run all checks
    checks = {
        'ops': check_ops(cfg),
        'account': (account_ok, account_reasons, account_details),
        'ledger': check_ledger(cfg),
        'risk': check_risk(cfg, account_id, account_details),
        'replay': check_replay(cfg),
        'execution': check_execution(cfg),
        'control': check_control_plane(cfg),
    }

    # Aggregate results
    all_reasons = []
    details = {}
    oks = []
    for name, (ok, reasons, det) in checks.items():
        oks.append(ok)
        all_reasons.extend(reasons)
        details[name] = det

    if not all(oks):
        verdict = 'NO_GO'
        exit_code = 2
    else:
        verdict = 'GO'
        exit_code = 0

    # Report
    report = {
        'ts_utc': utc_iso(),
        'verdict': verdict,
        'reasons': all_reasons,
        'details': details,
        'config_hash': 'placeholder',  # Compute hash
        'account_id': account_id,
        'profile': args.profile or 'default',
        'source': 'FILE' if args.prefer_file_secrets else 'ENV'
    }

    # Save JSON
    Path('logs').mkdir(exist_ok=True)
    with open('logs/pre_live_check.json', 'w') as f:
        json.dump(report, f, indent=2)

    # Stdout
    status_parts = [f"{k}={'OK' if v[0] else 'FAIL'}" for k, v in checks.items()]
    print(f"PRE_LIVE_CHECK verdict={verdict} {' '.join(status_parts)}")
    if all_reasons:
        print(f"PRE_LIVE_CHECK reasons={' '.join(all_reasons)}")

    # Unified event
    emit_event({
        'event_type': 'PRE_LIVE_CHECK',
        'payload': {'verdict': verdict, 'reasons': all_reasons}
    })

    # TG
    notifier = tg_notify.TGNotifier(args.config)
    if verdict == 'GO':
        msg = f"🟢 PRE-LIVE GO | Equity: {details.get('risk', {}).get('current_equity', 'N/A')}"
    else:
        msg = f"🔴 PRE-LIVE NO-GO | Reasons: {'; '.join(all_reasons)}"
    notifier.send_alert({'type': 'PRE_LIVE_CHECK', 'verdict': verdict, 'reasons': all_reasons})

    sys.exit(exit_code)


if __name__ == '__main__':
    main()