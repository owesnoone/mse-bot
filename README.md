# MSE Bot

**A small Python project that demonstrates how a futures bot checks account data before starting and records its decision for inspection.**

`Python 3.10+` · `JSON snapshots` · `CSV events` · `Offline verification`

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

In a disposable checkout, use Python 3.9 or newer for these offline commands. The targeted tests use the standard library and require no API keys. On Windows, replace `python3` with `py -3` if needed.

```sh
python3 -m unittest discover -s tests -p "test_equity_manager.py" -v
python3 -m unittest discover -s tests -p "test_no_open_blocked.py" -v
```

Use a disposable checkout because these tests write local fixtures, and the event test replaces `logs/events_unified.csv`. A production checkout or account export is unnecessary.

### See a guard pass and a guard failure

Run these commands from the disposable checkout. The smoke runner substitutes a fake exchange client. The unused config path makes it use its built-in defaults.

```sh
python3 -c "import json; from datetime import datetime, timezone; from pathlib import Path; Path('fixture.json').write_text(json.dumps(dict(account_id='demo', market='USD-M Futures', equity=1000, free_margin=900, positions_count=0, open_orders_count=0, can_trade=True, ts_utc=datetime.now(timezone.utc).isoformat())), encoding='utf-8')"
python3 -m tools.smoke_runner --config offline-unused.yaml --profile demo --guard_pass --mock_snapshot fixture.json
python3 -m tools.smoke_runner --config offline-unused.yaml --profile demo --guard_fail
python3 -m tools.smoke_runner --config offline-unused.yaml --equity_update
```

Open `logs/events_unified.csv` and look for `LIVE_LITE_GUARD_OK`, `LIVE_LITE_GUARD_FAIL`, and `EQUITY_UPDATE`. The first run uses the synthetic snapshot. The second exercises the missing-snapshot path.

## What the checks prove

| Case | Observed behavior |
| --- | --- |
| Fresh snapshot | Equity uses the snapshot as its source. |
| Stale snapshot | The equity manager can read a valid curve as a fallback. |
| Missing required snapshot | Equity reports fallback rather than a fresh account source. |
| Synthetic event check | The fixture contains an equity update and no OPEN events. This is a logging check. |
| Future timestamp | The proposed fix has a regression test that verifies a future-dated snapshot cannot set the equity source or floor. [Fix and CI](https://github.com/owesnoone/mse-bot/pull/3) |

[Offline CI evidence](https://github.com/owesnoone/mse-bot/actions/runs/46078447209) covers the proposed equity change. Full dependency reproducibility, live exchange behavior, and financial performance remain unverified.

## Project map

| Area | Path |
| --- | --- |
| Equity and decision logic | [core/](core/) |
| Market data | [data/](data/) |
| Offline smoke tooling | [tools/smoke_runner.py](tools/smoke_runner.py) |
| Regression tests | [tests/](tests/) |
| Engineering notes and archived guides | [Documentation index](docs/README.md) |

Maintained by [Vladislav Gubanov](https://github.com/owesnoone). The release review tracks historical files and publication checks. [Release checklist](https://github.com/owesnoone/mse-bot/issues/2)
