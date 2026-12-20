"""The continuous watcher — keeps the corpus current up to the present moment.

Each layer refreshes at the rate its source actually changes, rather than at one
global tick:

    news       every ~10 min   (feeds publish on that order; 304s make it cheap)
    analysis   after any new article  (0.3s — free to redo)
    prices     hourly           (daily bars; the extra polls cost nothing)
    macro      daily
    calendar   daily

Two behaviours matter for running this unattended:

  * **Event bursts.** Within a few hours of a high-importance catalyst (RBI, Fed,
    CPI, EIA inventories) the news interval drops sharply — that is when the
    stories that move markets actually land.
  * **Adaptive backoff.** If a cycle brings nothing new across the whole feed
    set, the next interval stretches. A quiet Sunday costs far fewer requests
    than a Wednesday afternoon, without any calendar logic.

A file lock keeps two watchers (or a watcher and a manual run) from writing the
same SQLite file at once.
"""

from __future__ import annotations

import os
import signal
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from sqlalchemy import select

from .._compat import utcnow
from ..analysis.engine import build_view, persist_view, summarise
from ..collectors.calendar import collect_calendar
from ..collectors.macro import collect_macro
from ..collectors.news import collect_news
from ..collectors.providers import reset_breakers
from ..collectors.series import collect_series
from ..config import get_settings
from ..database import session_scope
from ..models import CollectionRun, Event
from ..nlp.enrich import enrich_pending

LOCK_PATH = Path(".tragent.lock")

#: Interval multiplier when nothing new arrives, and its ceiling.
_QUIET_GROWTH = 1.5
_QUIET_MAX_MULTIPLIER = 6.0

#: How close a high-importance event must be to trigger burst polling.
_EVENT_BURST_WINDOW = timedelta(hours=3)


class AlreadyRunning(RuntimeError):
    """Another watcher holds the lock."""


class _Lock:
    """Advisory lock via exclusive file creation. Stale locks are reclaimed."""

    def __init__(self, path: Path = LOCK_PATH) -> None:
        self.path = path
        self.acquired = False

    def __enter__(self) -> "_Lock":
        if self.path.exists():
            try:
                pid = int(self.path.read_text().split()[0])
                os.kill(pid, 0)  # signal 0 = existence check only
            except (ValueError, IndexError, ProcessLookupError, OSError):
                self.path.unlink(missing_ok=True)  # stale — previous run died
            else:
                raise AlreadyRunning(
                    f"another Tragent watcher is running (pid {pid}). "
                    f"Stop it, or delete {self.path} if you are sure it is dead."
                )
        self.path.write_text(f"{os.getpid()} {utcnow().isoformat()}\n")
        self.acquired = True
        return self

    def __exit__(self, *exc) -> None:
        if self.acquired:
            self.path.unlink(missing_ok=True)


@dataclass
class Schedule:
    """When each layer is next due. All intervals in seconds."""

    news: float = 600.0
    series: float = 3600.0
    macro: float = 86400.0
    calendar: float = 86400.0

    next_news: float = 0.0
    next_series: float = 0.0
    next_macro: float = 0.0
    next_calendar: float = 0.0

    quiet_multiplier: float = 1.0
    burst: bool = False

    def due(self, now: float) -> list[str]:
        tasks = []
        if now >= self.next_news:
            tasks.append("news")
        if now >= self.next_series:
            tasks.append("series")
        if now >= self.next_macro:
            tasks.append("macro")
        if now >= self.next_calendar:
            tasks.append("calendar")
        return tasks

    def news_interval(self) -> float:
        if self.burst:
            return max(120.0, self.news / 5.0)
        return self.news * self.quiet_multiplier

    def sleep_for(self, now: float) -> float:
        upcoming = min(
            self.next_news, self.next_series, self.next_macro, self.next_calendar
        )
        return max(1.0, min(upcoming - now, 300.0))


@dataclass
class WatcherStats:
    cycles: int = 0
    articles: int = 0
    quotes: int = 0
    errors: int = 0
    started_at: datetime = field(default_factory=utcnow)


def event_burst_active(reference: datetime | None = None) -> tuple[bool, str]:
    """Is a high-importance catalyst close enough to warrant faster polling?"""
    now = reference or utcnow()
    today = date.today()
    with session_scope() as db:
        rows = db.scalars(
            select(Event).where(
                Event.importance == "high",
                Event.date >= today.isoformat(),
                Event.date <= (today + timedelta(days=1)).isoformat(),
            )
        ).all()
        names = [(e.name, e.date) for e in rows]

    for name, day in names:
        # Events carry a date but no clock time; treat the whole day as live and
        # burst through it rather than pretending to a precision we don't have.
        try:
            when = datetime.fromisoformat(day)
        except ValueError:
            continue
        if abs((when.date() - now.date()).days) == 0:
            return True, name
        if timedelta(0) <= (when - now) <= _EVENT_BURST_WINDOW:
            return True, name
    return False, ""


