# OPPA

**How do agent harnesses fail, and recover, when the model or API misbehaves?**

OPPA is a small research project that reverse engineers an LLM agent harness's *behavior* (starting with OpenCode V2), using a deterministic fault-injection mock LLM server, and then builds an independent Rust harness to test the reconstructed model of that behavior. See [BRIEF.md](BRIEF.md) for the full project brief, scope, timeline, and ethics notes.

> **Status (Phase 1):** the Python probe lab is implemented and tested. The Rust independent harness is scaffolded but requires a Rust toolchain (`cargo`) to build; it has not been compiled here yet.

## Idea in one paragraph

Instead of disassembling binaries, we probe the harness through an OpenAI-compatible mock LLM server whose responses are fully scripted. We inject faults (malformed tool JSON, unknown tools, HTTP 429/500, truncated streams, oversized outputs) and record structural traces of how the harness reacts and recovers. Those traces give us an evidence-backed architectural reconstruction, and our own Rust harness is the way we verify we understood the behavior.

## Repository layout

```
.
├── BRIEF.md                   # Full project brief (share this)
├── ARCHITECTURE.md            # Reconstructed behavior + evidence (Phase 2)
├── EVALUATION.md              # Differential results (Phase 4)
├── cases/scenarios.json       # Declarative scripted responses + fault injection
├── probe_lab/
│   ├── mock_llm.py            # FastAPI OpenAI-compatible streaming mock server
│   ├── reference_harness.py   # Minimal Python agent loop (lab validation / baseline)
│   ├── trace.py               # Shared JSONL trace format, summarizer, comparison
│   ├── analyze.py             # CLI for summaries, structural diff reports, charts
│   └── test_lab.py            # End-to-end pytest suite
├── mini-harness/              # Independent Rust harness (Phase 3)
└── traces/                    # Generated JSONL traces (redacted structural metadata)
```

Traces store **structural metadata only** (message roles, byte lengths, tool names, fault types) — never raw prompts or file contents — and secret-like strings are redacted on write.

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

Available scenarios: `happy_tool_call`, `chained_tool_calls`, `malformed_tool_json`, `unknown_tool`, `http_429`, `http_500`, `truncated_sse`, `oversized_output`.

Select a scenario for any harness via header `X-OPPA-Scenario`, query `?scenario=...`, or set it once with `POST /control/reset {"scenario": "...", "run_id": "..."}`. Control endpoints: `/control/status`, `/control/reset`, `/control/event`.

## Phase 0: wiring OpenCode V2 to the mock

Before recording real OpenCode traces:

1. Pin an exact OpenCode V2 version in this README and snapshot its published OpenAPI spec (V2 server routes live under `/api/`; confirm the exact spec URL rather than assuming a path).
2. Configure a custom OpenAI-compatible provider (per the [V2 providers guide](https://opencode.ai/v2/docs/providers/)) in `opencode.jsonc`, for example:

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
      "headers": { "X-OPPA-Scenario": "happy_tool_call" },
      "models": { "mock": { "name": "OPPA Mock", "capabilities": { "tools": true } } }
    }
  }
}
```

   Config changes reload automatically on save (no restart). Change `X-OPPA-Scenario` to switch faults, or use `POST /control/reset {"scenario": "...", "run_id": "..."}` to pin the scenario and trace filename. Set `OPPA_API_KEY=dummy` when launching the OpenCode service if the `env` entry is required.
3. Run a few throwaway sessions with `OPENCODE_LOG_LEVEL=DEBUG` and inspect `~/.local/share/opencode/log/opencode.log` (`role=server`).
4. Redact secrets and sensitive prompts before saving or sharing anything.

## Independent implementation, not strict clean-room

The same people read OpenCode's source/docs and write OPPA's implementation, so this is an **independent reimplementation**, not strict clean-room (which would separate source readers from writers). AI assistants including OpenCode may be used to write our code and docs; all committed code is authored for this project and no OpenCode source files are copied verbatim. See [BRIEF.md](BRIEF.md#ai-assistance-policy-set-this-before-starting-especially-if-graded).
