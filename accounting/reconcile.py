from __future__ import annotations

import json
from datetime import datetime
from typing import Optional
from .equity_curve import EquityCurve
from core.account_snapshot import AccountSnapshot


class ReconcileResult:
    def __init__(self, snapshot_equity: float, ledger_equity: float):
        self.snapshot_equity = snapshot_equity
        self.ledger_equity = ledger_equity
        self.drift_usd = snapshot_equity - ledger_equity
        self.drift_pct = (self.drift_usd / snapshot_equity * 100) if snapshot_equity != 0 else 0.0

    def is_warn(self, warn_usd: float, warn_pct: float) -> bool:
        return abs(self.drift_usd) > warn_usd or abs(self.drift_pct) > warn_pct

    def is_hard(self, hard_usd: float, hard_pct: float) -> bool:
        return abs(self.drift_usd) > hard_usd or abs(self.drift_pct) > hard_pct


def reconcile_snapshot(snapshot: AccountSnapshot, equity_curve: EquityCurve, cfg: dict) -> Optional[ReconcileResult]:
    """Reconcile snapshot with ledger equity."""
    ledger_equity = equity_curve.get_current_equity(snapshot.account_id)
    result = ReconcileResult(snapshot.equity, ledger_equity)

    if result.is_hard(cfg.get('drift_hard_usd', 25.0), cfg.get('drift_hard_pct', 2.0)):
        # Hard drift
        return result, "HARD"
    elif result.is_warn(cfg.get('drift_warn_usd', 5.0), cfg.get('drift_warn_pct', 0.5)):
        # Warn drift
        return result, "WARN"
    else:
        # OK
        return result, "OK"