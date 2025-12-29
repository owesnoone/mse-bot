# core/risk.py (FIXED: backward-compatible state loading + ignores unknown keys)
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from accounting.equity_curve import EquityCurve
from core.account_snapshot import AccountSnapshot


@dataclass
class RiskState:
    # Persistent
    manual_pause: bool = False
    consecutive_sl: int = 0
    daily_dd_limit_pct: float = 2.5
    cooldown_until_ts_utc: str = ""  # ISO utc

    # Optional bookkeeping (safe defaults)
    last_loss_ts_utc: str = ""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_iso() -> str:
    return _utc_now().isoformat()


def _parse_iso_utc(s: str) -> Optional[datetime]:
    try:
        if not s:
            return None
        ss = str(s).replace("Z", "+00:00")
        dt = datetime.fromisoformat(ss)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


@dataclass
class RiskDecisionResult:
    ok: bool
    reason_code: str = ""
    reason_raw: str = ""
    qty: float | None = None
    notional: float | None = None
    min_notional: float | None = None
    sl_dist: float | None = None
    risk_pct: float | None = None
    fees_est: float | None = None
    margin_req: float | None = None


class RiskEngine:
    """
    RiskEngine = system safety layer (NOT position sizing).
    Responsibilities:
      - manual pause
      - max consecutive SL
      - daily DD limit (optional bookkeeping)
      - cooldown after loss

    It must be resilient to old state schema changes.
    """

    def __init__(
        self,
        *,
        state_path: str = "logs/risk_state.json",
        max_consecutive_sl: int = 2,
        daily_dd_limit_pct: float = 2.5,
        cooldown_minutes_after_loss: int = 30,
        reset_state: bool = False,
        manual_pause_default: Optional[bool] = None,
        base_risk_pct: float = 1.0,
        dd_risk_map: Optional[list[dict[str, float]]] = None,
        equity_curve: Optional[EquityCurve] = None,
        snapshot: Optional[AccountSnapshot] = None,
    ):
        self.state_path = str(state_path)
        self.max_consecutive_sl = int(max_consecutive_sl)
        self.daily_dd_limit_pct_default = float(daily_dd_limit_pct)
        self.cooldown_minutes_after_loss = int(cooldown_minutes_after_loss)
        self.manual_pause_default = manual_pause_default
        self.base_risk_pct = max(0.0, float(base_risk_pct))
        self.dd_risk_map = self._normalize_dd_map(dd_risk_map or [])
        self.equity_curve = equity_curve
        self.snapshot = snapshot

        self.state: RiskState = self._load()

        if reset_state:
            self.state = RiskState(
                manual_pause=bool(manual_pause_default) if manual_pause_default is not None else False,
                consecutive_sl=0,
                daily_dd_limit_pct=float(self.daily_dd_limit_pct_default),
                cooldown_until_ts_utc="",
                last_loss_ts_utc="",
            )

        # ensure defaults exist even if state loaded from old schema
        if not isinstance(self.state.daily_dd_limit_pct, (int, float)) or float(self.state.daily_dd_limit_pct) <= 0:
            self.state.daily_dd_limit_pct = float(self.daily_dd_limit_pct_default)

        if manual_pause_default is not None:
            self.state.manual_pause = bool(manual_pause_default)

        self._save()

    # ---------------- state I/O ----------------

    def _load(self) -> RiskState:
        if not self.state_path or not os.path.exists(self.state_path):
            return RiskState(daily_dd_limit_pct=float(self.daily_dd_limit_pct_default))

        try:
            with open(self.state_path, "r", encoding="utf-8") as f:
                data: Dict[str, Any] = json.load(f) or {}

            # ---- MIGRATIONS (legacy keys) ----
            # legacy: daily_dd_pct -> daily_dd_limit_pct
            if "daily_dd_pct" in data and "daily_dd_limit_pct" not in data:
                data["daily_dd_limit_pct"] = data.pop("daily_dd_pct")

            # legacy: cooldown_until_ts -> cooldown_until_ts_utc
            if "cooldown_until_ts" in data and "cooldown_until_ts_utc" not in data:
                data["cooldown_until_ts_utc"] = data.pop("cooldown_until_ts")

            # ---- DROP unknown keys (prevents crash on schema drift) ----
            allowed = set(getattr(RiskState, "__dataclass_fields__", {}).keys())
            data = {k: v for k, v in data.items() if k in allowed}

            # defaults
            if "daily_dd_limit_pct" not in data:
                data["daily_dd_limit_pct"] = float(self.daily_dd_limit_pct_default)

            return RiskState(**data)
        except Exception:
            # If file is corrupted or incompatible, reset safely
            return RiskState(daily_dd_limit_pct=float(self.daily_dd_limit_pct_default))

    def _save(self) -> None:
        if not self.state_path:
            return
        os.makedirs(os.path.dirname(self.state_path) or ".", exist_ok=True)
        with open(self.state_path, "w", encoding="utf-8") as f:
            json.dump(self.state.__dict__, f, ensure_ascii=False, indent=2)

    # ---------------- risk compression ----------------

    @staticmethod
    def _normalize_dd_map(dd_map: list[dict[str, float]]) -> list[dict[str, float]]:
        norm: list[dict[str, float]] = []
        for row in dd_map:
            try:
                dd = float(row.get("dd_gte", 0.0))
                rp = float(row.get("risk_pct", 0.0))
                norm.append({"dd_gte": max(0.0, dd), "risk_pct": max(0.0, rp)})
            except Exception:
                continue
        norm = sorted(norm, key=lambda r: r["dd_gte"])
        for i, row in enumerate(norm):
            row["tier"] = i
        return norm

    @staticmethod
    def get_dd(equity: float, peak_equity: float) -> float:
        try:
            eq = float(equity)
            peak = float(peak_equity)
            if peak <= 0:
                return 0.0
            return max(0.0, (peak - eq) / peak)
        except Exception:
            return 0.0

    def get_effective_risk_pct(self, equity: float, peak_equity: float) -> tuple[float, int, float]:
        """
        Returns (effective_risk_pct, risk_tier_index, dd_current)
        dd_risk_map defines risk tiers by dd_gte. Falls back to base_risk_pct.
        """
        dd = self.get_dd(equity, peak_equity)
        rp = self.base_risk_pct if self.base_risk_pct > 0 else 0.0
        tier = -1
        if self.dd_risk_map:
            for row in self.dd_risk_map:
                if dd >= row["dd_gte"]:
                    rp = row["risk_pct"]
                    tier = row.get("tier", tier)
        rp = max(0.0, min(rp, self.base_risk_pct if self.base_risk_pct > 0 else rp))
        return rp, tier, dd

    # ---------------- pause / gating ----------------

    def set_manual_pause(self, paused: bool) -> None:
        self.state.manual_pause = bool(paused)
        self._save()

    def should_pause(self) -> bool:
        # Manual pause always wins
        if bool(self.state.manual_pause):
            return True

        # Hard pause if too many consecutive SL
        if int(self.state.consecutive_sl) >= int(self.max_consecutive_sl):
            return True

        # Cooldown active
        dt = _parse_iso_utc(self.state.cooldown_until_ts_utc)
        if dt is not None and _utc_now() < dt:
            return True

        return False

    def can_trade(self, confidence: int, rr: float, fsm_state: Any) -> RiskDecisionResult:
        # NOTE: do NOT change entry/edge; only safety gating.
        if self.should_pause():
            return RiskDecisionResult(False, reason_code="PAUSED", reason_raw="Risk: paused/cooldown")

        # These checks are placeholders; keep minimal & stable.
        if int(confidence) <= 0:
            return RiskDecisionResult(False, reason_code="CONF_INVALID", reason_raw="Risk: invalid confidence")
        if float(rr) <= 0:
            return RiskDecisionResult(False, reason_code="RR_INVALID", reason_raw="Risk: invalid RR")

        # If FSM provides a paused state string/enum, detect it conservatively
        try:
            if str(getattr(fsm_state, "value", fsm_state)).upper() == "PAUSED":
                return RiskDecisionResult(False, reason_code="FSM_PAUSED", reason_raw="FSM: paused")
        except Exception:
            pass

        return RiskDecisionResult(True, reason_code="OK", reason_raw="")

    # ---------------- outcome hooks (optional) ----------------

    def register_outcome(self, r_multiple: float, exit_type: str = "") -> None:
        """
        Optional hook. Call it only when you decide to sync outcomes->risk.
        r_multiple < 0 counts as loss. "SL" is treated as SL.
        """
        r = float(r_multiple)
        et = (exit_type or "").strip().upper()

        is_loss = r < 0
        is_sl = (et == "SL")

        if is_sl or is_loss:
            self.state.consecutive_sl = int(self.state.consecutive_sl) + (1 if is_sl else 0)
            self.state.last_loss_ts_utc = _utc_iso()

            if self.cooldown_minutes_after_loss > 0:
                cooldown_until = _utc_now().timestamp() + (self.cooldown_minutes_after_loss * 60)
                self.state.cooldown_until_ts_utc = datetime.fromtimestamp(cooldown_until, tz=timezone.utc).isoformat()
        else:
            # win resets SL streak
            self.state.consecutive_sl = 0

        self._save()

    def get_current_equity_usd(self, account_id: str) -> float:
        """
        Get current equity in USD for risk calculations.
        Uses EquityCurve if available, falls back to snapshot, then 0.0.
        """
        if self.equity_curve:
            return self.equity_curve.get_current_equity(account_id)
        if self.snapshot and self.snapshot.account_id == account_id:
            return self.snapshot.equity
        return 0.0
