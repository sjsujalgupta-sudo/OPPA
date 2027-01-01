# OPPA Structural Trace Comparison

- **reference-py/happy** vs **reference-py/malformed**

## Wire-level structural checks

| Check | Result |
|---|---|
| same_tool_bearing_request_count | DIFF |
| same_roles_per_request | DIFF |
| same_tool_result_error_types | DIFF |
| same_retry_count | PASS |
| same_faults_injected | DIFF |
| same_side_request_count | PASS |

## Wire-level metrics

| Metric | reference-py/happy | reference-py/malformed |
|---|---:|---:|
| tool_bearing_requests | 2 | 3 |
| side_requests | 0 | 0 |
| tool_result_requests | 1 | 2 |
| retry_count | 0 | 0 |
| max_request_bytes | 8873 | 9177 |
| duration_s | 0.022 | 0.033 |

### Tool-result error types on the wire
- reference-py/happy: `none`
- reference-py/malformed: `Error: malformed, Error: malformed`

### Retry delays (seconds after injected fault)
- reference-py/happy: `[]`
- reference-py/malformed: `[]`

### Roles per request
- reference-py/happy: `[['user'], ['user', 'assistant', 'tool']]`
- reference-py/malformed: `[['user'], ['user', 'assistant', 'tool'], ['user', 'assistant', 'tool', 'assistant', 'tool']]`

## Diagnostics (not used for fidelity)

These are self-reported by our harness or emitted by the mock; OpenCode does not emit them.

| Diagnostic | reference-py/happy | reference-py/malformed |
|---|---:|---:|
| diag_tool_calls_emitted | 1 | 2 |
| diag_truncated_responses | 0 | 0 |
| diag_tool_execs | 1 | 2 |
| diag_tool_exec_errors | 0 | 1 |
| diag_malformed_tool_args | 0 | 1 |
| diag_context_trims | 0 | 0 |
| diag_harness_errors | 0 | 0 |

## Faults injected

- reference-py/happy: `none`
- reference-py/malformed: `malformed_tool_json`

Side effects on disk (e.g. `marker.txt` line count in `cut_after_full_args`) are measured separately.
