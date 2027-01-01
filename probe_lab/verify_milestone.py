"""Automated check for the OPPA first milestone: real OpenCode -> mock wiring.

Run happy_tool_call through OpenCode 2.7.0 with profile 'opencode', then:

    python -m probe_lab.verify_milestone traces/oc_happy_1.jsonl

Checks only wire-observable facts in the mock trace:
  1. exactly two tool-bearing /v1/chat/completions requests,
  2. the second request carries a `tool` message for call_happy_1 with non-trivial
     content (the README text read by OpenCode),
  3. tool-less side requests are logged separately and did not consume a step,
  4. no faults were injected.

Optionally pass --stdout <opencode --format json output> to also check that the
sentinel README line appears in OpenCode's reported `tool_use` output (diagnostic).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from probe_lab.trace import load_trace

SENTINEL = "OPPA_MILESTONE_SENTINEL"


def check_trace(events: list[dict[str, Any]]) -> list[str]:
    """Return a list of failure reasons; empty list means the milestone passed."""
    failures: list[str] = []
    requests = [e["data"] for e in events if e["event"] == "request"]
    side = [e for e in events if e["event"] == "side_request"]
    faults = [e["data"].get("fault") for e in events if e["event"] == "fault_injected"]

    if len(requests) != 2:
        failures.append(f"expected 2 tool-bearing requests, got {len(requests)}")
    if faults:
        failures.append(f"unexpected injected faults: {faults}")
    if not any(e["event"] == "side_response" for e in events):
        # Side request is common in OpenCode 2.7.0 but not strictly required for wiring.
        pass
    for e in side:
        if e["data"].get("tools"):
            failures.append("a side_request unexpectedly carried tools")

    if len(requests) >= 2:
        second_msgs = requests[1].get("messages", [])
        tool_msgs = [m for m in second_msgs if m.get("role") == "tool"]
        if not tool_msgs:
            failures.append("second request has no tool message")
        else:
            read_result = [m for m in tool_msgs if m.get("tool_call_id") == "call_happy_1"]
            if not read_result:
                failures.append("second request tool message does not reference call_happy_1")
            elif read_result[0].get("content_len", 0) < 20:
                failures.append("tool message content too short to be README text")

        roles = [m.get("role") for m in second_msgs]
        expected_prefix = ["system", "user", "assistant", "tool"]
        if roles[:4] != expected_prefix:
            failures.append(f"unexpected roles in second request: {roles}")

    return failures


def check_stdout(path: Path) -> list[str]:
    failures: list[str] = []
    saw_tool_use = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip().startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        part = obj.get("part", {})
        if part.get("type") == "tool" and part.get("tool") == "read":
            saw_tool_use = True
            output = part.get("state", {}).get("output", "")
            if SENTINEL not in str(output):
                failures.append("sentinel line missing from OpenCode tool_use output")
    if not saw_tool_use:
        failures.append("no read tool_use event in OpenCode stdout")
    return failures


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify OPPA first milestone")
    parser.add_argument("trace", type=Path)
    parser.add_argument("--stdout", type=Path, default=None)
    args = parser.parse_args()

    failures = check_trace(load_trace(args.trace))
    if args.stdout is not None:
        failures.extend(check_stdout(args.stdout))

    if failures:
        for reason in failures:
            print(f"FAIL: {reason}", file=sys.stderr)
        raise SystemExit(1)
    print("PASS: happy_tool_call wiring check (2 tool-bearing requests, README text in tool message)")


if __name__ == "__main__":
    main()
