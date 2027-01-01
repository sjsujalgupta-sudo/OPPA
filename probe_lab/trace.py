"""Shared OPPA trace format, wire-level summarizer, and differential comparison.

Trace events (JSONL, one object per line):
  {"ts": ISO8601, "source": "mock"|"harness", "event": str, "data": {...}}

Event types:
  run_start, request, side_request, side_response, response,
  fault_injected, tool_exec, harness_error, run_end

Fidelity is judged ONLY on wire-observable quantities that both OpenCode and
our harnesses expose (roles per request, tool-result error types, retry counts
and delays, injected faults, side requests). Self-reported harness events and
mock response metadata are kept as diagnostics, never as agreement checks.

Traces store structural metadata (roles, lengths, tool names, error types),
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

WIRE_CHECKS = [
    "same_tool_bearing_request_count",
    "same_roles_per_request",
    "same_tool_result_error_types",
    "same_retry_count",
    "same_faults_injected",
    "same_side_request_count",
]

RETRYABLE_FAULTS = {"http_429", "http_500", "truncated_sse", "cut_after_full_args"}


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


def _parse_ts(value: str) -> datetime:
    text = value.replace("Z", "+00:00")
    return datetime.fromisoformat(text)


def summarize(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute wire-level metrics plus clearly separated diagnostics."""
    requests = [e for e in events if e["event"] == "request"]
    request_data = [e["data"] for e in requests]
    responses = [e["data"] for e in events if e["event"] == "response"]
    faults = [e["data"].get("fault") for e in events if e["event"] == "fault_injected"]
    tool_execs = [e["data"] for e in events if e["event"] == "tool_exec"]
    harness_errors = [e["data"] for e in events if e["event"] == "harness_error"]
    side_requests = [e for e in events if e["event"] == "side_request"]

    roles_per_request = [
        [msg.get("role") for msg in req["data"].get("messages", [])]
        for req in requests
    ]
    flat_roles: list[str] = []
    prev_len = 0
    for req in request_data:
        msgs = req.get("messages", [])
        start = min(prev_len, len(msgs))
        flat_roles.extend(msg.get("role") for msg in msgs[start:])
        prev_len = len(msgs)

    tool_messages = [
        msg for req in request_data for msg in req.get("messages", [])
        if msg.get("role") == "tool"
    ]
    tool_result_error_types = [msg["error_type"] for msg in tool_messages if msg.get("error_type")]
    tool_result_requests = sum(
        1 for req in request_data
        if req.get("messages") and req["messages"][-1].get("role") == "tool"
    )

    # Retry delay = elapsed time from an injected retryable fault to the next
    # wire request. Non-retryable faults (malformed JSON, unknown tool) are not retries.
    retry_delays: list[float] = []
    for i, event in enumerate(events):
        if event["event"] != "fault_injected" or event["data"].get("fault") not in RETRYABLE_FAULTS:
            continue
        for following in events[i + 1:]:
            if following["event"] == "request":
                delay = round((_parse_ts(following["ts"]) - _parse_ts(event["ts"])).total_seconds(), 3)
                retry_delays.append(max(0.0, delay))
                break
            if following["event"] in ("fault_injected", "run_end"):
                break

    start_times = [e["ts"] for e in events if e["event"] == "run_start"]
    end_times = [e["ts"] for e in events if e["event"] == "run_end"]
    duration = None
    if start_times and end_times:
        duration = round((_parse_ts(end_times[-1]) - _parse_ts(start_times[0])).total_seconds(), 3)

    tool_calls = [tc for resp in responses for tc in resp.get("tool_calls", [])]

    return {
        # Wire-observable (used for fidelity checks)
        "tool_bearing_requests": len(requests),
        "side_requests": len(side_requests),
        "roles_per_request": roles_per_request,
        "tool_result_requests": tool_result_requests,
        "tool_result_error_types": tool_result_error_types,
        "faults_injected": faults,
        "retry_count": len(retry_delays),
        "retry_delays_s": retry_delays,
        # Diagnostics: self-reported by our harness or emitted by the mock only
        "diag_role_sequence": flat_roles,
        "diag_tool_calls_emitted": len(tool_calls),
        "diag_truncated_responses": sum(1 for r in responses if r.get("truncated")),
        "diag_tool_execs": len(tool_execs),
        "diag_tool_exec_errors": sum(1 for t in tool_execs if not t.get("ok", True)),
        "diag_malformed_tool_args": sum(1 for t in tool_execs if t.get("parse_error")),
        "diag_context_trims": sum(1 for e in harness_errors if e.get("kind") == "context_trimmed"),
        "diag_harness_errors": len(harness_errors),
        "request_bytes": [r.get("bytes", 0) for r in request_data],
        "max_request_bytes": max((r.get("bytes", 0) for r in request_data), default=0),
        "duration_s": duration,
    }


