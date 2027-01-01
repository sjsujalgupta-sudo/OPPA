"""OPPA mock LLM server: deterministic OpenAI-compatible streaming + fault injection.

Run:
    uvicorn probe_lab.mock_llm:app --host 127.0.0.1 --port 8765

Select scenario and tool profile with POST /control/reset:
    {"scenario": "happy_tool_call", "run_id": "demo", "profile": "opencode"}

Profiles translate canonical scenario tools (read, glob, grep, shell) into the
tool names/arguments each harness actually offers:
    opencode -> read{path}, glob{pattern}, grep{pattern,path}, shell{command}
    oppa     -> read_file{path}, list_files{path}, grep{pattern,path}, run_cmd{command}

Tool-less requests (e.g. OpenCode's title generation) get a fixed reply and do
NOT consume scripted steps. Traces store structural metadata only, never raw
prompt or file contents; secret-like strings are redacted on write.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Iterator

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from probe_lab.trace import TraceWriter

REPO_ROOT = Path(__file__).resolve().parent.parent
SCENARIOS_PATH = Path(os.environ.get("OPPA_SCENARIOS", REPO_ROOT / "cases" / "scenarios.json"))
TRACES_DIR = Path(os.environ.get("OPPA_TRACES_DIR", REPO_ROOT / "traces"))

SENSITIVE_HEADERS = {"authorization", "x-api-key", "api-key", "cookie", "set-cookie"}
ERROR_RE = re.compile(r"(tool\.[a-z0-9-]+|Error: [A-Za-z_]+)")


def load_scenarios(path: Path = SCENARIOS_PATH) -> tuple[dict[str, Any], dict[str, Any]]:
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    return data["scenarios"], data["profiles"]


def redact_headers(headers: Any) -> dict[str, str]:
    return {k: ("[REDACTED]" if k.lower() in SENSITIVE_HEADERS else v) for k, v in headers.items()}


def error_type_of(content: Any) -> str | None:
    if isinstance(content, str):
        match = ERROR_RE.search(content)
        return match.group(1) if match else None
    return None


def summary_of_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Structural summary of the conversation, without storing raw content."""
    out: list[dict[str, Any]] = []
    for msg in messages:
        content = msg.get("content", "")
        if isinstance(content, (dict, list)):
            content_len = len(json.dumps(content))
            err_type = None
        elif isinstance(content, str):
            content_len = len(content)
            err_type = error_type_of(content)
        else:
            content_len = 0
            err_type = None
        out.append({
            "role": msg.get("role"),
            "content_len": content_len,
            "tool_call_ids": [tc.get("id") for tc in msg.get("tool_calls", []) or []],
            "tool_call_id": msg.get("tool_call_id"),
            "error_type": err_type,
        })
    return out


def translate_tool(canonical: str, arguments: dict[str, Any], profile: str) -> tuple[str, dict[str, Any]]:
    """Map a canonical scenario tool call into the target harness's tool schema.

    Unrecognized tool names pass through verbatim so 'unknown_tool' really is unknown.
    """
    if canonical == "read":
        return ("read" if profile == "opencode" else "read_file", {"path": arguments.get("path", "README.md")})
    if canonical == "glob":
        return ("glob" if profile == "opencode" else "list_files",
                {"pattern": arguments.get("pattern", "*")} if profile == "opencode" else {"path": "."})
    if canonical == "grep":
        return ("grep", {"pattern": arguments.get("pattern", "OPPA"),
                         "path": arguments.get("path", "README.md")})
    if canonical == "shell":
        return ("shell" if profile == "opencode" else "run_cmd",
                {"command": arguments.get("command", "echo ran >> marker.txt")})
    return canonical, dict(arguments)


class MockState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.scenarios, self.profiles = load_scenarios()
        self.active_scenario = "happy_tool_call"
        self.active_profile = "opencode"
        self.run_id = f"run_{uuid.uuid4().hex[:8]}"
        self.counter = 0
        self.writer = TraceWriter(TRACES_DIR / f"{self.run_id}.jsonl")
        self.writer.emit("mock", "run_start", {
            "run_id": self.run_id, "scenario": self.active_scenario, "profile": self.active_profile,
        })

    def reset(self, scenario: str, run_id: str | None, profile: str | None) -> dict[str, Any]:
        if scenario not in self.scenarios:
            raise HTTPException(status_code=400, detail=f"unknown scenario: {scenario}")
        if profile is not None and profile not in self.profiles:
            raise HTTPException(status_code=400, detail=f"unknown profile: {profile}")
        with self.lock:
            self.active_scenario = scenario
            if profile is not None:
                self.active_profile = profile
            self.run_id = run_id or f"{scenario}_{uuid.uuid4().hex[:8]}"
            self.counter = 0
            self.writer = TraceWriter(TRACES_DIR / f"{self.run_id}.jsonl")
            self.writer.emit("mock", "run_start", {
                "run_id": self.run_id, "scenario": scenario, "profile": self.active_profile,
            })
        return self.status()

    def status(self) -> dict[str, Any]:
        return {
            "active_scenario": self.active_scenario,
            "active_profile": self.active_profile,
            "run_id": self.run_id,
            "request_count": self.counter,
            "available_scenarios": sorted(self.scenarios),
        }

    def next_response(self) -> tuple[int, dict[str, Any]]:
        responses = self.scenarios[self.active_scenario]["responses"]
        with self.lock:
            idx = self.counter
            self.counter += 1
        return idx, responses[min(idx, len(responses) - 1)]


state = MockState()
app = FastAPI(title="OPPA Mock LLM", version="2.0")


