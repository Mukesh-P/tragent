"""The agent's tool surface.

Design rule: every tool returns *pre-computed* structure, never raw corpus. The
quantitative engine already scored 1,600 articles and enumerated 2,187
scenarios; the agent's job is to interrogate that view, challenge it, and decide
what matters — not to re-read the news itself. That keeps token spend
proportional to reasoning depth instead of corpus size.

Each tool opens its own short session so a long agent run never holds a
transaction open, and returns compact JSON so the model spends context on
thinking rather than on formatting.
"""

from __future__ import annotations

import json
import time
from datetime import timedelta

from anthropic import beta_tool
from sqlalchemy import or_, select

from .._compat import utcnow
from ..analysis.drivers import DRIVERS_BY_KEY
from ..analysis.engine import build_view
from ..analysis.features import compute_features, load_closes
from ..collectors.series import SERIES_BY_KEY
from ..database import session_scope
from ..models import Article, Event, Insight

# ── Cached view ───────────────────────────────────────────────────────
# One agent run makes many tool calls against the same underlying data;
# rebuilding the full view each time would be wasteful and, worse, could shift
# numbers mid-conversation.

_CACHE: dict[str, object] = {"view": None, "at": 0.0}
_TTL_SECONDS = 600.0


def _view(force: bool = False):
    if not force and _CACHE["view"] is not None:
        if time.time() - float(_CACHE["at"]) < _TTL_SECONDS:
            return _CACHE["view"]
    with session_scope() as db:
        view = build_view(db)
    _CACHE["view"], _CACHE["at"] = view, time.time()
    return view


def invalidate_cache() -> None:
    _CACHE["view"], _CACHE["at"] = None, 0.0
    _CALIBRATION["fits"], _CALIBRATION["at"] = None, 0.0


# Calibration scans the full price history, so it is cached harder than the
# view — the underlying betas move on a scale of weeks, not minutes.
_CALIBRATION: dict[str, object] = {"fits": None, "at": 0.0}
_CALIBRATION_TTL = 3600.0


def _calibration() -> tuple[dict, dict]:
    """(evidence index, per-driver confidence label), cached."""
    from ..analysis.calibration import (
        calibrate,
        coefficient_confidence,
        evidence_index,
    )

    fresh = (
        _CALIBRATION["fits"] is not None
        and time.time() - float(_CALIBRATION["at"]) < _CALIBRATION_TTL
    )
    if not fresh:
        with session_scope() as db:
            _CALIBRATION["fits"] = calibrate(db)
        _CALIBRATION["at"] = time.time()

    fits = _CALIBRATION["fits"] or []
    return evidence_index(fits), coefficient_confidence(fits)


def _json(payload: object) -> str:
    return json.dumps(payload, default=str, ensure_ascii=False)


# ── Tools ─────────────────────────────────────────────────────────────


@beta_tool
def get_market_view() -> str:
    """Get the current cross-market view: active drivers, sector stances, and the
    top recommendations, computed from all collected news and price data.

    This is the right first call for almost any question — it establishes what
    is currently moving before you drill into specifics.
    """
    view = _view()
    return _json(
        {
            "generated_at": view.generated_at,
            "summary": view.corpus,
            "drivers": {
                k: {
                    "label": d["label"], "score": d["score"],
                    "direction": d["direction"], "confidence": d["confidence"],
                    "news_volume": d["news_volume"],
                }
                for k, d in view.drivers.items()
            },
            "top_sectors": view.recommendations[:15],
            "regions": view.regions,
            "scenario_space": {
                "enumerated": view.scenarios.total_enumerated,
                "active_drivers": view.scenarios.active_drivers,
                "held_drivers": view.scenarios.held_drivers,
                "note": view.scenarios.coverage_note,
            },
        }
    )


