# OPPA — Differential Evaluation

Wire-observable comparison of OpenCode 2.7.0 against our independent harnesses on the same scripted scenarios.
Only wire-level quantities count for fidelity; self-reported harness events and mock metadata are diagnostics (see `probe_lab/trace.py`).

## Summary per scenario

| Scenario | Harness | Tool-bearing reqs | Side reqs | Roles per request | Tool-result error types | Retries (s) | Faults |
|---|---|---:|---:|---|---|---|---|
| `happy_tool_call` | OpenCode 2.7.0 | 2 | 1 | ['system', 'user']<br>['system', 'user', 'assistant', 'tool'] | `none` | 0 | `none` |
| `happy_tool_call` | reference-py | 2 | 0 | ['user']<br>['user', 'assistant', 'tool'] | `none` | 0 | `none` |
| `malformed_tool_json` | OpenCode 2.7.0 | 3 | 1 | ['system', 'user']<br>['system', 'user', 'assistant', 'tool']<br>['system', 'user', 'assistant', 'tool', 'assistant', 'tool'] | `tool.input-json, tool.input-json` | 0 | `malformed_tool_json` |
| `malformed_tool_json` | reference-py | 3 | 0 | ['user']<br>['user', 'assistant', 'tool']<br>['user', 'assistant', 'tool', 'assistant', 'tool'] | `Error: malformed, Error: malformed` | 0 | `malformed_tool_json` |
| `http_429` | OpenCode 2.7.0 | 3 | 1 | ['system', 'user']<br>['system', 'user']<br>['system', 'user', 'assistant', 'tool'] | `none` | 1.971 | `http_429` |
| `http_429` | reference-py | 3 | 0 | ['user']<br>['user']<br>['user', 'assistant', 'tool'] | `none` | 0.006 | `http_429` |
| `truncated_sse` | OpenCode 2.7.0 | 3 | 1 | ['system', 'user']<br>['system', 'user']<br>['system', 'user', 'assistant', 'tool'] | `none` | 2.08 | `truncated_sse` |
| `truncated_sse` | reference-py | 3 | 0 | ['user']<br>['user', 'user']<br>['user', 'user', 'assistant', 'tool'] | `none` | 0.007 | `truncated_sse` |
| `cut_after_full_args` | OpenCode 2.7.0 | 3 | 1 | ['system', 'user']<br>['system', 'user']<br>['system', 'user', 'assistant', 'tool'] | `none` | 1.889 | `cut_after_full_args` |
| `cut_after_full_args` | reference-py | 3 | 0 | ['user']<br>['user', 'user']<br>['user', 'user', 'assistant', 'tool'] | `none` | 0.008 | `cut_after_full_args` |

## Structural checks: OpenCode 2.7.0 vs reference-py

| Scenario | same_tool_bearing_request_count | same_roles_per_request | same_tool_result_error_types | same_retry_count | same_faults_injected | same_side_request_count |
|---|---|---|---|---|---|---|
| `happy_tool_call` | PASS | DIFF | PASS | PASS | PASS | DIFF |
| `malformed_tool_json` | PASS | DIFF | DIFF | PASS | PASS | DIFF |
| `http_429` | PASS | DIFF | PASS | PASS | PASS | DIFF |
| `truncated_sse` | PASS | DIFF | PASS | PASS | PASS | DIFF |
| `cut_after_full_args` | PASS | DIFF | PASS | PASS | PASS | DIFF |

## Disk side effect (`cut_after_full_args`)

`shell {"command": "echo ran >> marker.txt"}` arrives complete, then the stream is cut without `finish_reason` or `[DONE]`.
- OpenCode 2.7.0: `marker.txt` = 1 line (cut-off call not executed; retry ran once).
- reference-py: `marker.txt` = 1 line (verified by `test_cut_after_full_args_disk_side_effect`).

## Known structural divergences (intentional / open)

- **Side requests:** OpenCode emits a tool-less title-generation request; our harnesses do not. Excluded from the scripted step counter, counted separately in `side_requests`.
- **System prompt & roles:** OpenCode prepends a `system` message; our harnesses start with `user`. `roles_per_request` therefore differs in shape.
- **Truncated-stream recovery:** OpenCode replays a clean `system` + `user` request. `reference-py` appends a `"Previous response was truncated; please retry."` user message; the Rust harness replays its clean message vector unchanged (evidence-based reconstruction). Both avoid double-execution.
- **429 backoff:** OpenCode waits ~2 s even for `Retry-After: 0`. `reference-py` waits `min(Retry-After, 1.0)` = 0 s; the Rust harness uses a `max(2.0)` s floor to match the observed behavior.
