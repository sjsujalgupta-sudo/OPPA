# OPPA Structural Trace Comparison

- **reference-py/happy** vs **reference-py/malformed**
- **Structural agreement:** 14%

## Structural checks

| Check | Result |
|---|---|
| same_faults_injected | DIFF |
| same_request_count | DIFF |
| same_response_count | DIFF |
| same_role_sequence | DIFF |
| same_tool_call_count | DIFF |
| same_tool_exec_count | DIFF |
| same_truncation_count | PASS |

## Metrics

| Metric | reference-py/happy | reference-py/malformed |
|---|---:|---:|
| requests | 2 | 3 |
| responses | 2 | 3 |
| tool_calls_emitted | 1 | 2 |
| malformed_tool_args | 0 | 1 |
| tool_execs | 1 | 2 |
| tool_exec_errors | 0 | 1 |
| context_trims | 0 | 0 |
| harness_errors | 0 | 0 |
| truncated_responses | 0 | 0 |
| max_request_bytes | 5880 | 6184 |
| duration_s | 0.02 | 0.025 |

## Role sequence

- reference-py/happy: `user -> assistant -> tool`
- reference-py/malformed: `user -> assistant -> tool -> assistant -> tool`

## Faults injected

- reference-py/happy: `none`
- reference-py/malformed: `malformed_tool_json`

> Structural fidelity only. Scripted responses cannot measure real-world tool success rates.
