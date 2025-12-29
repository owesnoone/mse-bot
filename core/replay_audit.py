import json
import csv
import os
import pathlib
from datetime import datetime, timedelta, timezone
from typing import Dict, Any, List, Optional, Tuple
import math

class ReplayAudit:
    def __init__(self, run_dir: str, start_equity: float = 1000.0, min_closed: int = 20, min_tpm: float = 10.0,
                 expectancy_min: float = 0.4, avg_wl_min: float = 3.0, avg_loss_max: float = -0.6):
        self.run_dir = pathlib.Path(run_dir)
        self.start_equity = start_equity
        self.min_closed = min_closed
        self.min_tpm = min_tpm
        self.expectancy_min = expectancy_min
        self.avg_wl_min = avg_wl_min
        self.avg_loss_max = avg_loss_max
        self.audit_data = {}
        self.verdict = None
        self.fail_reasons = []

    def run_audit(self) -> Dict[str, Any]:
        """Main audit function."""
        try:
            # Load meta
            meta = self._load_meta()
            if not meta:
                self.verdict = "NO_DATA_EXECUTED"
                self.fail_reasons = ["MISSING_META"]
                return self._build_report()

            # Check executed trades
            if meta.get('close_executed_count', 0) == 0:
                self.verdict = "NO_DATA_EXECUTED"
                self.fail_reasons = ["NO_EXECUTED_TRADES"]
                return self._build_report()

            # Load equity data
            equity_data = self._load_equity_data()
            if not equity_data:
                self.verdict = "AUDIT_ERROR"
                self.fail_reasons = ["NO_EQUITY_DATA"]
                return self._build_report()

            # Calculate metrics
            self._calculate_metrics(equity_data, meta)

            # Determine verdict
            self._determine_verdict()

            return self._build_report()

        except Exception as e:
            self.verdict = "AUDIT_ERROR"
            self.fail_reasons = [f"EXCEPTION: {str(e)}"]
            return self._build_report()

    def _load_meta(self) -> Optional[Dict[str, Any]]:
        """Load run_meta.json."""
        meta_file = self.run_dir / 'run_meta.json'
        if not meta_file.exists():
            return None
        with open(meta_file, 'r') as f:
            return json.load(f)

    def _load_equity_data(self) -> Optional[List[Dict[str, Any]]]:
        """Load equity data from best available source."""
        # Try equity_curve.csv first
        equity_file = self.run_dir / 'equity_curve.csv'
        if equity_file.exists():
            return self._load_equity_curve(equity_file)

        # Try ledger.csv
        ledger_file = self.run_dir / 'ledger.csv'
        if ledger_file.exists():
            return self._load_ledger(ledger_file)

        # Try outcome_log.csv
        outcome_file = self.run_dir / 'outcome_log.csv'
        if outcome_file.exists():
            return self._load_outcomes(outcome_file)

        return None

    def _load_equity_curve(self, file_path: pathlib.Path) -> List[Dict[str, Any]]:
        """Load from equity_curve.csv."""
        data = []
        with open(file_path, 'r') as f:
            reader = csv.DictReader(f)
            for row in reader:
                ts = row.get('ts_utc') or row.get('timestamp')
                eq = float(row.get('equity') or row.get('equity_usd') or 0)
                data.append({'ts': ts, 'equity': eq})
        self.audit_data['data_source'] = 'EQUITY_CURVE'
        return data

    def _load_ledger(self, file_path: pathlib.Path) -> List[Dict[str, Any]]:
        """Load from ledger.csv and build equity."""
        data = []
        cumulative = 0.0
        with open(file_path, 'r') as f:
            reader = csv.DictReader(f)
            for row in reader:
                ts = row.get('ts_utc')
                amount = float(row.get('amount', 0))
                cumulative += amount
                data.append({'ts': ts, 'equity': self.start_equity + cumulative})
        self.audit_data['data_source'] = 'LEDGER'
        return data

    def _load_outcomes(self, file_path: pathlib.Path) -> List[Dict[str, Any]]:
        """Load from outcome_log.csv and build equity."""
        data = []
        cumulative = 0.0
        with open(file_path, 'r') as f:
            reader = csv.DictReader(f)
            for row in reader:
                ts = row.get('ts_close_utc') or row.get('ts_utc')
                pnl = float(row.get('pnl_usd', 0))
                fees = float(row.get('fees_usd', 0))
                funding = float(row.get('funding_usd', 0))
                net_pnl = pnl - fees - funding
                cumulative += net_pnl
                data.append({'ts': ts, 'equity': self.start_equity + cumulative})
        self.audit_data['data_source'] = 'OUTCOMES'
        return data

    def _calculate_metrics(self, equity_data: List[Dict[str, Any]], meta: Dict[str, Any]):
        """Calculate all metrics."""
        if not equity_data:
            return

        # Normalize to start_equity
        first_eq = equity_data[0]['equity']
        scale = self.start_equity / first_eq if first_eq != 0 else 1.0
        scaled_equity = [{'ts': d['ts'], 'equity': d['equity'] * scale} for d in equity_data]

        # Period
        ts_first = datetime.fromisoformat(scaled_equity[0]['ts'].replace('Z', '+00:00'))
        ts_last = datetime.fromisoformat(scaled_equity[-1]['ts'].replace('Z', '+00:00'))
        days = (ts_last - ts_first).total_seconds() / 86400
        months = days / 30.4375

        self.audit_data.update({
            'period_from_utc': scaled_equity[0]['ts'],
            'period_to_utc': scaled_equity[-1]['ts'],
            'days': round(days, 2),
            'months': round(months, 2),
            'equity_start': self.start_equity,
            'equity_end': scaled_equity[-1]['equity']
        })

        if months <= 0:
            self.fail_reasons.append("BAD_TIME_RANGE")
            return

        # Total return
        profit_usd = self.audit_data['equity_end'] - self.start_equity
        total_return_pct = (profit_usd / self.start_equity) * 100

        # Monthly returns
        monthly_geo = (self.audit_data['equity_end'] / self.start_equity) ** (1 / months) - 1
        monthly_geo_pct = monthly_geo * 100
        monthly_lin = (self.audit_data['equity_end'] / self.start_equity - 1) / months
        monthly_lin_pct = monthly_lin * 100

        # Max drawdown
        running_peak = self.start_equity
        max_dd = 0.0
        for point in scaled_equity:
            running_peak = max(running_peak, point['equity'])
            dd = point['equity'] / running_peak - 1
            max_dd = min(max_dd, dd)
        max_dd_pct = max_dd * 100

        self.audit_data.update({
            'profit_usd': round(profit_usd, 2),
            'total_return_pct': round(total_return_pct, 2),
            'monthly_geo_pct': round(monthly_geo_pct, 2),
            'monthly_lin_pct': round(monthly_lin_pct, 2),
            'max_dd_pct': round(max_dd_pct, 2)
        })

        # Load and calculate trade metrics
        trades = self._load_trade_data()
        trade_metrics = self._calculate_trade_metrics(trades, months)
        self.audit_data.update(trade_metrics)

        # Check sample size
        if trade_metrics['closed_trades'] < self.min_closed:
            self.fail_reasons.append("INSUFFICIENT_SAMPLE")

    def _load_trade_data(self) -> List[Dict[str, Any]]:
        """Load trade data from outcome_log.csv."""
        outcome_file = self.run_dir / 'outcome_log.csv'
        if not outcome_file.exists():
            return []

        trades = []
        with open(outcome_file, 'r') as f:
            reader = csv.DictReader(f)
            for row in reader:
                # Only executed trades
                if row.get('executed', 'true').lower() != 'true':
                    continue
                trade = {
                    'ts_close': row.get('ts_close_utc') or row.get('ts_utc'),
                    'pnl_usd': float(row.get('pnl_usd', 0)),
                    'fees_usd': float(row.get('fees_usd', 0)),
                    'funding_usd': float(row.get('funding_usd', 0)),
                    'r_multiple': float(row.get('r_multiple', 0)) if row.get('r_multiple') else None
                }
                trades.append(trade)
        return trades

    def _calculate_trade_metrics(self, trades: List[Dict[str, Any]], months: float):
        """Calculate trade-based metrics."""
        if not trades:
            return {
                'closed_trades': 0,
                'trades_per_month': 0,
                'win_rate': 0,
                'avg_win_R': 0,
                'avg_loss_R': 0,
                'avg_win_loss_ratio': 0,
                'expectancy_R': 0
            }

        closed_trades = len(trades)
        wins = [t for t in trades if t['pnl_usd'] > 0]
        losses = [t for t in trades if t['pnl_usd'] < 0]

        win_rate = len(wins) / closed_trades if closed_trades > 0 else 0

        # R metrics
        r_wins = [t['r_multiple'] for t in wins if t['r_multiple'] is not None]
        r_losses = [t['r_multiple'] for t in losses if t['r_multiple'] is not None]

        avg_win_R = sum(r_wins) / len(r_wins) if r_wins else 0
        avg_loss_R = sum(r_losses) / len(r_losses) if r_losses else 0
        avg_win_loss_ratio = abs(avg_win_R / avg_loss_R) if avg_loss_R != 0 else 0

        # Expectancy
        all_r = [t['r_multiple'] for t in trades if t['r_multiple'] is not None]
        expectancy_R = sum(all_r) / len(all_r) if all_r else 0

        if not all_r:
            self.fail_reasons.append("MISSING_R_MULTIPLE")

        trades_per_month = closed_trades / months if months > 0 else 0

        return {
            'closed_trades': closed_trades,
            'trades_per_month': round(trades_per_month, 1),
            'win_rate': round(win_rate, 2),
            'avg_win_R': round(avg_win_R, 2),
            'avg_loss_R': round(avg_loss_R, 2),
            'avg_win_loss_ratio': round(avg_win_loss_ratio, 2),
            'expectancy_R': round(expectancy_R, 2)
        }

    def _determine_verdict(self):
        """Determine GO/NO-GO verdict."""
        # Pre-checks already done in run_audit
        exp = self.audit_data.get('expectancy_R', 0)
        wl_ratio = self.audit_data.get('avg_win_loss_ratio', 0)
        avg_loss = self.audit_data.get('avg_loss_R', 0)
        tpm = self.audit_data.get('trades_per_month', 0)

        if exp < self.expectancy_min:
            self.fail_reasons.append("EXPECTANCY_BELOW_0_4")
        if wl_ratio < self.avg_wl_min:
            self.fail_reasons.append("AVG_WIN_LOSS_RATIO_BELOW_3")
        if avg_loss > self.avg_loss_max:  # avg_loss is negative, so > -0.6 means worse than -0.6
            self.fail_reasons.append("AVG_LOSS_WORSE_THAN_-0_6")
        if tpm < self.min_tpm:
            self.fail_reasons.append("TRADES_PER_MONTH_BELOW_10")

        if not self.fail_reasons:
            self.verdict = "GO"
        else:
            self.verdict = "NO_GO"

    def _build_report(self) -> Dict[str, Any]:
        """Build the final report dict."""
        report = {
            'run_id': self.audit_data.get('run_id', 'unknown'),
            'symbol': self.audit_data.get('symbol', 'unknown'),
            'verdict': self.verdict,
            'fail_reasons': self.fail_reasons,
            'generated_ts_utc': datetime.now(timezone.utc).isoformat(),
            **self.audit_data
        }
        return report

    def save_report(self, report: Dict[str, Any]):
        """Save JSON report."""
        audit_file = self.run_dir / 'replay_audit.json'
        with open(audit_file, 'w') as f:
            json.dump(report, f, indent=2)

    def print_stdout(self, report: Dict[str, Any]):
        """Print 1-liner to stdout."""
        print(f"REPLAY_AUDIT verdict={report['verdict']} months={report.get('months', 0):.2f} "
              f"total={report.get('total_return_pct', 0):.2f}% m_geo={report.get('monthly_geo_pct', 0):.2f}% "
              f"maxDD={report.get('max_dd_pct', 0):.2f}% trades={report.get('closed_trades', 0)} "
              f"tpm={report.get('trades_per_month', 0):.1f} exp={report.get('expectancy_R', 0):.2f}R "
              f"W/L={report.get('avg_win_loss_ratio', 0):.2f} avgLoss={report.get('avg_loss_R', 0):.2f}R "
              f"source={report.get('data_source', 'UNKNOWN')}")

def audit_replay_performance(run_dir: str, **kwargs) -> Dict[str, Any]:
    """Main entry point for replay audit."""
    auditor = ReplayAudit(run_dir, **kwargs)
    report = auditor.run_audit()
    auditor.save_report(report)
    auditor.print_stdout(report)
    return report