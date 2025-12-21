# core/outcomes.py
from __future__ import annotations

import csv
import os
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from typing import Optional, Any, Callable, Dict, Tuple

import pandas as pd

from data.feed import fetch_ohlcv_df
from core.trade_state import load_trade_state, save_trade_state, TradeState
from core.risk import RiskEngine


@dataclass
class OutcomeConfig:
    enabled: bool = True
    poll_seconds: int = 60

    lookahead_bars_ltf: int = 600
    check_every_bars: int = 3

    expire_after_hours: int = 48
    max_fetch_bars: int = 3000

    # Keep CSV small
    write_active_snapshots: bool = False
    snapshot_every_bars: int = 24

    # Auto-close behavior:
    # - PAPER/SHADOW: True is safe (state-only)
    # - LIVE: usually False (you’ll close via exchange integration later)
    auto_close_on_hit_paper: bool = True
    auto_close_on_hit_live: bool = False

    # Output
    outcome_log_path: str = "logs/outcome_log.csv"
    trade_state_path: str = "logs/trade_state.json"


def _ensure_parent_dir(path: str) -> None:
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso_utc(s: str) -> Optional[datetime]:
    try:
        if not s:
            return None
        ss = s.replace("Z", "+00:00")
        dt = datetime.fromisoformat(ss)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _first_hit(side: str, high: float, low: float, sl: float, tp1: float, tp2: float) -> Optional[Tuple[str, float]]:
    # Priority: SL first, then TP2, then TP1 (bar-level)
    if side == "LONG":
        if sl and low <= sl:
            return ("SL", sl)
        if tp2 and high >= tp2:
            return ("TP2", tp2)
        if tp1 and high >= tp1:
            return ("TP1", tp1)
        return None
    if side == "SHORT":
        if sl and high >= sl:
            return ("SL", sl)
        if tp2 and low <= tp2:
            return ("TP2", tp2)
        if tp1 and low <= tp1:
            return ("TP1", tp1)
        return None
    return None


def _r_multiple(side: str, entry: float, sl: float, exit_price: float) -> float:
    denom = abs(float(entry) - float(sl))
    if denom <= 0:
        return 0.0
    if side == "LONG":
        return (float(exit_price) - float(entry)) / denom
    if side == "SHORT":
        return (float(entry) - float(exit_price)) / denom
    return 0.0


