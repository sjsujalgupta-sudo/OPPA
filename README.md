# OPPA

**How do agent harnesses fail, and recover, when the model or API misbehaves?**

OPPA is a solo personal research project that reverse engineers an LLM agent harness's *behavior* (starting with OpenCode V2), using a deterministic fault-injection mock LLM server, and then builds an independent Rust harness to test the reconstructed model of that behavior. See [BRIEF.md](BRIEF.md) for the full project brief, scope, timeline, and ethics notes.

> **Status:** Phases 1–4 complete for the solo scope. Python probe lab: 16/16 tests pass. Real `@opencode/cli@2.7.0` traces recorded for all 5 scenarios (first milestone PASS). Independent Rust `mini-harness` compiles cleanly with zero warnings and passes the same 5 scenarios; differential results in [EVALUATION.md](EVALUATION.md), behavioral reconstruction in [ARCHITECTURE.md](ARCHITECTURE.md). Next: the recursive self-hosting milestone (see below).

## Idea in one paragraph

Instead of disassembling binaries, we probe the harness through an OpenAI-compatible mock LLM server whose responses are fully scripted. We inject faults (malformed tool JSON, unknown tools, HTTP 429/500, truncated streams, oversized outputs) and record structural traces of how the harness reacts and recovers. Those traces give us an evidence-backed architectural reconstruction, and our own Rust harness is the way we verify we understood the behavior.

**Recursive hook:** *"I used OpenCode to build its own kind of harness."* The eventual goal is for OpenCode (with a real model) to write the Rust harness; the mock and test suite stay off-limits to that building agent so it cannot pass by weakening the referee. The project finishes with the Rust harness making a small, tested change to its own code ("self-hosting"). Note: the current `mini-harness` was authored by the project's coding agent (with Claude's review), so for a strict provenance claim we will start a fresh OpenCode-authored harness with the mock/tests held back as the referee.

## Repository layout

```
.
├── BRIEF.md                   # Full project brief (share this)
├── ARCHITECTURE.md            # Reconstructed behavior + evidence
├── EVALUATION.md              # Differential results (Phase 4)
├── cases/scenarios.json       # Declarative scripted responses + fault injection
├── probe_lab/
│   ├── mock_llm.py            # FastAPI OpenAI-compatible streaming mock server
│   ├── reference_harness.py   # Minimal Python agent loop (lab validation / baseline)
│   ├── trace.py               # Shared JSONL trace format, wire-level summarizer, comparison
│   ├── analyze.py             # CLI for summaries, structural diff reports, charts
│   ├── compare_all.py         # Generates EVALUATION.md from paired scenario traces
│   ├── verify_milestone.py    # Automated check for the OpenCode-to-mock wiring
│   └── test_lab.py            # End-to-end pytest suite
├── mini-harness/              # Independent Rust harness (Phase 3)
├── scripts/                   # Reproducible runners (OpenCode V2 and Rust harness)
└── traces/                    # Generated JSONL traces (redacted structural metadata)
```

Traces store **structural metadata only** (message roles, byte lengths, tool names, error types) — never raw prompts or file contents — and secret-like strings are redacted on write.

## Quickstart (Python probe lab)

Requires Python 3.11+ with `fastapi`, `uvicorn`, `httpx`, `pytest`, `pandas`, `matplotlib`.

```powershell
# 1. Run the end-to-end test suite (drives mock + reference harness in-process)
python -m pytest probe_lab/test_lab.py -q

# 2. Start the mock LLM server
python -m uvicorn probe_lab.mock_llm:app --host 127.0.0.1 --port 8765

# 3. In another terminal, run a scripted scenario
python -m probe_lab.reference_harness --scenario happy_tool_call --run-id demo_happy
python -m probe_lab.reference_harness --scenario malformed_tool_json --run-id demo_malformed

# 4. Compare two traces structurally
python -m probe_lab.analyze traces/demo_happy.jsonl traces/demo_malformed.jsonl --report EVALUATION.md --chart traces/comparison.png
```

**Priority scenarios (4):** `happy_tool_call`, `malformed_tool_json`, `http_429`, `truncated_sse`, plus `cut_after_full_args` (does a cut stream cause a side effect to run twice?). Also available as a superset: `chained_tool_calls`, `unknown_tool`, `http_500`, `oversized_output`.

Select a scenario **only** with `POST /control/reset {"scenario": "...", "run_id": "...", "profile": "opencode"|"oppa"}`. Profiles translate canonical scenario tools into the tool names each harness actually offers:

