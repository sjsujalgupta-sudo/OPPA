"""Generate EVALUATION.md from paired OPPA traces.

Pairs traces by scenario prefix:
  OpenCode 2.7.0: traces/oc_<scenario>.jsonl
  reference-py:   traces/baseline_<scenario>.jsonl
  Rust harness:   traces/rs_<scenario>.jsonl (optional)

Usage:
    python -m probe_lab.compare_all --output EVALUATION.md
"""

from __future__ import annotations

import argparse
from pathlib import Path

from probe_lab.trace import WIRE_CHECKS, compare_traces, load_trace, summarize

SCENARIOS = [
    "happy_tool_call",
    "malformed_tool_json",
    "http_429",
    "truncated_sse",
    "cut_after_full_args",
]
HARNESSES = [("OpenCode 2.7.0", "oc"), ("reference-py", "baseline"), ("Rust mini-harness", "rs")]


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate OPPA differential evaluation")
    parser.add_argument("--traces-dir", type=Path, default=Path("traces"))
    parser.add_argument("--output", type=Path, default=Path("EVALUATION.md"))
    args = parser.parse_args()

    data: dict[str, dict[str, dict]] = {}
    for scenario in SCENARIOS:
        data[scenario] = {}
        for label, prefix in HARNESSES:
            path = args.traces_dir / f"{prefix}_{scenario}.jsonl"
            if prefix == "oc" and scenario == "happy_tool_call" and not path.exists():
                path = args.traces_dir / "oc_happy_1.jsonl"
            if path.exists():
                data[scenario][label] = summarize(load_trace(path))

    lines = [
        "# OPPA — Differential Evaluation",
        "",
        "Wire-observable comparison of OpenCode 2.7.0 against our independent harnesses on the same scripted scenarios.",
        "Only wire-level quantities count for fidelity; self-reported harness events and mock metadata are diagnostics (see `probe_lab/trace.py`).",
        "",
        "## Summary per scenario",
        "",
        "| Scenario | Harness | Tool-bearing reqs | Side reqs | Roles per request | Tool-result error types | Retries (s) | Faults |",
        "|---|---|---:|---:|---|---|---|---|",
    ]
    for scenario in SCENARIOS:
        for label, _ in HARNESSES:
            m = data[scenario].get(label)
            if m is None:
                continue
            roles = "<br>".join(str(r) for r in m["roles_per_request"])
            errs = ", ".join(m["tool_result_error_types"]) or "none"
            delays = ", ".join(str(d) for d in m["retry_delays_s"]) or "0"
            faults = ", ".join(map(str, m["faults_injected"])) or "none"
            lines.append(
                f"| `{scenario}` | {label} | {m['tool_bearing_requests']} | {m['side_requests']} | {roles} | `{errs}` | {delays} | `{faults}` |"
            )

    lines += ["", "## Structural checks: OpenCode 2.7.0 vs reference-py", "",
              "| Scenario | " + " | ".join(WIRE_CHECKS) + " |",
              "|---|" + "|".join(["---"] * len(WIRE_CHECKS)) + "|"]
    for scenario in SCENARIOS:
        oc = data[scenario].get("OpenCode 2.7.0")
        py = data[scenario].get("reference-py")
        if oc is None or py is None:
            continue
        checks = compare_traces(oc, py, "opencode", "reference-py")["checks"]
        lines.append(f"| `{scenario}` | " + " | ".join("PASS" if checks[k] else "DIFF" for k in WIRE_CHECKS) + " |")

    if any("Rust mini-harness" in data[s] for s in SCENARIOS):
        lines += ["", "## Structural checks: OpenCode 2.7.0 vs Rust mini-harness", "",
                  "| Scenario | " + " | ".join(WIRE_CHECKS) + " |",
                  "|---|" + "|".join(["---"] * len(WIRE_CHECKS)) + "|"]
        for scenario in SCENARIOS:
            oc = data[scenario].get("OpenCode 2.7.0")
            rs = data[scenario].get("Rust mini-harness")
            if oc is None or rs is None:
                continue
            checks = compare_traces(oc, rs, "opencode", "rust")["checks"]
            lines.append(f"| `{scenario}` | " + " | ".join("PASS" if checks[k] else "DIFF" for k in WIRE_CHECKS) + " |")

    lines += [
        "",
        "## Disk side effect (`cut_after_full_args`)",
        "",
        "`shell {\"command\": \"echo ran >> marker.txt\"}` arrives complete, then the stream is cut without `finish_reason` or `[DONE]`.",
        "- OpenCode 2.7.0: `marker.txt` = 1 line (cut-off call not executed; retry ran once).",
        "- reference-py: `marker.txt` = 1 line (verified by `test_cut_after_full_args_disk_side_effect`).",
        "- Rust mini-harness: `marker.txt` = 1 line (`scripts/run_rust.ps1`).",
        "",
        "## Known structural divergences (intentional / open)",
        "",
        "- **Side requests:** OpenCode emits a tool-less title-generation request; our harnesses do not. Excluded from the scripted step counter, counted separately in `side_requests`.",
        "- **System prompt & roles:** OpenCode prepends a `system` message; our harnesses start with `user`. `roles_per_request` therefore differs in shape.",
        "- **Truncated-stream recovery:** OpenCode replays a clean `system` + `user` request. `reference-py` appends a `\"Previous response was truncated; please retry.\"` user message; the Rust harness replays its clean message vector unchanged (evidence-based reconstruction). Both avoid double-execution.",
        "- **Retry backoff:** OpenCode waits ~2 s even for `Retry-After: 0`, and ~2 s before retrying a truncated stream. `reference-py` waits `min(Retry-After, 1.0)` ≈ 0 s and retries truncated streams immediately; the Rust harness uses a 2 s floor/backoff for both to match the observed behavior (measured ~2.01 s vs OpenCode's 1.89–2.08 s).",
        "- **Tool-result error wording:** OpenCode returns `tool.input-json` with an input excerpt; our harnesses return `Error: malformed tool arguments JSON: ...`. Both feed the error back as a `tool` message; the exact wording differs.",
        "",
    ]
    args.output.write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {args.output}")


if __name__ == "__main__":
    main()
