import argparse
import json
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

import yaml


def _make_probe_config(base_cfg: Path) -> Path:
    """
    Create a temporary copy of the given config with replay.pullback_probe forced to true.
    Returns path to the temp config file.
    """
    cfg = yaml.safe_load(base_cfg.read_text(encoding="utf-8")) or {}
    replay_cfg = cfg.get("replay") or {}
    replay_cfg["pullback_probe"] = True
    # keep other replay settings as-is; do not force enable/disable here
    cfg["replay"] = replay_cfg

    tmp_dir = Path(tempfile.mkdtemp())
    tmp_path = tmp_dir / f"{base_cfg.stem}_probe.yaml"
    tmp_path.write_text(yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return tmp_path

def main() -> None:
    ap = argparse.ArgumentParser(description="Run fast replay pack with pullback probe enabled and inspect it.")
    ap.add_argument("--config", default="config/replay/config_replay_research.yaml", help="Config to use for replay pack")
    ap.add_argument("--out", default="logs/replay_pack", help="Output root for pack")
    ap.add_argument("--policy_mode", default="RESEARCH")
    ap.add_argument("--windows", default="config/windows/windows_2023_10_01_10.yaml", help="Windows file to use for fast probe")
    ap.add_argument("--symbols", default="BTC/USDT,ETH/USDT")
    ap.add_argument("--pack_id", default="probe_fast_pullback")
    args = ap.parse_args()

    pack_dir = Path(args.out) / f"pack_{args.pack_id}"
    base_cfg_path = Path(args.config)
    if not base_cfg_path.exists():
        print(f"[PROBE] base config not found: {base_cfg_path}", file=sys.stderr)
        sys.exit(1)

    probe_cfg_path = _make_probe_config(base_cfg_path)

    pack_cmd = [
        sys.executable,
        "-m",
        "tools.replay_pack",
        "--config",
        str(probe_cfg_path),
        "--out",
        args.out,
        "--policy_mode",
        args.policy_mode,
        "--pack_id",
        args.pack_id,
        "--preset",
        "fast",
        "--symbols",
        args.symbols,
        "--windows",
        args.windows,
    ]

    print("[PROBE] running pack:", " ".join(pack_cmd))
    res = subprocess.run(pack_cmd, capture_output=True, text=True)
    print(res.stdout)
    if res.returncode != 0:
        print(res.stderr, file=sys.stderr)
        sys.exit(res.returncode)

    inspect_cmd = [
        sys.executable,
        "-m",
        "tools.inspect_entry_readiness",
        "--pack",
        str(pack_dir),
    ]
    print("[PROBE] running inspector:", " ".join(inspect_cmd))
    res2 = subprocess.run(inspect_cmd, capture_output=True, text=True)
    print(res2.stdout)
    if res2.returncode != 0:
        print(res2.stderr, file=sys.stderr)
        sys.exit(res2.returncode)

    verdict_path = pack_dir / "pullback_probe_verdict.json"
    if not verdict_path.exists():
        print(f"[PROBE] verdict file not found (expected at {verdict_path})", file=sys.stderr)
        sys.exit(1)
    try:
        verdict = json.loads(verdict_path.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"[PROBE] failed to read verdict: {e}", file=sys.stderr)
        sys.exit(1)
    print(
        "PROBE_FAST_VERDICT",
        f"class={verdict.get('class','')}",
        f"called={verdict.get('called_ratio',0)}",
        f"early_return={verdict.get('early_return_ratio',0)}",
        f"prereq={verdict.get('top_prereq_fail_code','')}",
        f"pack_dir={pack_dir}",
    )

    # Persist next_action.md based on verdict
    v_class = verdict.get("class", "")
    top_prereq = verdict.get("top_prereq_fail_code")
    branch_note = ""
    if v_class == "NOT_INVOKED":
        branch = "A (NOT_INVOKED)"
        branch_note = textwrap.dedent(
            """\
            ### What to instrument next (LOG-ONLY)
            - Add why_not_v2 fields: pullback_call_gate_code, pullback_call_gate_debug_json
            - Populate when candidate_path=not_called
            - Expected top gate to emerge >=70% after 1 run
            """
        )
    elif v_class == "EARLY_RETURN":
        branch = "B (EARLY_RETURN)"
        branch_note = textwrap.dedent(
            """\
            ### What to instrument next (LOG-ONLY)
            - For top prereq_fail_code: log measured_value vs threshold in probe debug_json
            - Ensure prereq_fail_code is never 'unknown'
            - Provide 3 examples with thresholds in next run
            """
        )
    elif v_class == "MIXED":
        branch = "C (MIXED)"
        branch_note = textwrap.dedent(
            """\
            ### What to instrument next (LOG-ONLY)
            - Split MIXED: log top2 prereq_fail_code and top2 call_gate_code with ratios
            - Goal: reduce MIXED to dominant A or B in next run
            """
        )
    else:
        branch = "NONE (NO_PROBE)"
        branch_note = "Probe not found; ensure replay.pullback_probe=true before running."

    next_action = textwrap.dedent(
        f"""\
        # NEXT ACTION (L2-J)

        verdict.class: {v_class}
        top_prereq: {top_prereq}
        called_ratio: {verdict.get('called_ratio',0)}
        early_return_ratio: {verdict.get('early_return_ratio',0)}

        ## Branch selected: {branch}

        {branch_note}
        """
    )
    next_action_path = pack_dir / "next_action.md"
    next_action_path.write_text(next_action, encoding="utf-8")


if __name__ == "__main__":
    main()
