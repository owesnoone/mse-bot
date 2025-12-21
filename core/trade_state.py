from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Optional, Dict, Any
import json
import os


@dataclass
class TradeState:
    symbol: str = ""
    side: str = ""  # LONG/SHORT
    is_open: bool = False

    decision_id: str = ""
    entry_price: float = 0.0
    sl: float = 0.0
    tp1: float = 0.0
    tp2: float = 0.0

    # Stats
    bars_in_trade: int = 0
    mfe_r: float = 0.0
    mae_r: float = 0.0

    # Runner bookkeeping (paper/replay)
    tp1_taken: bool = False
    runner_active: bool = False
    tp1_fraction: float = 0.6
    runner_fraction: float = 0.4

    def has_open(self) -> bool:
        return bool(self.is_open)

    def open(self, *, decision_id: str, symbol: str, side: str, entry_price: float, sl: float, tp1: float = 0.0, tp2: float = 0.0,
             tp1_fraction: float = 0.6, runner_fraction: float = 0.4) -> None:
        self.decision_id = str(decision_id)
        self.symbol = str(symbol)
        self.side = str(side)
        self.entry_price = float(entry_price)
        self.sl = float(sl)
        self.tp1 = float(tp1 or 0.0)
        self.tp2 = float(tp2 or 0.0)
        self.is_open = True

        self.bars_in_trade = 0
        self.mfe_r = 0.0
        self.mae_r = 0.0

        self.tp1_taken = False
        self.runner_active = False
        self.tp1_fraction = float(tp1_fraction)
        self.runner_fraction = float(runner_fraction)

    def close(self) -> None:
        self.is_open = False

    def risk_per_unit(self) -> float:
        d = abs(float(self.entry_price) - float(self.sl))
        return d if d > 1e-12 else 1e-12

    def update_on_bar(self, *, high: float, low: float) -> None:
        """
        Update MFE/MAE in R based on bar high/low.
        """
        if not self.is_open:
            return

        self.bars_in_trade += 1
        risk = self.risk_per_unit()

        if self.side == "LONG":
            # best = high - entry
            mfe = (float(high) - float(self.entry_price)) / risk
            mae = (float(low) - float(self.entry_price)) / risk
        else:
            # best for short = entry - low
            mfe = (float(self.entry_price) - float(low)) / risk
            mae = (float(self.entry_price) - float(high)) / risk

        if mfe > self.mfe_r:
            self.mfe_r = float(mfe)
        if mae < self.mae_r:
            self.mae_r = float(mae)


def save_trade_state(path: str, trade: TradeState) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(asdict(trade), f, ensure_ascii=False, indent=2)


def load_trade_state(path: str) -> TradeState:
    if not os.path.exists(path):
        return TradeState()
    with open(path, "r", encoding="utf-8") as f:
        data: Dict[str, Any] = json.load(f)
    t = TradeState()
    for k, v in data.items():
        if hasattr(t, k):
            setattr(t, k, v)
    return t
