"""OPPA mock LLM server: deterministic OpenAI-compatible streaming + fault injection.

Run:
    uvicorn probe_lab.mock_llm:app --host 127.0.0.1 --port 8765

Select a scenario per request with header `X-OPPA-Scenario`, query `?scenario=`,
or set the active scenario once via POST /control/reset.
Traces are written as JSONL to OPPA_TRACES_DIR (default: <repo>/traces).
Traces store structural metadata only (roles, lengths, tool names), never raw
prompt or file contents, so they are safe to share after basic redaction.
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Iterator

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from probe_lab.trace import TraceWriter

REPO_ROOT = Path(__file__).resolve().parent.parent
SCENARIOS_PATH = Path(os.environ.get("OPPA_SCENARIOS", REPO_ROOT / "cases" / "scenarios.json"))
TRACES_DIR = Path(os.environ.get("OPPA_TRACES_DIR", REPO_ROOT / "traces"))

SENSITIVE_HEADERS = {"authorization", "x-api-key", "api-key", "cookie", "set-cookie"}


def load_scenarios(path: Path = SCENARIOS_PATH) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    return data["scenarios"]


def redact_headers(headers: Any) -> dict[str, str]:
    return {k: ("[REDACTED]" if k.lower() in SENSITIVE_HEADERS else v) for k, v in headers.items()}


def summary_of_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Structural summary of the conversation, without storing raw content."""
    out: list[dict[str, Any]] = []
    for msg in messages:
        content = msg.get("content", "")
        if isinstance(content, (dict, list)):
            content_len = len(json.dumps(content))
        elif isinstance(content, str):
            content_len = len(content)
        else:
            content_len = 0
        out.append({
            "role": msg.get("role"),
            "content_len": content_len,
            "tool_call_ids": [tc.get("id") for tc in msg.get("tool_calls", []) or []],
            "tool_call_id": msg.get("tool_call_id"),
        })
    return out


class MockState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.scenarios = load_scenarios()
        self.active_scenario = "happy_tool_call"
        self.run_id = f"run_{uuid.uuid4().hex[:8]}"
        self.counter = 0
        self.writer = TraceWriter(TRACES_DIR / f"{self.run_id}.jsonl")
        self.writer.emit("mock", "run_start", {"run_id": self.run_id, "scenario": self.active_scenario})

    def reset(self, scenario: str, run_id: str | None) -> dict[str, Any]:
        if scenario not in self.scenarios:
            raise KeyError(f"unknown scenario: {scenario}")
        with self.lock:
            self.active_scenario = scenario
            self.run_id = run_id or f"{scenario}_{uuid.uuid4().hex[:8]}"
            self.counter = 0
            self.writer = TraceWriter(TRACES_DIR / f"{self.run_id}.jsonl")
            self.writer.emit("mock", "run_start", {"run_id": self.run_id, "scenario": scenario})
        return self.status()

    def status(self) -> dict[str, Any]:
        return {
            "active_scenario": self.active_scenario,
            "run_id": self.run_id,
            "request_count": self.counter,
            "available_scenarios": sorted(self.scenarios),
        }

    def next_response(self, scenario: str) -> tuple[int, dict[str, Any]]:
        responses = self.scenarios[scenario]["responses"]
        with self.lock:
            idx = self.counter
            self.counter += 1
        return idx, responses[min(idx, len(responses) - 1)]


state = MockState()
app = FastAPI(title="OPPA Mock LLM", version="1.0")


