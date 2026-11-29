# Root and runtime cleanup

The portfolio branch removes 52 tracked artifacts from the current tree. The preceding documentation move is listed in the [history index](../history/README.md).

| Area | Treatment |
| --- | --- |
| Root | Removed debugging extracts, saved output, and a stale process lock. Existing launcher, build, import and replay-config paths are retained for callers. |
| Runtime | Removed generated account state, status, cursors and metadata. The Python modules and the two named historical smoke fixtures remain tracked. Generated state is ignored. |
| Source archives | Include the tracked Python modules under `runtime/` and the named smoke fixtures. |
| Remaining layout debt | Replay configs, helper scripts, cached market data and old audit samples still have existing paths. Their callers and distribution rights require review before relocations. |

Revert the cleanup commit to restore the tracked files and archive rules. The removed paths remain in earlier Git revisions. See the [release review](https://github.com/owesnoone/mse-bot/issues/2) for historical distribution.

## Removed paths

- `mse.lock`
- `nohup.out`
- `output.txt`
- `output2.txt`
- `output3.txt`
- `output4.txt`
- `output5.txt`
- `run/mse.lock`
- `runtime/account_snapshot.json`
- `runtime/config_hash.txt`
- `runtime/heartbeat.json`
- `runtime/launcher_status.json`
- `runtime/ledger_cursor_owesnoone.json`
- `runtime/ledger_cursor_test.json`
- `runtime/runtime_state.json`
- `runtime/stack_meta.json`
- `temp_app_rr2.txt`
- `temp_app_vars.txt`
- `temp_cap_block.txt`
- `temp_cfg_risk.txt`
- `temp_cfg_rr.txt`
- `temp_context.txt`
- `temp_dbg.txt`
- `temp_dbg2.txt`
- `temp_decision_block.txt`
- `temp_decision_replay.txt`
- `temp_decision_replay2.txt`
- `temp_equity_top.txt`
- `temp_fn.txt`
- `temp_head.txt`
- `temp_inspect_snippet.txt`
- `temp_inspect_snippet2.txt`
- `temp_log_event_unified.txt`
- `temp_log_event_unified2.txt`
- `temp_log_event_unified3.txt`
- `temp_log_headers.txt`
- `temp_logheaders.txt`
- `temp_logsetup.txt`
- `temp_loop_main.txt`
- `temp_loop_start.txt`
- `temp_loopend.txt`
- `temp_outcome.txt`
- `temp_paper.txt`
- `temp_paths.txt`
- `temp_replay_block.txt`
- `temp_replay_decide.txt`
- `temp_risk2.txt`
- `temp_rp.txt`
- `temp_summary.txt`
- `temp_tail.txt`
- `temp_ts.txt`
- `temp_unified.txt`
