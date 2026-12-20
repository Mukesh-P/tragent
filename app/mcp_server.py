"""Tragent as an MCP server — drive it from Claude Code, no API key needed.

`scripts/ask.py` calls the Anthropic API directly, which bills to a Developer
Platform account. A Claude.ai Pro/Max subscription cannot pay for that: they are
separate products. No configuration makes one fund the other.

This is the way round it. Instead of Tragent calling a model, Tragent *exposes
its tools* and you drive them from a client you already pay for — Claude Code or
Claude Desktop. The reasoning happens in that session, on your subscription;
Tragent supplies the data, the driver states, the scenarios and the evidence.

The same tools the API agent had. The difference is which side owns the loop.

Run it directly (`python -m app.mcp_server`) or let Claude Code start it from
`.mcp.json`.
"""

from __future__ import annotations

import json

from mcp.server import MCPServer

from .agent.prompts import SYSTEM_PROMPT
from .agent.tools import (
    _calibration,
    _view,
    invalidate_cache,
)
from .database import init_db

server = MCPServer(
    name="tragent",
    title="Tragent — markets research",
    instructions=(
        "Cross-market research over India, the US, Singapore and Malaysia plus "
        "the global commodity, currency and rates complex.\n\n"
        + SYSTEM_PROMPT
    ),
)


def _dump(payload: object) -> str:
    return json.dumps(payload, default=str, ensure_ascii=False, indent=None)


# ── Market view ───────────────────────────────────────────────────────


@server.tool()
def get_market_view() -> str:
    """Current cross-market view: active macro drivers, sector stances and the
    top recommendations, computed from all collected news and price data.
    Start here for almost any question."""
    view = _view()
    return _dump(
        {
            "generated_at": view.generated_at,
            "corpus": view.corpus,
            "drivers": {
                k: {"label": d["label"], "score": d["score"],
                    "direction": d["direction"], "confidence": d["confidence"],
                    "news_volume": d["news_volume"]}
                for k, d in view.drivers.items()
            },
            "top_sectors": view.recommendations[:15],
            "regions": view.regions,
            "scenario_space": {
                "enumerated": view.scenarios.total_enumerated,
                "active_drivers": view.scenarios.active_drivers,
                "note": view.scenarios.coverage_note,
            },
        }
    )


@server.tool()
def get_driver_detail(driver_key: str) -> str:
    """Full picture for one macro driver: current state, the evidence behind it,
    the economic mechanism, every sector it affects, and whether those
    coefficients are backed by realised price data.

    driver_key: crude, gold, silver, base_metals, dollar, rupee, us_rates,
    india_rates, inflation, growth, risk_appetite, flows, geopolitics,
    ai_capex, palm_oil."""
    from .analysis.drivers import DRIVERS_BY_KEY

    driver = DRIVERS_BY_KEY.get(driver_key)
    if driver is None:
        return _dump({"error": f"unknown driver '{driver_key}'",
                      "available": sorted(DRIVERS_BY_KEY)})
    evidence, confidence = _calibration()
    return _dump(
        {
            "driver": driver_key, "label": driver.label,
            "mechanism": driver.mechanism,
            "state": _view().drivers.get(driver_key, {}),
            "sector_impact_coefficients": dict(
                sorted(driver.impact.items(), key=lambda kv: -abs(kv[1]))
            ),
            "coefficient_confidence": confidence.get(driver_key, "untested"),
            "calibration": evidence.get(driver_key, {}),
        }
    )


@server.tool()
def get_sector_detail(sector: str) -> str:
    """Everything known about one sector: stance, which drivers push it and by
    how much, its scenario-weighted outcome distribution, and its best and worst
    scenarios. e.g. "Oil & Gas", "IT Services", "Banking", "US Technology"."""
    view = _view()
    detail = view.sectors.get(sector)
    if detail is None:
        return _dump({"error": f"unknown sector '{sector}'",
                      "available": sorted(view.sectors)})
    return _dump(
        {
            "sector": sector, "point_view": detail,
            "distribution": view.scenarios.sector_distribution.get(sector, {}),
            "recommendation": next(
                (r for r in view.recommendations if r["sector"] == sector), None
            ),
        }
    )


# ── Evidence ──────────────────────────────────────────────────────────