def run_cycle(tasks: list[str], trigger: str = "schedule") -> dict:
    """One pass over the due layers. Never raises — records and continues."""
    started = time.time()
    outcome = {
        "tasks": tasks, "articles_new": 0, "quotes_new": 0,
        "feeds_polled": 0, "feeds_not_modified": 0, "feeds_failed": 0,
        "errors": [], "summary": "",
    }

    if "news" in tasks:
        try:
            with session_scope() as db:
                result = collect_news(db)
            outcome["articles_new"] = result.stored
            outcome["feeds_polled"] = result.details.get("feeds_polled", 0)
            outcome["feeds_not_modified"] = result.details.get("feeds_not_modified", 0)
            outcome["feeds_failed"] = result.details.get("feeds_failed", 0)
            outcome["errors"].extend(result.errors[:5])
        except Exception as exc:  # noqa: BLE001
            outcome["errors"].append(f"news: {exc}")

    if "series" in tasks:
        try:
            reset_breakers()
            with session_scope() as db:
                result = collect_series(db)
            outcome["quotes_new"] = result.stored
            outcome["errors"].extend(result.errors[:3])
        except Exception as exc:  # noqa: BLE001
            outcome["errors"].append(f"series: {exc}")

    if "calendar" in tasks:
        try:
            with session_scope() as db:
                collect_calendar(db)
        except Exception as exc:  # noqa: BLE001
            outcome["errors"].append(f"calendar: {exc}")

    if "macro" in tasks:
        try:
            with session_scope() as db:
                collect_macro(db)
        except Exception as exc:  # noqa: BLE001
            outcome["errors"].append(f"macro: {exc}")

    # Enrich and re-analyse only when something actually arrived — recomputing
    # an unchanged view would just churn the database.
    if outcome["articles_new"] or outcome["quotes_new"]:
        try:
            with session_scope() as db:
                enrich_pending(db)
            with session_scope() as db:
                view = build_view(db)
                persist_view(db, view, mode="quant")
                outcome["summary"] = summarise(view)
                # Write down today's prediction and grade anything now old
                # enough. This is the only out-of-sample evidence the project
                # will ever have, so it accrues from the first cycle.
                from ..analysis.tracking import grade, record

                outcome["snapshots"] = record(db, view)
                outcome["graded"] = grade(db).get("graded", 0)
            from ..agent.tools import invalidate_cache

            invalidate_cache()
        except Exception as exc:  # noqa: BLE001
            outcome["errors"].append(f"analysis: {exc}")

    outcome["duration_seconds"] = round(time.time() - started, 2)

    with session_scope() as db:
        db.add(
            CollectionRun(
                started_at=utcnow(), finished_at=utcnow(), trigger=trigger,
                tasks=tasks, articles_new=outcome["articles_new"],
                quotes_new=outcome["quotes_new"],
                feeds_polled=outcome["feeds_polled"],
                feeds_not_modified=outcome["feeds_not_modified"],
                feeds_failed=outcome["feeds_failed"],
                duration_seconds=outcome["duration_seconds"],
                ok=not outcome["errors"],
                detail={"errors": outcome["errors"][:5],
                        "summary": outcome["summary"][:500]},
            )
        )
    return outcome


def watch(
    news_interval: float | None = None,
    series_interval: float | None = None,
    once: bool = False,
    on_cycle=None,
) -> WatcherStats:
    """Run until interrupted. `on_cycle(outcome, schedule)` is called per cycle."""
    settings = get_settings()
    schedule = Schedule(
        news=news_interval or float(settings.news_interval_seconds),
        series=series_interval or float(settings.series_interval_seconds),
        macro=float(settings.macro_interval_seconds),
        calendar=float(settings.calendar_interval_seconds),
    )
    stats = WatcherStats()
    stopping = {"flag": False}

    def _stop(signum, frame):  # noqa: ARG001
        stopping["flag"] = True

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _stop)
        except (ValueError, OSError):
            pass  # not the main thread — caller handles shutdown

    with _Lock():
        while not stopping["flag"]:
            now = time.monotonic()
            tasks = schedule.due(now)

            if tasks:
                schedule.burst, burst_reason = event_burst_active()
                outcome = run_cycle(tasks)

                stats.cycles += 1
                stats.articles += outcome["articles_new"]
                stats.quotes += outcome["quotes_new"]
                stats.errors += len(outcome["errors"])

                # Quiet periods stretch the interval; any new article resets it.
                if "news" in tasks:
                    if outcome["articles_new"] == 0:
                        schedule.quiet_multiplier = min(
                            schedule.quiet_multiplier * _QUIET_GROWTH,
                            _QUIET_MAX_MULTIPLIER,
                        )
                    else:
                        schedule.quiet_multiplier = 1.0

                now = time.monotonic()
                if "news" in tasks:
                    schedule.next_news = now + schedule.news_interval()
                if "series" in tasks:
                    schedule.next_series = now + schedule.series
                if "macro" in tasks:
                    schedule.next_macro = now + schedule.macro
                if "calendar" in tasks:
                    schedule.next_calendar = now + schedule.calendar

                if on_cycle:
                    on_cycle(outcome, schedule, burst_reason)
                if once:
                    break
            else:
                time.sleep(schedule.sleep_for(time.monotonic()))

    return stats
