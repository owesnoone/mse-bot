import math

from core.risk import RiskEngine


def make_engine():
    dd_map = [
        {"dd_gte": 0.00, "risk_pct": 10.0},
        {"dd_gte": 0.15, "risk_pct": 7.0},
        {"dd_gte": 0.25, "risk_pct": 5.0},
        {"dd_gte": 0.35, "risk_pct": 3.0},
        {"dd_gte": 0.45, "risk_pct": 1.0},
    ]
    return RiskEngine(base_risk_pct=10.0, dd_risk_map=dd_map, reset_state=True)


def _risk_for_dd(engine: RiskEngine, dd: float) -> float:
    equity = 100.0 * (1 - dd)
    peak = 100.0
    rp, _, _ = engine.get_effective_risk_pct(equity, peak)
    return rp


def test_risk_tiers():
    eng = make_engine()
    assert math.isclose(_risk_for_dd(eng, 0.00), 10.0)
    assert math.isclose(_risk_for_dd(eng, 0.16), 7.0)
    assert math.isclose(_risk_for_dd(eng, 0.26), 5.0)
    assert math.isclose(_risk_for_dd(eng, 0.36), 3.0)
    assert math.isclose(_risk_for_dd(eng, 0.50), 1.0)


def test_monotonic_non_increasing():
    eng = make_engine()
    prev = 999
    for dd in [i / 100 for i in range(0, 60, 5)]:
        rp = _risk_for_dd(eng, dd)
        assert rp <= prev + 1e-9
        prev = rp
