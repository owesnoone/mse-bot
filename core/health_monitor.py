"""
MSE HEALTH MONITOR - Runtime Integrity Checker

Monitors system health during live operation.
Triggers auto-pause on critical failures.

Usage (from run_service):
    from core.health_monitor import HealthMonitor
    
    health = HealthMonitor(config, clients, ledgers, equity_curves)
    
    # In main loop
    verdict, reasons, metrics = health.check()
    if verdict == "FAIL":
        # Auto-pause + alert
"""

import csv
import json
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Dict, List, Any, Optional, Tuple, Set


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_iso() -> str:
    return utc_now().isoformat()


class HealthMonitor:
    """Runtime health monitor."""
    
    def __init__(self, config: Dict[str, Any], clients: Dict[str, Any], ledgers: Dict[str, Any], equity_curves: Dict[str, Any]):
        self.config = config
        self.clients = clients
        self.ledgers = ledgers
        self.equity_curves = equity_curves
        
        # Tracking
        self.last_check_ts: Optional[datetime] = None
        self.check_count = 0
        self.fail_count = 0
        self.warn_count = 0
        
        # Dedupe sentinels
        self.seen_action_ids: Set[str] = set()
    
    def check(self) -> Tuple[str, List[str], Dict[str, Any]]:
        """
        Run health check snapshot.
        
        Returns:
            (verdict, reasons, metrics)
            verdict: "PASS"|"WARN"|"FAIL"
        """
        self.check_count += 1
        self.last_check_ts = utc_now()
        
        reasons = []
        metrics = {}
        
        # 1. Heartbeat freshness
        hb_ok, hb_reasons, hb_metrics = self._check_heartbeat()
        reasons.extend(hb_reasons)
        metrics['heartbeat'] = hb_metrics
        
        # 2. Account snapshot freshness + can_trade
        acc_ok, acc_reasons, acc_metrics = self._check_account_freshness()
        reasons.extend(acc_reasons)
        metrics['account'] = acc_metrics
        
        # 3. Reconcile drift
        drift_ok, drift_reasons, drift_metrics = self._check_reconcile_drift()
        reasons.extend(drift_reasons)
        metrics['reconcile'] = drift_metrics
        
        # 4. Ledger/equity freshness
        ledger_ok, ledger_reasons, ledger_metrics = self._check_ledger_equity_freshness()
        reasons.extend(ledger_reasons)
        metrics['ledger'] = ledger_metrics
        
        # 5. Events unified growth (not frozen)
        events_ok, events_reasons, events_metrics = self._check_events_growth()
        reasons.extend(events_reasons)
        metrics['events'] = events_metrics
        
        # 6. Time offset warnings
        time_ok, time_reasons, time_metrics = self._check_time_offset()
        reasons.extend(time_reasons)
        metrics['time'] = time_metrics
        
        # 7. Pause/kill flags
        flags_ok, flags_reasons, flags_metrics = self._check_control_flags()
        reasons.extend(flags_reasons)
        metrics['control_flags'] = flags_metrics
        
        # 8. Dedupe sentinel (no duplicate OPEN_EXECUTED)
        dedup_ok, dedup_reasons, dedup_metrics = self._check_dedupe_sentinel()
        reasons.extend(dedup_reasons)
        metrics['dedupe'] = dedup_metrics
        
        # Aggregate verdict
        critical_checks = [hb_ok, acc_ok, drift_ok, flags_ok, dedup_ok]
        warn_checks = [ledger_ok, events_ok, time_ok]
        
        if not all(critical_checks):
            verdict = "FAIL"
            self.fail_count += 1
        elif not all(warn_checks):
            verdict = "WARN"
            self.warn_count += 1
        else:
            verdict = "PASS"
        
        return verdict, reasons, metrics
    
    def _check_heartbeat(self) -> Tuple[bool, List[str], Dict[str, Any]]:
        """Check heartbeat freshness."""
        try:
            hb_path = Path('logs/heartbeat_log.csv')
            if not hb_path.exists():
                return False, ["NO_HEARTBEAT_FILE"], {}
            
            with open(hb_path, 'r') as f:
                lines = f.readlines()
                if len(lines) <= 1:
                    return False, ["HEARTBEAT_EMPTY"], {}
                
                last = lines[-1].strip().split(',')
                if len(last) == 0:
                    return False, ["HEARTBEAT_PARSE_ERROR"], {}
                
                ts_str = last[0]
                ts = datetime.fromisoformat(ts_str)
                # Ensure ts is aware (fromisoformat may return naive if no timezone in string)
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                age = (utc_now() - ts).total_seconds()
                
                # Stale threshold: 900 seconds (15 min)
                if age > 900:
                    return False, [f"HEARTBEAT_STALE age={age:.0f}s"], {"age_sec": age}
                
                return True, [], {"age_sec": age, "last_ts": ts_str}
        except Exception as e:
            return False, [f"HEARTBEAT_ERROR: {str(e)}"], {}
    
    def _check_account_freshness(self) -> Tuple[bool, List[str], Dict[str, Any]]:
        """Check account snapshot freshness and can_trade."""
        reasons = []
        metrics = {}
        
        try:
            for acc_id, client in self.clients.items():
                snapshot = client.get_account_snapshot()
                
                # Check can_trade
                if not snapshot.get('can_trade'):
                    reasons.append(f"{acc_id}:CANNOT_TRADE")
                
                # Check freshness
                ts_str = snapshot.get('ts_utc', '')
                if ts_str:
                    ts = datetime.fromisoformat(ts_str)
                    age = (utc_now() - ts).total_seconds()
                    
                    # Stale threshold: 300 seconds (5 min)
                    if age > 300:
                        reasons.append(f"{acc_id}:STALE_SNAPSHOT age={age:.0f}s")
                    
                    metrics[acc_id] = {
                        "age_sec": age,
                        "equity": snapshot.get('equity', 0),
                        "can_trade": snapshot.get('can_trade', False)
                    }
            
            return len(reasons) == 0, reasons, metrics
        except Exception as e:
            return False, [f"ACCOUNT_ERROR: {str(e)}"], {}
    
    def _check_reconcile_drift(self) -> Tuple[bool, List[str], Dict[str, Any]]:
        """Check reconcile drift status (detect HARD drifts)."""
        reasons = []
        metrics = {}
        
        try:
            from accounting.reconcile import reconcile_snapshot
            from core.account_snapshot import AccountSnapshot
            
            ledger_cfg = self.config.get('ledger', {})
            
            for acc_id, client in self.clients.items():
                snapshot_dict = client.get_account_snapshot()
                
                snap_obj = AccountSnapshot(
                    account_id=acc_id,
                    market="USD-M Futures",
                    equity=snapshot_dict.get('equity', 0),
                    free_margin=snapshot_dict.get('free_margin', 0),
                    positions=snapshot_dict.get('positions_count', 0),
                    can_trade=snapshot_dict.get('can_trade', False),
                    ts_utc=datetime.fromisoformat(snapshot_dict.get('ts_utc', utc_iso())),
                    source='HEALTH_CHECK',
                    profile=acc_id
                )
                
                equity_curve = self.equity_curves.get(acc_id)
                if not equity_curve:
                    continue
                
                result, status = reconcile_snapshot(snap_obj, equity_curve, ledger_cfg)
                
                if status == "HARD":
                    reasons.append(f"{acc_id}:HARD_DRIFT drift_usd={result.drift_usd:.2f}")
                
                metrics[acc_id] = {
                    "status": status,
                    "drift_usd": result.drift_usd if result else 0,
                    "drift_pct": result.drift_pct if result else 0
                }
            
            return len(reasons) == 0, reasons, metrics
        except Exception as e:
            return False, [f"RECONCILE_ERROR: {str(e)}"], {}
    
    def _check_ledger_equity_freshness(self) -> Tuple[bool, List[str], Dict[str, Any]]:
        """Check ledger and equity curve have recent updates."""
        reasons = []
        metrics = {}
        
        try:
            # Check ledger
            ledger_path = Path('logs/ledger.csv')
            if ledger_path.exists():
                with open(ledger_path, 'r') as f:
                    lines = f.readlines()
                    if len(lines) > 1:
                        last = lines[-1].strip().split(',')
                        if len(last) > 0:
                            ts_str = last[0]
                            ts = datetime.fromisoformat(ts_str)
                            # Ensure ts is aware (fromisoformat may return naive if no timezone in string)
                            if ts.tzinfo is None:
                                ts = ts.replace(tzinfo=timezone.utc)
                            age = (utc_now() - ts).total_seconds()
                            
                            # Warn threshold: 86400 seconds (24h)
                            if age > 86400:
                                reasons.append(f"LEDGER_STALE age={age:.0f}s")
                            
                            metrics['ledger_age_sec'] = age
            
            # Check equity curve
            eq_path = Path('logs/equity_curve.csv')
            if eq_path.exists():
                with open(eq_path, 'r') as f:
                    lines = f.readlines()
                    if len(lines) > 1:
                        last = lines[-1].strip().split(',')
                        if len(last) > 0:
                            ts_str = last[0]
                            ts = datetime.fromisoformat(ts_str)
                            # Ensure ts is aware (fromisoformat may return naive if no timezone in string)
                            if ts.tzinfo is None:
                                ts = ts.replace(tzinfo=timezone.utc)
                            age = (utc_now() - ts).total_seconds()
                            
                            # Warn threshold: 86400 seconds (24h)
                            if age > 86400:
                                reasons.append(f"EQUITY_STALE age={age:.0f}s")
                            
                            metrics['equity_age_sec'] = age
            
            # Warnings, not critical
            return True, reasons, metrics
        except Exception as e:
            return True, [f"LEDGER_EQUITY_WARN: {str(e)}"], {}
    
    def _check_events_growth(self) -> Tuple[bool, List[str], Dict[str, Any]]:
        """Check events_unified is growing (not frozen)."""
        try:
            events_path = Path('logs/events_unified.csv')
            if not events_path.exists():
                return True, ["NO_EVENTS_FILE"], {}
            
            # Check file size
            size = events_path.stat().st_size
            
            # Check last modified time
            mtime = datetime.fromtimestamp(events_path.stat().st_mtime, tz=timezone.utc)
            age = (utc_now() - mtime).total_seconds()
            
            # Warn if no updates in 1 hour (might be OK if no trades)
            reasons = []
            if age > 3600:
                reasons.append(f"EVENTS_STALE mtime_age={age:.0f}s")
            
            return True, reasons, {"size_bytes": size, "mtime_age_sec": age}
        except Exception as e:
            return True, [f"EVENTS_WARN: {str(e)}"], {}
    
    def _check_time_offset(self) -> Tuple[bool, List[str], Dict[str, Any]]:
        """Check system time offset warnings."""
        reasons = []
        metrics = {}
        
        try:
            for acc_id, client in self.clients.items():
                # Get server time
                server_time_ms = client.exchange.fetch_time()
                local_time_ms = int(utc_now().timestamp() * 1000)
                
                offset_ms = abs(server_time_ms - local_time_ms)
                
                # Warn threshold: 5000ms (5s)
                if offset_ms > 5000:
                    reasons.append(f"{acc_id}:TIME_OFFSET offset_ms={offset_ms}")
                
                metrics[acc_id] = {"offset_ms": offset_ms}
            
            return True, reasons, metrics
        except Exception as e:
            return True, [f"TIME_WARN: {str(e)}"], {}
    
    def _check_control_flags(self) -> Tuple[bool, List[str], Dict[str, Any]]:
        """Check pause/kill flags."""
        reasons = []
        
        if Path('runtime/kill').exists():
            reasons.append("KILL_FLAG_SET")
        
        # Note: pause flag is not a failure, just info
        pause_set = Path('runtime/pause').exists()
        
        return len(reasons) == 0, reasons, {"pause_set": pause_set}
    
    def _check_dedupe_sentinel(self) -> Tuple[bool, List[str], Dict[str, Any]]:
        """Check for duplicate OPEN_EXECUTED action_ids."""
        try:
            events_path = Path('logs/events_unified.csv')
            if not events_path.exists():
                return True, [], {}
            
            # Read recent OPEN_EXECUTED events
            with open(events_path, 'r') as f:
                reader = csv.DictReader(f)
                for row in reader:
                    event_type = row.get('event_type', '')
                    action_id = row.get('action_id', '')
                    
                    if event_type == 'OPEN_EXECUTED' and action_id:
                        if action_id in self.seen_action_ids:
                            # CRITICAL: duplicate detected
                            return False, [f"DUPLICATE_OPEN_EXECUTED action_id={action_id}"], {}
                        self.seen_action_ids.add(action_id)
            
            return True, [], {"unique_action_ids": len(self.seen_action_ids)}
        except Exception as e:
            return False, [f"DEDUPE_ERROR: {str(e)}"], {}
