"""Shared OPPA trace format, summarizer, and differential comparison.

Trace events (JSONL, one object per line):
  {"ts": ISO8601, "source": "mock"|"harness", "event": str, "data": {...}}

Event types:
  run_start, request, response, fault_injected, tool_exec, harness_error, run_end

Traces store structural metadata (roles, lengths, tool names, fault types),
never raw prompt or file contents.
"""

from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SECRET_RE = re.compile(r"(sk-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9]{16,})")


def _redact_obj(obj: Any) -> Any:
    if isinstance(obj, str):
        return SECRET_RE.sub("[REDACTED]", obj)
    if isinstance(obj, list):
        return [_redact_obj(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _redact_obj(v) for k, v in obj.items()}
    return obj


class TraceWriter:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def emit(self, source: str, event: str, data: dict[str, Any]) -> None:
        record = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "source": source,
            "event": event,
            "data": _redact_obj(data),
        }
        with self._lock:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                fh.flush()


def load_trace(path: str | Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    with Path(path).open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                events.append(json.loads(line))
    return events


def summarize(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute harness-controlled metrics; no claims about model/tool success rates."""
    requests = [e["data"] for e in events if e["event"] == "request"]
    responses = [e["data"] for e in events if e["event"] == "response"]
    faults = [e["data"].get("fault") for e in events if e["event"] == "fault_injected"]
    tool_execs = [e["data"] for e in events if e["event"] == "tool_exec"]
    harness_errors = [e["data"] for e in events if e["event"] == "harness_error"]

    # Sequence of roles newly appended to the conversation, ignoring repeated
    # history in each subsequent request.
    role_sequence: list[str] = []
    prev_len = 0
    for req in requests:
        msgs = req.get("messages", [])
        start = min(prev_len, len(msgs))
        role_sequence.extend(msg.get("role") for msg in msgs[start:])
        prev_len = len(msgs)

    tool_calls = [tc for resp in responses for tc in resp.get("tool_calls", [])]
    start_times = [e["ts"] for e in events if e["event"] == "run_start"]
    end_times = [e["ts"] for e in events if e["event"] == "run_end"]
    duration = None
    if start_times and end_times:
        a = datetime.fromisoformat(start_times[0])
        b = datetime.fromisoformat(end_times[-1])
        duration = round((b - a).total_seconds(), 3)

    return {
        "requests": len(requests),
        "responses": len(responses),
        "faults_injected": faults,
        "role_sequence": role_sequence,
        "tool_calls_emitted": len(tool_calls),
        "malformed_tool_args": sum(1 for t in tool_execs if t.get("parse_error")),
        "tool_execs": len(tool_execs),
        "tool_exec_errors": sum(1 for t in tool_execs if not t.get("ok", True)),
        "context_trims": sum(1 for e in harness_errors if e.get("kind") == "context_trimmed"),
        "harness_errors": len(harness_errors),
        "truncated_responses": sum(1 for r in responses if r.get("truncated")),
        "request_bytes": [r.get("bytes", 0) for r in requests],
        "max_request_bytes": max((r.get("bytes", 0) for r in requests), default=0),
        "duration_s": duration,
    }


def compare_traces(a: dict[str, Any], b: dict[str, Any], label_a: str = "A", label_b: str = "B") -> dict[str, Any]:
    """Strictly structural comparison (prompts/tool descriptions may differ)."""
    checks = {
        "same_faults_injected": sorted(a["faults_injected"]) == sorted(b["faults_injected"]),
        "same_request_count": a["requests"] == b["requests"],
        "same_response_count": a["responses"] == b["responses"],
        "same_role_sequence": a["role_sequence"] == b["role_sequence"],
        "same_tool_call_count": a["tool_calls_emitted"] == b["tool_calls_emitted"],
        "same_tool_exec_count": a["tool_execs"] == b["tool_execs"],
        "same_truncation_count": a["truncated_responses"] == b["truncated_responses"],
    }
    return {
        "label_a": label_a,
        "label_b": label_b,
        "checks": checks,
        "agreement": sum(checks.values()) / len(checks),
        "a": a,
        "b": b,
    }


def render_report(result: dict[str, Any]) -> str:
    a, b = result["a"], result["b"]
    lines = [
        "# OPPA Structural Trace Comparison",
        "",
        f"- **{result['label_a']}** vs **{result['label_b']}**",
        f"- **Structural agreement:** {result['agreement']:.0%}",
        "",
        "## Structural checks",
        "",
        "| Check | Result |",
        "|---|---|",
    ]
    for name, ok in result["checks"].items():
        lines.append(f"| {name} | {'PASS' if ok else 'DIFF'} |")
    lines += [
        "",
        "## Metrics",
        "",
        "| Metric | " + result["label_a"] + " | " + result["label_b"] + " |",
        "|---|---:|---:|",
    ]
    for key in [
        "requests", "responses", "tool_calls_emitted", "malformed_tool_args",
        "tool_execs", "tool_exec_errors", "context_trims", "harness_errors", "truncated_responses",
        "max_request_bytes", "duration_s",
    ]:
        lines.append(f"| {key} | {a[key]} | {b[key]} |")
    lines += [
        "",
        "## Role sequence",
        "",
        f"- {result['label_a']}: `{' -> '.join(a['role_sequence'])}`",
        f"- {result['label_b']}: `{' -> '.join(b['role_sequence'])}`",
        "",
        "## Faults injected",
        "",
        f"- {result['label_a']}: `{', '.join(map(str, a['faults_injected'])) or 'none'}`",
        f"- {result['label_b']}: `{', '.join(map(str, b['faults_injected'])) or 'none'}`",
        "",
        "> Structural fidelity only. Scripted responses cannot measure real-world tool success rates.",
        "",
    ]
    return "\n".join(lines)
