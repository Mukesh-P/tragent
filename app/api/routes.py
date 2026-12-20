"""REST surface. Every endpoint is read-only except /collect and /agent/ask."""

from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .._compat import utcnow
from ..analysis.drivers import DRIVERS_BY_KEY
from ..analysis.engine import build_view
from ..analysis.features import compute_features
from ..collectors.series import SERIES_BY_KEY
from ..config import get_settings
from ..database import get_db
from ..models import (
    AnalysisRun,
    Article,
    CollectionRun,
    Event,
    Insight,
    Quote,
    Recommendation,
    Source,
)
from ..services.algotra_bridge import sector_overlay
from ..services.pipeline import run_pipeline

router = APIRouter()


# ── Health & meta ─────────────────────────────────────────────────────


@router.get("/health")
def health(db: Session = Depends(get_db)) -> dict:
    settings = get_settings()
    return {
        "status": "ok",
        "app": settings.app_name,
        "time": utcnow().isoformat(),
        "llm_configured": settings.llm_configured,
        "model": settings.anthropic_model if settings.llm_configured else None,
        "algotra_integration": "enabled" if settings.algotra_enabled else "disabled",
        "counts": {
            "articles": db.scalar(select(func.count()).select_from(Article)) or 0,
            "quotes": db.scalar(select(func.count()).select_from(Quote)) or 0,
            "events": db.scalar(select(func.count()).select_from(Event)) or 0,
            "runs": db.scalar(select(func.count()).select_from(AnalysisRun)) or 0,
            "insights": db.scalar(select(func.count()).select_from(Insight)) or 0,
        },
        "series_tracked": len(SERIES_BY_KEY),
        "drivers_tracked": len(DRIVERS_BY_KEY),
    }


@router.get("/live")
def live(db: Session = Depends(get_db)) -> dict:
    """Is the watcher actually keeping up? The endpoint to alert on.

    `freshness_seconds` is the honest number: how long since a cycle completed.
    If it exceeds a few times your news interval, the watcher is wedged or dead.
    """
    last = db.scalars(
        select(CollectionRun).order_by(CollectionRun.id.desc()).limit(1)
    ).first()
    recent = db.scalars(
        select(CollectionRun).order_by(CollectionRun.id.desc()).limit(20)
    ).all()

    newest_article = db.scalar(select(func.max(Article.published_at)))
    settings = get_settings()

    age = None
    if last and last.finished_at:
        age = round((utcnow() - last.finished_at).total_seconds(), 1)

    # A feed is "struggling" once it has failed enough to be in cooldown.
    struggling = db.scalars(
        select(Source).where(Source.consecutive_failures > 0)
    ).all()

    return {
        "watcher_seen": last is not None,
        "freshness_seconds": age,
        "expected_interval_seconds": settings.news_interval_seconds,
        "healthy": age is not None and age < settings.news_interval_seconds * 3,
        "last_cycle": {
            "at": last.finished_at.isoformat() if last and last.finished_at else None,
            "tasks": last.tasks if last else [],
            "articles_new": last.articles_new if last else 0,
            "feeds_polled": last.feeds_polled if last else 0,
            "feeds_not_modified": last.feeds_not_modified if last else 0,
            "feeds_failed": last.feeds_failed if last else 0,
            "duration_seconds": last.duration_seconds if last else 0,
            "ok": last.ok if last else None,
        },
        "newest_article_at": newest_article.isoformat() if newest_article else None,
        "last_20_cycles": {
            "articles": sum(r.articles_new for r in recent),
            "failures": sum(r.feeds_failed for r in recent),
            "avg_seconds": round(
                sum(r.duration_seconds for r in recent) / max(len(recent), 1), 1
            ),
        },
        "struggling_feeds": [
            {
                "name": s.name,
                "failures": s.consecutive_failures,
                "cooldown_until": s.cooldown_until.isoformat()
                if s.cooldown_until else None,
                "last_error": s.last_error[:160],
            }
            for s in struggling
        ],
    }


@router.get("/catalog")
def catalog() -> dict:
    """What Tragent tracks — series, drivers, and the regions covered."""
    return {
        "regions": ["india", "us", "singapore", "malaysia", "global"],
        "series": [
            {
                "key": s.key, "label": s.label, "group": s.group,
                "region": s.region, "note": s.note,
            }
            for s in SERIES_BY_KEY.values()
        ],
        "drivers": [
            {"key": d.key, "label": d.label, "mechanism": d.mechanism,
             "sectors_affected": len(d.impact)}
            for d in DRIVERS_BY_KEY.values()
        ],
    }


# ── Collection ────────────────────────────────────────────────────────


class CollectRequest(BaseModel):
    collect: bool = True
    include_macro: bool = True
    analyse: bool = True


@router.post("/collect")
def collect(payload: CollectRequest | None = None) -> dict:
    """Run the pipeline. Cold runs take a few minutes — call it from a scheduler."""
    body = payload or CollectRequest()
    report = run_pipeline(
        collect=body.collect, include_macro=body.include_macro, analyse=body.analyse
    )
    return report.as_dict()


