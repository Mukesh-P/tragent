"""One entry point that turns stored data into a defensible view.

    features  ->  driver states  ->  sector impact
                                 ->  exhaustive scenarios  ->  distribution
                                                           ->  recommendations

Deterministic end to end: same data in, same view out, no LLM involved. The
agent layer sits *above* this and reasons about its output rather than replacing
it, which keeps the numbers reproducible and the token spend bounded.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .._compat import utcnow
from ..models import AnalysisRun, Event, Quote, Recommendation, Scenario as ScenarioRow
from . import rules, scoring
from .drivers import ALL_SECTORS, DriverState, read_driver_states, sector_impact
from .features import compute_all, correlation_matrix
from .news_signal import coverage, region_sentiment, surprises, theme_sentiment
from .scenarios import ScenarioAnalysis, enumerate_scenarios

#: Series worth correlating — the cross-asset spine.
_CORE_SERIES = [
    "brent", "gold", "silver", "copper", "dxy", "usdinr",
    "nifty", "sp500", "sti", "klci", "us_treasury_long", "semis",
]


@dataclass
class MarketView:
    generated_at: str
    drivers: dict[str, dict]
    sectors: dict[str, dict]
    scenarios: ScenarioAnalysis
    features: dict[str, dict]
    themes: dict[str, dict]
    regions: dict[str, dict]
    top_stories: list[dict]
    corpus: dict
    correlations: dict[str, dict[str, float]] = field(default_factory=dict)
    recommendations: list[dict] = field(default_factory=list)
    freshness: dict = field(default_factory=dict)
    upcoming_events: list[dict] = field(default_factory=list)

    def as_dict(self, verbose: bool = False) -> dict:
        payload = {
            "generated_at": self.generated_at,
            "corpus": self.corpus,
            "data_freshness": self.freshness,
            "scale": {
                "convention": "Algotra-compatible: 100 = average, 15 points per "
                              "standard deviation",
                "good_score": scoring.GOOD_SCORE,
                "exit_score": scoring.EXIT_SCORE,
                "ratings": scoring.RATING_ORDER,
                "caveat": scoring.CAVEAT,
            },
            "drivers": self.drivers,
            "sectors": self.sectors,
            "recommendations": self.recommendations,
            "scenarios": self.scenarios.as_dict(),
            "regions": self.regions,
            "upcoming_events": self.upcoming_events,
            "top_stories": self.top_stories,
        }
        if verbose:
            payload["features"] = self.features
            payload["themes"] = self.themes
            payload["correlations"] = self.correlations
        return payload


def _build_recommendations(
    sectors: dict[str, dict], distribution: dict[str, dict]
) -> list[dict]:
    """Turn the sector view into stances, with the asymmetry made explicit.

    Conviction deliberately penalises dispersion: a sector with a strong mean
    but a wide scenario spread is a weaker call than a modest, robust one.
    """
    out: list[dict] = []
    for sector, view in sectors.items():
        dist = distribution.get(sector, {})
        expected = dist.get("expected_impact", view["score"])
        dispersion = dist.get("dispersion", 0.0)
        prob_positive = dist.get("prob_positive", 0.5)

        # Blend the point view with the scenario-weighted expectation.
        blended = 0.5 * view["score"] + 0.5 * expected
        robustness = 1.0 / (1.0 + max(dispersion, 0.0) * 1.5)
        conviction = min(1.0, abs(blended) * 1.6 * robustness)

        if blended > 0.10:
            stance = "tailwind"
        elif blended < -0.10:
            stance = "headwind"
        else:
            stance = "neutral"

        top_drivers = view.get("drivers", [])[:3]
        if top_drivers:
            reason = "; ".join(
                f"{d['driver_label']} {d['driver_direction']} "
                f"({d['contribution']:+.2f})"
                for d in top_drivers
            )
        else:
            reason = "no active driver currently touches this sector"

        out.append(
            {
                "sector": sector,
                "stance": stance,
                "score": round(blended, 4),
                "conviction": round(conviction, 4),
                "prob_positive": prob_positive,
                "downside_p05": dist.get("p05"),
                "upside_p95": dist.get("p95"),
                "dispersion": round(dispersion, 4),
                "rationale": reason,
                "drivers": top_drivers,
                "worst_scenario": dist.get("worst_scenario"),
                "best_scenario": dist.get("best_scenario"),
            }
        )

    out.sort(key=lambda r: -abs(r["score"]))
    return out


def build_view(
    db: Session,
    lookback_hours: int = 72,
    max_active_drivers: int = 7,
    with_correlations: bool = True,
) -> MarketView:
    """Compute the full market view from whatever is currently stored."""
    features = compute_all(db)
    themes = theme_sentiment(db, lookback_hours=lookback_hours)
    states: dict[str, DriverState] = read_driver_states(features, themes)
    sectors = sector_impact(states)
    analysis = enumerate_scenarios(states, ALL_SECTORS, max_active=max_active_drivers)
    recommendations = _build_recommendations(sectors, analysis.sector_distribution)

    # ── Algotra parity + rule gates ───────────────────────────────────
    # Publish on Algotra's 100-centred scale, then let the rules downgrade
    # anything resting on thin, stale, or single-driver evidence.
    driver_dicts = {k: v.as_dict() for k, v in states.items()}
    freshness = rules.check_freshness(_last_bar_dates(db))
    upcoming = _upcoming_events(db, rules.EVENT_WINDOW_DAYS)

    scoring.apply_scale(recommendations)
    rules.apply(recommendations, driver_dicts, upcoming, freshness)

    correlations = (
        correlation_matrix(db, [k for k in _CORE_SERIES if k in features])
        if with_correlations else {}
    )

    return MarketView(
        generated_at=utcnow().isoformat(),
        drivers=driver_dicts,
        sectors=sectors,
        scenarios=analysis,
        features={k: v.as_dict() for k, v in features.items()},
        themes=themes,
        regions=region_sentiment(db, lookback_hours=lookback_hours),
        top_stories=surprises(db),
        corpus=coverage(db, lookback_hours=lookback_hours),
        correlations=correlations,
        recommendations=recommendations,
        freshness=freshness,
        upcoming_events=upcoming,
    )


def _last_bar_dates(db: Session) -> dict[str, str]:
    """series -> most recent stored bar date, for the staleness rule."""
    rows = db.execute(
        select(Quote.series, func.max(Quote.date)).group_by(Quote.series)
    ).all()
    return {series: last for series, last in rows}


def _upcoming_events(db: Session, days: int) -> list[dict]:
    """Scheduled catalysts inside the rule window, soonest first."""
    from datetime import date, timedelta

    today = date.today().isoformat()
    end = (date.today() + timedelta(days=days)).isoformat()
    rows = db.scalars(
        select(Event)
        .where(Event.date >= today, Event.date <= end)
        .order_by(Event.date.asc())
    ).all()
    return [
        {
            "date": e.date, "name": e.name, "region": e.region,
            "importance": e.importance, "affects": e.affects or [],
        }
        for e in rows
    ]


def persist_view(
    db: Session, view: MarketView, mode: str = "quant", question: str = ""
) -> AnalysisRun:
    """Store a view as an AnalysisRun with its scenarios and recommendations."""
    run = AnalysisRun(
        started_at=utcnow(),
        finished_at=utcnow(),
        mode=mode,
        question=question,
        article_count=view.corpus.get("articles", 0),
        scenario_count=view.scenarios.total_enumerated,
        drivers=view.drivers,
        summary=summarise(view),
    )
    db.add(run)
    db.flush()

    # Store only the scenarios worth revisiting — the full 2,187 belong in the
    # distribution, not in a table someone has to read.
    ranked = sorted(view.scenarios.scenarios, key=lambda s: -s.probability)[:20]
    extremes = sorted(view.scenarios.scenarios, key=lambda s: s.expected_impact)
    keep = {id(s): s for s in ranked}
    for s in extremes[:3] + extremes[-3:]:
        keep[id(s)] = s

    for scenario in keep.values():
        db.add(
            ScenarioRow(
                run_id=run.id,
                label=scenario.label[:400],
                states=scenario.states,
                probability=scenario.probability,
                sector_impact={
                    k: round(v, 4) for k, v in scenario.sector_impact.items()
                },
                expected_impact=scenario.expected_impact,
                evidence=scenario.drivers_moved,
            )
        )

    for rec in view.recommendations[:30]:
        db.add(
            Recommendation(
                run_id=run.id,
                scope="sector",
                subject=rec["sector"],
                stance=rec["stance"],
                conviction=rec["conviction"],
                rationale=rec["rationale"],
                evidence={
                    "score": rec["score"],
                    "prob_positive": rec["prob_positive"],
                    "downside_p05": rec["downside_p05"],
                    "upside_p95": rec["upside_p95"],
                    "drivers": rec["drivers"],
                },
            )
        )

    db.flush()
    return run


def summarise(view: MarketView) -> str:
    """A short, plain-English read of the current view."""
    active = [
        d for d in view.drivers.values()
        if d["direction"] != "flat" and d["confidence"] > 0.2
    ]
    active.sort(key=lambda d: -abs(d["score"]) * d["confidence"])

    lines: list[str] = []
    if active:
        moves = ", ".join(
            f"{d['label']} {d['direction']} ({d['score']:+.2f})" for d in active[:5]
        )
        lines.append(f"Active drivers: {moves}.")
    else:
        lines.append("No driver is currently showing a decisive move.")

    tailwinds = [r for r in view.recommendations if r["stance"] == "tailwind"][:4]
    headwinds = [r for r in view.recommendations if r["stance"] == "headwind"][:4]
    if tailwinds:
        lines.append(
            "Tailwind: "
            + ", ".join(f"{r['sector']} ({r['score']:+.2f})" for r in tailwinds)
            + "."
        )
    if headwinds:
        lines.append(
            "Headwind: "
            + ", ".join(f"{r['sector']} ({r['score']:+.2f})" for r in headwinds)
            + "."
        )

    lines.append(
        f"Enumerated {view.scenarios.total_enumerated} joint scenarios across "
        f"{len(view.scenarios.active_drivers)} active drivers, from "
        f"{view.corpus.get('unique_after_dedupe', 0)} de-duplicated articles "
        f"across {view.corpus.get('sources_active', 0)} sources."
    )
    return " ".join(lines)