| Canonical | `opencode` profile | `oppa` profile |
|---|---|---|
| `read` | `read{path}` | `read_file{path}` |
| `glob` | `glob{pattern}` | `list_files{path}` |
| `grep` | `grep{pattern,path}` | `grep{pattern,path}` |
| `shell` | `shell{command}` | `run_cmd{command}` |

Control endpoints: `GET /control/status`, `POST /control/reset`, `POST /control/event`, `GET /v1/models`.

Tool-less requests (e.g. OpenCode's session-title generation) receive a fixed `oppa-side-reply` and **do not** advance the scripted response counter; they are logged as `side_request` / `side_response` events.

## Phase 0: wiring OpenCode V2 to the mock

Pin **`@opencode/cli@2.7.0`**. Configure a custom OpenAI-compatible provider (per the [V2 providers guide](https://opencode.ai/v2/docs/providers/)) in `opencode.jsonc`:

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "model": "oppa/mock",
  "providers": {
    "oppa": {
      "name": "OPPA Mock",
      "env": ["OPPA_API_KEY"],
      "package": "@opencode/ai/providers/openai-compatible",
      "settings": { "baseURL": "http://127.0.0.1:8765/v1" },
      "models": { "mock": { "name": "OPPA Mock", "capabilities": { "tools": true } } }
    }
  }
}
```

Do **not** put `X-OPPA-Scenario` in the provider headers: a header would override `/control/reset` and let a trace be named for one scenario while another is served. Select the scenario with `/control/reset` before each run; the mock defaults to `profile: opencode`.

Run OpenCode with `--standalone`, a throwaway `HOME` and a disposable workspace containing `README.md`:

```powershell
# One command: prepares throwaway HOME/workspace, calls /control/reset, runs OpenCode,
# and saves its --format json output to traces/<run_id>.stdout.jsonl
.\scripts\run_opencode.ps1 -Scenario happy_tool_call -RunId oc_happy_1
```

Set `OPENCODE_LOG_LEVEL=DEBUG` and inspect the throwaway `HOME`'s logs (`role=server`) if a run misbehaves. Use `--auto` only for scenarios that need it, in a disposable directory. Redact secrets and sensitive prompts before saving or sharing anything.

### First milestone (wiring check) — PASS

`traces/oc_happy_1.jsonl` was recorded through real OpenCode 2.7.0. Reproduce the check:

```powershell
python -m probe_lab.verify_milestone traces/oc_happy_1.jsonl
```

It asserts: **two tool-bearing requests**, the **second request carries the README text in a `tool` message** (`role: "tool"`, `tool_call_id: call_happy_1`), no injected faults, and tool-less side requests logged separately without consuming a step. Real OpenCode traces for all 5 priority/fault scenarios are in `traces/oc_*.jsonl`, with the differential summary in [EVALUATION.md](EVALUATION.md).

## Fidelity metric

Structural comparison uses **wire-observable quantities only** (`probe_lab/trace.py`): tool-bearing request count, roles per request, tool-result error types, retry count and delay, injected faults, side-request count, and disk side effects (e.g. `marker.txt` line count in `cut_after_full_args`). Self-reported harness events (`tool_exec`, `harness_error`) and mock metadata (`truncated_responses`, `tool_calls_emitted`) are kept as **diagnostics**, never as fidelity checks. There is no single agreement percentage.

## Independent Rust harness

`mini-harness/` implements the reconstructed loop in Rust (4 tools, SSE tool-call deltas keyed by `index`, HTTP retry, malformed-JSON error feedback, truncated-stream clean replay, ~2 s 429 backoff). Build and record the same 5 scenarios:

```powershell
cd mini-harness
cargo build --release
cd ..
.\scripts\run_rust.ps1
python -m probe_lab.compare_all --output EVALUATION.md
```

On Windows without MSVC Build Tools, the GNU toolchain works: `rustup toolchain install stable-x86_64-pc-windows-gnu --profile minimal` plus a MinGW `gcc`/`dlltool` on `PATH` (e.g. WinLibs UCRT).

## Independent implementation, not strict clean-room

The same person reads OpenCode's source/docs and writes OPPA's implementation, so this is an **independent reimplementation**, not strict clean-room (which would separate source readers from writers). AI assistants including OpenCode and Claude are used freely to write code, docs, and analysis; all committed code is authored for this project and no OpenCode source files are copied verbatim. See [BRIEF.md](BRIEF.md#ai-assistance-policy).
