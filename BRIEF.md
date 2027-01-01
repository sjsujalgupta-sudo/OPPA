# Project Brief: How Do Agent Harnesses Fail and Recover?

**One-line pitch:** Use an existing AI coding agent (OpenCode V2) as both the *subject* and the *assistant* to reconstruct its own agent-loop behavior, then build an independent Rust harness that reproduces the observed fault-handling behavior — with a Python fault-injection probe lab to prove it quantitatively.

**Guiding research question:** *How do agent harnesses fail, and recover, when the model or API misbehaves?* The self-referential "OpenCode studying OpenCode" angle is the hook; failure and recovery is the actual subject matter.

**Context:** solo, personal project (no team, no grading). Therefore: no clean-room team split, no assessment-related disclosure requirements. Aim for a focused, finished artifact (~3–4 weekends) rather than the full 5–7 weekend team scope.

---

## 1. Background

An **LLM harness** (or "agent harness") is the software wrapped around a language model that turns it into a usable agent: it assembles prompts, defines and dispatches tools, streams responses, parses tool calls, manages context/compaction, enforces permissions, retries on failure, and maintains sessions. Harnesses like Claude Code, Cursor, Cline, Codex CLI, Aider, and OpenCode are among the most popular AI tools today, but their internal behavior is rarely documented in detail.

Most "reverse engineering" projects target a binary or a file format. This project targets **behavior and architecture** instead — which is more relevant to modern AI software and much more tractable for a small team.

## 2. Core idea (and the meta twist)

The subject is **OpenCode V2's harness**. Two things make this unusually practical and memorable:

1. **It is inspectable by design.** OpenCode V2 is client/server: the TUI connects to a background service that owns sessions, configuration, plugins, permissions, and tool execution. V2 server routes live under `/api/`, with a published OpenAPI spec (exact URL/pin to be confirmed in Phase 0), structured debug logs (`~/.local/share/opencode/log/opencode.log`, `OPENCODE_LOG_LEVEL=DEBUG`), a plugin hook system, and a documented config model (agents, tools, commands, skills, MCP, permissions). So we have *ground truth* from APIs, logs, and source — no obfuscation, no guessing through a proxy.
2. **The recursion is the point.** We use OpenCode itself to write the analysis tools, probe scripts, and clean-room implementation that model OpenCode's own harness. Then we run both on identical inputs and compare traces. It is a self-referential study: *an agent harness reconstructing itself*.

If the group wants a strictly **closed-source** target later, the same probe/analysis pipeline can be pointed at a commercial harness (e.g. Claude Code via a local proxy or `ANTHROPIC_BASE_URL`); see §10.

## 3. What we are actually reverse engineering (research questions)

Not "crack the app" — we are answering concrete architectural questions:

- **Session & message model:** How is a session structured? How are user messages, assistant messages, tool results, and system/instruction context represented and ordered?
- **Prompt assembly:** Which pieces are injected into a request (agent definitions, skills, instructions, references, tool schemas, environment context), and how do they changes across turns?
- **Tool dispatch loop:** How are tool calls parsed from streamed responses, validated against permissions, executed, and fed back to the model? What happens on malformed tool calls or tool errors?
- **Context management:** How does context grow per turn? When/how does compaction or truncation happen? What is the token overhead of the harness itself?
- **Extensibility boundaries:** What can plugins/hooks observe or transform, and where does the harness draw the line between client, server, and provider?
- **Failure behavior:** Retries, streaming interruptions, rate limits, timeouts.

These become testable hypotheses, each verified against logs/API traces and then encoded in our own implementation.

## 4. Scope

