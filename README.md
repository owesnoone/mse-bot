# MSE Bot

**Modular Python USD-M futures trading runtime with equity safety guards, risk policy matrix, shadow evaluation, and deterministic replay.**

`Python 3.9+` · `CCXT` · `Pydantic` · `Pandas` · `Telegram Notifications`

[Architecture](#architecture) · [Quick Start](#quick-start) · [Verification](#verification) · [Project Structure](#project-structure)

---

## Overview

MSE Bot separates market data ingestion, equity state resolution, pre-trade safety gating, risk compression, and replay evaluation into independent Python modules. Before any execution loop starts, the startup guard validates account snapshot freshness, configuration integrity, and equity fallback rules, recording every decision to a structured CSV event journal.

## Architecture

```mermaid
flowchart TD
    Market["Exchange OHLCV & Derivatives Feeds"] --> Signals["Strategy & Shadow Evaluation"]
    Snapshot["Timestamped Account Snapshot"] --> Equity["Equity & Fallback Manager"]
    Equity --> Guard["Pre-Trade Safety Guard"]
    Policy["Risk Policy Matrix"] --> Guard
    Guard --> Runtime["Trading Runtime & Ledger"]
    Signals --> Runtime
    Guard --> Events["Structured Event Journal (CSV)"]
    Runtime --> Events
    Runtime --> Alerts["Telegram Operator Notifications"]
```

| Subsystem | Responsibility | Location |
| --- | --- | --- |
| Core Engine | Equity resolution, risk compression, edge decay, and position guards | [core/](core/) |
| Market Data | CCXT OHLCV feeds and USD-M funding / open-interest collectors | [data/](data/) |
| Accounting & Ledger | Account management, immutable ledger accounting, and balance tracking | [accounting/](accounting/) · [ledger_manager.py](ledger_manager.py) |
| Safety & Runtime | Heartbeat monitoring, pre-live checks, startup guard, and service runner | [runtime/](runtime/) · [tools/](tools/) |
| Replay & Research | Deterministic replay packs, window definitions, and shadow evaluation | [replay/](replay/) · [config/replay/](config/replay/) · [config/windows/](config/windows/) |
| Notifications | Structured Telegram status and incident alerts | [tg/](tg/) · [tg_notify.py](tg_notify.py) |

## Quick Start

### 1. Install dependencies

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Configure

Copy the sample configuration and add your exchange and notification settings locally (never commit credentials):

```sh
cp config.example.yaml config.yaml
```

### 3. Run startup verification and unit tests

The startup verifier and offline regression suite run with Python's standard library and require no network access or exchange keys:

```sh
python3 -m tools.verify_startup
python3 -m unittest \
  tests.test_equity_manager \
  tests.test_edge_decay_full \
  tests.test_guard_exchange_client_selftest \
  tests.test_ledger \
  tests.test_no_open_blocked \
  tests.test_risk_compression \
  tests.test_shadow_discovery \
  tests.test_shadow_merge \
  tests.test_typing_utils -v
```

Expected startup verification output:

```text
MSE Bot | Startup Guard & Equity Verification
LIVE_LITE_GUARD_OK     fresh account snapshot accepted
LIVE_LITE_GUARD_FAIL   ACCOUNT_SNAPSHOT_FAILED | SNAPSHOT_REQUIRED
EQUITY_UPDATE          FALLBACK
```

## Verification

| Check | Coverage |
| --- | --- |
| Equity manager | Fresh snapshots, stale fallback to equity curve, missing snapshot gating, and future-timestamp rejection |
| Startup safety guard | Exchange client self-test, snapshot freshness validation, and fail-closed startup blocking |
| Ledger & risk controls | Ledger accounting invariants, risk compression, no-open blocking, and edge-decay logic |
| Shadow pipeline | Shadow discovery, evaluation, and policy merge workflows |
| Source integrity | AST syntax verification across all tracked Python modules in CI |

Automated checks run on every push and pull request in [CI](.github/workflows/offline-equity.yml) with network access blocked.

## Project Structure

```text
mse-bot/
├── app.py                     # Main application entrypoint
├── config.example.yaml        # Configuration template
├── requirements.txt           # Python dependencies
├── core/                      # Equity, risk, strategy, and safety logic
├── data/                      # Market and derivatives data feeds
├── accounting/                # Ledger and PnL accounting modules
├── runtime/                   # Heartbeat, safety, and log management
├── replay/                    # Deterministic replay engine
├── tg/                        # Telegram bot and notification modules
├── tools/                     # CLI utilities, startup guard, and verification tools
├── config/
│   ├── accounts.yaml          # Account profile mappings
│   ├── replay/                # Replay and research configuration profiles
│   └── windows/               # Replay time-window definitions
├── configs/
│   └── config.lock.json       # Configuration integrity lock
├── scripts/
│   ├── launchers/             # Runtime launcher scripts
│   ├── service/               # Windows service install/start/stop scripts
│   └── checks/                # Local verification and acceptance helpers
├── tests/                     # Unit and regression test suite
└── docs/                      # Architecture, operations, and reference documentation
```

See the [Documentation Index](docs/README.md) for operational guides and technical references.

Maintained by [Vladislav Gubanov](https://github.com/owesnoone).
