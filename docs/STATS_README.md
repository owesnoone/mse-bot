# Executed-Stats v1

Generate metrics from closed, executed trades only. Designed for honest money measurement in LIVE_LITE.

## Inputs

Use executed-only sources. No replay, no would-open:
- `ledger.csv` (executed ledger; rows with closed trades and valid R)
- `events_unified.csv` (optional; used for validation only)
- `equity_curve.csv` (optional; for MaxDD basis)

## Overrides & Priority

You can fix paths for reproducibility via CLI or launcher.ini.

Priority:
1. CLI flags
2. `launcher.ini` `[stats]` section
3. Autodetect (fallback)

### launcher.ini

```
[stats]
ledger_path=runtime/ledger.csv
events_path=runtime/events_unified.csv
equity_path=runtime/equity_curve.csv
output_dir=reports
```

Leave any field empty to let autodetect handle it.

### CLI

```
python -m tools.msectl stats --ini launcher/launcher.ini \
  --ledger runtime/ledger.csv \
  --events runtime/events_unified.csv \
  --equity runtime/equity_curve.csv \
  --outdir reports
```

## Outputs

Written to `output_dir`:
- `reports/executed_stats_v1.json`
- `reports/executed_stats_v1.txt`

## Behavior

- If no ledger found → `Status: NO_DATA` (exit code 2)
  - Message includes attempted paths and hints to use CLI/INI overrides.
- If `N_closed = 0` → `Status: NO_EXECUTED_TRADES_YET` (exit code 0)
- Else → `Status: OK` and metrics:
  - `N_closed`
  - `Expectancy (R)`
  - `AvgWin (R)` / `AvgLoss (R)`
  - `AvgWin/AvgLoss`
  - `WinRate` (informational)
  - `MaxDD` (from `equity_curve` if present; else cumulative R)
  - `Streaks`: max win streak, max loss streak
  - `Fees/slippage` sums (if present in ledger)

## Quick Run

```
python -m tools.msectl stats --ini launcher/launcher.ini
```

When real files are in place, paste `reports/executed_stats_v1.txt` here for analysis.

## Optional

You can add a soft-check in `doctor` for presence of stats inputs (WARN only).