**In scope**
- An **independent reimplementation** of a single-agent, single-provider CLI harness: `prompt → model → tool call → execute → result → repeat`. (Not strict "clean-room": the same people read OpenCode's source/docs and write the implementation. If graded work requires strict clean-room, split the team into a source-reading group and a writing group with separate OpenCode sessions.)
- 3–5 local tools (`read_file`, `list_files`, `grep`, `run_cmd`) with basic permission gating and timeouts.
- Streaming responses (SSE), structured JSONL tracing of every turn.
- Context budgeting and a simple compaction/truncation policy.
- Python lab: deterministic mock LLM server, trace analyzer, differential test suite, charts.
- A written architecture reconstruction document (`ARCHITECTURE.md`) describing the observed behavior, with evidence references.

**Out of scope (v1)**
- Full TUI, multi-agent orchestration, MCP, LSP, plugin ecosystem, OAuth, sandboxing via containers, fine-tuning or training models.
- Reproducing proprietary prompts verbatim or copying OpenCode source code.

**AI assistance policy**
- Solo personal project: AI assistants, including OpenCode itself and Claude, **may** be used freely to write our probe lab, analysis scripts, documentation, and Rust implementation.
- All code committed to OPPA is authored for this project; no OpenCode (or other) source files are copied verbatim. Our contribution is the experimental design, scenario definitions, measurements, and original implementation.
- No grading/audit disclosure is needed, though noting which assistant helped with which part in `EVALUATION.md` is still nice provenance.

## 5. What we will build

| Component | Language | Purpose |
|---|---|---|
| `probe-lab` | Python (FastAPI, uvicorn, httpx, pandas, matplotlib) | **The center of the project.** Mock OpenAI-compatible streaming LLM server with scripted responses and fault injection (malformed tool JSON, truncated stream, 429, huge output). Captures full request/response traces as JSONL. Lets us drive *any* harness deterministically and observe its state machine. |
| `trace-analyzer` | Python | Parses traces from both OpenCode and our harness; computes harness-controlled metrics: message roles/order, turn count, retry count, error feedback sent to the model, request/context size, truncation/compaction points, plus side-by-side diff reports and plots. |
| `mini-harness` | Rust (`tokio`, `reqwest`, `serde`, `serde_json`, `clap`, `tiktoken-rs` optional) | Independent agent-harness implementation used to *test our understanding*: streaming client, tool registry + dispatcher, permission checks, context budget/compaction, JSONL tracing, simple terminal output. |
| `ARCHITECTURE.md` + `EVALUATION.md` | Docs | Reconstructed behavioral spec with evidence, plus quantitative comparison of the two harnesses. |

**Repo layout (`OPPA`)**

```
OPPA/
├── README.md
├── BRIEF.md
├── ARCHITECTURE.md        # reconstructed behavior + evidence
├── EVALUATION.md          # differential results
├── probe-lab/             # Python mock LLM + fault injection + trace analysis
├── mini-harness/          # Rust independent harness
├── traces/                # captured JSONL (redacted, no secrets)
└── cases/                 # scripted probe scenarios + expected behaviors
```

## 6. Step-by-step plan (what we are supposed to do)

**Phase 0 — Ground truth (half day)**
- **Pin an exact OpenCode version** (record it in `README.md`) and snapshot the published OpenAPI spec; verify the exact spec URL and route prefix under `/api/` rather than assuming a path.
- Fetch/read the pinned OpenCode V2 docs (`https://opencode.ai/v2/docs/`).
- Locate the harness loop in the source tree; identify session, provider, tool, and permission modules.
- Run a few throwaway sessions with `OPENCODE_LOG_LEVEL=DEBUG` and inspect `opencode.log` (`role=server` entries). **Redact API keys, prompts, and file contents before saving any trace.**

**Phase 1 — Build the oracle (1–2 days)**
- Write `probe-lab`: a local mock LLM server implementing the streaming API shape OpenCode expects.
- Define ~10 scripted scenarios: normal tool call, chained tool calls, malformed JSON tool call, tool error, truncated stream, 429 retry, oversized tool output, context-limit pressure.
- Point OpenCode at the mock endpoint (via its configured/custom provider settings) and capture traces for every scenario.

**Phase 2 — Reconstruct the behavior (2–3 days)**
- Form hypotheses from the traces and source; write them into `ARCHITECTURE.md` with evidence (log lines, request payloads, code references).
- Specifically pin down: request shape, tool schema format, tool-call parsing, error/retry handling, context growth, and compaction trigger.

**Phase 3 — Independent implementation (3–5 days)**
- Implement `mini-harness` in Rust against the *public* API contract, writing all code ourselves (not copying source).
- Start with the happy path (one tool call), then add streaming assembly, error recovery, and context budgeting.
- Log traces in the same JSONL schema as Phase 1 so comparisons are direct.

**Phase 4 — Differential testing & evaluation (1–2 days)**
- Replay every Phase 1 scenario against `mini-harness` using the identical mock server.
- Compare: request payload structure, number of turns, retry count, token usage per turn, handling of malformed/faulted responses, final outcome.
- Fix divergences where they are bugs; document intentional simplifications.

**Phase 5 — Write-up & demo (1 day)**
- `EVALUATION.md` with tables/charts and a demo: run both harnesses on the same scripted scenario and show the trace diff live.
- Optional bonus: have `mini-harness` run on the task "analyze OpenCode's harness" — full recursion achieved.

**Timeline:** 5–7 weekends for a full team scope (phases sum to ~8.5–13.5 working days).

### Solo/personal cut-down (~3–4 weekends)
- **Priority scenarios (4):** `happy_tool_call`, `malformed_tool_json`, `http_429`, `truncated_sse`. These directly answer the research question. Defer `chained_tool_calls`, `unknown_tool`, `http_500` (redundant with 429), and `oversized_output`/compaction. All 8 remain in the repo as a superset.
- **Rust harness v1:** happy path + HTTP retry + malformed JSON error feedback + truncated-stream recovery. Skip context budgeting/compaction until later.
- **Milestone order:** (1) one scripted tool call through real OpenCode against the mock → full trace; (2) the 4 priority scenarios through OpenCode; (3) Rust harness passing the same 4; (4) `EVALUATION.md` structural diff.
- **AI assistance:** free to use OpenCode/Claude for coding and analysis since this is personal; still write our own code rather than copying OpenCode source files verbatim.

## 7. Why this is tractable ("not too complex")

- Ground truth is available: documented V2 API, OpenAPI spec, debug logs, and open source — no reverse-engineering of obfuscated binaries or proprietary crypto.
- The mock LLM server makes behavior *deterministic*; you control the oracle, so every hypothesis is directly testable.
- v1 deliberately limits to one agent, one provider, and a handful of local tools.
- Rust + Python play to their strengths: Python for probing/analysis/visualization, Rust for a fast, safe, single-binary harness.

## 8. How we know it succeeded

1. **Coverage:** every Phase 1 scenario produces a captured trace for both harnesses.
2. **Fidelity (defined strictly as structural agreement):** since prompts and tool descriptions necessarily differ, compare *structure* only — message roles and order, number of turns, request shape, retry count, and what error/recovery action follows each injected fault. Do not claim a percentage of "correct tool calls" from scripted replies.
3. **Efficiency:** harness-controlled token/request overhead and latency per turn for both. If we want real-world tool success rates, add a small separate set of runs against a real model with fixed tasks.
4. **Artifacts:** an independently written, buildable Rust crate; a reproducible Python probe lab; an evidence-backed architecture document.

## 9. Legal & ethical notes

- OpenCode is open source; study and independent reimplementation are fine. Still: **write all implementation code ourselves**, do not copy source files verbatim, and credit the project.
- If extending to a closed-source harness: use only your own account/API key and your own test files, do not bypass auth/billing or violate ToS, and publish architectural observations plus your own code rather than verbatim proprietary system prompts.
- Traces contain prompts and file contents — **redact secrets and sensitive data** before sharing.

## 10. Optional extension: a closed-source comparison target

Once the pipeline works on OpenCode, point the same `probe-lab` at a popular proprietary harness such as Claude Code (free to install; pay only for API usage, and configurable to use a custom base URL / local proxy). That turns the project from "reconstruct an open harness" into "compare an open-source harness and a closed-source harness on identical probes" — a stronger research story if the group specifically wants a proprietary target. The core deliverables and methodology stay the same.

## 11. Risks & mitigations

| Risk | Mitigation |
|---|---|
| OpenCode's API/provider config changes between versions | Pin the exact version in `README.md` and snapshot the OpenAPI spec in the repo. |
| Scope exceeds available time | Use the solo cut-down above: 4 priority fault scenarios, skip compaction, keep the mock lab intact. |
| Terminology nit ("clean-room") | This is an *independent reimplementation*; no team split is needed for a personal project. |
| Provider SDK streaming details differ | Implement against one concrete API (OpenAI-compatible) first; document divergences. |
| Scope creep into TUI / multi-agent / MCP | Explicitly out of scope for v1; add as stretch goals only after Phase 4. |
| Trace data leaks API keys or private code | Automated redaction step in `probe-lab` before any trace is saved or shared. |
| "Is this really reverse engineering?" | Yes for behavioral/architectural reconstruction; if the group wants strict proprietary RE, use §10. |
