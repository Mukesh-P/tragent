#!/usr/bin/env python
"""Test the driver coefficients against realised prices.

    .venv/bin/python scripts/calibrate.py
    .venv/bin/python scripts/calibrate.py --all        # include inconclusive
    .venv/bin/python scripts/calibrate.py --json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.analysis.calibration import calibrate, summarise  # noqa: E402
from app.database import init_db, session_scope  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Calibrate driver coefficients")
    parser.add_argument("--all", action="store_true",
                        help="show inconclusive pairs too")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--lookback", type=int, default=400)
    args = parser.parse_args()

    init_db()
    with session_scope() as db:
        fits = calibrate(db, lookback=args.lookback)

    if not fits:
        print("\n  No pairs testable — collect price data first "
              "(.venv/bin/python scripts/collect.py)\n")
        return 1

    stats = summarise(fits)

    if args.json:
        print(json.dumps(
            {"summary": stats, "fits": [f.as_dict() for f in fits]},
            indent=2,
        ))
        return 0

    print("\n" + "=" * 78)
    print("  DRIVER COEFFICIENT CALIBRATION")
    print("=" * 78)
    print(f"  {stats['pairs_tested']} pairs tested · "
          f"{stats['significant']} statistically significant · "
          f"{stats['pairs_untestable']} untestable (no price proxy)")
    if stats["agreement_rate"] is not None:
        print(f"  Of the significant results, "
              f"{stats['confirms']} confirm the prior and "
              f"{stats['contradicts']} contradict it "
              f"({stats['agreement_rate']:.0%} agreement)")
    if stats["direct_proxy_agreement"] is not None:
        print(f"  Restricted to direct proxies (no proxy error): "
              f"{stats['direct_proxy_agreement']:.0%} agreement across "
              f"{stats['direct_proxy_significant']} results")

    shown = fits if args.all else [f for f in fits if f.significant]

    print(f"\n  {'sector':20} {'driver':14} {'prior':>6} {'beta':>8} "
          f"{'t':>6} {'R²':>6}  verdict")
    print("  " + "-" * 74)
    for fit in shown:
        flag = "  ←" if fit.verdict == "CONTRADICTS" else ""
        print(f"  {fit.sector[:20]:20} {fit.driver[:14]:14} "
              f"{fit.prior:>+6.2f} {fit.beta:>+8.3f} {fit.t_stat:>+6.1f} "
              f"{fit.r_squared:>6.3f}  {fit.verdict}{flag}")

    contradictions = [f for f in fits if f.verdict == "CONTRADICTS"]
    if contradictions:
        print("\n  CONTRADICTED PRIORS — worth re-examining")
        print("  " + "-" * 74)
        for fit in contradictions:
            direction = "helps" if fit.prior > 0 else "hurts"
            actual = "outperformed" if fit.beta > 0 else "underperformed"
            print(f"  {fit.driver} → {fit.sector}")
            print(f"    prior says rising {fit.driver} {direction} it "
                  f"({fit.prior:+.2f}); over {fit.observations} days it "
                  f"{actual} (beta {fit.beta:+.3f}, t={fit.t_stat:+.1f})")
            if fit.proxy_quality == "loose":
                print(f"    note: '{fit.proxy}' is a loose proxy for this "
                      f"sector — the mismatch may be the proxy, not the prior")

    print(f"\n  {stats['caveat']}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
