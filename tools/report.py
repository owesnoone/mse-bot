# tools/report.py - Generate markdown report from aggregate/policy data
from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Any, Dict, Optional

from tools.common_io import safe_read_json, safe_read_csv


def generate_report(
    agg_dir: str,
    policy_dir: Optional[str] = None,
    out_dir: str = "report",
) -> Dict[str, Any]:
    """Generate markdown report from aggregate and policy data."""
    # Read aggregate data
    summary = safe_read_json(Path(agg_dir) / "aggregate_summary.json")
    symbol_df = safe_read_csv(Path(agg_dir) / "summary_by_symbol.csv")

    if not summary:
        return {"error": "No aggregate summary found"}

    # Read policy if available
    policy = None
    if policy_dir:
        policy_path = Path(policy_dir) / "policy.yaml"
        if policy_path.exists():
            try:
                import yaml
                with open(policy_path, "r") as f:
                    policy = yaml.safe_load(f)
            except Exception:
                pass

    # Generate report
    report_lines = [
        "# MSE Analytics Report\n",
        f"Generated: {summary.get('ts', 'Unknown')}\n",
        "## Summary\n",
        f"- Total runs analyzed: {summary.get('total_runs', 0)}",
        f"- Processed runs: {summary.get('processed_runs', 0)}",
        f"- Total trades: {summary.get('total_trades', 0)}",
        f"- Warnings: {len(summary.get('warnings', []))}\n",
    ]

    if symbol_df is not None and not symbol_df.empty:
        report_lines.extend([
            "## Symbol Performance\n",
            "| Symbol | Runs | Trades | Avg Return % | Median Return % | Avg Max DD % | Avg Expectancy R | Stability |",
            "|--------|------|--------|--------------|-----------------|---------------|------------------|-----------|",
        ])

        for _, row in symbol_df.iterrows():
            report_lines.append(
                f"| {row.get('symbol', 'N/A')} | {row.get('runs_count', 0)} | {row.get('trades_total', 0)} | "
                f"{row.get('avg_return_pct', 0):.2f} | {row.get('median_return_pct', 0):.2f} | "
                f"{row.get('avg_max_dd_pct', 0):.2f} | {row.get('avg_avg_r', 0):.3f} | {row.get('stability_score', 0)} |"
            )

        report_lines.append("")

    if policy:
        report_lines.extend([
            "## Trading Policy\n",
            f"- Approved symbols: {len(policy.get('filters', {}).get('symbols', []))}",
            f"- Min expectancy: {policy.get('filters', {}).get('min_expectancy_r', 0)}R",
            f"- Max drawdown: {policy.get('filters', {}).get('max_drawdown_pct', 0)*100:.1f}%",
            f"- Min sample: {policy.get('filters', {}).get('min_sample_trades', 0)} trades\n",
            "### Risk Limits",
            f"- Max position size: {policy.get('risk_limits', {}).get('max_position_size_pct', 0)*100:.1f}%",
            f"- Max daily loss: {policy.get('risk_limits', {}).get('max_daily_loss_pct', 0)*100:.1f}%",
            f"- Max total DD: {policy.get('risk_limits', {}).get('max_total_dd_pct', 0)*100:.1f}%\n",
        ])

    # Write report
    os.makedirs(out_dir, exist_ok=True)
    report_path = Path(out_dir) / "report.md"
    with open(report_path, "w") as f:
        f.write("\n".join(report_lines))

    return {
        "report_file": str(report_path),
        "symbols_analyzed": len(symbol_df) if symbol_df is not None else 0,
        "policy_applied": policy is not None,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--agg", required=True, help="Aggregate directory")
    parser.add_argument("--policy", help="Policy directory")
    parser.add_argument("--out", default="report", help="Output directory")
    args = parser.parse_args()

    result = generate_report(args.agg, args.policy, args.out)
    print(f"Report generation complete: {result}")


if __name__ == "__main__":
    main()