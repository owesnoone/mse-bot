# MSE Bot

Python-based trading-system engineering project with equity-state handling, risk guards, event logging and offline validation tools.

> Engineering demonstration only. No profitability, production reliability, or live trading performance is claimed. Public release requires a separate source/history security and licensing audit.

## Portfolio overview

| Area | Evidence in the documented workflow |
| --- | --- |
| Python | Equity management, position sizing and guard logic |
| Reliability | Freshness checks, fallback handling and fail-closed entry guards |
| Observability | Structured CSV events and equity-update diagnostics |
| Testing | Documented offline smoke runner and targeted unit-test commands |
| Current limitations | Fresh execution evidence, clean setup, dependency pinning and full repository hygiene still require verification |

## Offline verification (Windows PowerShell)

Use an isolated test environment, synthetic inputs and no exchange credentials. Do not start live trading. Review the smoke runner and config first to verify that the offline path cannot place orders.

```powershell
$now = (Get-Date).ToUniversalTime().ToString("o")
$snapshot = @{
    account_id="portfolio-demo"; market="USD-M Futures"
    equity=1000; free_margin=900
    positions_count=0; open_orders_count=0; can_trade=$true
    ts_utc=$now
} | ConvertTo-Json -Compress
New-Item -ItemType Directory -Force -Path runtime | Out-Null
Set-Content -Path runtime/mock_snapshot.json -Value $snapshot

# Fresh synthetic snapshot
py -m tools.smoke_runner --config config.yaml --guard_pass --mock_snapshot (Join-Path $PWD "runtime/mock_snapshot.json")

# Missing or stale snapshot
$env:MSE_MOCK_SNAPSHOT_PATH = ""
py -m tools.smoke_runner --config config.yaml --guard_fail

# Startup observability
py -m tools.smoke_runner --config config.yaml --equity_update
```

Expected checks (not newly executed in this documentation update):

- `EQUITY_UPDATE` includes source (SNAPSHOT, CURVE or CONFIG), freshness/fallback flags, drawdown, effective risk percentage and block reason.
- Fresh snapshot produces `LIVE_LITE_GUARD_OK`; missing/stale snapshot produces `LIVE_LITE_GUARD_FAIL` with the applicable reason.
- Blocked risk state produces no OPEN / OPEN_EXECUTED events.
- The smoke run does not alter executed-only `equity_curve.csv` accounting.

## Unit tests

```powershell
py -m unittest tests.test_equity_manager -v
py -m unittest tests.test_no_open_blocked -v
```

These cover freshness, fallback and blocked-open behavior. Record actual test output and commit SHA before reporting pass counts.

## Release readiness

- [ ] Confirm clean installation and pinned dependencies.
- [ ] Reproduce smoke and unit tests without external credentials.
- [ ] Audit source and complete Git history, releases, logs and datasets for secrets, personal information and licensing.
- [ ] Add architecture diagram and synthetic event example.
- [ ] Record independently reproducible results and limitations.

## Repository organization

Follow [FILE_LAYOUT_POLICY.md](docs/organization/FILE_LAYOUT_POLICY.md) and [AGENTS.md](AGENTS.md). Remaining disorder is technical debt, not completed cleanup. Keep runtime, logs and real credentials outside Git. No runtime or trading behavior was changed by this README revision.
