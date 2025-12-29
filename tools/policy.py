# tools/policy.py - Generate conservative trading policy from aggregates
from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Any, Dict, List

import pandas as pd

from tools.common_io import safe_read_json, safe_read_csv, safe_write_json


def generate_policy(
    agg_dir: str,
    out_dir: str,
    min_trades: int = 100,
    target_expectancy: float = 0.05,
    max_dd_cap: float = 0.15,
) -> Dict[str, Any]:
    """Generate conservative policy from aggregate data."""
    # Read aggregate data
    summary_path = Path(agg_dir) / "aggregate_summary.json"
    summary = safe_read_json(summary_path)
    if not summary:
        return {"error": "No aggregate summary found"}

    symbol_summary_path = Path(agg_dir) / "summary_by_symbol.csv"
    symbol_df = safe_read_csv(symbol_summary_path)
    if symbol_df is None or symbol_df.empty:
        return {"error": "No symbol summary data"}

    # Filter symbols with sufficient data
    valid_symbols = []
    for _, row in symbol_df.iterrows():
        symbol = row.get("symbol")
        if not symbol:
            continue

        trades_total = row.get("trades_total", 0)
        avg_return_pct = row.get("avg_return_pct", 0)
        avg_max_dd_pct = row.get("avg_max_dd_pct", 0)
        avg_avg_r = row.get("avg_avg_r", 0)

        if trades_total >= min_trades and avg_avg_r > target_expectancy and avg_max_dd_pct < max_dd_cap:
            valid_symbols.append({
                "symbol": symbol,
                "trades_total": trades_total,
                "avg_return_pct": avg_return_pct,
                "avg_max_dd_pct": avg_max_dd_pct,
                "avg_avg_r": avg_avg_r,
            })

    # Generate policy YAML structure
    policy = {
        "version": "1.0",
        "description": "Conservative trading policy generated from replay aggregates",
        "generated_at": pd.Timestamp.now().isoformat(),
        "filters": {
            "symbols": [s["symbol"] for s in valid_symbols],
            "min_expectancy_r": target_expectancy,
            "max_drawdown_pct": max_dd_cap,
            "min_sample_trades": min_trades,
        },
        "risk_limits": {
            "max_position_size_pct": 0.02,  # 2% of equity
            "max_daily_loss_pct": 0.05,     # 5% daily loss
            "max_total_dd_pct": max_dd_cap,
        },
        "trading_rules": {
            "require_edge_confirmation": True,
            "min_scenario_strength": "MEDIUM",
            "avoid_weak_signals": True,
        },
        "metadata": {
            "total_symbols_analyzed": len(symbol_df),
            "approved_symbols": len(valid_symbols),
            "total_trades_analyzed": summary.get("total_trades", 0),
        }
    }

    # Write policy.yaml
    import yaml
    policy_yaml_path = Path(out_dir) / "policy.yaml"
    os.makedirs(out_dir, exist_ok=True)
    with open(policy_yaml_path, "w") as f:
        yaml.dump(policy, f, default_flow_style=False, sort_keys=False)

    # Write explanation
    explanation = f"""# Trading Policy Explanation

Generated: {policy['generated_at']}

## Summary
- Analyzed {policy['metadata']['total_symbols_analyzed']} symbols
- Approved {policy['metadata']['approved_symbols']} symbols for trading
- Total trades analyzed: {policy['metadata']['total_trades_analyzed']}

## Approved Symbols
{chr(10).join(f"- {s['symbol']}: {s['trades_total']} trades, expectancy {s['avg_avg_r']:.3f}R" for s in valid_symbols)}

## Risk Limits
- Max position size: {policy['risk_limits']['max_position_size_pct']*100:.1f}%
- Max daily loss: {policy['risk_limits']['max_daily_loss_pct']*100:.1f}%
- Max total drawdown: {policy['risk_limits']['max_total_dd_pct']*100:.1f}%

## Filters Applied
- Minimum expectancy: {policy['filters']['min_expectancy_r']}R
- Maximum drawdown: {policy['filters']['max_drawdown_pct']*100:.1f}%
- Minimum sample size: {policy['filters']['min_sample_trades']} trades
"""

    explain_path = Path(out_dir) / "policy_explain.md"
    with open(explain_path, "w") as f:
        f.write(explanation)

    return {
        "policy_file": str(policy_yaml_path),
        "explanation_file": str(explain_path),
        "approved_symbols": len(valid_symbols),
        "total_analyzed": len(symbol_df),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--agg", required=True, help="Aggregate directory")
    parser.add_argument("--out", required=True, help="Output directory")
    parser.add_argument("--min_trades", type=int, default=100)
    parser.add_argument("--target", type=float, default=0.05, help="Target expectancy R")
    parser.add_argument("--max_dd_cap", type=float, default=0.15, help="Max DD cap pct")
    args = parser.parse_args()

    result = generate_policy(args.agg, args.out, args.min_trades, args.target, args.max_dd_cap)
    print(f"Policy generation complete: {result}")


if __name__ == "__main__":
    main()