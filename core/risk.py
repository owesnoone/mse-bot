from __future__ import annotations

import json
import os
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from typing import Optional, List

from core.fsm import ProjectState


@dataclass
class RiskState:
    consecutive_sl: int = 0
    daily_dd_pct: float = 0.0
    trades_today: int = 0
    last_day_utc: str = ""
    paused: bool = False
    paused_reason: str = ""
    cooldown_until_utc: str = ""

    # self-audit
    rolling_r: List[float] = None  # persisted
    rolling_window: int = 30
    min_expectancy_r: float = -0.10  # pause if avg R < this and window is full

    def __post_init__(self):
        if self.rolling_r is None:
            self.rolling_r = []


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_iso() -> str:
    return _utc_now().isoformat()


def _ensure_parent_dir(path: str) -> None:
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)


def _parse_iso(s: str) -> Optional[datetime]:
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


class RiskEngine:
    def __init__(
        self,
        *,
        state_path: str = "logs/risk_state.json",
        max_one_trade: bool = True,
        max_consecutive_sl: int = 2,
        daily_dd_limit_pct: float = 2.5,
        cooldown_minutes_after_loss: int = 30,
        max_risk_per_trade_pct: float = 0.5,
        max_trades_per_day: int = 3,
        # self-audit
        rolling_window: int = 30,
        min_expectancy_r: float = -0.10,
    ):
        self.state_path = state_path
        self.max_one_trade = max_one_trade
        self.max_consecutive_sl = int(max_consecutive_sl)
        self.daily_dd_limit_pct = float(daily_dd_limit_pct)
        self.cooldown_minutes_after_loss = int(cooldown_minutes_after_loss)
        self.max_risk_per_trade_pct = float(max_risk_per_trade_pct)
        self.max_trades_per_day = int(max_trades_per_day)

        self.default_rolling_window = int(rolling_window)
        self.default_min_expectancy_r = float(min_expectancy_r)

        self.state = self._load()

    def _load(self) -> RiskState:
        if not self.state_path or not os.path.exists(self.state_path):
            return RiskState(
                last_day_utc=str(_utc_now().date()),
                rolling_window=self.default_rolling_window,
                min_expectancy_r=self.default_min_expectancy_r,
            )
        try:
            with open(self.state_path, "r", encoding="utf-8") as f:
                data = json.load(f) or {}
            rs = RiskState()
            rs.consecutive_sl = int(data.get("consecutive_sl", 0) or 0)
            rs.daily_dd_pct = float(data.get("daily_dd_pct", 0.0) or 0.0)
            rs.trades_today = int(data.get("trades_today", 0) or 0)
            rs.last_day_utc = str(data.get("last_day_utc", "")) or str(_utc_now().date())
            rs.paused = bool(data.get("paused", False))
            rs.paused_reason = str(data.get("paused_reason", ""))

            rs.cooldown_until_utc = str(data.get("cooldown_until_utc", ""))

            rr = data.get("rolling_r", [])
            if isinstance(rr, list):
                rs.rolling_r = [float(x) for x in rr if x is not None]
            else:
                rs.rolling_r = []

            rs.rolling_window = int(data.get("rolling_window", self.default_rolling_window) or self.default_rolling_window)
            rs.min_expectancy_r = float(data.get("min_expectancy_r", self.default_min_expectancy_r) or self.default_min_expectancy_r)
            return rs
        except Exception:
            return RiskState(
                last_day_utc=str(_utc_now().date()),
                rolling_window=self.default_rolling_window,
                min_expectancy_r=self.default_min_expectancy_r,
            )

    def save(self) -> None:
        if not self.state_path:
            return
        _ensure_parent_dir(self.state_path)
        with open(self.state_path, "w", encoding="utf-8") as f:
            json.dump(asdict(self.state), f, ensure_ascii=False, indent=2)

    def _roll_day_if_needed(self) -> None:
        today = str(_utc_now().date())
        if self.state.last_day_utc != today:
            self.state.last_day_utc = today
            self.state.daily_dd_pct = 0.0
            self.state.consecutive_sl = 0
            self.state.trades_today = 0
            self.state.paused = False
            self.state.paused_reason = ""
            self.state.cooldown_until_utc = ""

    def _in_cooldown(self) -> bool:
        dt = _parse_iso(self.state.cooldown_until_utc)
        if not dt:
            return False
        return _utc_now() < dt

    def should_pause(self) -> bool:
        self._roll_day_if_needed()
        if self.state.paused:
            return True
        if self.state.daily_dd_pct >= self.daily_dd_limit_pct:
            return True
        if self.state.consecutive_sl >= self.max_consecutive_sl:
            return True
        return False

    def can_trade(self, conf: int, rr: float, fsm_state: ProjectState) -> tuple[bool, str]:
        self._roll_day_if_needed()

        if fsm_state == ProjectState.PAUSED:
            return False, "Risk: PAUSED (FSM)"

        if self.should_pause():
            return False, f"Risk: paused ({self.state.paused_reason or 'limits'})"

        if self._in_cooldown():
            return False, "Risk: cooldown"

        if self.max_trades_per_day > 0 and self.state.trades_today >= self.max_trades_per_day:
            return False, f"Risk: max trades/day reached ({self.max_trades_per_day})"

        if int(conf) < 55:
            return False, "Risk: low confidence"

        if rr is not None and float(rr) != 0.0 and float(rr) < 1.2:
            return False, "Risk: RR too low"

        return True, ""

    def on_trade_opened(self) -> None:
        self._roll_day_if_needed()
        self.state.trades_today += 1
        self.save()

    def calc_position_size(self, balance: float, risk_pct: float, entry: float, sl: float) -> tuple[float, float]:
        """
        Returns (position_size_units, risk_amount).
        Units = amount of base asset (approx).
        """
        b = float(balance)
        rp = min(float(risk_pct), float(self.max_risk_per_trade_pct))
        risk_amount = b * (rp / 100.0)

        e = float(entry)
        s = float(sl)
        dist = abs(e - s)
        if dist <= 0:
            return 0.0, 0.0

        size = risk_amount / dist
        if size < 0:
            size = 0.0
        return float(size), float(risk_amount)

    # -----------------------------
    # Self-audit + result tracking
    # -----------------------------
    def _self_audit_update(self) -> None:
        w = max(5, int(self.state.rolling_window))
        if len(self.state.rolling_r) < w:
            return
        avg_r = sum(self.state.rolling_r[-w:]) / float(w)
        if avg_r < float(self.state.min_expectancy_r):
            self.state.paused = True
            self.state.paused_reason = f"SELF_AUDIT: expectancy decay avgR={avg_r:.3f} (<{self.state.min_expectancy_r:.3f})"

    def register_trade_result(self, r_multiple: float) -> None:
        self._roll_day_if_needed()

        r = float(r_multiple)

        # classic limits
        if r < 0:
            self.state.consecutive_sl += 1
            self.state.daily_dd_pct += abs(r) * self.max_risk_per_trade_pct
            until = _utc_now().timestamp() + self.cooldown_minutes_after_loss * 60
            self.state.cooldown_until_utc = datetime.fromtimestamp(until, tz=timezone.utc).isoformat()
        else:
            self.state.consecutive_sl = 0

        if self.state.daily_dd_pct >= self.daily_dd_limit_pct:
            self.state.paused = True
            self.state.paused_reason = "LIMIT: daily DD"
        if self.state.consecutive_sl >= self.max_consecutive_sl:
            self.state.paused = True
            self.state.paused_reason = "LIMIT: consecutive SL"

        # self-audit rolling expectancy
        self.state.rolling_r.append(r)
        # keep bounded history
        if len(self.state.rolling_r) > max(200, int(self.state.rolling_window) * 5):
            self.state.rolling_r = self.state.rolling_r[-max(200, int(self.state.rolling_window) * 5):]
        self._self_audit_update()

        self.save()

    def set_manual_pause(self, on: bool, reason: str = "") -> None:
        self._roll_day_if_needed()
        self.state.paused = bool(on)
        self.state.paused_reason = str(reason or ("MANUAL" if on else ""))
        if on:
            self.state.cooldown_until_utc = ""
        self.save()
