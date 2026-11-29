# MSE Bot

**A small Python project that demonstrates how a futures bot checks account data before starting and records its decision for inspection.**

`Python 3.9+ for the demo` · `JSON snapshots` · `CSV events`

[Data flow](#data-flow) · [Run offline](#run-offline) · [What the checks prove](#what-the-checks-prove) · [Project map](#project-map)

## Data flow

```mermaid
flowchart TD
    Market["Exchange OHLCV and derivative data"] --> Signals["Feed and strategy inputs"]
    Snapshot["Timestamped account snapshot"] --> Equity["Equity and fallback calculation"]
    Equity --> Guard["Startup checks and decision"]
    Guard --> Runner["Bot runtime"]
    Signals --> Runner
    Guard --> Events
    Runner --> Events["Structured CSV events"]
```

| Data | Source | Where to inspect it |
| --- | --- | --- |
| Price candles | Exchange OHLCV through CCXT, converted to a timestamp-indexed table | [Market feed](data/feed.py) |
| Funding and open interest | Public Binance USD-M endpoints in the derivatives module | [Derivatives inputs](data/derivatives.py) |
| Account equity | Timestamped account snapshot, then a recorded equity curve or a configured fallback where applicable | [Equity manager](core/equity.py) |
| Guard decisions | The startup guard reports account, configuration, and risk checks | [Guard](tools/live_lite_guard.py) · [Event writer](tools/smoke_runner.py) |
| Demo inputs | Tests write small synthetic snapshots and inspect the resulting state or events | [Equity tests](tests/test_equity_manager.py) |

## Run offline

From the repository root, run the demo with Python 3.9 or newer. It uses the standard library. On Windows, use `py -3` in place of `python3`.

```sh
python3 -m tools.portfolio_demo
python3 -m unittest tests.test_equity_manager -v
```

The demo generates an account snapshot in a temporary directory, passes it to the real startup guard through a mock exchange client, and prints the resulting CSV events. It also runs the same guard with no snapshot and checks equity fallback. It does not use your checkout's account files.

```text
MSE Bot | Synthetic startup journal
LIVE_LITE_GUARD_OK     synthetic snapshot accepted
LIVE_LITE_GUARD_FAIL   ACCOUNT_SNAPSHOT_FAILED | SNAPSHOT_REQUIRED
EQUITY_UPDATE          FALLBACK
```

## What the checks prove

| Case | Observed behavior |
| --- | --- |
| Fresh snapshot | Equity uses the snapshot as its source. |
| Stale snapshot | The equity manager can read a valid curve as a fallback. |
| Missing required snapshot | Equity reports fallback rather than a fresh account source. |
| Offline startup journal | The same guard accepts the synthetic snapshot, rejects a missing one, and records the fallback equity source. |
| Future timestamp | A regression test verifies that a future-dated snapshot cannot set the equity source or floor. [Merged fix](https://github.com/owesnoone/mse-bot/pull/3) |

[Offline CI](https://github.com/owesnoone/mse-bot/actions/workflows/offline-equity.yml) runs the four equity regressions and the startup demo with network access blocked. Full dependency reproducibility, live exchange behavior, and financial performance remain unverified.

## Project map

| Area | Path |
| --- | --- |
| Equity and decision logic | [core/](core/) |
| Market data | [data/](data/) |
| Offline demo and smoke tooling | [Demo](tools/portfolio_demo.py) · [Smoke runner](tools/smoke_runner.py) |
| Regression tests | [tests/](tests/) |
| Engineering notes and archived guides | [Documentation index](docs/README.md) |

Maintained by [Vladislav Gubanov](https://github.com/owesnoone). The release review tracks historical files and publication checks. [Release checklist](https://github.com/owesnoone/mse-bot/issues/2)
