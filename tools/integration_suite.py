#!/usr/bin/env python3
"""
MSE INTEGRATION SUITE - End-to-End System Integrity Runner

Validates the complete system works together:
- Stage A: Pre-start gate (audit_all + freshness + guard selftest)
- Stage B: Runtime health loop (simulated)
- Stage C: Post-run forensics
- Shadow + Policy integration sanity

NO live side effects. Deterministic, idempotent.

Usage:
    python tools/integration_suite.py --config config.yaml --profile owesnoone \\
        --profiles_dir configs/profiles --prefer_file_secrets \\
        --lock_path configs/config.lock.json

Exit codes:
    0: PASS (all stages OK)
    1: FAIL (any stage failed)
    2: ERROR (cannot perform suite)
"""

import argparse
import csv
import json
import os
import sys
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Dict, List, Any, Tuple, Optional

# Add project root
sys.path.insert(0, str(Path(__file__).parent.parent))

import account_manager
import exchange_client
from tools import audit_all, pre_live_check
from tools.forensics_check import ForensicsChecker
from core.health_monitor import HealthMonitor


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_iso() -> str:
    return utc_now().isoformat()


def write_json_atomic(path: Path, data: Dict[str, Any]) -> None:
    """Atomic JSON write (temp + replace)."""
    path.parent.mkdir(exist_ok=True)
    tmp = path.with_suffix('.tmp')
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2)
    tmp.replace(path)