@beta_tool
def get_driver_detail(driver_key: str) -> str:
    """Get the full picture for one driver: its current state, the evidence
    behind that reading, the economic mechanism, every sector it affects, and
    whether those sector coefficients are backed by realised price data.

    The `calibration` field is important: coefficients marked `confirms` have
    measured support, `CONTRADICTS` means realised prices disagreed with the
    prior, and anything absent was never testable. Weight your reasoning
    accordingly — an untested coefficient is an assertion, not a finding.

    Args:
        driver_key: One of crude, gold, silver, base_metals, dollar, rupee,
            us_rates, india_rates, inflation, growth, risk_appetite, flows,
            geopolitics, ai_capex, palm_oil.
    """
    driver = DRIVERS_BY_KEY.get(driver_key)
    if driver is None:
        return _json(
            {"error": f"unknown driver '{driver_key}'",
             "available": sorted(DRIVERS_BY_KEY)}
        )
    view = _view()
    state = view.drivers.get(driver_key, {})
    evidence, confidence = _calibration()

    return _json(
        {
            "driver": driver_key,
            "label": driver.label,
            "mechanism": driver.mechanism,
            "state": state,
            "measured_by_series": [s for s, _ in driver.series],
            "measured_by_news_themes": [t for t, _ in driver.themes],
            "sector_impact_coefficients": dict(
                sorted(driver.impact.items(), key=lambda kv: -abs(kv[1]))
            ),
            "coefficient_confidence": confidence.get(driver_key, "untested"),
            "calibration": evidence.get(driver_key, {}),
            "calibration_note": (
                "Coefficients are reasoned priors. Where a listed equity proxy "
                "exists they were regressed against realised excess returns; "
                "sectors absent from `calibration` have no proxy and remain "
                "untested. Priors are never refitted to the test window."
            ),
        }
    )


@beta_tool
def get_sector_detail(sector: str) -> str:
    """Get everything known about one sector: its stance, which drivers push it
    and by how much, its scenario-weighted outcome distribution, and the
    specific best and worst scenarios for it.

    Args:
        sector: e.g. "Oil & Gas", "IT Services", "Banking", "US Technology",
            "MY Plantation", "SG Banking". Call get_market_view first to see
            valid names.
    """
    view = _view()
    detail = view.sectors.get(sector)
    if detail is None:
        return _json(
            {"error": f"unknown sector '{sector}'",
             "available": sorted(view.sectors)}
        )
    return _json(
        {
            "sector": sector,
            "point_view": detail,
            "distribution": view.scenarios.sector_distribution.get(sector, {}),
            "recommendation": next(
                (r for r in view.recommendations if r["sector"] == sector), None
            ),
        }
    )


@beta_tool
def search_news(
    query: str = "",
    region: str = "",
    theme: str = "",
    hours: int = 72,
    limit: int = 15,
) -> str:
    """Search the collected news corpus. Returns headlines with their computed
    sentiment, relevance, themes and tickers — use it to verify a claim or to
    find the specific stories behind a driver reading.

    Args:
        query: Free text matched against headline and summary. Empty matches all.
        region: Filter to india, us, singapore, malaysia, or global. Empty = all.
        theme: Filter to one theme, e.g. crude, gold, rates_us, inflation, flows.
        hours: How far back to look. Default 72.
        limit: Maximum headlines to return. Default 15, max 50.
    """
    limit = max(1, min(limit, 50))
    cutoff = utcnow() - timedelta(hours=max(hours, 1))

    with session_scope() as db:
        stmt = select(Article).where(
            Article.published_at >= cutoff, Article.dup_of.is_(None)
        )
        if region:
            stmt = stmt.where(Article.region == region.lower())
        if query:
            pattern = f"%{query.lower()}%"
            stmt = stmt.where(
                or_(Article.title.ilike(pattern), Article.summary.ilike(pattern))
            )
        articles = db.scalars(
            stmt.order_by(Article.published_at.desc()).limit(400)
        ).all()

        if theme:
            articles = [a for a in articles if theme.lower() in (a.themes or [])]

        articles.sort(
            key=lambda a: -(abs(a.sentiment) * a.sentiment_conf + a.relevance)
        )
        results = [
            {
                "id": a.id, "title": a.title, "source": a.source_name,
                "region": a.region,
                "published_at": a.published_at.strftime("%Y-%m-%d %H:%M"),
                "sentiment": round(a.sentiment, 3),
                "confidence": round(a.sentiment_conf, 2),
                "relevance": round(a.relevance, 2),
                "themes": a.themes, "tickers": a.tickers, "url": a.url,
            }
            for a in articles[:limit]
        ]

    return _json({"query": query, "region": region, "theme": theme,
                  "matches": len(results), "articles": results})


