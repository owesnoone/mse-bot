from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from enum import Enum


class TradeLifecycle(str, Enum):
    NONE = "NONE"
    PLANNED = "PLANNED"
    OPEN = "OPEN"
    EXITING = "EXITING"
    CLOSED = "CLOSED"


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class TradeState:
    """Single-trade state persisted to JSON.

    This supports the app's lifecycle flow:
      NONE -> PLANNED -> OPEN -> (EXITING) -> CLOSED -> reset() -> NONE

    Additional fields (tp/mfe/mae/runner bookkeeping) are safe extras for
    paper/replay/outcome analytics.
    """

    # Lifecycle
    state: TradeLifecycle = TradeLifecycle.NONE

    # Identity
    decision_id: str = ""
    symbol: str = ""
    side: str = ""  # LONG/SHORT

    # Plan / risk
    entry_price: float = 0.0
    sl: float = 0.0
    tp1: float = 0.0
    tp2: float = 0.0

    # Timestamps
    plan_created_at_utc: str = ""
    opened_at_utc: str = ""
    closed_at_utc: str = ""

    # Runner-style stats (optional)
    mfe_r: float = 0.0
    mae_r: float = 0.0
    tp1_hit: bool = False
    tp2_hit: bool = False

    # Idempotency tracking
    last_executed_decision_id: str = ""
    sent_orders: dict = None
    close_parts: dict = None
    open_action_id: str = ""
    close_action_id: str = ""

    def has_planned(self) -> bool:
        return self.state == TradeLifecycle.PLANNED and bool(self.decision_id)

    def has_open(self) -> bool:
        return self.state == TradeLifecycle.OPEN and bool(self.decision_id)

    def plan(
        self,
        *,
        decision_id: str,
        symbol: str,
        side: str,
        entry_price: float,
        sl: float,
        tp1: float = 0.0,
        tp2: float = 0.0,
    ) -> None:
        self.state = TradeLifecycle.PLANNED
        self.decision_id = str(decision_id)
        self.symbol = str(symbol)
        self.side = str(side).upper()
        self.entry_price = float(entry_price)
        self.sl = float(sl)
        self.tp1 = float(tp1)
        self.tp2 = float(tp2)
        self.plan_created_at_utc = _utc_iso()
        self.opened_at_utc = ""
        self.closed_at_utc = ""
        self.mfe_r = 0.0
        self.mae_r = 0.0
        self.tp1_hit = False
        self.tp2_hit = False

    def open(self) -> None:
        if not self.decision_id:
            return
        self.state = TradeLifecycle.OPEN
        if not self.opened_at_utc:
            self.opened_at_utc = _utc_iso()

    def exiting(self) -> None:
        if self.has_open():
            self.state = TradeLifecycle.EXITING

    def close(self) -> None:
        if self.decision_id:
            self.state = TradeLifecycle.CLOSED
            self.closed_at_utc = _utc_iso()

    def manual_close(self) -> None:
        """Force-close trade lifecycle (used by UI/manual actions)."""
        if self.decision_id:
            self.state = TradeLifecycle.CLOSED
            self.closed_at_utc = _utc_iso()
        else:
            self.reset()

    def reset(self) -> None:
        self.state = TradeLifecycle.NONE
        self.decision_id = ""
        self.symbol = ""
        self.side = ""
        self.entry_price = 0.0
        self.sl = 0.0
        self.tp1 = 0.0
        self.tp2 = 0.0
        self.plan_created_at_utc = ""
        self.opened_at_utc = ""
        self.closed_at_utc = ""
        self.mfe_r = 0.0
        self.mae_r = 0.0
        self.tp1_hit = False
        self.tp2_hit = False
        self.last_executed_decision_id = ""
        self.sent_orders = {}
        self.close_parts = {}
        self.open_action_id = ""
        self.close_action_id = ""

    # Order dedupe helpers
    def has_order(self, order_key: str) -> bool:
        return bool(self.sent_orders and order_key in self.sent_orders)

    def register_order(self, order_key: str, order_id: str, intent: str, status: str):
        if self.sent_orders is None:
            self.sent_orders = {}
        self.sent_orders[order_key] = {
            "order_id": order_id,
            "intent": intent,
            "status": status,
            "ts": datetime.now(timezone.utc).timestamp(),
        }
        if intent.upper().startswith("OPEN"):
            self.open_action_id = order_id

    def mark_order_terminal(self, order_key: str, status: str):
        if self.sent_orders and order_key in self.sent_orders:
            self.sent_orders[order_key]["status"] = status

    def next_close_part_suffix(self, decision_id: str) -> str:
        if self.close_parts is None:
            self.close_parts = {}
        cur = int(self.close_parts.get(decision_id, 0))
        cur += 1
        self.close_parts[decision_id] = cur
        return f"part{cur}"


def save_trade_state(path: str, ts: TradeState) -> None:
    if not path:
        return
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    try:
        with open(path, "w", encoding="utf-8") as f:
            data = asdict(ts)
            data["state"] = ts.state.value
            if data.get("sent_orders") is None:
                data["sent_orders"] = {}
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def load_trade_state(path: str) -> TradeState:
    if not path or not os.path.exists(path):
        return TradeState()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f) or {}
        ts = TradeState()
        # Backward/forward compatible loading
        state_s = str(data.get("state", TradeLifecycle.NONE.value))
        try:
            ts.state = TradeLifecycle(state_s)
        except Exception:
            ts.state = TradeLifecycle.NONE
        for k, v in data.items():
            if hasattr(ts, k):
                setattr(ts, k, v)
        if ts.sent_orders is None:
            ts.sent_orders = {}
        if ts.close_parts is None:
            ts.close_parts = {}
        return ts
    except Exception:
        return TradeState()
