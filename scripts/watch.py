#!/usr/bin/env python
"""Keep the corpus live — run continuously until stopped.

    .venv/bin/python scripts/watch.py                 # 10-min news cadence
    .venv/bin/python scripts/watch.py --news 300      # 5-min
    .venv/bin/python scripts/watch.py --once          # one cycle, then exit
    .venv/bin/python scripts/watch.py --quiet         # for logs / cron

Safe to leave running for weeks. Ctrl-C (or SIGTERM) shuts down cleanly.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.database import init_db  # noqa: E402
from app.services.watcher import AlreadyRunning, watch  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Tragent live watcher")
    parser.add_argument("--news", type=float, default=None,
                        help="news poll interval in seconds (default 600)")
    parser.add_argument("--series", type=float, default=None,
                        help="price poll interval in seconds (default 3600)")
    parser.add_argument("--once", action="store_true",
                        help="run a single cycle and exit (for cron)")
    parser.add_argument("--quiet", action="store_true",
                        help="one line per cycle, no banner")
    args = parser.parse_args()

    init_db()

    if not args.quiet:
        print("\n  Tragent watcher — Ctrl-C to stop")
        print(f"  news every {args.news or 600:.0f}s · "
              f"prices every {args.series or 3600:.0f}s · "
              f"macro and calendar daily")
        print("  Feeds that answer 304 Not Modified cost almost nothing, so an "
              "idle cycle is cheap.\n", flush=True)

    def report(outcome, schedule, burst_reason):
        stamp = datetime.now().strftime("%H:%M:%S")
        bits = [
            f"+{outcome['articles_new']} articles",
            f"{outcome['feeds_not_modified']} unchanged",
        ]
        if outcome["quotes_new"]:
            bits.append(f"+{outcome['quotes_new']} bars")
        if outcome["feeds_failed"]:
            bits.append(f"{outcome['feeds_failed']} failed")
        if burst_reason:
            bits.append(f"BURST ({burst_reason})")
        elif schedule.quiet_multiplier > 1.0:
            bits.append(f"quiet x{schedule.quiet_multiplier:.1f}")

        print(f"  {stamp}  {' · '.join(bits)}  [{outcome['duration_seconds']:.0f}s]",
              flush=True)
        if outcome["summary"] and not args.quiet:
            print(f"            {outcome['summary'][:150]}", flush=True)
        for err in outcome["errors"][:2]:
            print(f"            ! {err[:100]}", flush=True)

    try:
        stats = watch(
            news_interval=args.news,
            series_interval=args.series,
            once=args.once,
            on_cycle=report,
        )
    except AlreadyRunning as exc:
        print(f"\n  {exc}\n")
        return 1
    except KeyboardInterrupt:
        print("\n  stopped\n")
        return 0

    print(f"\n  {stats.cycles} cycles · {stats.articles} new articles · "
          f"{stats.quotes} new bars · {stats.errors} errors\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
