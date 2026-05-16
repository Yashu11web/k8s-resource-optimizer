#!/usr/bin/env python3
"""
CLI entrypoint.

Usage
-----
    python cli.py input.json
    python cli.py input.json --output results.json
    cat input.json | python cli.py -
"""

import argparse
import json
import sys

from app.optimizer import WorkloadMetrics, analyze_all
from app.schemas import WorkloadInput, OptimizationResponse


def load_input(path: str) -> list[dict]:
    if path == "-":
        return json.load(sys.stdin)
    with open(path) as fh:
        return json.load(fh)


def main():
    parser = argparse.ArgumentParser(
        description="K8s Resource Optimizer – CLI mode"
    )
    parser.add_argument(
        "input",
        help="Path to JSON metrics file, or '-' to read from stdin",
    )
    parser.add_argument(
        "--output", "-o",
        default=None,
        help="Write results to this file instead of stdout",
    )
    parser.add_argument(
        "--only-flagged",
        action="store_true",
        help="Only print workloads that have at least one recommendation",
    )
    args = parser.parse_args()

    # ── Load & validate ───────────────────────────────────────────────────────
    try:
        raw = load_input(args.input)
    except (FileNotFoundError, json.JSONDecodeError) as exc:
        print(f"[ERROR] Could not read input: {exc}", file=sys.stderr)
        sys.exit(1)

    if not isinstance(raw, list):
        print("[ERROR] Input JSON must be an array", file=sys.stderr)
        sys.exit(1)

    workloads: list[WorkloadMetrics] = []
    for i, item in enumerate(raw):
        try:
            validated = WorkloadInput(**item)
            workloads.append(
                WorkloadMetrics(
                    deployment=validated.deployment,
                    cpu_request=validated.cpu_request,
                    cpu_usage_avg=validated.cpu_usage_avg,
                    memory_request=validated.memory_request,
                    memory_usage_avg=validated.memory_usage_avg,
                )
            )
        except Exception as exc:
            print(f"[ERROR] Item {i} is invalid: {exc}", file=sys.stderr)
            sys.exit(1)

    # ── Analyse ───────────────────────────────────────────────────────────────
    results = analyze_all(workloads)

    if args.only_flagged:
        results = [
            r for r in results
            if r.recommended_cpu is not None or r.recommended_memory is not None
        ]

    output = [
        OptimizationResponse(**r.__dict__).model_dump(exclude_none=False)
        for r in results
    ]

    serialised = json.dumps(output, indent=2)

    if args.output:
        with open(args.output, "w") as fh:
            fh.write(serialised)
        print(f"Results written to {args.output}")
    else:
        print(serialised)


if __name__ == "__main__":
    main()