def sse_chunk(delta: dict[str, Any], finish_reason: str | None = None) -> str:
    payload = {
        "id": "chatcmpl-oppa",
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": "oppa-mock",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }
    return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


def side_request_stream() -> Iterator[str]:
    """Fixed reply for tool-less side requests; does not consume scenario steps."""
    yield sse_chunk({"role": "assistant", "content": "oppa-side-reply"})
    yield sse_chunk({}, "stop")
    yield "data: [DONE]\n\n"


def stream_events(spec: dict[str, Any], idx: int, scenario: str, profile: str) -> Iterator[str]:
    fault = spec.get("fault")
    content = spec.get("content", "")

    if fault == "oversized_output":
        content = "A" * int(spec.get("chars", 20000))
        state.writer.emit("mock", "fault_injected", {"request_index": idx, "scenario": scenario, "fault": fault})

    tool_calls = spec.get("tool_calls") or []
    if fault == "malformed_tool_json":
        tool_calls = [{"id": spec.get("tool_id", "call_malformed"),
                       "tool": spec.get("tool", "read"),
                       "arguments_raw": '{"path": '}]
        state.writer.emit("mock", "fault_injected", {"request_index": idx, "scenario": scenario, "fault": fault})
    elif fault == "unknown_tool":
        state.writer.emit("mock", "fault_injected", {"request_index": idx, "scenario": scenario, "fault": fault})
    elif fault in ("truncated_sse", "cut_after_full_args"):
        state.writer.emit("mock", "fault_injected", {"request_index": idx, "scenario": scenario, "fault": fault})
        raw = '{"pa' if fault == "truncated_sse" else json.dumps(
            spec.get("arguments", {"command": "echo ran >> marker.txt"}), ensure_ascii=False
        )
        tool_calls = [{"id": spec.get("tool_id", "call_cut"),
                       "tool": spec.get("tool", "read" if fault == "truncated_sse" else "shell"),
                       "arguments_raw": raw}]

    chunk_size = 512 if fault == "oversized_output" else 40
    for i in range(0, len(content), chunk_size):
        yield sse_chunk({"content": content[i : i + chunk_size]})

    emitted_calls: list[dict[str, Any]] = []
    for index, tc in enumerate(tool_calls):
        name, args = translate_tool(tc.get("tool", "shell"), tc.get("arguments", {}) if "arguments" in tc else {}, profile)
        args_raw = tc.get("arguments_raw")
        if args_raw is None:
            args_raw = json.dumps(args, ensure_ascii=False)
        yield sse_chunk({"tool_calls": [{
            "index": index, "id": tc["id"], "type": "function",
            "function": {"name": name, "arguments": ""},
        }]})
        for i in range(0, len(args_raw), 24):
            yield sse_chunk({"tool_calls": [{
                "index": index,
                "function": {"arguments": args_raw[i : i + 24]},
            }]})
        emitted_calls.append({"id": tc["id"], "name": name, "arguments": args_raw})

    if fault in ("truncated_sse", "cut_after_full_args"):
        # End the stream without finish_reason or [DONE].
        state.writer.emit("mock", "response", {
            "request_index": idx, "content_len": len(content), "tool_calls": emitted_calls,
            "finish_reason": None, "truncated": True,
        })
        return

    finish_reason = "tool_calls" if emitted_calls else "stop"
    state.writer.emit("mock", "response", {
        "request_index": idx, "content_len": len(content), "tool_calls": emitted_calls,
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
    return state.reset(
        payload.get("scenario", "happy_tool_call"),
        payload.get("run_id"),
        payload.get("profile"),
    )


@app.get("/control/status")
async def control_status() -> dict[str, Any]:
    return state.status()


@app.post("/control/event")
async def control_event(payload: dict[str, Any]) -> dict[str, bool]:
    state.writer.emit(payload.get("source", "harness"), payload.get("event", "log"), payload.get("data", {}))
    return {"ok": True}


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    raw = await request.body()
    body = json.loads(raw) if raw else {}
    headers = redact_headers(request.headers)

    # Tool-less requests are side requests (e.g. session title generation).
    # They must not advance the scripted response counter.
    if not body.get("tools"):
        state.writer.emit("mock", "side_request", {
            "model": body.get("model"),
            "messages": summary_of_messages(body.get("messages", [])),
            "bytes": len(raw),
            "headers": headers,
        })
        state.writer.emit("mock", "side_response", {"content": "oppa-side-reply"})
        return StreamingResponse(side_request_stream(), media_type="text/event-stream")

    idx, spec = state.next_response()
    scenario = state.active_scenario
    profile = state.active_profile
    state.writer.emit("mock", "request", {
        "request_index": idx,
        "scenario": scenario,
        "profile": profile,
        "model": body.get("model"),
        "messages": summary_of_messages(body.get("messages", [])),
        "tools": [t.get("function", {}).get("name") for t in body.get("tools", [])],
        "bytes": len(raw),
        "headers": headers,
    })

    fault = spec.get("fault")
    if fault == "http_429":
        state.writer.emit("mock", "fault_injected", {"request_index": idx, "scenario": scenario, "fault": fault})
        return JSONResponse(
            status_code=429,
            content={"error": {"message": "rate_limit_exceeded", "type": "rate_limit_error"}},
            headers={"Retry-After": str(spec.get("retry_after", 0))},
        )
    if fault == "http_500":
        state.writer.emit("mock", "fault_injected", {"request_index": idx, "scenario": scenario, "fault": fault})
        return JSONResponse(
            status_code=500,
            content={"error": {"message": "internal_server_error", "type": "server_error"}},
        )

    return StreamingResponse(
        stream_events(spec, idx, scenario, profile),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-OPPA-Request-Index": str(idx)},
    )
