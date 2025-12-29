# tools/common_io.py - Common I/O utilities for analytics tools
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd


def safe_read_json(path: str | Path) -> Optional[Dict[str, Any]]:
    """Safely read JSON file, return None on error."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def safe_read_csv(path: str | Path) -> Optional[pd.DataFrame]:
    """Safely read CSV file, return None on error."""
    try:
        return pd.read_csv(path)
    except Exception:
        return None


def safe_write_json(path: str | Path, data: Any) -> bool:
    """Safely write JSON file, return True on success."""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False


def safe_write_csv(path: str | Path, df: pd.DataFrame) -> bool:
    """Safely write DataFrame to CSV, return True on success."""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        df.to_csv(path, index=False)
        return True
    except Exception:
        return False


def normalize_metrics(metrics: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize metrics keys to standard names."""
    mapping = {
        "winrate": "winrate_pct",
        "expectancy": "avg_r",
        "final_equity_usd": "equity_end_usd",
        "max_dd_pct": "max_drawdown_pct",
        "profit_factor": "pf",
    }
    normalized = {}
    for k, v in metrics.items():
        std_key = mapping.get(k, k)
        normalized[std_key] = v
    return normalized


def extract_run_metadata(run_dir: Path) -> Dict[str, Any]:
    """Extract metadata from a run directory."""
    meta = {
        "run_id": run_dir.name,
        "symbol": None,
        "from_utc": None,
        "to_utc": None,
        "psy": None,
        "epoch": None,
    }

    # Parse run_id: <symbol>__<from>-<to>__psy0/psy1
    parts = run_dir.name.split("__")
    if len(parts) == 3:
        meta["symbol"] = parts[0]
        try:
            date_range = parts[1]
            frm, to = date_range.split("-")
            meta["from_utc"] = frm
            meta["to_utc"] = to
        except Exception:
            pass
        try:
            meta["psy"] = int(parts[2].replace("psy", ""))
        except Exception:
            pass

    # Try metrics_money.json first (has symbol if not parsed)
    metrics = safe_read_json(run_dir / "metrics_money.json")
    if metrics:
        meta["symbol"] = meta["symbol"] or metrics.get("symbol")

    # Try replay_log.json for from/to if needed
    if not meta["symbol"] or not meta["from_utc"]:
        replay_log = safe_read_json(run_dir / "replay_log.json")
        if replay_log and isinstance(replay_log, list) and replay_log:
            # replay_log is a list of entries
            if not meta["symbol"]:
                # Symbol might be in the first entry or elsewhere
                pass
            # Could extract from/to from timestamps
            pass

    return meta


def list_run_dirs(root: str | Path, pattern: str = "*") -> List[Path]:
    """List run directories matching pattern."""
    root_path = Path(root)
    if not root_path.exists():
        return []
    return [d for d in root_path.glob(pattern) if d.is_dir()]
