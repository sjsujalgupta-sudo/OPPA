"""OPPA trace analyzer: structural summaries and differential reports.

Usage:
    python -m probe_lab.analyze traces/a.jsonl [traces/b.jsonl] \
        --report EVALUATION.md --chart traces/comparison.png
"""

from __future__ import annotations

import argparse
from pathlib import Path

from probe_lab.trace import compare_traces, load_trace, render_report, summarize


def make_chart(path_a: Path, path_b: Path | None, output: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    a = summarize(load_trace(path_a))
    series = [(path_a.stem, a["request_bytes"])]
    if path_b is not None:
        b = summarize(load_trace(path_b))
        series.append((path_b.stem, b["request_bytes"]))

    fig, ax = plt.subplots(figsize=(9, 4))
    for label, values in series:
        ax.plot(range(1, len(values) + 1), values, marker="o", label=label)
    ax.set_xlabel("Request #")
    ax.set_ylabel("Serialized request bytes (structural metadata)")
    ax.set_title("OPPA context growth per request")
    ax.legend()
    ax.grid(True, alpha=0.3)
    output.parent.mkdir(parents=True, exist_ok=True)
    fig.tight_layout()
    fig.savefig(output)
    plt.close(fig)


def main() -> None:
    parser = argparse.ArgumentParser(description="Analyze and compare OPPA traces")
    parser.add_argument("trace_a", type=Path)
    parser.add_argument("trace_b", type=Path, nargs="?")
    parser.add_argument("--label-a", default=None)
    parser.add_argument("--label-b", default=None)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--chart", type=Path)
    args = parser.parse_args()

    events_a = load_trace(args.trace_a)
    sum_a = summarize(events_a)
    if args.trace_b is None:
        print(f"=== {args.label_a or args.trace_a.stem} ===")
        for key, value in sum_a.items():
            print(f"  {key}: {value}")
    else:
        sum_b = summarize(load_trace(args.trace_b))
        result = compare_traces(
            sum_a, sum_b,
            args.label_a or args.trace_a.stem,
            args.label_b or args.trace_b.stem,
        )
        report = render_report(result)
        print(report)
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(report, encoding="utf-8")

    if args.chart:
        make_chart(args.trace_a, args.trace_b, args.chart)


if __name__ == "__main__":
    main()