@server.tool()
def get_track_record() -> str:
    """Whether this model actually predicts anything: the walk-forward
    backtest, the coefficient calibration, and the live forward record.

    Call this before stating a view with confidence — the sector ranking has no
    demonstrated predictive power, and answers should reflect that."""
    from .analysis.backtest import run as backtest_run
    from .analysis.calibration import summarise as calibration_summary
    from .analysis.tracking import record_card
    from .database import session_scope

    _, confidence = _calibration()
    from .agent.tools import _CALIBRATION

    with session_scope() as db:
        historical = {h: backtest_run(db, horizon=h).as_dict() for h in (5, 15, 30)}
        live = record_card(db)

    return _dump(
        {
            "historical_backtest": {
                str(h): {k: r[k] for k in
                         ("information_coefficient", "ic_t_stat", "hit_rate",
                          "dates_evaluated")}
                for h, r in historical.items()
            },
            "backtest_caveat": historical[15]["caveat"],
            "coefficient_calibration": calibration_summary(
                _CALIBRATION["fits"] or []
            ),
            "coefficient_confidence_by_driver": confidence,
            "live_forward_record": live,
        }
    )


# ── Data ──────────────────────────────────────────────────────────────


@server.tool()
def search_news(
    query: str = "", region: str = "", theme: str = "",
    hours: int = 72, limit: int = 15,
) -> str:
    """Search the collected news corpus. Returns headlines with computed
    sentiment, relevance, themes and tickers.

    region: india, us, singapore, malaysia, global.
    theme: crude, gold, silver, rates_us, inflation, flows, geopolitics, ..."""
    from datetime import timedelta

    from sqlalchemy import or_, select

    from ._compat import utcnow
    from .database import session_scope
    from .models import Article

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
        articles.sort(key=lambda a: -(abs(a.sentiment) * a.sentiment_conf + a.relevance))
        out = [
            {"title": a.title, "source": a.source_name, "region": a.region,
             "published_at": a.published_at.strftime("%Y-%m-%d %H:%M"),
             "sentiment": round(a.sentiment, 3),
             "relevance": round(a.relevance, 2),
             "themes": a.themes, "tickers": a.tickers, "url": a.url}
            for a in articles[:limit]
        ]
    return _dump({"matches": len(out), "articles": out})


