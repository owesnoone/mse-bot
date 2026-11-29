# Shadow Policy Evaluation (Stage 10.3)

## Overview
Shadow Policy Evaluation v1.0 is an A/B testing harness that compares baseline replay results against shadow policy results to determine if shadow candidates improve performance. It produces a verdict (KEEP, REVERT, INCONCLUSIVE) based on expectancy improvements and execution safety guards.

## Usage
Run the tool using the module command:

```bash
python -m tools.shadow_eval \
  --config config/replay/config_replay_edge_accept.yaml \
  --windows config/windows/windows_edge_decay_mid.yaml \
  --out logs/shadow_eval \
  --baseline_pack_id edge_eval_A \
  --shadow_pack_id edge_eval_B \
  --shadow_policy_path logs/shadow/pack_edge_accept_fast_01/policy_matrix_shadow.json \
  --delta_E 0.05 \
  --min_trades 80 \
  --max_exec_drop_pct 0.30
```

### Parameters
- `--config`: Config YAML path for replay
- `--windows`: Windows YAML path for replay
- `--out`: Output root directory
- `--baseline_pack_id`: Pack ID for baseline run
- `--shadow_pack_id`: Pack ID for shadow run
- `--shadow_policy_path`: Path to shadow policy JSON
- `--delta_E`: Minimum expectancy improvement for KEEP (default: 0.05)
- `--min_trades`: Minimum total trades for evaluation (default: 80)
- `--max_exec_drop_pct`: Maximum execution drop percentage (default: 0.30)
- `--skip_run`: Skip running replay_pack, analyze existing packs

## Outputs

### shadow_eval_summary.json
Contains evaluation results:
- Inputs (config, windows, pack IDs, policy path, thresholds)
- Baseline and shadow metrics (close_exec_total, expectancy, etc.)
- Verdict and reason

### shadow_eval_table.csv
Per-run comparison table:
- run_id, symbol, baseline_close_exec, shadow_close_exec, expectancy, etc.

### events_unified_shadow_eval.csv
Audit events for the evaluation completion.

## Verdict Logic
- **KEEP**: Shadow expectancy >= baseline + delta_E AND shadow exec >= baseline * (1 - max_exec_drop_pct)
- **REVERT**: Shadow expectancy <= baseline - delta_E OR exec drop > max_exec_drop_pct
- **INCONCLUSIVE**: Insufficient trades or delta_E not significant

## Metrics Extraction
Reads from pack_table.csv, run_meta.json, edge_decay_report.json, outcomes.csv with fallbacks.

## Testing
Run unit tests with:
```bash
python -m unittest tests.test_shadow_eval
```

Tests cover verdict logic and execution drop guards.

## Next Steps
- **Stage 10.4**: Use `tools/shadow_merge.py` for auto-merge and rollback (see `docs/shadow_merge.md`)