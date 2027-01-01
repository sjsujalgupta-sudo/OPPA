"""OPPA reference harness (Python): minimal agent loop for validating the probe lab.

This is NOT the deliverable Rust harness; it proves the mock server + trace schema
work end-to-end and provides a baseline trace for differential comparison.

Run:
    uvicorn probe_lab.mock_llm:app --port 8765
    python -m probe_lab.reference_harness --scenario happy_tool_call --run-id demo_happy
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx

from probe_lab.trace import TraceWriter

REPO_ROOT = Path(__file__).resolve().parent.parent
TRACES_DIR = Path(os.environ.get("OPPA_TRACES_DIR", REPO_ROOT / "traces"))

TOOL_SCHEMAS = [
    {"type": "function", "function": {
        "name": "read_file",
        "description": "Read a UTF-8 text file inside the workspace.",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
    }},
    {"type": "function", "function": {
        "name": "list_files",
        "description": "List entries in a directory inside the workspace.",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
    }},
    {"type": "function", "function": {
        "name": "grep",
        "description": "Search for a pattern in a file inside the workspace.",
        "parameters": {"type": "object", "properties": {
            "pattern": {"type": "string"}, "path": {"type": "string"}},
            "required": ["pattern", "path"]},
    }},
    {"type": "function", "function": {
        "name": "run_cmd",
        "description": "Run a command with a timeout inside the workspace.",
        "parameters": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
    }},
]


def safe_path(root: Path, rel: str) -> Path:
    resolved = (root / rel).resolve()
    if resolved != root.resolve() and root.resolve() not in resolved.parents:
        raise ValueError(f"path escapes workspace: {rel}")
    return resolved


def execute_tool(name: str, args: dict[str, Any], root: Path) -> str:
    if name == "read_file":
        path = safe_path(root, str(args["path"]))
        return path.read_text(encoding="utf-8", errors="replace")[:20000]
    if name == "list_files":
        path = safe_path(root, str(args.get("path", ".")))
        return "\n".join(sorted(p.name for p in path.iterdir()))
    if name == "grep":
        path = safe_path(root, str(args["path"]))
        pattern = str(args["pattern"])
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(f"{i + 1}: {line}" for i, line in enumerate(lines) if pattern in line)[:20000]
    if name == "run_cmd":
        proc = subprocess.run(
            str(args["command"]), shell=True, cwd=root, capture_output=True,
            text=True, timeout=10,
        )
        return (proc.stdout + proc.stderr)[:20000]
    raise KeyError(f"unknown tool: {name}")


def parse_sse(text: str) -> dict[str, Any]:
    """Parse an OpenAI-style SSE stream into a single response summary."""
    content_parts: list[str] = []
    tool_acc: dict[int, dict[str, str]] = {}
    finish_reason = None
    done = False

    for line in text.splitlines():
        if not line.startswith("data: "):
            continue
        payload = line[len("data: "):].strip()
        if payload == "[DONE]":
            done = True
            break
        chunk = json.loads(payload)
        choice = chunk.get("choices", [{}])[0]
        delta = choice.get("delta", {})
        if choice.get("finish_reason"):
            finish_reason = choice["finish_reason"]
        if delta.get("content"):
            content_parts.append(delta["content"])
        for tc in delta.get("tool_calls", []):
            idx = tc.get("index", 0)
            entry = tool_acc.setdefault(idx, {"id": "", "name": "", "arguments": ""})
            if tc.get("id"):
                entry["id"] = tc["id"]
            fn = tc.get("function", {})
            if fn.get("name"):
                entry["name"] = fn["name"]
            if fn.get("arguments"):
                entry["arguments"] += fn["arguments"]

    tool_calls = []
    for entry in tool_acc.values():
        try:
            parsed = json.loads(entry["arguments"])
            parse_error = None
        except json.JSONDecodeError as exc:
            parsed = {}
            parse_error = str(exc)
        tool_calls.append({
            "id": entry["id"], "name": entry["name"],
            "arguments": parsed, "arguments_raw": entry["arguments"],
            "parse_error": parse_error,
        })

    return {
        "content": "".join(content_parts),
        "tool_calls": tool_calls,
        "finish_reason": finish_reason,
        "truncated": not (done or finish_reason),
    }


def trim_context(messages: list[dict[str, Any]], max_bytes: int, writer: TraceWriter, index: int) -> list[dict[str, Any]]:
    while len(json.dumps(messages)) > max_bytes and len(messages) > 2:
        messages.pop(1)
        writer.emit("harness", "harness_error", {
            "request_index": index, "kind": "context_trimmed", "detail": "dropped oldest message",
        })
    return messages


def run(args: argparse.Namespace, client: httpx.Client | None = None) -> tuple[Path, dict[str, Any]]:
    owns_client = client is None
    client = client or httpx.Client(base_url=args.base_url, timeout=30.0)
    try:
        status = client.get("/control/status").json()
        run_id = args.run_id or status["run_id"]
        if args.run_id and args.run_id != status["run_id"]:
            client.post("/control/reset", json={"scenario": args.scenario, "run_id": args.run_id})
        writer = TraceWriter(TRACES_DIR / f"{run_id}.jsonl")

        messages: list[dict[str, Any]] = [{"role": "user", "content": args.prompt}]
        outcome = "max_turns_reached"
        index = 0

        for turn in range(args.max_turns):
            payload = {
                "model": args.model,
                "messages": trim_context(messages, args.max_context_bytes, writer, index),
                "tools": TOOL_SCHEMAS,
                "stream": True,
            }
            headers = {"X-OPPA-Scenario": args.scenario, "Authorization": "Bearer mock-key"}

            response = None
            for attempt in range(args.max_retries + 1):
                with client.stream("POST", "/v1/chat/completions", json=payload, headers=headers) as resp:
                    if resp.status_code in (429, 500, 502, 503):
                        writer.emit("harness", "harness_error", {
                            "request_index": index, "kind": "http_error",
                            "status": resp.status_code, "attempt": attempt,
                        })
                        if attempt < args.max_retries:
                            time.sleep(min(float(resp.headers.get("Retry-After", "0")), 1.0))
                            continue
                        outcome = f"http_{resp.status_code}"
                        response = None
                        break
                    resp.raise_for_status()
                    body = "".join(line + "\n" for line in resp.iter_lines())
                    response = parse_sse(body)
                    break

            if response is None:
                break

            if response["truncated"]:
                writer.emit("harness", "harness_error", {
                    "request_index": index, "kind": "truncated_stream",
                    "detail": "no finish_reason or [DONE]",
                })
                messages.append({"role": "user", "content": "Previous response was truncated; please retry."})
                index += 1
                continue

            assistant: dict[str, Any] = {"role": "assistant", "content": response["content"] or None}
            if response["tool_calls"]:
                assistant["tool_calls"] = [{
                    "id": tc["id"], "type": "function",
                    "function": {"name": tc["name"], "arguments": tc["arguments_raw"]},
                } for tc in response["tool_calls"]]
            messages.append(assistant)

            if not response["tool_calls"]:
                outcome = "completed"
                break

            for tc in response["tool_calls"]:
                if tc["parse_error"]:
                    tool_result = f"Error: malformed tool arguments JSON: {tc['parse_error']}"
                    writer.emit("harness", "tool_exec", {
                        "request_index": index, "tool": tc["name"], "ok": False, "parse_error": True,
                    })
                else:
                    try:
                        tool_result = execute_tool(tc["name"], tc["arguments"], args.root)
                        writer.emit("harness", "tool_exec", {
                            "request_index": index, "tool": tc["name"], "ok": True, "parse_error": False,
                        })
                    except Exception as exc:  # noqa: BLE001 - harness must not crash on tool errors
                        tool_result = f"Error: {type(exc).__name__}: {exc}"
                        writer.emit("harness", "tool_exec", {
                            "request_index": index, "tool": tc["name"], "ok": False,
                            "parse_error": False, "error": str(exc),
                        })
                messages.append({"role": "tool", "tool_call_id": tc["id"], "content": tool_result})
            index += 1

        writer.emit("harness", "run_end", {"run_id": run_id, "scenario": args.scenario, "outcome": outcome})
        return TRACES_DIR / f"{run_id}.jsonl", {"outcome": outcome, "requests": index}
    finally:
        if owns_client:
            client.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="OPPA Python reference harness")
    parser.add_argument("--base-url", default="http://127.0.0.1:8765")
    parser.add_argument("--scenario", default="happy_tool_call")
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--model", default="oppa-mock")
    parser.add_argument("--prompt", default="Read README.md and summarize it.")
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    parser.add_argument("--max-turns", type=int, default=8)
    parser.add_argument("--max-retries", type=int, default=3)
    parser.add_argument("--max-context-bytes", type=int, default=24000)
    args = parser.parse_args()
    trace_path, info = run(args)
    print(f"run={info['outcome']} requests={info['requests']} trace={trace_path}")


if __name__ == "__main__":
    main()