@server.tool()
def get_series(series_key: str, days: int = 90) -> str:
    """Price history and computed technical features for one market series.
    e.g. brent, wti, gold, silver, copper, dxy, usdinr, usdmyr, usdsgd, nifty,
    sp500, nasdaq_comp, sti, klci, vix, semis."""
    from .analysis.features import compute_features, load_closes
    from .collectors.series import SERIES_BY_KEY
    from .database import session_scope

    spec = SERIES_BY_KEY.get(series_key)
    if spec is None:
        return _dump({"error": f"unknown series '{series_key}'",
                      "available": sorted(SERIES_BY_KEY)})
    with session_scope() as db:
        features = compute_features(db, series_key)
        dates, closes, provider = load_closes(db, series_key)
    if not dates:
        return _dump({"series": series_key, "error": "no data collected yet"})
    step = max(1, len(dates) // 40)
    return _dump(
        {
            "series": series_key, "label": spec.label, "provider": provider,
            "features": features.as_dict() if features else None,
            "history": [
                {"date": dates[i], "close": round(float(closes[i]), 4)}
                for i in range(max(0, len(dates) - days), len(dates), step)
            ],
        }
    )


@server.tool()
def compare_series(series_keys: str, days: int = 120) -> str:
    """Compare several series side by side with their return correlation.
    Use it to test whether two things actually move together before asserting a
    relationship. series_keys is comma-separated, e.g. "brent,usdinr,nifty"."""
    from .analysis.features import compute_features, correlation_matrix
    from .collectors.series import SERIES_BY_KEY
    from .database import session_scope

    keys = [k.strip() for k in series_keys.split(",") if k.strip()]
    unknown = [k for k in keys if k not in SERIES_BY_KEY]
    if unknown:
        return _dump({"error": f"unknown series: {unknown}"})
    if len(keys) < 2:
        return _dump({"error": "provide at least two series keys"})
    with session_scope() as db:
        features = {k: compute_features(db, k) for k in keys}
        matrix = correlation_matrix(db, keys, lookback=days)
    return _dump(
        {
            "series": {k: (f.as_dict() if f else {"error": "insufficient history"})
                       for k, f in features.items()},
            "correlations": matrix,
        }
    )


@server.tool()
def list_scenarios(sector: str = "", kind: str = "likely", limit: int = 8) -> str:
    """Inspect the enumerated scenario space — every combination of active
    driver states with joint probabilities and sector impacts.

    kind: likely (highest probability), best, or worst."""
    view = _view()
    scenarios = view.scenarios.scenarios
    if not scenarios:
        return _dump({"error": "no scenarios — driver activity too low"})
    if sector and sector not in view.sectors:
        return _dump({"error": f"unknown sector '{sector}'"})

    def score(s):
        return s.sector_impact.get(sector, 0.0) if sector else s.expected_impact

    if kind == "likely":
        chosen = sorted(scenarios, key=lambda s: -s.probability)
    elif kind == "best":
        chosen = sorted(scenarios, key=score, reverse=True)
    elif kind == "worst":
        chosen = sorted(scenarios, key=score)
    else:
        return _dump({"error": "kind must be likely, best or worst"})
    return _dump(
        {
            "total_enumerated": view.scenarios.total_enumerated,
            "active_drivers": view.scenarios.active_drivers,
            "scenarios": [s.as_dict(top_sectors=5)
                          for s in chosen[: max(1, min(limit, 20))]],
        }
    )


@server.tool()
def get_upcoming_events(days: int = 21, region: str = "") -> str:
    """Scheduled catalysts in the next N days — central bank decisions,
    inflation prints, inventory reports, expiries."""
    from datetime import date, timedelta

    from sqlalchemy import select

    from .database import session_scope
    from .models import Event

    today = date.today().isoformat()
    end = (date.today() + timedelta(days=max(days, 1))).isoformat()
    with session_scope() as db:
        stmt = select(Event).where(Event.date >= today, Event.date <= end)
        if region:
            stmt = stmt.where(Event.region == region.lower())
        rows = db.scalars(stmt.order_by(Event.date.asc())).all()
        out = [{"date": e.date, "name": e.name, "region": e.region,
                "importance": e.importance, "affects": e.affects, "notes": e.notes}
               for e in rows]
    return _dump({"count": len(out), "events": out})


@server.tool()
def get_theme_breakdown(theme: str = "") -> str:
    """News sentiment aggregated by theme, with the headlines driving each.
    Empty theme returns all themes summarised."""
    view = _view()
    if theme:
        stats = view.themes.get(theme)
        if stats is None:
            return _dump({"error": f"no articles for theme '{theme}'",
                          "available": sorted(view.themes)})
        return _dump(stats)
    return _dump(
        {k: {"count": v["count"], "weighted_sentiment": v["weighted_sentiment"],
             "agreement": v["agreement"], "positive": v["positive"],
             "negative": v["negative"]}
         for k, v in view.themes.items()}
    )


# ── Memory ────────────────────────────────────────────────────────────


@server.tool()
def save_insight(key: str, content: str, tags: str = "") -> str:
    """Save a durable conclusion for future sessions. Use for judgements that
    outlive today — a relationship you verified, a source that proved
    unreliable. Not for today's price levels."""
    from sqlalchemy import select

    from ._compat import utcnow
    from .database import session_scope
    from .models import Insight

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
    return _dump({"status": action, "key": key})


@server.tool()
def recall_insights(tag: str = "", limit: int = 20) -> str:
    """Retrieve insights saved by earlier sessions."""
    from sqlalchemy import select

    from .database import session_scope
    from .models import Insight

    with session_scope() as db:
        rows = db.scalars(
            select(Insight).order_by(Insight.updated_at.desc()).limit(200)
        ).all()
        if tag:
            rows = [r for r in rows
                    if tag.lower() in [t.lower() for t in (r.tags or [])]]
        out = [{"key": r.key, "content": r.content, "tags": r.tags,
                "updated_at": r.updated_at.strftime("%Y-%m-%d")}
               for r in rows[:limit]]
    return _dump({"count": len(out), "insights": out})


# ── Refresh ───────────────────────────────────────────────────────────


@server.tool()
def refresh_data(full: bool = False) -> str:
    """Re-collect and re-analyse. `full=False` (default) re-runs analysis on
    stored data in seconds; `full=True` re-fetches every news feed and price
    series first and takes a few minutes."""
    from .services.pipeline import run_pipeline

    report = run_pipeline(collect=full, include_macro=full, analyse=True)
    invalidate_cache()
    return _dump(report.as_dict())


def main() -> None:
    init_db()
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
