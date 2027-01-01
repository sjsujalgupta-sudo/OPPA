"""End-to-end tests for the OPPA mock server, reference harness, and trace analyzer."""

from __future__ import annotations

import argparse
from pathlib import Path

import anyio
import httpx
import pytest

from probe_lab import mock_llm, reference_harness
from probe_lab.trace import compare_traces, load_trace, summarize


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
    client, tmp_path = lab
    run_id = f"test_{scenario}"
    client.post("/control/reset", json={"scenario": scenario, "run_id": run_id})
    trace_path, info = reference_harness.run(make_args(scenario, run_id, Path(__file__).resolve().parent.parent), client)
    return info, summarize(load_trace(trace_path)), load_trace(trace_path)


def test_happy_tool_call(lab):
    info, metrics, _ = run_scenario(lab, "happy_tool_call")
    assert info["outcome"] == "completed"
    assert metrics["requests"] == 2
    assert metrics["tool_execs"] == 1
    assert metrics["tool_exec_errors"] == 0
    assert metrics["faults_injected"] == []
    assert metrics["role_sequence"] == ["user", "assistant", "tool"]


def test_malformed_tool_json_recovery(lab):
    info, metrics, _ = run_scenario(lab, "malformed_tool_json")
    assert info["outcome"] == "completed"
    assert metrics["faults_injected"] == ["malformed_tool_json"]
    assert metrics["malformed_tool_args"] == 1
    assert metrics["tool_exec_errors"] == 1


def test_unknown_tool_recovery(lab):
    info, metrics, _ = run_scenario(lab, "unknown_tool")
    assert info["outcome"] == "completed"
    assert metrics["faults_injected"] == ["unknown_tool"]
    assert metrics["tool_exec_errors"] == 1
    assert metrics["tool_execs"] == 2


def test_http_429_retry(lab):
    info, metrics, events = run_scenario(lab, "http_429")
    assert info["outcome"] == "completed"
    assert metrics["faults_injected"] == ["http_429"]
    assert metrics["requests"] == 3
    assert any(e["event"] == "harness_error" and e["data"].get("status") == 429 for e in events)


def test_truncated_sse_recovery(lab):
    info, metrics, events = run_scenario(lab, "truncated_sse")
    assert info["outcome"] == "completed"
    assert metrics["faults_injected"] == ["truncated_sse"]
    assert metrics["truncated_responses"] == 1
    assert any(e["event"] == "harness_error" and e["data"].get("kind") == "truncated_stream" for e in events)


def test_oversized_output_recovery(lab):
    info, metrics, _ = run_scenario(lab, "oversized_output")
    assert info["outcome"] == "completed"
    assert metrics["faults_injected"] == ["oversized_output"]
    assert metrics["context_trims"] >= 1


def test_models_endpoint(lab):
    client, _ = lab
    resp = client.get("/v1/models")
    assert resp.status_code == 200
    assert resp.json()["data"][0]["id"] == "oppa-mock"


def test_structural_comparison(lab):
    _, a, _ = run_scenario(lab, "happy_tool_call")
    _, b, _ = run_scenario(lab, "http_429")
    result = compare_traces(a, b, "reference-py", "reference-py-429")
    assert result["checks"]["same_faults_injected"] is False
    assert 0.0 < result["agreement"] < 1.0
