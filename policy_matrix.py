from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _key(symbol: str, side: str, regime: str) -> str:
    sym = str(symbol or "").upper()
    sd = str(side or "").upper()
    rg = str(regime or "UNKNOWN").upper()
    return f"{sym}|{sd}|{rg}"


def load(path: str) -> dict:
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:
        return {}


def save(path: str, data: dict) -> None:
    if not path:
        return
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp_path = None
    try:
        import tempfile

        with tempfile.NamedTemporaryFile("w", delete=False, encoding="utf-8") as tmp:
            json.dump(data, tmp, ensure_ascii=False, indent=2)
            tmp_path = tmp.name
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except Exception:
                pass


def get_state(data: dict, symbol: str, side: str, regime: str) -> str:
    entry = data.get(_key(symbol, side, regime)) or {}
    return str(entry.get("state") or "ALLOW").upper()


def apply_cut_l1(data: dict, symbol: str, side: str, regime: str, reason: str, source: str, action_id: str) -> tuple[bool, dict]:
    k = _key(symbol, side, regime)
    entry = data.get(k) or {}
    if entry.get("action_id") == action_id:
        return False, data
    if str(entry.get("state") or "").upper() == "CUT_L1":
        # already cut, keep original action_id
        return False, data
    data[k] = {
        "state": "CUT_L1",
        "reason": reason,
        "source": source,
        "updated_at": _utc_now_iso(),
        "action_id": action_id,
    }
    return True, data


def apply_allow(data: dict, symbol: str, side: str, regime: str, reason: str, source: str, action_id: str) -> tuple[bool, dict]:
    k = _key(symbol, side, regime)
    entry = data.get(k) or {}
    if entry.get("action_id") == action_id:
        return False, data
    if str(entry.get("state") or "").upper() == "ALLOW":
        # already allow, keep original action_id
        return False, data
    data[k] = {
        "state": "ALLOW",
        "reason": reason,
        "source": source,
        "updated_at": _utc_now_iso(),
        "action_id": action_id,
    }
    return True, data
