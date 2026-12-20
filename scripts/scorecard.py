#!/usr/bin/env python
"""Does the sector model predict anything? Walk-forward evaluation.

    .venv/bin/python scripts/scorecard.py
    .venv/bin/python scripts/scorecard.py --horizon 5 --horizon 15 --horizon 30
    .venv/bin/python scripts/scorecard.py --json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.analysis.backtest import run  # noqa: E402
from app.database import init_db, session_scope  # noqa: E402


def verdict(ic: float, t_stat: float) -> str:
    """Plain-language read of an information coefficient."""
    if abs(t_stat) < 1.5:
        return "no detectable signal — indistinguishable from noise"
    if ic > 0.10:
        return "suspiciously strong — check for lookahead before believing it"
    if ic > 0.03:
        return "genuine signal, in the range a useful equity model lives in"
    if ic > 0.01:
        return "weak but positive"
    if ic < -0.03:
        return "inverted — the ranking is backwards"
    return "marginal"


def main() -> int:
    parser = argparse.ArgumentParser(description="Tragent sector scorecard")
    parser.add_argument("--horizon", type=int, action="append",
                        help="forward window in trading days (repeatable)")
    parser.add_argument("--step", type=int, default=1,
                        help="days between evaluation dates")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    horizons = args.horizon or [5, 15, 30]

    init_db()
    results = {}
    with session_scope() as db:
        for horizon in horizons:
            results[horizon] = run(db, horizon=horizon, step=args.step)

    if args.json:
        print(json.dumps(
            {str(h): r.as_dict() for h, r in results.items()}, indent=2
        ))
        return 0

    print("\n" + "=" * 78)
    print("  TRAGENT SCORECARD — does the sector ranking predict returns?")
    print("=" * 78)

    first = results[horizons[0]]
    if first.dates_evaluated == 0:
        print(f"\n  {first.caveat}\n")
        return 1

    print(f"\n  {'horizon':>8} {'dates':>7} {'preds':>7} {'IC':>8} "
          f"{'t':>6} {'hit rate':>9}   read")
    print("  " + "-" * 74)
    for horizon in horizons:
        r = results[horizon]
        if r.dates_evaluated == 0:
            print(f"  {horizon:>6}d  {r.caveat}")
            continue
        print(f"  {horizon:>6}d {r.dates_evaluated:>7} {r.predictions:>7} "
              f"{r.information_coefficient:>+8.4f} {r.ic_t_stat:>+6.1f} "
              f"{r.hit_rate:>8.1%}   {verdict(r.information_coefficient, r.ic_t_stat)}")

    headline = results[horizons[len(horizons) // 2]]

    print(f"\n  REALISED RETURN BY PREDICTED STANCE "
          f"({headline.horizon}-day horizon)")
    print("  " + "-" * 74)
    print(f"  {'bucket':28} {'n':>6} {'mean':>9} {'median':>9} {'% positive':>11}")
    for label, stats in headline.by_bucket.items():
        if not stats.get("n"):
            print(f"  {label:28} {0:>6}")
            continue
        print(f"  {label:28} {stats['n']:>6} "
              f"{stats['mean_excess_return_pct']:>+8.2f}% "
              f"{stats['median_excess_return_pct']:>+8.2f}% "
              f"{stats['pct_positive']:>10.1%}")
    print("\n  A working model shows mean excess return rising monotonically "
          "down this table.")

    print(f"\n  PER SECTOR ({headline.horizon}-day)")
    print("  " + "-" * 74)
    print(f"  {'sector':24} {'n':>6} {'hit rate':>10} {'corr':>8}")
    for sector, stats in headline.per_sector.items():
        print(f"  {sector[:24]:24} {stats['n']:>6} "
              f"{stats['hit_rate']:>9.1%} {stats['correlation']:>+8.3f}")

    print(f"\n  {headline.caveat}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
