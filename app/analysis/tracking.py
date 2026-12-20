"""Forward track record — the only honest test of the *whole* system.

`backtest.py` can reconstruct the price-driven half of the model historically,
but not the news half: the article corpus is days old, not months. So the only
way to learn whether the full system — news sentiment included — predicts
anything is to write down today's prediction, wait, and grade it.

That takes weeks to become meaningful, which is precisely why it records from
the first watcher cycle instead of when someone gets around to it.

Grading uses the same excess-return convention as the backtest (sector proxy
minus benchmark), so the two numbers are directly comparable.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from .._compat import utcnow
from ..models import SectorSnapshot
from .backtest import backtest_universe
from .features import load_closes

DEFAULT_HORIZON = 15


def record(db: Session, view, as_of: str | None = None) -> int:
    """Persist today's sector predictions. Idempotent per (date, sector)."""
    day = as_of or date.today().isoformat()
    existing = set(
        db.scalars(
            select(SectorSnapshot.sector).where(SectorSnapshot.date == day)
        ).all()
    )

    written = 0
    for rec in view.recommendations:
        if rec["sector"] in existing:
            continue
        db.add(
            SectorSnapshot(
                date=day,
                sector=rec["sector"],
                score=rec["score"],
                algotra_score=rec.get("algotra_score", 100.0),
                stance=rec["stance"],
                conviction=rec["conviction"],
                flags=[f["rule"] for f in rec.get("flags", [])],
            )
        )
        written += 1
    db.flush()
    return written


def grade(db: Session, horizon: int = DEFAULT_HORIZON) -> dict:
    """Grade every snapshot old enough to have a realised outcome."""
    universe = backtest_universe()
    cutoff = (date.today() - timedelta(days=int(horizon * 1.5))).isoformat()

    pending = db.scalars(
        select(SectorSnapshot).where(
            SectorSnapshot.graded_at.is_(None),
            SectorSnapshot.date <= cutoff,
        )
    ).all()
    if not pending:
        return {"graded": 0, "reason": "nothing old enough to grade yet"}

    # date -> close, per series, loaded once.
    prices: dict[str, dict[str, float]] = {}

    def series_prices(key: str) -> dict[str, float]:
        if key not in prices:
            dates, closes, _ = load_closes(db, key)
            prices[key] = dict(zip(dates, (float(c) for c in closes)))
        return prices[key]

    graded, skipped = 0, 0
    for snapshot in pending:
        spec = universe.get(snapshot.sector)
        if spec is None:
            # No price proxy — this sector can never be graded. Mark it so it
            # stops being re-examined on every run.
            snapshot.graded_at = utcnow()
            snapshot.horizon_days = horizon
            skipped += 1
            continue

        proxy, benchmark, _ = spec
        proxy_px, bench_px = series_prices(proxy), series_prices(benchmark)

        start = snapshot.date
        if start not in proxy_px or start not in bench_px:
            skipped += 1
            continue

        # Find the first trading date at least `horizon` calendar days later.
        target = (
            datetime.fromisoformat(start).date() + timedelta(days=horizon)
        ).isoformat()
        later = sorted(d for d in proxy_px if d >= target and d in bench_px)
        if not later:
            skipped += 1  # not enough forward data yet — try again next run
            continue
        end = later[0]

        if proxy_px[start] <= 0 or bench_px[start] <= 0:
            skipped += 1
            continue

        excess = (proxy_px[end] / proxy_px[start] - 1.0) - (
            bench_px[end] / bench_px[start] - 1.0
        )
        snapshot.forward_excess_return = float(excess)
        snapshot.horizon_days = horizon
        snapshot.graded_at = utcnow()
        snapshot.correct = (
            None if abs(snapshot.score) <= 0.05
            else (snapshot.score > 0) == (excess > 0)
        )
        graded += 1

    db.flush()
    return {"graded": graded, "skipped": skipped, "horizon_days": horizon}


def record_card(db: Session) -> dict:
    """The live track record so far, with an honest read on its weight."""
    rows = db.scalars(
        select(SectorSnapshot).where(SectorSnapshot.correct.is_not(None))
    ).all()

    total_snapshots = db.scalar(
        select(SectorSnapshot.id).limit(1)
    ) is not None

    if not rows:
        return {
            "graded_predictions": 0,
            "status": "accumulating" if total_snapshots else "not started",
            "note": (
                "Forward tracking needs roughly 30 trading days before the "
                "first predictions can be graded, and several months before "
                "the numbers mean anything."
            ),
        }

    scores = np.array([r.score for r in rows])
    returns = np.array([r.forward_excess_return for r in rows])
    correct = np.array([bool(r.correct) for r in rows])

    by_stance: dict[str, dict] = {}
    for stance in ("tailwind", "neutral", "headwind"):
        members = [r for r in rows if r.stance == stance]
        if members:
            member_returns = np.array([r.forward_excess_return for r in members])
            by_stance[stance] = {
                "n": len(members),
                "mean_excess_return_pct": round(
                    float(member_returns.mean()) * 100, 3
                ),
                "hit_rate": round(
                    float(np.mean([bool(r.correct) for r in members])), 3
                ),
            }

    # A hit rate needs a few hundred observations before it separates from
    # chance. Say so rather than presenting 20 samples as a track record.
    n = len(rows)
    weight = (
        "meaningful" if n >= 300
        else "indicative" if n >= 100
        else "too few to interpret"
    )

    return {
        "graded_predictions": n,
        "distinct_days": len({r.date for r in rows}),
        "hit_rate": round(float(correct.mean()), 4),
        "mean_excess_return_pct": round(float(returns.mean()) * 100, 3),
        "correlation": round(float(np.corrcoef(scores, returns)[0, 1]), 4)
        if scores.std() > 0 and returns.std() > 0 else 0.0,
        "by_stance": by_stance,
        "sample_weight": weight,
        "note": (
            "Live out-of-sample record of the full model, news included — "
            "the only test the historical backtest cannot perform."
        ),
    }
