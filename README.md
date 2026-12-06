<div align="center">
  <img src="docs/branding/mse-bot-logo-bw.png" width="144" alt="MSE Bot monochrome MB monogram">
  <h1>MSE Bot</h1>
  <p><strong>Modular Python USD-M futures trading runtime with equity safety guards, risk policy matrix, shadow evaluation, and deterministic replay</strong></p>
  <p><code>Python 3.12</code> · <code>CCXT</code> · <code>Pydantic</code> · <code>Pandas</code> · <code>Telegram Notifications</code></p>
  <p><a href="https://owesnoone.github.io/mse-bot/">Live Page ↗</a> · <a href="#architecture">Architecture</a> · <a href="#quick-start">Quick Start</a> · <a href="#verification">Verification</a> · <a href="#project-structure">Project Structure</a></p>
</div>

---

MSE Bot separates market data ingestion, equity state resolution, pre-trade safety gating, risk compression, and replay evaluation into independent Python modules. The LIVE-lite startup guard checks account freshness, ordinary and conditional orders, and configuration integrity before the service starts execution. Guard decisions are recorded in a structured CSV event journal.

![MSE Bot visual cover — Modular Python USD-M Futures Runtime](site/og-card.png)

## Key Capabilities

| Area | Architecture |
| --- | --- |
| **Equity & Fallback Manager** | Resolves live account snapshots, handles stale-data fallback to the equity curve, blocks on missing snapshots, and rejects future timestamps. |
| **LIVE-Lite Pre-Trade Safety Guard** | Runs exchange client self-tests, config lock integrity checks (`config.lock.json`), and fail-closed startup gating before placing orders. |
| **Risk Policy Matrix & Ledger** | Enforces risk compression, no-open blocking, edge-decay controls, and immutable accounting invariants across fills. |
| **Deterministic Replay & Shadow** | Replays cached BTC/USDT OHLCV windows offline with zero exchange access and runs shadow discovery/evaluation pipelines. |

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
python -m pip install -r requirements.txt
python -m tools.run_service --help
```

On Windows PowerShell, activate the environment with `.venv\Scripts\Activate.ps1`.

### 2. Configure

Copy the sample configuration and add your exchange and notification settings locally (never commit credentials):

```sh
cp config.example.yaml config.yaml
```

### 3. Check an account snapshot

Check a local JSON snapshot without calling the exchange:

```sh
python -m tools.check_account /path/to/account-snapshot.json
```

The result includes a JSON status and reason codes. Exit code **0** means the snapshot passed, **1** means the checks blocked, and **2** means invalid input. The checker requires a recent timezone-aware snapshot, confirmed trading permission, and zero positions and orders.

The read-only account probe can save the exchange snapshot to an ignored local file. Create a local config lock for the same profile and configuration before running the probe:

```sh
python -m tools.config_integrity --config config.yaml --profile my-profile --lock_path runtime/config.lock.json --update --verify
python -m tools.run_service --config config.yaml --profile my-profile --lock_path runtime/config.lock.json --account_probe --snapshot-out runtime/account_snapshot.json
python -m tools.check_account runtime/account_snapshot.json
```

Run `python -m tools.verify_startup` for the isolated startup regression on generated data.

### 4. Replay cached market data

The included BTC/USDT candles can be replayed from a clean checkout without exchange access. After installing the dependencies, run:

```sh
python -m tools.replay --config config/replay/config_replay_research.yaml --symbol BTC/USDT --from 2023-10-01 --to 2023-10-03 --offline --out logs/replay/october-2023
```

Read the decisions, equity curve, and audit verdict in the output directory. The selected configuration uses paper execution during replay. Offline mode stops if a required cache is missing.

## Verification

| Check | Coverage | Workflow |
| --- | --- | --- |
| Equity manager | Fresh snapshots, stale fallback to equity curve, missing snapshot gating, and future-timestamp rejection | [offline-equity.yml](.github/workflows/offline-equity.yml) |
| Startup safety guard | Exchange client self-test, snapshot freshness validation, and fail-closed startup blocking | [offline-equity.yml](.github/workflows/offline-equity.yml) |
| Ledger & risk controls | Ledger accounting invariants, risk compression, no-open blocking, and edge-decay logic | [offline-equity.yml](.github/workflows/offline-equity.yml) |
| Shadow pipeline | Shadow discovery, evaluation, and policy merge workflows | [offline-equity.yml](.github/workflows/offline-equity.yml) |
| Hosting isolation & AST | GitHub Pages-only enforcement (`owesnoone.github.io`), branding integrity, and Python AST verification | [github-pages.yml](.github/workflows/github-pages.yml) |

[CI](.github/workflows/offline-equity.yml) installs the pinned dependencies and verifies startup and account checks on Windows and Ubuntu with network access blocked during tests. The [release review](https://github.com/owesnoone/mse-bot/issues/2) tracks live integration and historical distribution.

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
├── site/                      # GitHub Pages showcase (https://owesnoone.github.io/mse-bot/)
├── tests/                     # Unit and regression test suite
└── docs/                      # Architecture, branding, operations, and reference documentation
```

Windows launchers are in `scripts/launchers/` and Windows service commands are in `scripts/service/`. Update shortcuts that point to the former root paths. The launcher resolves its default checkout path relative to `launcher/launcher.ini`.

See the [Documentation Index](docs/README.md) for operational guides and technical references.

Maintained by [Vladislav Gubanov](https://github.com/owesnoone).
