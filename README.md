## Smoke + Unit Tests

### Offline smoke (no exchange)

Smoke не трогает биржу. Пишет события в `events_unified.csv` и проверяет контракт `EquityManager + sizing`.

Guard PASS (fresh snapshot):

```powershell
$now = (Get-Date).ToUniversalTime().ToString("o")
$snapshot = @{
	account_id="owesnoone"; market="USD-M Futures";
	equity=317.23; free_margin=300;
	positions_count=0; open_orders_count=0; can_trade=$true;
	ts_utc=$now
} | ConvertTo-Json -Compress

New-Item -ItemType Directory -Force -Path runtime | Out-Null
Set-Content -Path runtime/mock_snapshot.json -Value $snapshot
$env:MSE_MOCK_SNAPSHOT_PATH = (Join-Path $PWD "runtime/mock_snapshot.json")

py -m tools.smoke_runner --config config.yaml --guard_pass --mock_snapshot (Join-Path $PWD "runtime/mock_snapshot.json")
```

Guard FAIL (missing/stale snapshot):

```powershell
$env:MSE_MOCK_SNAPSHOT_PATH = ""
py -m tools.smoke_runner --config config.yaml --guard_fail
```

Service EQUITY_UPDATE event (startup observability):

```powershell
py -m tools.smoke_runner --config config.yaml --equity_update
```

### What to verify

Открой `events_unified.csv` и проверь:
- `EQUITY_UPDATE` есть и включает:
	- `source` ∈ `SNAPSHOT|CURVE|CONFIG`
	- `is_stale`, `is_fallback`
	- `dd_pct`
	- `risk_pct_effective`
	- `risk_block_reason` (ставится при stale/fallback или require_snapshot блоке)
- Guard события:
	- PASS: `LIVE_LITE_GUARD_OK`
	- FAIL: `LIVE_LITE_GUARD_FAIL` с `SNAPSHOT_REQUIRED` или `SNAPSHOT_STALE`
- При блокировке (`risk_block_reason != None`): нет `OPEN` / `OPEN_EXECUTED`.

### Manual executed-only check

`equity_curve.csv` меняется только через executed trade accounting (ledger polling), не через smoke. Для короткого smoke-запуска кривая не должна меняться, если не запущен полный сервис.

---

## Unit tests (TODO 6)

Запуск:

```powershell
py -m unittest tests.test_equity_manager -v
py -m unittest tests.test_no_open_blocked -v
```

Ожидается:
- `test_equity_manager` покрывает:
	- свежий snapshot → `source=SNAPSHOT`
	- stale snapshot → fallback в `CURVE/CONFIG` с `is_fallback=True`
	- `require_snapshot_for_live_lite=true` + stale/missing → `risk_block_reason` установлен
- `test_no_open_blocked` утверждает:
	- `risk_block_reason` установлен
	- нет попыток `OPEN` когда заблокировано

---

## Path/venv note (Windows)

Если `.venv` путь ломается (WSL смешанные пути), используй:

```powershell
py -m tools.smoke_runner ...
py -m unittest ...
```

---

## VS Code tasks (optional)

Можешь добавить задачи:
- Smoke: Guard PASS
- Smoke: Guard FAIL
- Smoke: EQUITY_UPDATE
- Tests: EquityManager
- Tests: No OPEN blocked

VS Code: run tasks `Smoke:*` then `Tests:*`.
Acceptance: all tasks pass + executed-only check confirms equity_curve unchanged during smoke.

# mse-bot

## Обязательный порядок файлов

Для любого нового файла и любой реорганизации действует [FILE_LAYOUT_POLICY.md](docs/organization/FILE_LAYOUT_POLICY.md) и корневой [AGENTS.md](AGENTS.md): обычные материалы размещаются в тематических каталогах, технические файлы фиксированного пути остаются на месте, переносы выполняются только после проверки ссылок, сборки и команд. **Оставшийся беспорядок — открытый технический долг**, не подтверждённое завершение уборки.
