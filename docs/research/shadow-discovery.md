# Shadow Edge Discovery v1.1

## Overview
Shadow Edge Discovery v1.1 is a hardened replay-only tool that analyzes executed trades from unified events to identify patterns in top and bottom performance tails. It outputs candidate policy actions with evidence for validation, without modifying any trading logic.

## Usage
Run the tool using the module command:

```bash
python -m tools.shadow_discovery --pack_dir <path_to_pack_directory> --out <output_directory> --top_pct 0.2 --bottom_pct 0.2
```

### Parameters
- `--pack_dir`: Path to the replay pack directory containing events_unified.csv files
- `--out`: Output directory for generated analysis files
- `--top_pct`: Percentage of trades to consider in the top tail (default: 0.2)
- `--bottom_pct`: Percentage of trades to consider in the bottom tail (default: 0.2)
- `--min_count`: Minimum trade count required for a group to be considered (default: 5)
- `--min_share`: Minimum share threshold for tail concentration (default: 0.25)
- `--min_score`: Minimum evidence score for policy candidates (default: 0.15)
- `--final_events`: Comma-separated list of final close event types (default: "CLOSE_EXECUTED,SL,TP1,TP2,EXPIRED")
- `--max_examples`: Maximum number of example trades per candidate (default: 5)
- `--apply`: Enable policy application mode (default: False)
- `--dry_run`: Show what would be applied without making changes (default: False)
- `--policy_path`: Path to policy matrix JSON file for apply operations
- `--apply_actions`: Comma-separated actions to apply (default: "CUT_L1,KEEP")
- `--min_score_apply`: Minimum score threshold for apply (default: 0.2)
- `--min_count_apply`: Minimum count threshold for apply (default: 10)
- `--max_applies`: Maximum number of policy changes to apply (default: 5)
- `--emit_events`: Emit unified events for applied changes (default: True)

## Outputs

### shadow_summary.json
Contains overall statistics about the analyzed trades:
- Pack directory and generation timestamp
- Total trades, used trades, and exclusion counts with reasons
- R-multiple distribution statistics (mean, median, percentiles)
- Tail sizes used in analysis

### shadow_top_groups.csv
Groups dominating the top performance tail:
- symbol, side, regime: Grouping dimensions
- n_top: Number of trades in top tail
- top_share: Proportion of top tail
- avg_R_top: Average R-multiple in top tail
- run_ids_included: Comma-separated list of run IDs

### shadow_bottom_groups.csv
Groups dominating the bottom performance tail:
- symbol, side, regime: Grouping dimensions
- n_bottom: Number of trades in bottom tail
- bottom_share: Proportion of bottom tail
- avg_R_bottom: Average R-multiple in bottom tail
- run_ids_included: Comma-separated list of run IDs

### shadow_group_table.csv
Complete group statistics for all groups:
- symbol, side, regime: Grouping dimensions
- n_total: Total trades in group
- n_top, n_bottom: Trades in tails
- avg_R_total, avg_R_top, avg_R_bottom: Average R-multiples
- top_share, bottom_share: Tail proportions

### policy_candidates.json
Candidate policy actions with evidence:
- CUT_L1: Groups concentrated in bottom tail (potential cuts)
- KEEP: Groups concentrated in top tail (potential keeps)
- Includes run_ids_included, n_total_group, examples_bottom, examples_top for validation

## Policy Application (Stage 10.2)
The tool supports optional application of shadow candidates to the policy matrix with safety controls.

### Apply Mode Usage
```bash
# Dry run to see what would be applied
python -m tools.shadow_discovery --pack_dir <pack> --out <out> --apply --dry_run --policy_path policy.json

# Apply top candidates with safety limits
python -m tools.shadow_discovery --pack_dir <pack> --out <out> --apply --policy_path policy.json --max_applies 3 --min_score_apply 0.25
```

### Apply Safety Features
- **Read-only by default**: Apply only enabled with explicit `--apply` flag
- **Dry-run support**: `--dry_run` shows changes without applying them
- **Idempotent operations**: Same action_id prevents duplicate applications
- **Filtered application**: Only applies candidates meeting score/count thresholds
- **Change capping**: `--max_applies` limits total policy changes
- **Event logging**: Emits unified events for audit trail (pack-level events_unified_shadow.csv)

### Apply Outputs
- **events_unified_shadow.csv**: Unified events for applied policy changes
- **Updated policy.json**: Policy matrix with applied changes (only if changes made)
- Console output showing applied/skipped counts

### Apply Logic
1. Loads existing policy matrix from `--policy_path`
2. Filters candidates by `--apply_actions`, `--min_score_apply`, `--min_count_apply`
3. Sorts by score descending, takes top `--max_applies`
4. Applies each candidate with deterministic action_id (SHA1 hash)
5. Saves policy only if changes were made
6. Emits events for each applied change

## Trade Matching Rules
- Identifies trades by position_id > action_id > decision_id > symbol|side|ts fallback
- Requires OPEN_EXECUTED and at least one final close event (SL, TP1, TP2, EXPIRED, CLOSE_EXECUTED)
- Uses the last final event by timestamp (or row order if no timestamp)
- Extracts R-multiple from final event, supporting multiple column names and decimal comma format
- Excludes trades with missing components and tracks exclusion reasons

## Testing
Run unit tests with:
```bash
python -m unittest tests.test_shadow_discovery
```

Tests cover:
- Trade parsing and matching functions
- Policy application idempotency
- Action ID determinism
- Apply logic for CUT_L1 and ALLOW states

## Next Steps
- **Stage 10.3**: Use `tools/shadow_eval.py` for A/B evaluation of applied shadow policies (see [shadow evaluation guide](shadow-evaluation.md))

Tests cover:
- Trade parsing and matching functions
- Policy application idempotency
- Action ID determinism
- Apply logic for CUT_L1 and ALLOW states