@beta_tool
def get_series(series_key: str, days: int = 90) -> str:
    """Get price history and computed technical features for one market series.

    Args:
        series_key: e.g. brent, wti, gold, silver, copper, dxy, usdinr, usdmyr,
            usdsgd, nifty, sp500, nasdaq_comp, sti, klci, vix, semis, us10y.
        days: How many trailing calendar days of bars to return. Default 90.
    """
    spec = SERIES_BY_KEY.get(series_key)
    if spec is None:
        return _json(
            {"error": f"unknown series '{series_key}'",
             "available": sorted(SERIES_BY_KEY)}
        )

    with session_scope() as db:
        features = compute_features(db, series_key)
        dates, closes, provider = load_closes(db, series_key)

    if not dates:
        return _json(
            {"series": series_key, "error": "no data collected for this series yet"}
        )

    # Weekly sampling keeps long windows readable without dumping 250 numbers.
    step = max(1, len(dates) // 40)
    sampled = [
        {"date": dates[i], "close": round(float(closes[i]), 4)}
        for i in range(max(0, len(dates) - days), len(dates), step)
    ]
    return _json(
        {
            "series": series_key, "label": spec.label, "group": spec.group,
            "region": spec.region, "provider": provider, "note": spec.note,
            "features": features.as_dict() if features else None,
            "history": sampled,
        }
    )


@beta_tool
def compare_series(series_keys: str, days: int = 120) -> str:
    """Compare several market series side by side, with their return correlation
    over the window. Use this to test whether two things are actually moving
    together before asserting a relationship.

    Args:
        series_keys: Comma-separated keys, e.g. "brent,usdinr,nifty".
        days: Correlation lookback in trading days. Default 120.
    """
    keys = [k.strip() for k in series_keys.split(",") if k.strip()]
    unknown = [k for k in keys if k not in SERIES_BY_KEY]
    if unknown:
        return _json({"error": f"unknown series: {unknown}",
                      "available": sorted(SERIES_BY_KEY)})
    if len(keys) < 2:
        return _json({"error": "provide at least two series keys"})

    from ..analysis.features import correlation_matrix

    with session_scope() as db:
        features = {k: compute_features(db, k) for k in keys}
        matrix = correlation_matrix(db, keys, lookback=days)

    return _json(
        {
            "series": {
                k: (f.as_dict() if f else {"error": "insufficient history"})
                for k, f in features.items()
            },
            "correlations": matrix,
            "note": "Correlation is on daily returns over shared trading dates.",
        }
    )


@beta_tool
def list_scenarios(sector: str = "", kind: str = "likely", limit: int = 8) -> str:
    """Inspect the enumerated scenario space — every combination of active
    driver states, with joint probabilities and sector impacts.

    Args:
        sector: Rank scenarios by their impact on this sector. Empty = overall.
        kind: "likely" (highest probability), "best" (most favourable),
            or "worst" (most damaging).
        limit: How many scenarios to return. Default 8.
    """
    view = _view()
    scenarios = view.scenarios.scenarios
    if not scenarios:
        return _json({"error": "no scenarios — driver activity too low"})

    if sector:
        if sector not in view.sectors:
            return _json({"error": f"unknown sector '{sector}'",
                          "available": sorted(view.sectors)})
        key = lambda s: s.sector_impact.get(sector, 0.0)  # noqa: E731
    else:
        key = lambda s: s.expected_impact  # noqa: E731

    if kind == "likely":
        chosen = sorted(scenarios, key=lambda s: -s.probability)
    elif kind == "best":
        chosen = sorted(scenarios, key=key, reverse=True)
    elif kind == "worst":
        chosen = sorted(scenarios, key=key)
    else:
        return _json({"error": "kind must be one of: likely, best, worst"})

    return _json(
        {
            "kind": kind, "sector": sector or "overall",
            "total_enumerated": view.scenarios.total_enumerated,
            "active_drivers": view.scenarios.active_drivers,
            "scenarios": [
                {
                    **s.as_dict(top_sectors=5),
                    "sector_impact": round(key(s), 4) if sector else None,
                }
                for s in chosen[: max(1, min(limit, 20))]
            ],
        }
    )


@beta_tool
def get_upcoming_events(days: int = 21, region: str = "") -> str:
    """List scheduled catalysts in the next N days — central bank decisions,
    inflation prints, inventory reports, expiries.

    Args:
        days: Horizon in days. Default 21.
        region: Filter to india, us, singapore, malaysia, global. Empty = all.
    """
    from datetime import date

    today = date.today().isoformat()
    end = (date.today() + timedelta(days=max(days, 1))).isoformat()

    with session_scope() as db:
        stmt = select(Event).where(Event.date >= today, Event.date <= end)
        if region:
            stmt = stmt.where(Event.region == region.lower())
        events = db.scalars(stmt.order_by(Event.date.asc())).all()
        payload = [
            {
                "date": e.date, "name": e.name, "region": e.region,
                "importance": e.importance, "affects": e.affects, "notes": e.notes,
            }
            for e in events
        ]

    return _json({"horizon_days": days, "count": len(payload), "events": payload})


@beta_tool
def get_theme_breakdown(theme: str = "") -> str:
    """Get news sentiment aggregated by theme, with the headlines driving each.

    Args:
        theme: One theme to expand, e.g. crude, gold, silver, rates_us,
            inflation, flows, geopolitics. Empty returns all themes summarised.
    """
    view = _view()
    if theme:
        stats = view.themes.get(theme)
        if stats is None:
            return _json({"error": f"no articles for theme '{theme}'",
                          "available": sorted(view.themes)})
        return _json(stats)
    return _json(
        {
            k: {
                "count": v["count"],
                "weighted_sentiment": v["weighted_sentiment"],
                "agreement": v["agreement"],
                "positive": v["positive"], "negative": v["negative"],
            }
            for k, v in view.themes.items()
        }
    )


@beta_tool
def get_track_record() -> str:
    """Get the evidence on whether this model actually predicts anything:
    the historical walk-forward test, the coefficient calibration, and the live
    forward record so far.

    Call this whenever a question turns on how much to trust the sector
    rankings, or when you are about to state a view with confidence.
    """
    from ..analysis.backtest import run as backtest_run
    from ..analysis.calibration import summarise as calibration_summary
    from ..analysis.tracking import record_card

    _, confidence = _calibration()
    fits = _CALIBRATION["fits"] or []

    with session_scope() as db:
        historical = {h: backtest_run(db, horizon=h).as_dict() for h in (5, 15, 30)}
        live = record_card(db)

    return _json(
        {
            "historical_backtest": {
                str(h): {
                    "information_coefficient": r["information_coefficient"],
                    "ic_t_stat": r["ic_t_stat"],
                    "hit_rate": r["hit_rate"],
                    "dates_evaluated": r["dates_evaluated"],
                }
                for h, r in historical.items()
            },
            "backtest_caveat": historical[15]["caveat"],
            "coefficient_calibration": calibration_summary(fits),
            "coefficient_confidence_by_driver": confidence,
            "live_forward_record": live,
            "how_to_read_this": (
                "The mechanisms have measured support; the assembled ranking "
                "does not. An information coefficient near zero means the "
                "sector ordering carried no predictive information over the "
                "tested window. Reason from the mechanisms and the current "
                "evidence, not from the ranking's authority."
            ),
        }
    )


@beta_tool
def save_insight(key: str, content: str, tags: str = "") -> str:
    """Save a durable conclusion for future runs. Use this for judgements that
    stay true beyond today — a relationship you verified, a source that proved
    unreliable, a threshold that mattered. Do not save today's price levels.

    Args:
        key: Short stable identifier, e.g. "crude-rupee-passthrough".
        content: The insight, written so a future run understands it cold.
        tags: Comma-separated tags, e.g. "crude,rupee,india".
    """
    tag_list = [t.strip() for t in tags.split(",") if t.strip()]
    with session_scope() as db:
        existing = db.scalar(select(Insight).where(Insight.key == key))
        if existing:
            existing.content, existing.tags = content, tag_list
            existing.updated_at = utcnow()
            action = "updated"
        else:
            db.add(Insight(key=key, content=content, tags=tag_list))
            action = "created"
    return _json({"status": action, "key": key})


@beta_tool
def recall_insights(tag: str = "", limit: int = 20) -> str:
    """Retrieve insights saved by earlier runs.

    Args:
        tag: Filter to one tag. Empty returns the most recent insights.
        limit: Maximum to return. Default 20.
    """
    with session_scope() as db:
        rows = db.scalars(
            select(Insight).order_by(Insight.updated_at.desc()).limit(200)
        ).all()
        if tag:
            rows = [r for r in rows if tag.lower() in [t.lower() for t in (r.tags or [])]]
        payload = [
            {
                "key": r.key, "content": r.content, "tags": r.tags,
                "updated_at": r.updated_at.strftime("%Y-%m-%d"),
            }
            for r in rows[:limit]
        ]
    return _json({"count": len(payload), "insights": payload})


#: Client-side tools, in the order the agent sees them.
TOOLS = [
    get_market_view,
    get_driver_detail,
    get_sector_detail,
    search_news,
    get_series,
    compare_series,
    list_scenarios,
    get_upcoming_events,
    get_theme_breakdown,
    get_track_record,
    save_insight,
    recall_insights,
]
