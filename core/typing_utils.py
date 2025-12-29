from __future__ import annotations

from decimal import Decimal
from typing import Any, Optional, Tuple


class NumericParseError(ValueError):
    def __init__(self, field: str, raw: Any, hint: Optional[str] = None) -> None:
        self.field = field
        self.raw = raw
        self.hint = hint
        message = f"Numeric parse failed for field='{field}' raw='{raw}'"
        if hint:
            message = f"{message} hint={hint}"
        super().__init__(message)


def _normalize_str_number(value: str) -> str:
    value = value.strip()
    if value == "":
        return value
    # Remove spaces used as thousand separators
    value = value.replace(" ", "")
    # Replace comma with dot only if dot absent
    if "," in value and "." not in value:
        value = value.replace(",", ".")
    return value


def to_float(x: Any, field: str, default: Optional[float] = None) -> Optional[float]:
    if x is None:
        return default
    if isinstance(x, bool):
        # Avoid treating bool as int
        return float(x)
    if isinstance(x, (float, int, Decimal)):
        return float(x)
    if isinstance(x, str):
        norm = _normalize_str_number(x)
        if norm == "":
            return default
        try:
            return float(norm)
        except Exception as exc:  # noqa: BLE001
            raise NumericParseError(field, x, hint=str(exc)) from exc
    raise NumericParseError(field, x, hint="unsupported type")


def to_int(x: Any, field: str, default: Optional[int] = None) -> Optional[int]:
    if x is None:
        return default
    if isinstance(x, bool):
        return int(x)
    if isinstance(x, int):
        return x
    if isinstance(x, (float, Decimal)):
        rounded = round(float(x))
        if abs(float(x) - rounded) < 1e-6:
            return int(rounded)
        raise NumericParseError(field, x, hint="not close to int")
    if isinstance(x, str):
        norm = _normalize_str_number(x)
        if norm == "":
            return default
        # Allow strings like "123.0"
        try:
            as_float = float(norm)
        except Exception as exc:  # noqa: BLE001
            raise NumericParseError(field, x, hint=str(exc)) from exc
        return to_int(as_float, field, default)
    raise NumericParseError(field, x, hint="unsupported type")


def to_bool(x: Any, field: str, default: Optional[bool] = None) -> Optional[bool]:
    if x is None:
        return default
    if isinstance(x, bool):
        return x
    if isinstance(x, (int, float)):
        return bool(x)
    if isinstance(x, str):
        norm = x.strip().lower()
        if norm in {"true", "1", "yes", "y"}:
            return True
        if norm in {"false", "0", "no", "n"}:
            return False
        raise NumericParseError(field, x, hint="invalid boolean string")
    raise NumericParseError(field, x, hint="unsupported type")


def normalize_account_snapshot(raw: dict) -> dict:
    """Normalize numeric fields of an account snapshot dict."""
    if raw is None:
        raise NumericParseError("snapshot", raw, hint="snapshot is None")
    normalized = dict(raw)
    normalized["equity"] = to_float(raw.get("equity"), "equity", default=0.0)
    normalized["free_margin"] = to_float(raw.get("free_margin"), "free_margin", default=0.0)
    normalized["positions_count"] = to_int(raw.get("positions_count"), "positions_count", default=0)
    normalized["open_orders_count"] = to_int(raw.get("open_orders_count"), "open_orders_count", default=0)
    normalized["positions"] = to_int(raw.get("positions"), "positions", default=normalized.get("positions_count", 0))
    normalized["can_trade"] = to_bool(raw.get("can_trade"), "can_trade", default=False)
    return normalized


def normalize_ledger_amount(field: str, raw: Any, default: float = 0.0) -> float:
    """Normalize a ledger numeric field to float with consistent errors."""
    value = to_float(raw, field, default=None)
    if value is None:
        raise NumericParseError(field, raw, hint="missing value")
    return value