class OutcomeTracker:
    """
    Tracks outcomes for the currently open TradeState.
    Writes final outcome once per decision_id, and optionally auto-closes TradeState in PAPER.
    Calls RiskEngine.register_trade_result(r_multiple) on finalization -> enables self-audit auto-pause.
    """

    def __init__(
        self,
        *,
        cfg: OutcomeConfig,
        exchange: Any,
        ltf: str,
        risk: RiskEngine,
        execution_mode: str,
        send: Optional[Callable[[str], None]] = None,
    ):
        self.cfg = cfg
        self.ex = exchange
        self.ltf = ltf
        self.risk = risk
        self.execution_mode = (execution_mode or "OBSERVE").upper().strip()
        self.send = send or (lambda _t: None)

        self._bar_counter = 0
        self._finalized_cache: Dict[str, str] = {}  # decision_id -> status

        self._init_csv()

    def _init_csv(self) -> None:
        _ensure_parent_dir(self.cfg.outcome_log_path)
        if os.path.exists(self.cfg.outcome_log_path):
            return
        with open(self.cfg.outcome_log_path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow([
                "ts_utc",
                "symbol",
                "decision_id",
                "status",
                "side",
                "entry",
                "sl",
                "tp1",
                "tp2",
                "exit_price",
                "r_multiple",
                "bars_elapsed",
                "reason",
            ])

    def _is_finalized(self, decision_id: str) -> bool:
        if not decision_id:
            return True
        if decision_id in self._finalized_cache:
            return True
        # Light scan: avoid heavy file scans frequently
        # Cache is enough for process lifetime; restart-safe is handled by decision_id dedupe in logs elsewhere.
        return False

    def _mark_finalized(self, decision_id: str, status: str) -> None:
        if decision_id:
            self._finalized_cache[decision_id] = status

    def _append_row(self, row: list) -> None:
        with open(self.cfg.outcome_log_path, "a", newline="", encoding="utf-8") as f:
            csv.writer(f).writerow(row)

    def run_once(self) -> None:
        if not self.cfg.enabled:
            return

        self._bar_counter += 1

        st = load_trade_state(self.cfg.trade_state_path)
        if not st.has_open():
            return

        # Throttle checks
        if self.cfg.check_every_bars > 1 and (self._bar_counter % int(self.cfg.check_every_bars) != 0):
            # Optional active snapshots
            if self.cfg.write_active_snapshots and (self._bar_counter % int(self.cfg.snapshot_every_bars) == 0):
                self._append_active_snapshot(st)
            return

        if self._is_finalized(st.decision_id):
            return

        opened = _parse_iso_utc(st.opened_at_utc) or _utc_now()
        age = _utc_now() - opened
        expired = age >= timedelta(hours=int(self.cfg.expire_after_hours))

        # Fetch recent LTF bars (bounded)
        df = fetch_ohlcv_df(self.ex, st.symbol, self.ltf, limit=int(self.cfg.max_fetch_bars))
        if df is None or len(df) < 5:
            return

        # Only consider bars after open time
        df2 = df.loc[df.index >= opened]
        if df2 is None or len(df2) == 0:
            return

        # Bound lookahead
        df2 = df2.tail(int(self.cfg.lookahead_bars_ltf))

        # Check last bar hit (simple, low compute)
        high = float(df2["high"].iloc[-1])
        low = float(df2["low"].iloc[-1])

        sl = float(st.sl or 0.0)
        tp1 = float(st.tp1 or 0.0)
        tp2 = float(st.tp2 or 0.0)

        hit = _first_hit(st.side, high, low, sl, tp1, tp2)
        status = None
        exit_price = None
        reason = ""

        if hit:
            status, exit_price = hit
            reason = status
        elif expired:
            status, exit_price = ("EXPIRED", float(df2["close"].iloc[-1]))
            reason = "TIME"

        if status is None:
            if self.cfg.write_active_snapshots and (self._bar_counter % int(self.cfg.snapshot_every_bars) == 0):
                self._append_active_snapshot(st)
            return

        # Finalize
        r = _r_multiple(st.side, st.entry_price, st.sl, float(exit_price))
        bars_elapsed = int(len(df2))

        self._append_row([
            _utc_now().isoformat(),
            st.symbol,
            st.decision_id,
            status,
            st.side,
            f"{float(st.entry_price):.8f}",
            f"{float(st.sl):.8f}",
            f"{float(st.tp1):.8f}",
            f"{float(st.tp2):.8f}",
            f"{float(exit_price):.8f}",
            f"{float(r):.4f}",
            bars_elapsed,
            reason,
        ])

        # Feed Risk self-audit
        self.risk.register_trade_result(float(r))

        self._mark_finalized(st.decision_id, status)

        # Auto-close (state-only) depending on mode
        auto_close = False
        if self.execution_mode in ("PAPER", "SHADOW"):
            auto_close = bool(self.cfg.auto_close_on_hit_paper)
        elif self.execution_mode == "LIVE":
            auto_close = bool(self.cfg.auto_close_on_hit_live)

        if auto_close:
            st.close()
            st.reset()
            save_trade_state(self.cfg.trade_state_path, st)

        # Notify
        self.send(
            f"{st.symbol}\nOUTCOME: {status}\n"
            f"r={r:.2f} entry={float(st.entry_price):.6f} exit={float(exit_price):.6f}\n"
            f"reason={reason}\n"
            f"auto_close={auto_close}"
        )

    def _append_active_snapshot(self, st: TradeState) -> None:
        # Optional small heartbeat; not a final record
        self._append_row([
            _utc_now().isoformat(),
            st.symbol,
            st.decision_id,
            "ACTIVE",
            st.side,
            f"{float(st.entry_price):.8f}",
            f"{float(st.sl):.8f}",
            f"{float(st.tp1):.8f}",
            f"{float(st.tp2):.8f}",
            "",
            "",
            "",
            "snapshot",
        ])
