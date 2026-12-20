#!/usr/bin/env python
"""Print the current market view — no LLM required.

    .venv/bin/python scripts/report.py
    .venv/bin/python scripts/report.py --sector "Oil & Gas"
    .venv/bin/python scripts/report.py --scenarios worst
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.analysis.engine import build_view, summarise  # noqa: E402
from app.database import init_db, session_scope  # noqa: E402

BAR_WIDTH = 22


def bar(value: float, scale: float = 0.6) -> str:
    """A small signed bar so a column of scores reads at a glance."""
    half = BAR_WIDTH // 2
    filled = int(min(abs(value) / scale, 1.0) * half)
    if value >= 0:
        return " " * half + "█" * filled + " " * (half - filled)
    return " " * (half - filled) + "█" * filled + " " * half


def main() -> int:
    parser = argparse.ArgumentParser(description="Tragent market report")
    parser.add_argument("--sector", help="drill into one sector")
    parser.add_argument("--scenarios", choices=["likely", "best", "worst"],
                        help="show scenarios of this kind")
    parser.add_argument("--hours", type=int, default=72, help="news lookback")
    args = parser.parse_args()

    init_db()
    with session_scope() as db:
        view = build_view(db, lookback_hours=args.hours)

    corpus = view.corpus
    print("\n" + "=" * 78)
    print(f"  TRAGENT MARKET VIEW — {view.generated_at[:16].replace('T', ' ')} UTC")
    print("=" * 78)
    print(
        f"  {corpus['unique_after_dedupe']} unique articles / "
        f"{corpus['articles']} collected · {corpus['sources_active']} sources · "
        f"diversity {corpus['source_diversity']:.2f}"
    )
    regions = ", ".join(
        f"{r}: {d['sentiment']:+.2f} ({d['count']})"
        for r, d in sorted(view.regions.items(), key=lambda kv: -kv[1]["count"])
    )
    print(f"  Regional tone — {regions}")

    if args.sector:
        return _sector_detail(view, args.sector)
    if args.scenarios:
        return _scenarios(view, args.scenarios)

    print("\n  DRIVERS" + " " * 30 + "score        conf   news")
    print("  " + "-" * 74)
    ranked = sorted(
        view.drivers.values(), key=lambda d: -abs(d["score"]) * d["confidence"]
    )
    for d in ranked:
        marker = {"up": "▲", "down": "▼", "flat": "·"}[d["direction"]]
        print(
            f"  {marker} {d['label'][:30]:30} {bar(d['score'])} "
            f"{d['score']:+.2f}  {d['confidence']:.2f}  {d['news_volume']:>4}"
        )

    print("\n  SECTOR VIEW (Algotra scale: 100 = average, 15 = 1 std)")
    print(f"  {'sector':24}{'':13}{'score':>7} {'rating':11} {'P(+)':>5} {'p05':>6}  flags")
    print("  " + "-" * 74)
    for rec in view.recommendations[:16]:
        if rec["stance"] == "neutral" and abs(rec["score"]) < 0.05:
            continue
        p05 = rec["downside_p05"]
        downside = f"{p05:+.2f}" if p05 is not None else "    —"
        flags = ",".join(rec.get("downgraded_by", [])) or ""
        print(
            f"  {rec['sector'][:23]:24}{bar(rec['score'], 0.35)}"
            f"{rec['algotra_score']:>7.1f} {rec['rating']:11} "
            f"{rec['prob_positive']:.2f} {downside}  {flags}"
        )
    print(f"\n  {view.as_dict()['scale']['caveat']}")

    print(f"\n  SCENARIO SPACE")
    print("  " + "-" * 74)
    print(f"  {view.scenarios.coverage_note}")

    print(f"\n  SUMMARY")
    print("  " + "-" * 74)
    for line in summarise(view).split(". "):
        if line.strip():
            print(f"  {line.strip().rstrip('.')}.")

    print("\n  TOP STORIES")
    print("  " + "-" * 74)
    for story in view.top_stories[:6]:
        print(f"  [{story['sentiment']:+.2f}] {story['title'][:66]}")
        print(f"          {story['source']} · {story['region']} · "
              f"{', '.join(story['themes'][:3])}")
    print()
    return 0


def _sector_detail(view, sector: str) -> int:
    detail = view.sectors.get(sector)
    if detail is None:
        print(f"\n  Unknown sector '{sector}'. Available:\n")
        for name in sorted(view.sectors):
            print(f"    {name}")
        return 1

    dist = view.scenarios.sector_distribution.get(sector, {})
    rec = next((r for r in view.recommendations if r["sector"] == sector), {})

    print(f"\n  SECTOR: {sector}")
    print("  " + "-" * 74)
    print(f"  Stance     {rec.get('stance', '?')}  "
          f"(score {rec.get('score', 0):+.3f}, conviction {rec.get('conviction', 0):.2f})")
    print(f"  Outcome    expected {dist.get('expected_impact', 0):+.3f} · "
          f"p05 {dist.get('p05', 0):+.3f} · p95 {dist.get('p95', 0):+.3f} · "
          f"P(+) {dist.get('prob_positive', 0):.2f}")
    print("\n  Driver contributions")
    for d in detail["drivers"]:
        print(f"    {d['driver_label'][:34]:34} {d['driver_direction']:5} "
              f"coef {d['coefficient']:+.2f} → {d['contribution']:+.3f}")
    print(f"\n  Best scenario   {dist.get('best_scenario', '—')}")
    print(f"  Worst scenario  {dist.get('worst_scenario', '—')}\n")
    return 0


def _scenarios(view, kind: str) -> int:
    scenarios = view.scenarios.scenarios
    if kind == "likely":
        chosen = sorted(scenarios, key=lambda s: -s.probability)
    elif kind == "best":
        chosen = sorted(scenarios, key=lambda s: -s.expected_impact)
    else:
        chosen = sorted(scenarios, key=lambda s: s.expected_impact)

    print(f"\n  SCENARIOS ({kind}) — {len(scenarios)} enumerated")
    print("  " + "-" * 74)
    for s in chosen[:10]:
        print(f"\n  p={s.probability:.4f}  impact={s.expected_impact:+.3f}")
        print(f"  {s.label[:72]}")
        top = sorted(s.sector_impact.items(), key=lambda kv: -abs(kv[1]))[:5]
        print("    " + " · ".join(f"{name} {val:+.2f}" for name, val in top))
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
