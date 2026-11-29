# Repository layout migration

Paths are relative to the repository root. Revert the layout pull request to restore the previous paths and links.

| Previous path | Current path |
| --- | --- |
| `config.replay.b.yaml` | `config/replay/config.replay.b.yaml` |
| `config.replay.c.yaml` | `config/replay/config.replay.c.yaml` |
| `config.replay.tmp.yaml` | `config/replay/config.replay.tmp.yaml` |
| `config_replay_edge_accept.yaml` | `config/replay/config_replay_edge_accept.yaml` |
| `config_replay_ignore.yaml` | `config/replay/config_replay_ignore.yaml` |
| `config_replay_psy0.yaml` | `config/replay/config_replay_psy0.yaml` |
| `config_replay_psy1.yaml` | `config/replay/config_replay_psy1.yaml` |
| `config_replay_research.yaml` | `config/replay/config_replay_research.yaml` |
| `config_replay_research_baseline.yaml` | `config/replay/config_replay_research_baseline.yaml` |
| `config_replay_strict.yaml` | `config/replay/config_replay_strict.yaml` |
| `config_replay_temp.yaml` | `config/replay/config_replay_temp.yaml` |
| `docs/ACCEPTANCE_QUICK_REF.md` | `docs/acceptance/quick-reference.md` |
| `docs/FIX_TEST_C_REPORT.md` | `docs/history/acceptance/test-c-fix.md` |
| `docs/INTEGRATION_SUITE_FINAL_DELIVERY.md` | `docs/history/acceptance/integration-final-delivery.md` |
| `docs/INTEGRITY_SUITE.md` | `docs/acceptance/integrity-suite.md` |
| `docs/INTEGRITY_SUITE_DELIVERY.md` | `docs/history/acceptance/integrity-delivery.md` |
| `docs/LIVE_lite_BOOTSTRAP_GUIDE.md` | `docs/operations/live-lite-bootstrap.md` |
| `docs/SPEC_AUTONOMY_PACK_v1.md` | `docs/operations/autonomy-spec.md` |
| `docs/STACK_ACCEPTANCE.md` | `docs/acceptance/stack-acceptance.md` |
| `docs/STATS_README.md` | `docs/operations/service-statistics.md` |
| `docs/acceptance.md` | `docs/acceptance/README.md` |
| `docs/ops_24x7.md` | `docs/operations/service-operations.md` |
| `docs/shadow_discovery.md` | `docs/research/shadow-discovery.md` |
| `docs/shadow_eval.md` | `docs/research/shadow-evaluation.md` |
| `docs/shadow_merge.md` | `docs/research/shadow-merge.md` |
| `test.txt` | `tests/fixtures/launcher/test.txt` |
| `tmp_config_missing.yaml` | `tests/fixtures/audit/tmp_config_missing.yaml` |
| `tmp_config_present.yaml` | `tests/fixtures/audit/tmp_config_present.yaml` |
| `tmp_present/run_001/pack_audit_summary.json` | `tests/fixtures/audit/present/run_001/pack_audit_summary.json` |
| `tmp_present/run_001/replay_audit.json` | `tests/fixtures/audit/present/run_001/replay_audit.json` |
| `windows_2023_10.yaml` | `config/windows/windows_2023_10.yaml` |
| `windows_2023_10_01_10.yaml` | `config/windows/windows_2023_10_01_10.yaml` |
| `windows_edge_decay_fast.yaml` | `config/windows/windows_edge_decay_fast.yaml` |
| `windows_edge_decay_mid.yaml` | `config/windows/windows_edge_decay_mid.yaml` |
| `windows_edge_decay_multi.yaml` | `config/windows/windows_edge_decay_multi.yaml` |
| `windows_full.yaml` | `config/windows/windows_full.yaml` |

The root retains the Python import entry points, service launchers, active live configuration example, and dependency manifest. The 20 moved root files are research configurations, date windows, and test fixtures. Run research commands from the repository root so relative data and output paths resolve as before.