# ── Market view ───────────────────────────────────────────────────────


@router.get("/analysis")
def analysis(
    verbose: bool = Query(False, description="Include raw features and correlations"),
    lookback_hours: int = Query(72, ge=6, le=336),
    db: Session = Depends(get_db),
) -> dict:
    view = build_view(db, lookback_hours=lookback_hours)
    return view.as_dict(verbose=verbose)


@router.get("/analysis/overlay")
def overlay(db: Session = Depends(get_db)) -> dict:
    """The exact payload Algotra would consume, once integration is enabled.

    Exposed now so the contract is inspectable while the integration stays off.
    """
    return sector_overlay(build_view(db))


@router.get("/drivers")
def drivers(db: Session = Depends(get_db)) -> dict:
    return build_view(db, with_correlations=False).drivers


@router.get("/drivers/{driver_key}")
def driver_detail(driver_key: str, db: Session = Depends(get_db)) -> dict:
    driver = DRIVERS_BY_KEY.get(driver_key)
    if driver is None:
        raise HTTPException(404, f"unknown driver '{driver_key}'")
    view = build_view(db, with_correlations=False)
    return {
        "key": driver.key, "label": driver.label, "mechanism": driver.mechanism,
        "state": view.drivers.get(driver_key),
        "impact": dict(sorted(driver.impact.items(), key=lambda kv: -abs(kv[1]))),
    }


@router.get("/calibration")
def calibration(
    lookback: int = Query(400, ge=90, le=2000), db: Session = Depends(get_db)
) -> dict:
    """Driver coefficients tested against realised excess returns.

    Answers the question the rest of the API cannot: are the causal claims in
    `drivers.py` supported by what prices actually did?
    """
    from ..analysis.calibration import (
        calibrate,
        coefficient_confidence,
        summarise,
    )

    fits = calibrate(db, lookback=lookback)
    return {
        "summary": summarise(fits),
        "confidence_by_driver": coefficient_confidence(fits),
        "fits": [f.as_dict() for f in fits],
    }


@router.get("/scorecard")
def scorecard(
    horizon: int = Query(15, ge=2, le=90), db: Session = Depends(get_db)
) -> dict:
    """Walk-forward test: does the sector ranking predict forward returns?"""
    from ..analysis.backtest import run as backtest_run
    from ..analysis.tracking import record_card

    return {
        "historical": backtest_run(db, horizon=horizon).as_dict(),
        "live_forward_record": record_card(db),
    }


@router.get("/sectors")
def sectors(db: Session = Depends(get_db)) -> dict:
    view = build_view(db, with_correlations=False)
    return {
        "recommendations": view.recommendations,
        "distribution": view.scenarios.sector_distribution,
    }


@router.get("/scenarios")
def scenarios(
    sector: str = Query("", description="Rank by impact on this sector"),
    kind: str = Query("likely", pattern="^(likely|best|worst)$"),
    limit: int = Query(10, ge=1, le=50),
    db: Session = Depends(get_db),
) -> dict:
    view = build_view(db, with_correlations=False)
    items = view.scenarios.scenarios
    if not items:
        return {"total_enumerated": 0, "scenarios": []}

    if sector and sector not in view.sectors:
        raise HTTPException(404, f"unknown sector '{sector}'")

    def score(s):
        return s.sector_impact.get(sector, 0.0) if sector else s.expected_impact

    if kind == "likely":
        chosen = sorted(items, key=lambda s: -s.probability)
    elif kind == "best":
        chosen = sorted(items, key=score, reverse=True)
    else:
        chosen = sorted(items, key=score)

    return {
        "total_enumerated": view.scenarios.total_enumerated,
        "active_drivers": view.scenarios.active_drivers,
        "held_drivers": view.scenarios.held_drivers,
        "coverage_note": view.scenarios.coverage_note,
        "scenarios": [s.as_dict() for s in chosen[:limit]],
    }


# ── News ──────────────────────────────────────────────────────────────


@router.get("/news")
def news(
    q: str = "",
    region: str = "",
    theme: str = "",
    hours: int = Query(72, ge=1, le=720),
    limit: int = Query(30, ge=1, le=200),
    db: Session = Depends(get_db),
) -> dict:
    cutoff = utcnow() - timedelta(hours=hours)
    stmt = select(Article).where(
        Article.published_at >= cutoff, Article.dup_of.is_(None)
    )
    if region:
        stmt = stmt.where(Article.region == region.lower())
    if q:
        pattern = f"%{q.lower()}%"
        stmt = stmt.where(
            or_(Article.title.ilike(pattern), Article.summary.ilike(pattern))
        )
    articles = db.scalars(stmt.order_by(Article.published_at.desc()).limit(600)).all()
    if theme:
        articles = [a for a in articles if theme.lower() in (a.themes or [])]

    return {
        "count": len(articles[:limit]),
        "articles": [
            {
                "id": a.id, "title": a.title, "source": a.source_name,
                "region": a.region, "published_at": a.published_at.isoformat(),
                "sentiment": round(a.sentiment, 3),
                "confidence": round(a.sentiment_conf, 3),
                "relevance": round(a.relevance, 3),
                "themes": a.themes, "tickers": a.tickers, "url": a.url,
            }
            for a in articles[:limit]
        ],
    }


