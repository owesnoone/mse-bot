# core/exposure.py
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional


@dataclass
class ExposureState:
    market_exposure: str = "NEUTRAL"  # LONG/SHORT/NEUTRAL
    open_symbol: str = ""


class ExposureController:
    """
    Minimal correlation/exposure control:
      - only 1 open/active in correlated group
      - if BTC open -> ETH blocked (same group)
    """

    def __init__(self, correlated_groups: Optional[List[List[str]]] = None):
        self.groups = correlated_groups or [["BTC/USDT", "ETH/USDT"]]
        self.state = ExposureState()

    def _group_of(self, symbol: str) -> Optional[List[str]]:
        for g in self.groups:
            if symbol in g:
                return g
        return None

    def can_open(self, symbol: str) -> tuple[bool, str]:
        if not self.state.open_symbol:
            return True, ""
        g = self._group_of(symbol)
        if g and self.state.open_symbol in g:
            return False, f"Exposure: correlated asset blocked (open={self.state.open_symbol})"
        if symbol == self.state.open_symbol:
            return False, "Exposure: same symbol already open"
        return False, "Exposure: only 1 open trade allowed"

    def set_open(self, symbol: str, side: str) -> None:
        self.state.open_symbol = symbol
        self.state.market_exposure = side.upper() if side else "NEUTRAL"

    def clear(self) -> None:
        self.state.open_symbol = ""
        self.state.market_exposure = "NEUTRAL"
