# core/account.py
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Account:
    balance: float = 0.0
    equity: float = 0.0

    max_risk_per_trade_pct: float = 0.5
    max_leverage_allowed: float = 3.0
    margin_used_pct: float = 0.0