def compare_traces(a: dict[str, Any], b: dict[str, Any], label_a: str = "A", label_b: str = "B") -> dict[str, Any]:
    """Structural comparison on wire-observable metrics only. No agreement score."""
    checks = {
        "same_tool_bearing_request_count": a["tool_bearing_requests"] == b["tool_bearing_requests"],
        "same_roles_per_request": a["roles_per_request"] == b["roles_per_request"],
        "same_tool_result_error_types": a["tool_result_error_types"] == b["tool_result_error_types"],
        "same_retry_count": a["retry_count"] == b["retry_count"],
        "same_faults_injected": sorted(map(str, a["faults_injected"])) == sorted(map(str, b["faults_injected"])),
        "same_side_request_count": a["side_requests"] == b["side_requests"],
    }
    return {"label_a": label_a, "label_b": label_b, "checks": checks, "a": a, "b": b}


def render_report(result: dict[str, Any]) -> str:
    a, b = result["a"], result["b"]
    lines = [
        "# OPPA Structural Trace Comparison",
        "",
        f"- **{result['label_a']}** vs **{result['label_b']}**",
        "",
        "## Wire-level structural checks",
        "",
        "| Check | Result |",
        "|---|---|",
    ]
    for name in WIRE_CHECKS:
        ok = result["checks"][name]
        lines.append(f"| {name} | {'PASS' if ok else 'DIFF'} |")
    lines += [
        "",
        "## Wire-level metrics",
        "",
        "| Metric | " + result["label_a"] + " | " + result["label_b"] + " |",
        "|---|---:|---:|",
    ]
    for key in ["tool_bearing_requests", "side_requests", "tool_result_requests",
                "retry_count", "max_request_bytes", "duration_s"]:
        lines.append(f"| {key} | {a[key]} | {b[key]} |")
    lines += [
        "",
        "### Tool-result error types on the wire",
        f"- {result['label_a']}: `{', '.join(a['tool_result_error_types']) or 'none'}`",
        f"- {result['label_b']}: `{', '.join(b['tool_result_error_types']) or 'none'}`",
        "",
        "### Retry delays (seconds after injected fault)",
        f"- {result['label_a']}: `{a['retry_delays_s']}`",
        f"- {result['label_b']}: `{b['retry_delays_s']}`",
        "",
        "### Roles per request",
        f"- {result['label_a']}: `{a['roles_per_request']}`",
        f"- {result['label_b']}: `{b['roles_per_request']}`",
        "",
        "## Diagnostics (not used for fidelity)",
        "",
        "These are self-reported by our harness or emitted by the mock; OpenCode does not emit them.",
        "",
        "| Diagnostic | " + result["label_a"] + " | " + result["label_b"] + " |",
        "|---|---:|---:|",
    ]
    for key in ["diag_tool_calls_emitted", "diag_truncated_responses", "diag_tool_execs",
                "diag_tool_exec_errors", "diag_malformed_tool_args", "diag_context_trims",
                "diag_harness_errors"]:
        lines.append(f"| {key} | {a[key]} | {b[key]} |")
    lines += [
        "",
        "## Faults injected",
        "",
        f"- {result['label_a']}: `{', '.join(map(str, a['faults_injected'])) or 'none'}`",
        f"- {result['label_b']}: `{', '.join(map(str, b['faults_injected'])) or 'none'}`",
        "",
        "Side effects on disk (e.g. `marker.txt` line count in `cut_after_full_args`) are measured separately.",
        "",
    ]
    return "\n".join(lines)
