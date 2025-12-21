from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Literal, Any, Dict

import pandas as pd

from core.trade_state import TradeState, save_trade_state
from core.exposure import ExposureController


Mode = Literal["OBSERVE", "SHADOW", "PAPER", "LIVE"]


@dataclass
class ExecAdapterConfig:
    mode: Mode = "OBSERVE"
    live_armed: bool = False
    slippage_bps: float = 0.0
    commission_bps: float = 0.0
    trade_state_path: str = "trade_state.json"


class ExecutionAdapter:
    def __init__(self, *, cfg: ExecAdapterConfig, trade: TradeState, exposure: ExposureController):
        self.cfg = cfg
        self.trade = trade
        self.exposure = exposure

    def open_trade_state_only(
        self,
        *,
        decision_id: str,
        symbol: str,
        side: str,
        entry_fill: float,
        sl_price: float,
        tp1: float = 0.0,
        tp2: float = 0.0,
    ) -> None:
        self.trade.open(
            decision_id=decision_id,
            symbol=symbol,
            side=side,
            entry_price=float(entry_fill),
            sl=float(sl_price),
            tp1=float(tp1 or 0.0),
            tp2=float(tp2 or 0.0),
        )
        save_trade_state(self.cfg.trade_state_path, self.trade)

    def close_trade_state_only(self) -> None:
        self.trade.close()
        save_trade_state(self.cfg.trade_state_path, self.trade)

    def apply(
        self,
        *,
        symbol: str,
        ltf: str,
        ltf_df: pd.DataFrame,
        exec_plan: Any,
        side: Optional[str],
        catastrophic_sl: Optional[float],
        tp1: Optional[float],
        tp2: Optional[float],
        send,
    ) -> None:
        mode = self.cfg.mode

        action = str(getattr(exec_plan, "action", "DO_NOTHING"))
        meta: Dict[str, Any] = getattr(exec_plan, "meta", {}) or {}

        if action == "OPEN":
            if mode == "OBSERVE":
                return

            if mode == "LIVE" and not self.cfg.live_armed:
                send(f"{symbol}\nEXEC: LIVE blocked (not ARMED)")
                return

            did = str(meta.get("decision_id") or getattr(self.trade, "decision_id", "") or "")
            if not did:
                did = "NA"

            entry = float(ltf_df["close"].iloc[-1])
            entry_fill = entry * (1.0 + (self.cfg.slippage_bps / 10000.0)) if (side == "LONG") else entry * (1.0 - (self.cfg.slippage_bps / 10000.0))

            sl_price = float(catastrophic_sl or 0.0)
            if not sl_price:
                send(f"{symbol}\nEXEC: OPEN blocked (missing SL)")
                return

            if mode == "SHADOW":
                send(f"{symbol}\nEXEC: WOULD OPEN {side}\nmode=SHADOW\ndecision_id={did}")
                return

            if mode in ("PAPER", "LIVE"):
                self.open_trade_state_only(
                    decision_id=did,
                    symbol=symbol,
                    side=str(side),
                    entry_fill=entry_fill,
                    sl_price=sl_price,
                    tp1=float(tp1 or 0.0),
                    tp2=float(tp2 or 0.0),
                )
                send(f"{symbol}\nEXEC: {mode} OPEN {side}\nentry={entry_fill:.6f} sl={sl_price:.6f}\ndecision_id={did}")
                return

        if action == "CLOSE":
            if not self.trade.has_open():
                return

            close_type = str(meta.get("close_type", "CLOSE_UNKNOWN"))
            reason = str(meta.get("reason", ""))

            if mode == "SHADOW":
                send(f"{symbol}\nEXEC: WOULD CLOSE\n{close_type}\n{reason}\nmode=SHADOW\ndecision_id={self.trade.decision_id}")
                return

            if mode == "LIVE" and not self.cfg.live_armed:
                send(f"{symbol}\nEXEC: LIVE CLOSE blocked (not ARMED)")
                return

            if mode in ("PAPER", "LIVE"):
                self.close_trade_state_only()
                send(f"{symbol}\nEXEC: {mode} CLOSE\n{close_type}\n{reason}\ndecision_id={self.trade.decision_id}")
                return

        # HOLD/DO_NOTHING
        return
