# OPPA — Reconstructed Harness Behavior (OpenCode V2, pinned 2.7.0)

This document records what we actually observed on the wire when driving `@opencode/cli@2.7.0` (`opencode run --standalone --format json`, isolated `HOME` and workspace) with `probe_lab/mock_llm.py`. It is a behavioral reconstruction from traces, not a source-code map. Every claim below is tied to an observable event in the JSONL trace or to a mock-side control experiment.

## 1. Wire protocol assumptions that had to be corrected

These were bugs in the *probe*, found by running real OpenCode against the first version of the mock. Fixes are in `cases/scenarios.json` (v2) and `probe_lab/mock_llm.py`.

| Finding | Evidence | Fix |
|---|---|---|
| OpenCode sends a **tool-less request** (likely session-title generation) that races the main request and consumed a scripted response step. In all four priority scenarios the script did not play as written, though every run exited 0. | `request` / `response` events showed the scripted tool call swallowed by a side request. | Tool-less bodies get a fixed `oppa-side-reply` stream and do **not** increment the response counter; logged as `side_request` / `side_response`. |
| OpenCode offers `read`, `glob`, `grep`, `shell`, `write`, `edit` — **not** `read_file` / `list_files`. The initial happy path was actually an unknown-tool test. | `tools` list on `/v1/chat/completions` and `tool.execution` errors in tool results. | Canonical scenario tools + per-profile translation (`opencode` vs `oppa`). |
| OpenCode emits parallel tool-call deltas with distinct `index` values; the original mock hardcoded `index: 0`, causing our Python/Rust harnesses to merge parallel calls into one invalid call while still reporting `completed`. | `chained_tool_calls` trace: two calls with `index: 0` collapsed into one. | `enumerate(tool_calls)` for SSE indices; `chained_tool_calls` regression test. |
| A static `X-OPPA-Scenario` header in provider config **overrode `/control/reset`**, so a trace could be named for one scenario while another was served. | Mismatched `scenario` in `run_start` vs `fault_injected` / response contents. | Removed header from config; `/control/reset` is the single source of truth. |

After fixes 1 and 2, all four priority scenarios plus `chained_tool_calls` behaved as scripted in real OpenCode 2.7.0. We independently reproduced this in `traces/oc_*.jsonl`: in every scenario OpenCode emitted exactly 1 tool-less `side_request` (`system` + `user`, ~1.8 KB system prompt; main requests carry a ~22.8 KB system prompt and 11 tools: `edit`, `glob`, `grep`, `question`, `read`, `shell`, `skill`, `subagent`, `websearch`, `write`, `execute`). The first milestone check (`python -m probe_lab.verify_milestone traces/oc_happy_1.jsonl`) passes.

## 2. Observed failure & recovery behaviors

| Fault | Observed harness behavior | Trace signature |
|---|---|---|
| **Malformed tool JSON** | Not executed. A `tool.input-json` error with an input excerpt is returned to the model; the model then re-issues a valid call and finishes. | `fault_injected: malformed_tool_json` → `tool` message with `error_type: tool.input-json` → second tool-bearing request → final answer. |
| **Unknown tool** | Not executed. A `tool.execution` error is returned to the model, which recovers with a known tool. | `tool` message with `error_type: tool.execution` → follow-up tool call → final answer. |
| **HTTP 429** (`Retry-After: 0`) | Retried after ~2 s (its own backoff floor, not just `Retry-After`). Confirmed in `traces/oc_http_429.jsonl`: delay **1.971 s**. | `fault_injected: http_429` → ~2 s gap → next `request`. |
| **Stream cut without `finish_reason`** (mid-arguments, `truncated_sse`) | Partial call marked as an error; retried after ~2 s (`traces/oc_truncated_sse.jsonl`: **2.080 s**). **The retry request holds only system and user messages** — the harness does not keep the partial assistant/tool exchange. | `truncated: true` response → ~2 s gap → `request` whose `roles_per_request` is `["system", "user"]`. |
| **Stream cut after complete, valid `shell` arguments** (`cut_after_full_args`) | The cut-off call was **not** executed; the retried call ran once after **1.889 s**. `marker.txt` has exactly 1 line. This is the key double-execution safety check. | Truncated response with complete `arguments` → retry → `marker.txt` line count = 1. |

**Divergence worth noting:** the naive `reference-py` harness adds a `"Previous response was truncated; please retry."` user message and retries immediately; OpenCode instead waits ~2 s and replays a clean `system` + `user` request. Both avoid double-execution on `cut_after_full_args`. Our Rust harness adopts OpenCode's ~2 s backoff and clean replay (measured 2.011–2.015 s vs OpenCode's 1.889–2.080 s), demonstrating that the reconstruction predicts recovery behavior. See `EVALUATION.md` for the full differential.

## 3. Tool schemas and dispatch

OpenCode 2.7.0 advertises `read{path}`, `glob{pattern}`, `grep{pattern,path}`, `shell{command}`, `write`, `edit`, and others. Our `oppa` profile uses the smaller 4-tool set (`read_file`, `list_files`, `grep`, `run_cmd`) with matching argument schemas. Tool errors become `tool`-role messages returned to the model rather than terminating the run.

## 4. Wiring constraints (for reproducible runs)

- Pin `@opencode/cli@2.7.0`; exact provider config in [README.md](README.md#phase-0-wiring-opencode-v2-to-the-mock).
- Use `opencode run --standalone --format json`, throwaway `HOME` and disposable workspace.
- `--auto` only for scenarios that require it, and only in a disposable directory.
- `/v1/models` is served by the mock but was not requested in the observed runs.
- Tool-less side requests must be excluded from the scenario counter (see §1).

## 5. What remains open

- Long `Retry-After`: is the numeric value honored beyond the ~2 s floor, or capped?
- Persistent 429: after how many attempts / how much elapsed time does OpenCode give up?
- `finish_reason: "length"` arriving mid-tool-call: treated as truncation or as a valid call?
- Context budgeting / compaction: intentionally deferred for v1 (see `BRIEF.md` solo cut-down).
