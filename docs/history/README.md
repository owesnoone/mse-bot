# Historical engineering notes

| Topic | Entry point |
| --- | --- |
| Integration and acceptance suite | [Integration index](acceptance/integration-index.md) |
| Windows and WSL launcher | [Launcher index](launcher/index.md) |
| Guard and operations notes | [Guard status](operations/guard-status.md) |
| Maintenance and bug fixes | [Launcher status detection](maintenance/launcher-status-detection.md) · [Run metadata](maintenance/read-run-meta.md) |

## Repository layout review

The reviewed tree had **121 root files**, including 23 historical Markdown documents now grouped here. Active scripts, configurations, and imports retain their paths because they are used by launch and test commands. Tracked runtime files, caches, and temporary outputs are still a separate cleanup and release-review item. Some runtime locations also contain Python modules, so deleting a whole directory would break imports.

| Previous path | Current path |
| --- | --- |
| `00_START_HERE.md` | [`docs/history/acceptance/integration-start-here.md`](../../docs/history/acceptance/integration-start-here.md) |
| `CAPSTONE_DELIVERY.md` | [`docs/history/acceptance/integration-capstone-delivery.md`](../../docs/history/acceptance/integration-capstone-delivery.md) |
| `DELIVERY_COMPLETE.md` | [`docs/history/acceptance/integration-delivery.md`](../../docs/history/acceptance/integration-delivery.md) |
| `INDEX.md` | [`docs/history/acceptance/integration-index.md`](../../docs/history/acceptance/integration-index.md) |
| `INTEGRATION_SUITE_VERDICT.md` | [`docs/history/acceptance/integration-verdict.md`](../../docs/history/acceptance/integration-verdict.md) |
| `QUICK_REFERENCE.md` | [`docs/history/acceptance/integration-quick-reference.md`](../../docs/history/acceptance/integration-quick-reference.md) |
| `LAUNCHER_COMPLETE.md` | [`docs/history/launcher/final-summary.md`](../../docs/history/launcher/final-summary.md) |
| `LAUNCHER_DELIVERY.md` | [`docs/history/launcher/delivery.md`](../../docs/history/launcher/delivery.md) |
| `LAUNCHER_IMPLEMENTATION.md` | [`docs/history/launcher/implementation.md`](../../docs/history/launcher/implementation.md) |
| `LAUNCHER_INDEX.md` | [`docs/history/launcher/index.md`](../../docs/history/launcher/index.md) |
| `LAUNCHER_MANIFEST.md` | [`docs/history/launcher/manifest.md`](../../docs/history/launcher/manifest.md) |
| `LAUNCHER_README.md` | [`docs/history/launcher/overview.md`](../../docs/history/launcher/overview.md) |
| `ONE_CLICK_LAUNCHER.md` | [`docs/history/launcher/one-click-launcher.md`](../../docs/history/launcher/one-click-launcher.md) |
| `PHASE2_IMPLEMENTATION_SUMMARY.md` | [`docs/history/launcher/phase-2-stack-aware-launcher.md`](../../docs/history/launcher/phase-2-stack-aware-launcher.md) |
| `QUICKSTART_LAUNCHER.md` | [`docs/history/launcher/quick-start.md`](../../docs/history/launcher/quick-start.md) |
| `START_HERE_LAUNCHER.md` | [`docs/history/launcher/start-here.md`](../../docs/history/launcher/start-here.md) |
| `LIVE_LITE_GUARD_FINAL_STATUS.md` | [`docs/history/operations/guard-status.md`](../../docs/history/operations/guard-status.md) |
| `LIVE_LITE_GUARD_INTEGRATION.md` | [`docs/history/operations/guard-integration.md`](../../docs/history/operations/guard-integration.md) |
| `LIVE_LITE_GUARD_USAGE.md` | [`docs/history/operations/guard-reference.md`](../../docs/history/operations/guard-reference.md) |
| `YOUR_PATH_TO_FIRST_TRADE.md` | [`docs/history/operations/original-first-run-guide.md`](../../docs/history/operations/original-first-run-guide.md) |
| `ops_24x7.md` | [`docs/history/operations/automation-pack.md`](../../docs/history/operations/automation-pack.md) |
| `BUGFIX_STATUS_DETECTION.md` | [`docs/history/maintenance/launcher-status-detection.md`](../../docs/history/maintenance/launcher-status-detection.md) |
| `HOTFIX_READ_RUN_META.md` | [`docs/history/maintenance/read-run-meta.md`](../../docs/history/maintenance/read-run-meta.md) |

Revert the layout commit to restore the previous paths and their links together.
