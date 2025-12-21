# core/edge/impl_v1.py
from __future__ import annotations

from typing import Any
import pandas as pd

from core.features import impulse_score, volume_confirmation
from core.scenario.types import ScenarioSnapshot, ScenarioState, EdgeSnapshot, EdgeState


def _mtf_strength(mtf_df: pd.DataFrame) -> tuple[float, float]:
    try:
        imp = float(impulse_score(mtf_df, 20))
        vol = float(volume_confirmation(mtf_df, 20))
        return imp, vol
    except Exception:
        return 0.0, 0.0


class EdgeEngineV1:
    """
    Edge = допуск.
    MVP правила:
      - только если scenario CONFIRMED/ACTIVE
      - STRONG если ACTIVE + expansion признаки сильные
      - WEAK если есть blockers (корреляция/сессия/псих риск)
    """

    def evaluate(
        self,
        *,
        scenario: ScenarioSnapshot,
        mtf_df: pd.DataFrame,
        ltf_df: pd.DataFrame,
        deriv: Any | None,
        correlation_ok: bool,
        session_ok: bool,
    ) -> EdgeSnapshot:
        reasons: list[str] = []
        blockers: list[str] = []

        if scenario.state not in (ScenarioState.CONFIRMED, ScenarioState.ACTIVE) or scenario.side is None:
            return EdgeSnapshot(edge=EdgeState.NONE, reasons=["Scenario not confirmed/active"], blockers=[])

        if not correlation_ok:
            blockers.append("Correlation conflict")
        if not session_ok:
            blockers.append("Session denied")

        imp, vol = _mtf_strength(mtf_df)
        reasons.append(f"MTF imp={imp:.2f} vol={vol:.2f}")

        # Простейший “deriv risk” (не сигнал)
        try:
            fz = float(getattr(deriv, "funding_z", 0.0) or 0.0)
            oz = float(getattr(deriv, "oi_z", 0.0) or 0.0)
            reasons.append(f"Deriv z: funding_z={fz:.2f} oi_z={oz:.2f}")
            # если экстремально перекошено — не запрещаем, но ослабляем
            if abs(fz) >= 2.2 or abs(oz) >= 2.2:
                blockers.append("Deriv extreme (z>=2.2)")
        except Exception:
            pass

        # Edge grading
        edge = EdgeState.VALID

        if scenario.state == ScenarioState.ACTIVE and imp >= 1.20 and vol >= 0.65:
            edge = EdgeState.STRONG
            reasons.append("STRONG: expansion strong")
        elif imp < 1.05 or vol < 0.45:
            edge = EdgeState.WEAK
            reasons.append("WEAK: expansion not ready")
        else:
            edge = EdgeState.VALID
            reasons.append("VALID: conditions ok")

        # blockers cap
        if blockers and edge == EdgeState.STRONG:
            edge = EdgeState.VALID
        if blockers and edge == EdgeState.VALID:
            edge = EdgeState.WEAK

        return EdgeSnapshot(edge=edge, reasons=reasons[:10], blockers=blockers[:10])
