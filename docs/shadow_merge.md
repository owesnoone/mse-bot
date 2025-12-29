# Shadow Policy Auto-Merge + Rollback (Stage 10.4)

## Overview
Shadow Policy Auto-Merge + Rollback v1.0 automates the governance loop for shadow policies. Based on shadow_eval verdict, it merges approved policies into the main policy matrix and provides automatic rollback monitoring.

## Usage
Run the tool using the module command:

```bash
python -m tools.shadow_merge \
  --shadow_policy_path logs/shadow/pack_edge_accept_fast_01/policy_matrix_shadow.json \
  --main_policy_path policy_matrix.json \
  --eval_summary logs/shadow_eval/shadow_eval_summary.json \
  --out logs/shadow_merge \
  --cooldown_trades 50 \
  --rollback_delta_E -0.05 \
  --rollback_dd_guard 0.15 \
  --dry_run
```

### Parameters
- `--shadow_policy_path`: Path to shadow policy JSON (from Stage 10.2)
- `--main_policy_path`: Path to main policy JSON (canonical)
- `--eval_summary`: Path to shadow_eval_summary.json (from Stage 10.3)
- `--out`: Output directory
- `--cooldown_trades`: Trades before rollback check (default: 50)
- `--rollback_delta_E`: Rollback if expectancy drops by this (default: -0.05)
- `--rollback_dd_guard`: Rollback if DD increases by this (default: 0.15)
- `--dry_run`: Print actions without writing files

## Outputs

### shadow_merge_summary.json
Contains merge results:
- timestamp, verdict, merge_id, changes_count, dry_run

### policy_history.json
Audit history of all policy changes:
- entries: list of merges with merge_id, timestamp, source, changes, metrics

### events_unified_shadow_merge.csv
Unified events for merge actions:
- POLICY_SHADOW_MERGED
- POLICY_SHADOW_MERGE_SKIPPED
- POLICY_SHADOW_ROLLBACK_APPLIED

## Merge Logic
- Reads eval_summary.verdict
- If KEEP: merges shadow policy changes into main policy
- If REVERT/INCONCLUSIVE: skips with logged reason
- Idempotent via merge_id (SHA1 hash of pack_id + timestamp + policy_hash)

## Rollback Engine
Automatic rollback function `check_rollback()`:
- Checks if trades_since_merge >= cooldown_trades
- Triggers if expectancy <= baseline + rollback_delta_E OR DD >= baseline + rollback_dd_guard
- Rollback restores previous states from policy_history

## Testing
Run unit tests with:
```bash
python -m unittest tests.test_shadow_merge
```

Tests cover merge logic, idempotency, and rollback triggers.