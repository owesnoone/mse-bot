# core/edge_decay.py
from __future__ import annotations

import json
import os
import tempfile
from collections import Counter, deque
from typing import Any, Dict, Tuple


class EdgeDecay:
    """
    Full edge decay governance (executed-only).
    - Rolling expectancy windows (50/100)
    - Baseline capture when healthy
    - Triggers A/B (expectancy + distribution shift), C stubbed (disabled_no_regime)
    - Governance: if C disabled -> require A and B; else need >=2/3
    - Auto L1 cut: symbol+side
    """

    def __init__(
        self,
        state_path: str = "logs/edge_decay_state.json",
        threshold_e50: float = 0.20,
        threshold_e100: float = 0.15,
        min_len_50: int = 50,
        min_len_100: int = 100,
        baseline_threshold_e100: float = 0.25,
    ):
        self.state_path = str(state_path)
        self.threshold_e50 = float(threshold_e50)
        self.threshold_e100 = float(threshold_e100)
        self.min_len_50 = int(min_len_50)
        self.min_len_100 = int(min_len_100)
        self.baseline_threshold_e100 = float(baseline_threshold_e100)

        self.window_50: deque[float] = deque(maxlen=self.min_len_50)
        self.window_100: deque[float] = deque(maxlen=self.min_len_100)
        self.window_win_100: deque[float] = deque(maxlen=self.min_len_100)
        self.window_loss_100: deque[float] = deque(maxlen=self.min_len_100)

        self.baseline: dict[str, Any] = {}
        self.cuts: dict[str, set[str]] = {}
        self.load()

        # Run-scoped diagnostics (not persisted)
        self.n_close_exec_total: int = 0
        self.excluded_reasons_counts: Counter[str] = Counter()

    # ---------- Persistence ----------
    def load(self) -> None:
        if not self.state_path or not os.path.exists(self.state_path):
            self.baseline = {}
            self.cuts = {}
            return
        try:
            with open(self.state_path, "r", encoding="utf-8") as f:
                data = json.load(f) or {}
            self.baseline = data.get("baseline", {}) or {}
            self.cuts = {}
            for sym, sides in (data.get("cuts", {}) or {}).items():
                self.cuts[sym] = {str(s).upper() for s in sides}
        except Exception:
            self.baseline = {}
            self.cuts = {}

    def _save_atomic(self) -> None:
        if not self.state_path:
            return
        os.makedirs(os.path.dirname(self.state_path) or ".", exist_ok=True)
        payload = {
            "baseline": self.baseline,
            "cuts": {sym: sorted(list(sides)) for sym, sides in self.cuts.items()},
        }
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile("w", delete=False, encoding="utf-8") as tmp:
                json.dump(payload, tmp, ensure_ascii=False, indent=2)
                tmp_path = tmp.name
            os.replace(tmp_path, self.state_path)
        except Exception:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except Exception:
                    pass

    # ---------- Helpers ----------
    @staticmethod
    def _safe_float(v: Any) -> float | None:
        try:
            if v is None:
                return None
            if isinstance(v, (int, float)):
                return float(v)
            s = str(v).strip()
            if s == "":
                return None
            return float(s)
        except Exception:
            return None

    @staticmethod
    def _mean(vals: deque[float]) -> float | None:
        if not vals:
            return None
        try:
            return sum(vals) / len(vals)
        except Exception:
            return None

    def _append(self, rm: float) -> None:
        self.window_50.append(rm)
        self.window_100.append(rm)
        if rm > 0:
            self.window_win_100.append(rm)
        elif rm < 0:
            self.window_loss_100.append(abs(rm))

    def _apply_cut(self, symbol: str, side: str) -> bool:
        sym = str(symbol or "").upper()
        sd = str(side or "").upper()
        if not sym or not sd:
            return False
        if sym not in self.cuts:
            self.cuts[sym] = set()
        before = set(self.cuts[sym])
        self.cuts[sym].add(sd)
        changed = before != self.cuts[sym]
        if changed:
            self._save_atomic()
        return changed

    # ---------- Public API ----------
    def is_blocked(self, symbol: str, side: str, market_state: str | None = None) -> tuple[bool, str]:
        sym = str(symbol or "").upper()
        sd = str(side or "").upper()
        if not sym or not sd:
            return False, ""
        blocked = sd in self.cuts.get(sym, set())
        return blocked, ("EDGE_DECAY_L1" if blocked else "")

    def evaluate(self, symbol: str, side: str, market_state: str | None = None) -> dict[str, Any]:
        E50 = self._mean(self.window_50) if len(self.window_50) >= 1 else None
        E100 = self._mean(self.window_100) if len(self.window_100) >= 1 else None
        avg_win_100 = self._mean(self.window_win_100) if len(self.window_win_100) > 0 else 0.0
        avg_loss_100 = self._mean(self.window_loss_100) if len(self.window_loss_100) > 0 else 0.0

        # Baseline set rule
        baseline_set = False
        if (
            len(self.window_100) >= self.min_len_100
            and E100 is not None
            and E100 >= self.baseline_threshold_e100
            and not self.baseline
        ):
            self.baseline = {
                "baseline_E100": E100,
                "baseline_AvgWin100": avg_win_100,
                "baseline_AvgLoss100": avg_loss_100,
            }
            self._save_atomic()
            baseline_set = True

        # Trigger A
        trigger_a = False
        if len(self.window_50) >= self.min_len_50 and E50 is not None and E50 < self.threshold_e50:
            trigger_a = True
        if len(self.window_100) >= self.min_len_100 and E100 is not None and E100 < self.threshold_e100:
            trigger_a = True

        # Trigger B (distribution shift vs baseline)
        trigger_b = False
        baseline_available = bool(self.baseline)
        if baseline_available and len(self.window_100) >= self.min_len_100:
            base_win = float(self.baseline.get("baseline_AvgWin100", 0.0) or 0.0)
            base_loss = float(self.baseline.get("baseline_AvgLoss100", 0.0) or 0.0)
            if base_win > 0 and avg_win_100 < base_win * 0.70:
                trigger_b = True
            if base_loss > 0 and avg_loss_100 > base_loss * 1.30:
                trigger_b = True

        # Trigger C (stub)
        trigger_c = False
        trigger_c_reason = "disabled_no_regime"

        triggers_hit = []
        if trigger_a:
            triggers_hit.append("A")
        if trigger_b:
            triggers_hit.append("B")
        if trigger_c:
            triggers_hit.append("C")

        governance_ok = False
        if trigger_c_reason == "disabled_no_regime":
            governance_ok = trigger_a and trigger_b
        else:
            governance_ok = (len([t for t in (trigger_a, trigger_b, trigger_c) if t]) >= 2)

        cut_applied = False
        if governance_ok:
            cut_applied = self._apply_cut(symbol, side)

        snapshot = {
            "E50": E50,
            "E100": E100,
            "AvgWin100": avg_win_100,
            "AvgLoss100": avg_loss_100,
            "len50": len(self.window_50),
            "len100": len(self.window_100),
            "trigger_A": trigger_a,
            "trigger_B": trigger_b,
            "trigger_C": trigger_c,
            "trigger_C_reason": trigger_c_reason,
            "triggers_hit": triggers_hit,
            "governance_triggered": governance_ok,
            "baseline_set": baseline_set,
            "baseline": self.baseline,
            "cut_applied": cut_applied,
            "cuts_active": {sym: sorted(list(sides)) for sym, sides in self.cuts.items()},
            "cuts_active_count": len(self.cuts),
            "threshold_e50": self.threshold_e50,
            "threshold_e100": self.threshold_e100,
            "baseline_threshold_e100": self.baseline_threshold_e100,
            "baseline_e100_value": self.baseline.get("E100"),
            "min_len_50": self.min_len_50,
            "min_len_100": self.min_len_100,
        }
        return snapshot

    def update_on_close(self, symbol: str, side: str, r_multiple: Any, ts_utc: str, market_state: str | None = None) -> Dict[str, Any]:
        rm = self._safe_float(r_multiple)
        if rm is None:
            self.excluded_reasons_counts["missing_R"] += 1
            return {
                "E50": None,
                "E100": None,
                "trigger_A": False,
                "trigger_B": False,
                "trigger_C": False,
                "triggers_hit": [],
                "baseline_set": False,
                "governance_triggered": False,
                "cut_applied": False,
                "cuts_active": {sym: sorted(list(sides)) for sym, sides in self.cuts.items()},
                "cuts_active_count": len(self.cuts),
                "baseline_threshold_e100": self.baseline_threshold_e100,
                "baseline_e100_value": self.baseline.get("E100"),
                "len50": len(self.window_50),
                "len100": len(self.window_100),
                "n_close_exec_total": self.n_close_exec_total,
                "n_trades_used_e50": len(self.window_50),
                "n_trades_used_e100": len(self.window_100),
                "excluded_reasons_counts": dict(self.excluded_reasons_counts),
                "baseline_blocked_reason": "MISSING_R",
            }

        self.n_close_exec_total += 1
        self._append(rm)
        snap = self.evaluate(symbol, side, market_state=market_state)

        # Add diagnostics to snapshot
        snap["n_close_exec_total"] = self.n_close_exec_total
        snap["n_trades_used_e50"] = len(self.window_50)
        snap["n_trades_used_e100"] = len(self.window_100)
        snap["excluded_reasons_counts"] = dict(self.excluded_reasons_counts)
        snap["baseline_threshold_e100"] = self.baseline_threshold_e100
        snap["baseline_e100_value"] = self.baseline.get("E100")

        # Baseline blocked reason
        baseline_blocked_reason = ""
        if snap.get("baseline_set"):
            baseline_blocked_reason = ""
        else:
            if len(self.window_100) < self.min_len_100:
                baseline_blocked_reason = "INSUFFICIENT_E100_TRADES"
            elif snap.get("E100") is None:
                baseline_blocked_reason = "NO_E100"
            elif self.baseline:
                baseline_blocked_reason = "BASELINE_ALREADY_SET"
            elif snap.get("E100", 0) < self.baseline_threshold_e100:
                baseline_blocked_reason = "E100_BELOW_BASELINE_THRESHOLD"
        snap["baseline_blocked_reason"] = baseline_blocked_reason

        return snap


# Thin wrapper for backward compat
class EdgeDecayMin(EdgeDecay):
    def __init__(self, cuts_path: str = "logs/runtime_policy.json", **kwargs):
        super().__init__(state_path=cuts_path, **kwargs)
