"""Orchestration: collect -> enrich -> analyse, as one call.

Each stage is independently useful and independently failable. A stage that
errors is recorded and the pipeline continues, because a market view built from
news alone is still worth having when the price provider is down.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from ..analysis.engine import build_view, persist_view, summarise
from ..collectors.calendar import collect_calendar
from ..collectors.macro import collect_macro
from ..collectors.news import collect_news
from ..collectors.providers import breaker_status, reset_breakers
from ..collectors.series import collect_series
from .._compat import utcnow
from ..database import session_scope
from ..models import CollectionRun
from ..nlp.enrich import enrich_pending


@dataclass
class PipelineReport:
    steps: dict = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    duration_seconds: float = 0.0
    summary: str = ""
    run_id: int | None = None

    def as_dict(self) -> dict:
        return {
            "steps": self.steps,
            "errors": self.errors,
            "duration_seconds": round(self.duration_seconds, 2),
            "summary": self.summary,
            "run_id": self.run_id,
        }


def _run_step(report: PipelineReport, name: str, fn) -> None:
    started = time.time()
    try:
        with session_scope() as db:
            outcome = fn(db)
        payload = outcome.as_dict() if hasattr(outcome, "as_dict") else outcome
        payload["seconds"] = round(time.time() - started, 2)
        report.steps[name] = payload
        for err in payload.get("errors", []) or []:
            report.errors.append(f"{name}: {err}")
    except Exception as exc:  # noqa: BLE001 — a failed stage must not abort the run
        report.steps[name] = {
            "status": "failed", "error": str(exc),
            "seconds": round(time.time() - started, 2),
        }
        report.errors.append(f"{name}: {exc}")


def run_pipeline(
    collect: bool = True,
    include_macro: bool = True,
    analyse: bool = True,
) -> PipelineReport:
    """Full refresh. Roughly 2-4 minutes cold, seconds when only analysing."""
    started = time.time()
    report = PipelineReport()
    reset_breakers()

    if collect:
        _run_step(report, "news", collect_news)
        _run_step(report, "series", collect_series)
        _run_step(report, "calendar", lambda db: collect_calendar(db))
        if include_macro:
            _run_step(report, "macro", collect_macro)

    _run_step(report, "enrich", lambda db: enrich_pending(db))

    if analyse:
        try:
            with session_scope() as db:
                view = build_view(db)
                run = persist_view(db, view, mode="quant")
                report.run_id = run.id
                report.summary = summarise(view)
                report.steps["analysis"] = {
                    "scenarios": view.scenarios.total_enumerated,
                    "active_drivers": view.scenarios.active_drivers,
                    "sectors_scored": len(view.sectors),
                    "recommendations": len(view.recommendations),
                }
        except Exception as exc:  # noqa: BLE001
            report.steps["analysis"] = {"status": "failed", "error": str(exc)}
            report.errors.append(f"analysis: {exc}")

    # Providers that tripped are worth surfacing — it explains missing series.
    tripped = {k: v for k, v in breaker_status().items() if v >= 4}
    if tripped:
        report.steps["providers_unavailable"] = tripped

    report.duration_seconds = time.time() - started

    # Record the cycle in the same ledger the watcher writes to, so /api/live
    # reflects a manual `collect.py` run too. Without this, a successful manual
    # collection still reported the system as stale.
    news = report.steps.get("news", {}) or {}
    series = report.steps.get("series", {}) or {}
    details = news.get("details", {}) or {}
    try:
        with session_scope() as db:
            db.add(
                CollectionRun(
                    started_at=utcnow(), finished_at=utcnow(), trigger="manual",
                    tasks=[k for k in report.steps if k != "providers_unavailable"],
                    articles_new=news.get("stored", 0) or 0,
                    quotes_new=series.get("stored", 0) or 0,
                    feeds_polled=details.get("feeds_polled", 0) or 0,
                    feeds_not_modified=details.get("feeds_not_modified", 0) or 0,
                    feeds_failed=details.get("feeds_failed", 0) or 0,
                    duration_seconds=report.duration_seconds,
                    ok=not report.errors,
                    detail={"errors": report.errors[:5],
                            "summary": report.summary[:500]},
                )
            )
    except Exception as exc:  # noqa: BLE001 — the ledger must never fail a run
        report.errors.append(f"ledger: {exc}")

    # Refresh the agent's cached view so it reasons about the data we just pulled.
    from ..agent.tools import invalidate_cache

    invalidate_cache()
    return report
