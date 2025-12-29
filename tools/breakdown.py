import argparse
import json
from pathlib import Path
import pandas as pd
import numpy as np


CONF_BUCKETS = [
    (40, 49),
    (50, 59),
    (60, 69),
    (70, 79),
    (80, 100),
]


def conf_bucket(v: float) -> str:
    for a, b in CONF_BUCKETS:
        if a <= v <= b:
            return f"{a}-{b}"
    return "NA"


def load_run(run_dir: Path):
    d = pd.read_csv(run_dir / "decision_log.csv")
    o = pd.read_csv(run_dir / "outcome_log.csv")

    df = d.merge(o, on="decision_id", how="inner", suffixes=("", "_out"))
    df["conf_bucket"] = df["confidence"].apply(conf_bucket)
    return df


def agg(df, group_col):
    g = df.groupby(group_col)
    return pd.DataFrame({
        "n": g.size(),
        "WR": g.apply(lambda x: (x["r_multiple"] > 0).mean()),
        "avg_R": g["r_multiple"].mean(),
        "med_R": g["r_multiple"].median(),
        "sum_R": g["r_multiple"].sum(),
        "avg_MAE": g["mae"].mean() if "mae" in df else np.nan,
        "avg_MFE": g["mfe"].mean() if "mfe" in df else np.nan,
    }).reset_index()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True)
    args = ap.parse_args()

    run_dir = Path(args.run)
    df = load_run(run_dir)

    out = {}

    market = agg(df, "state")
    market.to_csv(run_dir / "breakdown_marketstate.csv", index=False)
    out["marketstate"] = market.to_dict("records")

    # Market state (HTF) breakdown if present
    key_htf = "ms_htf_log" if "ms_htf_log" in df.columns else ("market_state_htf" if "market_state_htf" in df.columns else None)
    if key_htf:
        mkt = agg(df, key_htf)
        mkt.to_csv(run_dir / "breakdown_market_state_htf.csv", index=False)
        out["market_state_htf"] = mkt.to_dict("records")
    else:
        out["market_state_htf"] = "market_state_htf not found"

    # Market state (MTF) breakdown if present
    key_mtf = "ms_mtf_log" if "ms_mtf_log" in df.columns else ("market_state_mtf" if "market_state_mtf" in df.columns else None)
    if key_mtf:
        mkt_mtf = agg(df, key_mtf)
        mkt_mtf.to_csv(run_dir / "breakdown_market_state_mtf.csv", index=False)
        out["market_state_mtf"] = mkt_mtf.to_dict("records")
    else:
        out["market_state_mtf"] = "market_state_mtf not found"

    side = agg(df, "side")
    side.to_csv(run_dir / "breakdown_side.csv", index=False)
    out["side"] = side.to_dict("records")

    conf = agg(df, "conf_bucket")
    conf.to_csv(run_dir / "breakdown_confidence.csv", index=False)
    out["confidence"] = conf.to_dict("records")

    # EDGE × WR (если есть scenario_log)
    scenelog = run_dir / "scenario_log.csv"
    if scenelog.exists():
        s = pd.read_csv(scenelog)
        s = s[["decision_id", "edge"]].dropna()
        df2 = df.merge(s, on="decision_id", how="inner")
        edge = agg(df2, "edge")
        edge.to_csv(run_dir / "breakdown_edge.csv", index=False)
        out["edge"] = edge.to_dict("records")
    else:
        out["edge"] = "scenario_log.csv not found"

    with open(run_dir / "breakdown_summary.json", "w") as f:
        json.dump(out, f, indent=2)


if __name__ == "__main__":
    main()