@router.get("/news/themes")
def news_themes(
    lookback_hours: int = Query(72, ge=1, le=720), db: Session = Depends(get_db)
) -> dict:
    from ..analysis.news_signal import theme_sentiment

    return theme_sentiment(db, lookback_hours=lookback_hours)


# ── Market series ─────────────────────────────────────────────────────


@router.get("/series")
def series_list(db: Session = Depends(get_db)) -> dict:
    rows = db.execute(
        select(Quote.series, func.count(Quote.id), func.max(Quote.date),
               func.max(Quote.provider))
        .group_by(Quote.series)
    ).all()
    stored = {r[0]: {"bars": r[1], "last_date": r[2], "provider": r[3]} for r in rows}
    return {
        "series": [
            {
                "key": s.key, "label": s.label, "group": s.group,
                "region": s.region, **stored.get(s.key, {"bars": 0}),
            }
            for s in SERIES_BY_KEY.values()
        ]
    }


@router.get("/series/{key}")
def series_detail(
    key: str, days: int = Query(180, ge=5, le=2000), db: Session = Depends(get_db)
) -> dict:
    spec = SERIES_BY_KEY.get(key)
    if spec is None:
        raise HTTPException(404, f"unknown series '{key}'")
    features = compute_features(db, key)
    rows = db.execute(
        select(Quote.date, Quote.open, Quote.high, Quote.low, Quote.close, Quote.volume)
        .where(Quote.series == key)
        .order_by(Quote.date.desc())
        .limit(days)
    ).all()
    return {
        "key": key, "label": spec.label, "group": spec.group,
        "region": spec.region, "note": spec.note,
        "features": features.as_dict() if features else None,
        "bars": [
            {"date": r[0], "open": r[1], "high": r[2],
             "low": r[3], "close": r[4], "volume": r[5]}
            for r in reversed(rows)
        ],
    }


# ── Calendar ──────────────────────────────────────────────────────────


@router.get("/events")
def events(
    days: int = Query(30, ge=1, le=365),
    region: str = "",
    db: Session = Depends(get_db),
) -> dict:
    today = date.today().isoformat()
    end = (date.today() + timedelta(days=days)).isoformat()
    stmt = select(Event).where(Event.date >= today, Event.date <= end)
    if region:
        stmt = stmt.where(Event.region == region.lower())
    rows = db.scalars(stmt.order_by(Event.date.asc())).all()
    return {
        "count": len(rows),
        "events": [
            {"date": e.date, "name": e.name, "region": e.region,
             "importance": e.importance, "affects": e.affects, "notes": e.notes}
            for e in rows
        ],
    }


# ── Agent ─────────────────────────────────────────────────────────────


class AskRequest(BaseModel):
    question: str = Field(..., min_length=3, max_length=4000)
    context: str = ""
    effort: str | None = Field(None, pattern="^(low|medium|high|xhigh|max)$")


@router.post("/agent/ask")
def agent_ask(payload: AskRequest) -> dict:
    from ..agent.runner import AgentUnavailable, ask

    try:
        return ask(payload.question, payload.context, payload.effort).as_dict()
    except AgentUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(502, str(exc)) from exc


@router.post("/agent/brief")
def agent_brief() -> dict:
    from ..agent.prompts import DAILY_BRIEF
    from ..agent.runner import AgentUnavailable, ask

    try:
        return ask(DAILY_BRIEF).as_dict()
    except AgentUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(502, str(exc)) from exc


@router.get("/runs")
def runs(limit: int = Query(20, ge=1, le=100), db: Session = Depends(get_db)) -> dict:
    rows = db.scalars(
        select(AnalysisRun).order_by(AnalysisRun.started_at.desc()).limit(limit)
    ).all()
    return {
        "runs": [
            {
                "id": r.id, "mode": r.mode,
                "started_at": r.started_at.isoformat(),
                "question": r.question, "summary": r.summary,
                "scenario_count": r.scenario_count, "usage": r.usage,
            }
            for r in rows
        ]
    }


@router.get("/runs/{run_id}")
def run_detail(run_id: int, db: Session = Depends(get_db)) -> dict:
    run = db.get(AnalysisRun, run_id)
    if run is None:
        raise HTTPException(404, f"no run {run_id}")
    recs = db.scalars(
        select(Recommendation).where(Recommendation.run_id == run_id)
    ).all()
    return {
        "id": run.id, "mode": run.mode, "question": run.question,
        "started_at": run.started_at.isoformat(),
        "summary": run.summary, "narrative": run.narrative,
        "drivers": run.drivers, "usage": run.usage,
        "recommendations": [
            {"subject": r.subject, "stance": r.stance,
             "conviction": r.conviction, "rationale": r.rationale,
             "evidence": r.evidence}
            for r in recs
        ],
    }
