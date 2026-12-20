#!/usr/bin/env python
"""Run the full pipeline: collect -> enrich -> analyse.

    .venv/bin/python scripts/collect.py            # everything
    .venv/bin/python scripts/collect.py --no-macro # skip keyed macro sources
    .venv/bin/python scripts/collect.py --analyse-only
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.database import init_db  # noqa: E402
from app.services.pipeline import run_pipeline  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Tragent data pipeline")
    parser.add_argument("--no-macro", action="store_true",
                        help="skip FRED/EIA (they need free API keys)")
    parser.add_argument("--analyse-only", action="store_true",
                        help="re-analyse stored data without fetching")
    parser.add_argument("--json", action="store_true", help="raw JSON output")
    args = parser.parse_args()

    init_db()
    report = run_pipeline(
        collect=not args.analyse_only,
        include_macro=not args.no_macro,
        analyse=True,
    )

    if args.json:
        print(json.dumps(report.as_dict(), indent=2, default=str))
        return 0

    print(f"\nTragent pipeline — {report.duration_seconds:.0f}s\n")
    for name, step in report.steps.items():
        if isinstance(step, dict) and step.get("status") == "failed":
            print(f"  {name:22} FAILED  {step['error'][:70]}")
        elif name == "news":
            print(f"  {name:22} {step['stored']:>5} new articles "
                  f"({step['details']['feeds_failed']}/{step['details']['feeds_tried']} "
                  f"feeds unavailable)")
        elif name == "series":
            d = step["details"]
            print(f"  {name:22} {step['stored']:>5} new bars, "
                  f"{d['series_ok']}/{d['series_tried']} series live")
            if d.get("degraded"):
                print(f"  {'':22}       degraded: {', '.join(d['degraded'])}")
        elif name == "enrich":
            print(f"  {name:22} {step['enriched']:>5} articles scored, "
                  f"{step['duplicates_marked']} duplicates clustered")
        elif name == "analysis":
            print(f"  {name:22} {step['scenarios']:>5} scenarios over "
                  f"{len(step['active_drivers'])} active drivers")
        elif isinstance(step, dict) and "stored" in step:
            print(f"  {name:22} {step['stored']:>5} stored")
        else:
            print(f"  {name:22} {step}")

    if report.summary:
        print(f"\n{report.summary}\n")
    if report.errors:
        print(f"{len(report.errors)} non-fatal source errors "
              f"(first 3 shown):")
        for err in report.errors[:3]:
            print(f"  - {err[:110]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
