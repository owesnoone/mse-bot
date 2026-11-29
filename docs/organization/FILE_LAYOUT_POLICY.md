# Repository Layout Policy

Every tracked file in MSE Bot belongs to a single canonical directory based on its function.

| Category | Canonical Location |
| --- | --- |
| Core Python packages & runtime entrypoints | `core/`, `data/`, `accounting/`, `runtime/`, `replay/`, `tg/`, `accounts/`, `exchanges/`, `utils/`, and fixed root entrypoints (`app.py`, `exchange_client.py`, `account_manager.py`, `ledger_manager.py`, `policy_matrix.py`, `tg_notify.py`, `check_zero_state.py`) |
| Configuration & replay definitions | `config/` (`accounts.yaml`, `replay/`, `windows/`), `configs/config.lock.json`, `config.example.yaml` |
| CLI tools & verification utilities | `tools/` |
| Launcher, service & check scripts | `scripts/launchers/`, `scripts/service/`, `scripts/checks/` |
| Unit tests & fixtures | `tests/` |
| Documentation | `docs/` (`operations/`, `acceptance/`, `research/`, `organization/`, `history/`) |
| Runtime logs, outputs & secrets | Local gitignored paths only; never committed |

## Contribution Guidelines

1. Place new modules, configs, scripts, and documents directly in their canonical directory rather than the repository root.
2. Before moving or renaming any script or module, verify all imports, relative paths, and CI workflows.
3. Keep credentials, exchange keys, and runtime outputs strictly out of Git.
4. Run `python3 -m tools.verify_startup` and the offline unit test suite before merging changes.