def sse_chunk(delta: dict[str, Any], finish_reason: str | None = None) -> str:
    payload = {
        "id": "chatcmpl-oppa",
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": "oppa-mock",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }
    return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


def pick_scenario(request: Request, query_scenario: str | None) -> str:
    return request.headers.get("x-oppa-scenario") or query_scenario or state.active_scenario


def stream_events(spec: dict[str, Any], idx: int, scenario: str) -> Iterator[str]:
    fault = spec.get("fault")
    content = spec.get("content", "")

    if fault == "oversized_output":
        content = "A" * int(spec.get("chars", 20000))
        state.writer.emit("mock", "fault_injected", {"request_index": idx, "scenario": scenario, "fault": fault})

    tool_calls = spec.get("tool_calls") or []
    if fault == "malformed_tool_json":
        tool_calls = [{"id": spec.get("tool_id", "call_malformed"),
                       "name": spec.get("tool_name", "read_file"),
                       "arguments_raw": '{"path": '}]
        state.writer.emit("mock", "fault_injected", {"request_index": idx, "scenario": scenario, "fault": fault})
    elif fault == "unknown_tool":
        state.writer.emit("mock", "fault_injected", {"request_index": idx, "scenario": scenario, "fault": fault})
    elif fault == "truncated_sse":
        state.writer.emit("mock", "fault_injected", {"request_index": idx, "scenario": scenario, "fault": fault})
        tool_calls = [{"id": spec.get("tool_id", "call_trunc"),
                       "name": spec.get("tool_name", "read_file"),
                       "arguments_raw": '{"pa'}]

    chunk_size = 512 if fault == "oversized_output" else 40
    for i in range(0, len(content), chunk_size):
        yield sse_chunk({"content": content[i : i + chunk_size]})

    for tc in tool_calls:
        args_raw = tc.get("arguments_raw")
        if args_raw is None:
            args_raw = json.dumps(tc.get("arguments", {}), ensure_ascii=False)
        yield sse_chunk({"tool_calls": [{
            "index": 0, "id": tc["id"], "type": "function",
            "function": {"name": tc["name"], "arguments": ""},
        }]})
        for i in range(0, len(args_raw), 24):
            yield sse_chunk({"tool_calls": [{
                "index": 0,
                "function": {"arguments": args_raw[i : i + 24]},
            }]})
        if fault == "truncated_sse":
            # Deliberately end the stream without finish_reason or [DONE].
            state.writer.emit("mock", "response", {
                "request_index": idx, "content_len": len(content), "tool_calls": [],
                "finish_reason": None, "truncated": True,
            })
            return

    finish_reason = "tool_calls" if tool_calls else "stop"
    state.writer.emit("mock", "response", {
        "request_index": idx, "content_len": len(content),
        "tool_calls": [{"id": tc["id"], "name": tc["name"],
                        "arguments": tc.get("arguments_raw", json.dumps(tc.get("arguments", {})))}
                       for tc in tool_calls],
        "finish_reason": finish_reason, "truncated": False,
    })
    yield sse_chunk({}, finish_reason)
    yield "data: [DONE]\n\n"


@app.get("/v1/models")
async def list_models() -> dict[str, Any]:
    return {
        "object": "list",
        "data": [{"id": "oppa-mock", "object": "model", "created": int(time.time()), "owned_by": "oppa"}],
    }


@app.post("/control/reset")
async def control_reset(payload: dict[str, Any]) -> dict[str, Any]:
    return state.reset(payload.get("scenario", "happy_tool_call"), payload.get("run_id"))


@app.get("/control/status")
async def control_status() -> dict[str, Any]:
    return state.status()


@app.post("/control/event")
async def control_event(payload: dict[str, Any]) -> dict[str, bool]:
    state.writer.emit(payload.get("source", "harness"), payload.get("event", "log"), payload.get("data", {}))
    return {"ok": True}


@app.post("/v1/chat/completions")
async def chat_completions(request: Request, scenario: str | None = Query(default=None)):
    raw = await request.body()
    body = json.loads(raw) if raw else {}
    active = pick_scenario(request, scenario)
    if active not in state.scenarios:
        return JSONResponse(status_code=400, content={"error": {"message": f"unknown scenario: {active}"}})

    idx, spec = state.next_response(active)
    state.writer.emit("mock", "request", {
        "request_index": idx,
        "scenario": active,
        "model": body.get("model"),
        "messages": summary_of_messages(body.get("messages", [])),
        "tools": [t.get("function", {}).get("name") for t in body.get("tools", [])],
        "bytes": len(raw),
        "headers": redact_headers(request.headers),
    })

    fault = spec.get("fault")
    if fault == "http_429":
        state.writer.emit("mock", "fault_injected", {"request_index": idx, "scenario": active, "fault": fault})
        return JSONResponse(
            status_code=429,
            content={"error": {"message": "rate_limit_exceeded", "type": "rate_limit_error"}},
            headers={"Retry-After": str(spec.get("retry_after", 0))},
        )
    if fault == "http_500":
        state.writer.emit("mock", "fault_injected", {"request_index": idx, "scenario": active, "fault": fault})
        return JSONResponse(
            status_code=500,
            content={"error": {"message": "internal_server_error", "type": "server_error"}},
        )

    return StreamingResponse(
        stream_events(spec, idx, active),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-OPPA-Scenario": active, "X-OPPA-Request-Index": str(idx)},
    )
