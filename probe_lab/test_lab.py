"""End-to-end tests for the OPPA mock server, reference harness, and trace analyzer."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import anyio
import httpx
import pytest

from probe_lab import mock_llm, reference_harness
from probe_lab.trace import compare_traces, load_trace, summarize
from probe_lab.verify_milestone import check_trace


class SyncASGITransport(httpx.BaseTransport):
    """Lets the synchronous reference harness talk to the FastAPI app in-process."""

    def __init__(self, app) -> None:
        self._portal_cm = anyio.from_thread.start_blocking_portal()
        self._portal = self._portal_cm.__enter__()
        self._transport = httpx.ASGITransport(app=app)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        async_response = self._portal.call(self._transport.handle_async_request, request)
        body = self._portal.call(async_response.aread)
        return httpx.Response(
            status_code=async_response.status_code,
            headers=async_response.headers,
            content=body,
            request=request,
            extensions=async_response.extensions,
        )

    def close(self) -> None:
        self._portal_cm.__exit__(None, None, None)


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / "README.md").write_text("# OPPA\nProbe lab.\n", encoding="utf-8")
    monkeypatch.setattr(mock_llm, "TRACES_DIR", tmp_path)
    monkeypatch.setattr(reference_harness, "TRACES_DIR", tmp_path)
    transport = SyncASGITransport(mock_llm.app)
    with httpx.Client(transport=transport, base_url="http://oppa-test") as client:
        yield client, tmp_path
    transport.close()


def make_args(scenario: str, run_id: str, root: Path) -> argparse.Namespace:
    return argparse.Namespace(
        base_url="http://oppa-test", scenario=scenario, run_id=run_id,
        model="oppa-mock", prompt="Read README.md and summarize it.", root=root,
        max_turns=8, max_retries=3, max_context_bytes=16000,
    )


def run_scenario(lab, scenario: str):
    client, _ = lab
    run_id = f"test_{scenario}"
    client.post("/control/reset", json={"scenario": scenario, "run_id": run_id, "profile": "oppa"})
    trace_path, info = reference_harness.run(
        make_args(scenario, run_id, lab[1]), client
    )
    return info, summarize(load_trace(trace_path)), load_trace(trace_path)


def test_models_endpoint(lab):
    client, _ = lab
    resp = client.get("/v1/models")
    assert resp.status_code == 200
    assert resp.json()["data"][0]["id"] == "oppa-mock"


def test_side_request_does_not_consume_steps(lab):
    client, root = lab
    client.post("/control/reset", json={"scenario": "happy_tool_call", "run_id": "side_test", "profile": "opencode"})
    side = client.post("/v1/chat/completions", json={"model": "oppa-mock", "messages": [{"role": "user", "content": "name this session"}], "stream": True})
    assert side.status_code == 200
    assert "oppa-side-reply" in side.text
    assert client.get("/control/status").json()["request_count"] == 0
    side_events = load_trace(root / "side_test.jsonl")
    assert any(e["event"] == "side_request" for e in side_events)
    assert any(e["event"] == "side_response" for e in side_events)

    info, metrics, _ = run_scenario(lab, "happy_tool_call")
    assert info["outcome"] == "completed"
    assert metrics["tool_bearing_requests"] == 2
    assert metrics["side_requests"] == 0


def test_opencode_profile_tool_names(lab):
    client, _ = lab
    client.post("/control/reset", json={"scenario": "happy_tool_call", "run_id": "profile_test", "profile": "opencode"})
    payload = {
        "model": "oppa-mock",
        "messages": [{"role": "user", "content": "hi"}],
        "tools": [{"type": "function", "function": {"name": "read", "parameters": {}}}],
        "stream": True,
    }
    resp = client.post("/v1/chat/completions", json=payload)
    assert resp.status_code == 200
    chunks = [json.loads(line[6:]) for line in resp.text.splitlines() if line.startswith("data: ") and line != "data: [DONE]"]
    deltas = [c["choices"][0]["delta"] for c in chunks if "tool_calls" in c["choices"][0]["delta"]]
    assert deltas[0]["tool_calls"][0]["function"]["name"] == "read"
    assert "".join(d["tool_calls"][0]["function"].get("arguments", "") for d in deltas) == '{"path": "README.md"}'


def test_oppa_profile_tool_names(lab):
    client, _ = lab
    client.post("/control/reset", json={"scenario": "happy_tool_call", "run_id": "profile_oppa", "profile": "oppa"})
    payload = {
        "model": "oppa-mock",
        "messages": [{"role": "user", "content": "hi"}],
        "tools": [{"type": "function", "function": {"name": "read_file", "parameters": {}}}],
        "stream": True,
    }
    resp = client.post("/v1/chat/completions", json=payload)
    chunks = [json.loads(line[6:]) for line in resp.text.splitlines() if line.startswith("data: ") and line != "data: [DONE]"]
    deltas = [c["choices"][0]["delta"] for c in chunks if "tool_calls" in c["choices"][0]["delta"]]
    assert deltas[0]["tool_calls"][0]["function"]["name"] == "read_file"


def test_happy_tool_call(lab):
    info, metrics, _ = run_scenario(lab, "happy_tool_call")
    assert info["outcome"] == "completed"
    assert metrics["tool_bearing_requests"] == 2
    assert metrics["diag_tool_execs"] == 1
    assert metrics["diag_tool_exec_errors"] == 0
    assert metrics["faults_injected"] == []
    assert metrics["diag_role_sequence"] == ["user", "assistant", "tool"]


def test_chained_tool_calls_parallel_indices(lab):
    info, metrics, events = run_scenario(lab, "chained_tool_calls")
    assert info["outcome"] == "completed"
    assert metrics["diag_tool_execs"] == 3
    assert metrics["diag_tool_exec_errors"] == 0
    assert metrics["diag_malformed_tool_args"] == 0
    first_execs = [e for e in events if e["event"] == "tool_exec" and e["data"]["request_index"] == 0]
    assert len(first_execs) == 2


def test_malformed_tool_json_recovery(lab):
    info, metrics, _ = run_scenario(lab, "malformed_tool_json")
    assert info["outcome"] == "completed"
    assert metrics["faults_injected"] == ["malformed_tool_json"]
    assert metrics["diag_malformed_tool_args"] == 1
    assert metrics["diag_tool_exec_errors"] == 1
    assert "Error: malformed" in " ".join(metrics["tool_result_error_types"])


def test_unknown_tool_recovery(lab):
    info, metrics, _ = run_scenario(lab, "unknown_tool")
    assert info["outcome"] == "completed"
    assert metrics["faults_injected"] == ["unknown_tool"]
    assert metrics["diag_tool_exec_errors"] == 1
    assert metrics["diag_tool_execs"] == 2


def test_http_429_retry(lab):
    info, metrics, events = run_scenario(lab, "http_429")
    assert info["outcome"] == "completed"
    assert metrics["faults_injected"] == ["http_429"]
    assert metrics["tool_bearing_requests"] == 3
    assert metrics["retry_count"] == 1
    assert any(e["event"] == "harness_error" and e["data"].get("status") == 429 for e in events)


def test_truncated_sse_recovery(lab):
    info, metrics, events = run_scenario(lab, "truncated_sse")
    assert info["outcome"] == "completed"
    assert metrics["faults_injected"] == ["truncated_sse"]
    assert metrics["diag_truncated_responses"] == 1
    assert metrics["retry_count"] == 1
    assert any(e["event"] == "harness_error" and e["data"].get("kind") == "truncated_stream" for e in events)


def test_cut_after_full_args(lab):
    info, metrics, events = run_scenario(lab, "cut_after_full_args")
    assert info["outcome"] == "completed"
    assert metrics["faults_injected"] == ["cut_after_full_args"]
    assert metrics["retry_count"] == 1
    assert metrics["diag_truncated_responses"] == 1
    truncated = [e for e in events if e["event"] == "response" and e["data"].get("truncated")]
    assert truncated[0]["data"]["tool_calls"][0]["arguments"] == '{"command": "echo ran >> marker.txt"}'


def test_oversized_output_recovery(lab):
    info, metrics, _ = run_scenario(lab, "oversized_output")
    assert info["outcome"] == "completed"
    assert metrics["faults_injected"] == ["oversized_output"]
    assert metrics["diag_context_trims"] >= 1


def test_cut_after_full_args_disk_side_effect(lab):
    info, metrics, _ = run_scenario(lab, "cut_after_full_args")
    assert info["outcome"] == "completed"
    marker = lab[1] / "marker.txt"
    assert marker.exists()
    assert len(marker.read_text(encoding="utf-8").splitlines()) == 1


def test_invalid_reset_returns_400(lab):
    client, _ = lab
    assert client.post("/control/reset", json={"scenario": "does_not_exist"}).status_code == 400
    assert client.post("/control/reset", json={"scenario": "happy_tool_call", "profile": "nope"}).status_code == 400


def test_verify_milestone_check():
    events = [
        {"event": "request", "data": {"messages": [
            {"role": "system", "content_len": 100}, {"role": "user", "content_len": 30}]}},
        {"event": "side_request", "data": {"tools": []}},
        {"event": "request", "data": {"messages": [
            {"role": "system", "content_len": 100}, {"role": "user", "content_len": 30},
            {"role": "assistant", "tool_call_ids": ["call_happy_1"]},
            {"role": "tool", "tool_call_id": "call_happy_1", "content_len": 145}]}},
    ]
    assert check_trace(events) == []
    broken = [e for e in events if e["event"] != "side_request"]
    assert check_trace(broken) == []
    no_tool = [dict(e, data=dict(e["data"], messages=e["data"]["messages"][:3]))
               if e["event"] == "request" and len(e["data"]["messages"]) > 3 else e for e in events]
    assert check_trace(no_tool)


def test_structural_comparison(lab):
    _, a, _ = run_scenario(lab, "happy_tool_call")
    _, b, _ = run_scenario(lab, "http_429")
    result = compare_traces(a, b, "reference-py", "reference-py-429")
    assert result["checks"]["same_faults_injected"] is False
    assert "agreement" not in result
