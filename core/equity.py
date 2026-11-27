from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Tuple

from core.typing_utils import normalize_account_snapshot, NumericParseError, to_float


@dataclass
class EquitySnapshot:
    equity: float
    free_margin: float
    positions: int
    can_trade: bool
    ts_utc: datetime
    source: str
    profile: Optional[str]


@dataclass
class EquityNow:
    equity: float
    source: str
    staleness_sec: float
    fallback_used: bool
    reconcile_status: str
    equity_floor: float
    meta: dict


class EquityManager:
    def __init__(
        self,
        *,
        snapshot_path: Path = Path("runtime/account_snapshot.json"),
        equity_curve_path: Path = Path("logs/equity_curve.csv"),
        refresh_sec: int = 60,
        max_staleness_sec: int = 120,
        max_upside_buffer_usdt: float = 0.0,
        require_snapshot_for_live_lite: bool = True,
        on_error=None,  # callback for errors like NumericParseError
    ) -> None:
        self.snapshot_path = snapshot_path
        self.equity_curve_path = equity_curve_path
        self.refresh_sec = int(refresh_sec)
        self.max_staleness_sec = int(max_staleness_sec)
        self.max_upside_buffer_usdt = float(max_upside_buffer_usdt)
        self.require_snapshot_for_live_lite = bool(require_snapshot_for_live_lite)
        self.on_error = on_error

    @staticmethod
    def _parse_dt(value: str) -> Optional[datetime]:
        try:
            if not value:
                return None
            return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(timezone.utc)
        except Exception:
            return None

    def _load_snapshot(self) -> Optional[EquitySnapshot]:
        if not self.snapshot_path.exists():
            return None
        try:
            data = json.loads(self.snapshot_path.read_text(encoding="utf-8"))
            normalized = normalize_account_snapshot(data)
            ts = self._parse_dt(normalized.get("ts_utc"))
            if ts is None:
                return None
            return EquitySnapshot(
                equity=normalized.get("equity", 0.0),
                free_margin=normalized.get("free_margin", 0.0),
                positions=normalized.get("positions", 0),
                can_trade=normalized.get("can_trade", False),
                ts_utc=ts,
                source=str(normalized.get("source", "")),
                profile=normalized.get("profile"),
            )
        except NumericParseError as e:
            if self.on_error:
                self.on_error({
                    'event_type': 'ACCOUNT_SNAPSHOT_INVALID',
                    'field': e.field,
                    'raw': e.raw,
                    'payload': {'error': str(e)}
                })
            return None
        except Exception:
            return None

    def _load_equity_curve(self) -> Tuple[Optional[float], Optional[float]]:
        if not self.equity_curve_path.exists():
            return None, None
        try:
            import csv

            with open(self.equity_curve_path, "r", encoding="utf-8-sig") as f:
                rows = list(csv.DictReader(f))
            if not rows:
                return None, None
            last = rows[-1]
            eq = to_float(last.get("equity_usd", 0.0), "equity_usd", default=0.0) or 0.0
            ts = self._parse_dt(last.get("ts_utc", ""))
            staleness = 0.0
            if ts:
                staleness = max(0.0, (datetime.now(timezone.utc) - ts).total_seconds())
            # compute peak for DD
            peak = eq
            try:
                peak = max(to_float(r.get("equity_usd", 0.0), "equity_usd", default=0.0) or 0.0 for r in rows)
            except Exception:
                peak = eq
            return (eq, peak if peak > 0 else eq)
        except Exception:
            return None, None

    def get_equity_now(self, *, config_balance: float) -> EquityNow:
        now = datetime.now(timezone.utc)
        snapshot = self._load_snapshot()
        snapshot_equity = None
        snapshot_staleness = None
        if snapshot:
            snapshot_equity = snapshot.equity
            snapshot_staleness = (now - snapshot.ts_utc).total_seconds()
        elif self.snapshot_path.exists() and self.on_error:
            # Snapshot exists but failed to load (likely parse error), emit RECONCILE_BLOCKED
            self.on_error({
                'event_type': 'RECONCILE_BLOCKED',
                'reason': 'NUMERIC_PARSE_ERROR:snapshot_load_failed',
                'payload': {'snapshot_path': str(self.snapshot_path)}
            })

        curve_equity, curve_peak = self._load_equity_curve()

        source = "FALLBACK"
        equity_now = float(config_balance)
        fallback_used = False
        reconcile_status = "NO_DATA"

        if snapshot and snapshot_staleness is not None and 0 <= snapshot_staleness <= self.max_staleness_sec:
            equity_now = snapshot_equity
            source = "SNAPSHOT"
            reconcile_status = "OK"
        elif curve_equity is not None:
            equity_now = curve_equity
            source = "EQUITY_CURVE"
            reconcile_status = "OK"
        else:
            fallback_used = True
            source = "FALLBACK"
            reconcile_status = "FALLBACK"

        floor_candidates = [config_balance]
        if snapshot_equity and snapshot_staleness is not None and snapshot_staleness >= 0:
            floor_candidates.append(snapshot_equity)
        if curve_equity:
            floor_candidates.append(curve_equity)
        equity_floor = min(fc for fc in floor_candidates if fc is not None)
        clamp_cap = equity_floor + max(0.0, self.max_upside_buffer_usdt)
        if equity_now > clamp_cap:
            equity_now = clamp_cap

        dd_current = 0.0
        peak_equity = curve_peak if curve_peak is not None else equity_now
        if peak_equity and peak_equity > 0:
            dd_current = max(0.0, (peak_equity - equity_now) / peak_equity)

        return EquityNow(
            equity=equity_now,
            source=source,
            staleness_sec=float(snapshot_staleness or 0.0),
            fallback_used=fallback_used,
            reconcile_status=reconcile_status,
            equity_floor=equity_floor,
            meta={"dd_current": dd_current, "peak_equity": peak_equity},
        )