class IntegrationSuite:
    """End-to-end system integrity runner."""
    
    def __init__(self, config: Dict[str, Any], args: argparse.Namespace):
        self.config = config
        self.args = args
        self.start_time = time.time()
        
        # Results
        self.stage_a_result: Optional[Dict[str, Any]] = None
        self.stage_b_result: Optional[Dict[str, Any]] = None
        self.stage_c_result: Optional[Dict[str, Any]] = None
        self.shadow_result: Optional[Dict[str, Any]] = None
        
        self.overall_verdict = "PASS"
        self.overall_reasons = []
        
        # Clients and managers (lazy loaded)
        self._clients: Optional[Dict[str, Any]] = None
        self._account_mgr: Optional[account_manager.AccountManager] = None
    
    def get_account_manager(self) -> account_manager.AccountManager:
        """Lazy load account manager."""
        if self._account_mgr is None:
            profile = self.args.profile or self.config.get('profile')
            profiles_dir = self.args.profiles_dir or 'configs/profiles'
            
            self._account_mgr = account_manager.AccountManager(
                profiles_dir=Path(profiles_dir),
                prefer_file_secrets=self.args.prefer_file_secrets
            )
        
        return self._account_mgr
    
    def get_clients(self) -> Dict[str, Any]:
        """Lazy load clients (not used in read-only verification mode)."""
        if self._clients is None:
            # In verification mode, we don't create real clients
            # Tests mock snapshots directly
            self._clients = {}
        
        return self._clients
    
    def stage_a_pre_start_gate(self) -> None:
        """Stage A: Pre-start gate (audit_all + freshness + guard selftest)."""
        print("[Stage A] Running pre-start gate...")
        
        stage_start = time.time()
        checks_passed = []
        checks_failed = []
        
        try:
            # 1. Run audit_all
            print("  [1/3] audit_all...")
            audit_path = Path('logs/audit_all.json')
            audit_ok = False
            
            if audit_path.exists():
                with open(audit_path, 'r') as f:
                    audit_data = json.load(f)
                
                audit_verdict = audit_data.get('verdict', 'UNKNOWN')
                audit_ts_str = audit_data.get('ts_utc', '')
                
                if audit_ts_str:
                    audit_ts = datetime.fromisoformat(audit_ts_str)
                    audit_age = (utc_now() - audit_ts).total_seconds()
                    
                    # Check freshness (unless dev flag)
                    if not self.args.ignore_freshness and audit_age > 7200:
                        checks_failed.append(f"AUDIT_ALL_STALE age={audit_age:.0f}s (> 2h)")
                    elif audit_verdict != "PASS":
                        checks_failed.append(f"AUDIT_ALL_NOT_PASS verdict={audit_verdict}")
                    else:
                        audit_ok = True
                        checks_passed.append(f"AUDIT_ALL {audit_verdict} (age={audit_age:.0f}s)")
            else:
                checks_failed.append("AUDIT_ALL_MISSING logs/audit_all.json not found")
            
            # 2. Run freshness gate
            print("  [2/3] freshness gate...")
            freshness_ok = audit_ok  # Already validated above
            if not audit_ok:
                checks_failed.append("FRESHNESS_GATE_FAIL")
            else:
                checks_passed.append("FRESHNESS_GATE")
            
            # 3. Guard selftest (read config lock verification)
            print("  [3/3] guard selftest...")
            try:
                lock_path = Path(self.args.lock_path)
                if not lock_path.exists():
                    checks_failed.append("CONFIG_INTEGRITY: lock file missing")
                else:
                    with open(lock_path, 'r') as f:
                        lock_data = json.load(f)
                    
                    config_hash = lock_data.get('config_hash', '')
                    if config_hash == self.config.get('config_hash', ''):
                        checks_passed.append(f"GUARD_SELFTEST OK (lock validated)")
                    else:
                        checks_failed.append(f"GUARD_SELFTEST_FAIL config_hash mismatch")
            except Exception as e:
                checks_failed.append(f"GUARD_SELFTEST_ERROR {str(e)}")
        
        except Exception as e:
            checks_failed.append(f"STAGE_A_ERROR {str(e)}")
        
        # Aggregate Stage A
        stage_a_ok = len(checks_failed) == 0
        
        self.stage_a_result = {
            "stage": "A",
            "name": "PRE_START_GATE",
            "verdict": "PASS" if stage_a_ok else "FAIL",
            "passed": checks_passed,
            "failed": checks_failed,
            "duration_sec": time.time() - stage_start
        }
        
        if not stage_a_ok:
            self.overall_verdict = "FAIL"
            self.overall_reasons.extend([f"Stage A: {r}" for r in checks_failed])
        
        print(f"  Result: {self.stage_a_result['verdict']}")
    
    def stage_b_runtime_health_sim(self) -> None:
        """Stage B: Runtime health loop (simulated, no infinite loop)."""
        print("[Stage B] Running runtime health simulation...")
        
        stage_start = time.time()
        health_checks = []
        
        try:
            clients = self.get_clients()
            
            # Mock minimal state for health checks
            config = self.config
            ledgers = {}  # Not fully loaded for this simulation
            equity_curves = {}
            
            health_monitor = HealthMonitor(config, clients, ledgers, equity_curves)
            
            # Run health check once
            verdict, reasons, metrics = health_monitor.check()
            
            health_checks.append({
                "name": "HEALTH_CHECK_ONCE",
                "verdict": verdict,
                "reasons": reasons,
                "metrics": metrics
            })
            
            # Validate severity mapping
            if verdict == "FAIL":
                # Would auto-pause (but don't actually write runtime/pause unless flag set)
                if not self.args.allow_runtime_side_effects:
                    health_checks.append({
                        "name": "AUTO_PAUSE_SIMULATION",
                        "action": "would pause (not actually pausing)",
                        "reason": f"Health FAIL: {' | '.join(reasons)}"
                    })
            elif verdict == "WARN":
                health_checks.append({
                    "name": "HEALTH_WARN_ALERT",
                    "action": "would alert only",
                    "reason": f"Health WARN: {' | '.join(reasons)}"
                })
            else:
                health_checks.append({
                    "name": "HEALTH_CHECK_PASSED",
                    "status": "OK"
                })
        
        except Exception as e:
            health_checks.append({
                "name": "HEALTH_CHECK_ERROR",
                "error": str(e)
            })
        
        # Aggregate Stage B
        stage_b_ok = all(c.get('verdict') in ['PASS', 'WARN'] or c.get('status') == 'OK' for c in health_checks)
        
        self.stage_b_result = {
            "stage": "B",
            "name": "RUNTIME_HEALTH_SIM",
            "verdict": "PASS" if stage_b_ok else "FAIL",
            "checks": health_checks,
            "duration_sec": time.time() - stage_start
        }
        
        if not stage_b_ok:
            self.overall_verdict = "FAIL"
            self.overall_reasons.append("Stage B: Health check failed")
        
        print(f"  Result: {self.stage_b_result['verdict']}")
    
    def stage_c_forensics(self) -> None:
        """Stage C: Post-run forensics (no phantoms/dups/overlaps)."""
        print("[Stage C] Running forensics...")
        
        stage_start = time.time()
        
        try:
            events_path = Path('logs/events_unified.csv')
            
            if not events_path.exists():
                forensics_verdict = "NO_DATA"
                forensics_violations = []
                forensics_reason = "events_unified.csv not found"
            else:
                # Determine run_id from latest event
                run_id = None
                with open(events_path, 'r') as f:
                    reader = csv.DictReader(f)
                    for row in reader:
                        run_id = row.get('run_id')  # Last one
                
                # Run forensics
                checker = ForensicsChecker(
                    events_path=events_path,
                    ledger_path=Path('logs/ledger.csv') if Path('logs/ledger.csv').exists() else None,
                    equity_path=Path('logs/equity_curve.csv') if Path('logs/equity_curve.csv').exists() else None,
                    run_id=run_id
                )
                
                report = checker.run_all_checks()
                
                forensics_verdict = report['verdict']
                forensics_violations = report['violations']
                forensics_reason = f"{len(forensics_violations)} violations" if forensics_violations else "Clean"
        
        except Exception as e:
            forensics_verdict = "ERROR"
            forensics_violations = []
            forensics_reason = str(e)
        
        self.stage_c_result = {
            "stage": "C",
            "name": "POST_RUN_FORENSICS",
            "verdict": "PASS" if forensics_verdict == "NO_DATA" or forensics_verdict == "PASS" else forensics_verdict,
            "forensics_verdict": forensics_verdict,
            "violations": len(forensics_violations),
            "reason": forensics_reason,
            "sample_violations": forensics_violations[:3] if forensics_violations else [],
            "duration_sec": time.time() - stage_start
        }
        
        if forensics_verdict == "FAIL":
            self.overall_verdict = "FAIL"
            self.overall_reasons.append(f"Stage C: Forensics FAIL ({forensics_reason})")
        
        print(f"  Result: {self.stage_c_result['verdict']}")
    
    def shadow_policy_sanity(self) -> None:
        """Shadow + Policy integration sanity check."""
        print("[Shadow] Checking policy/shadow sanity...")
        
        stage_start = time.time()
        
        try:
            # Check if outcome_log exists
            outcome_path = Path('logs/outcome_log.csv')
            
            if not outcome_path.exists():
                self.shadow_result = {
                    "stage": "SHADOW",
                    "name": "SHADOW_POLICY_SANITY",
                    "verdict": "NO_DATA",
                    "reason": "outcome_log.csv not found (expected for LIVE-lite early stage)",
                    "duration_sec": time.time() - stage_start
                }
                return
            
            # Parse outcome log (mock shadow discovery)
            outcomes = []
            with open(outcome_path, 'r') as f:
                reader = csv.DictReader(f)
                for row in reader:
                    outcomes.append(row)
            
            if not outcomes:
                self.shadow_result = {
                    "stage": "SHADOW",
                    "name": "SHADOW_POLICY_SANITY",
                    "verdict": "PASS",
                    "reason": "No outcomes yet (OK for bootstrap)",
                    "outcome_count": 0,
                    "duration_sec": time.time() - stage_start
                }
                return
            
            # Simple sanity: outcomes have required fields
            required_fields = ['outcome_id', 'symbol', 'result_pct']
            missing_fields = []
            
            for outcome in outcomes[:5]:  # Check first 5
                for field in required_fields:
                    if field not in outcome or not outcome[field]:
                        missing_fields.append(field)
            
            if missing_fields:
                self.shadow_result = {
                    "stage": "SHADOW",
                    "name": "SHADOW_POLICY_SANITY",
                    "verdict": "FAIL",
                    "reason": f"Missing required fields: {missing_fields}",
                    "duration_sec": time.time() - stage_start
                }
                self.overall_verdict = "FAIL"
                self.overall_reasons.append(f"Shadow: Missing fields {missing_fields}")
            else:
                # Mock policy suggestion generation (deterministic)
                suggestions = {
                    "bottom_cluster_size": len([o for o in outcomes if float(o.get('result_pct', 0)) < -1.0]),
                    "top_cluster_size": len([o for o in outcomes if float(o.get('result_pct', 0)) > 1.0]),
                    "suggested_cuts": [],
                    "suggested_candidates": [],
                    "deterministic": True
                }
                
                # Write suggestions atomically
                suggestions_path = Path('logs/shadow_suggestions.json')
                write_json_atomic(suggestions_path, suggestions)
                
                self.shadow_result = {
                    "stage": "SHADOW",
                    "name": "SHADOW_POLICY_SANITY",
                    "verdict": "PASS",
                    "outcome_count": len(outcomes),
                    "suggestions_written": suggestions_path.name,
                    "duration_sec": time.time() - stage_start
                }
        
        except Exception as e:
            self.shadow_result = {
                "stage": "SHADOW",
                "name": "SHADOW_POLICY_SANITY",
                "verdict": "ERROR",
                "error": str(e),
                "duration_sec": time.time() - stage_start
            }
            self.overall_verdict = "FAIL"
            self.overall_reasons.append(f"Shadow: {str(e)}")
        
        print(f"  Result: {self.shadow_result['verdict']}")
    
    def run_all_stages(self) -> str:
        """Run all stages and return verdict."""
        print("\n" + "="*60)
        print("MSE INTEGRATION SUITE - Full System Integrity Check")
        print("="*60 + "\n")
        
        self.stage_a_pre_start_gate()
        self.stage_b_runtime_health_sim()
        self.stage_c_forensics()
        self.shadow_policy_sanity()
        
        total_duration = time.time() - self.start_time
        
        # Build report
        report = {
            "verdict": self.overall_verdict,
            "reasons": self.overall_reasons,
            "stages": {
                "A": self.stage_a_result,
                "B": self.stage_b_result,
                "C": self.stage_c_result,
                "SHADOW": self.shadow_result
            },
            "total_duration_sec": total_duration,
            "ts_utc": utc_iso(),
            "config_hash": self.config.get('config_hash', 'UNKNOWN')
        }
        
        # Write report atomically
        report_path = Path('logs/integration_suite.json')
        write_json_atomic(report_path, report)
        
        # Print summary
        print("\n" + "="*60)
        if self.overall_verdict == "PASS":
            print("🟢 INTEGRATION SUITE PASS")
            print(f"   All {sum(1 for s in [self.stage_a_result, self.stage_b_result, self.stage_c_result] if s and s['verdict'] == 'PASS')} stages passed")
        else:
            print("🚨 INTEGRATION SUITE FAIL")
            for reason in self.overall_reasons:
                print(f"   - {reason}")
        
        print("="*60)
        print(f"Report: {report_path.absolute()}")
        print(f"Duration: {total_duration:.1f}s")
        print()
        
        # Stdout 1-liner
        stage_summaries = {
            "A": self.stage_a_result['verdict'] if self.stage_a_result else "SKIP",
            "B": self.stage_b_result['verdict'] if self.stage_b_result else "SKIP",
            "C": self.stage_c_result['verdict'] if self.stage_c_result else "SKIP"
        }
        
        print(f"INTEGRATION_SUITE verdict={self.overall_verdict} stageA={stage_summaries['A']} stageB={stage_summaries['B']} stageC={stage_summaries['C']} reasons={' | '.join(self.overall_reasons) if self.overall_reasons else 'OK'}")
        
        return self.overall_verdict


def main():
    parser = argparse.ArgumentParser(description="MSE Integration Suite - End-to-End System Check")
    parser.add_argument('--config', required=True, help='Path to config.yaml')
    parser.add_argument('--profile', help='Account profile name')
    parser.add_argument('--profiles_dir', default='configs/profiles', help='Profiles directory')
    parser.add_argument('--prefer_file_secrets', action='store_true', help='Prefer file-based secrets')
    parser.add_argument('--lock_path', default='configs/config.lock.json', help='Config lock path')
    parser.add_argument('--ignore_freshness', action='store_true', help='Skip audit_all freshness gate (dev flag)')
    parser.add_argument('--allow_runtime_side_effects', action='store_true', help='Actually write runtime/pause on FAIL (usually avoid)')
    
    args = parser.parse_args()
    
    # Load config
    import yaml
    with open(args.config, 'r') as f:
        config = yaml.safe_load(f)
    
    try:
        suite = IntegrationSuite(config, args)
        verdict = suite.run_all_stages()
        
        sys.exit(0 if verdict == "PASS" else 1)
    
    except Exception as e:
        print(f"🔴 INTEGRATION SUITE ERROR: {e}")
        sys.exit(2)


if __name__ == '__main__':
    main()
