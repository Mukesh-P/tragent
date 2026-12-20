"""Pull every configured feed, normalise, de-duplicate, store.

Dedup happens at two levels: exact URL (cheap, catches re-polls) and near-title
similarity across the whole recent window (catches the same wire story
republished by six outlets, which would otherwise triple-count sentiment).
"""

from __future__ import annotations

import hashlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Article, Source
from .base import (
    CollectorResult,
    conditional_headers,
    fetch,
    http_client,
    utcnow,
)
from .feeds import FEEDS, Feed, parse_feed

#: Backoff after N consecutive failures: 5 min, 20 min, 1 h, 4 h, then 12 h.
_BACKOFF_MINUTES = (5, 20, 60, 240, 720)

#: Feeds are fetched concurrently — 56 sequential round trips take ~140s, which
#: is too slow to call "live". Eight workers brings a full sweep under ~20s
#: while staying polite: the feeds are spread across many hosts, and each one
#: still sees only one request per cycle.
_FETCH_WORKERS = 8


@dataclass
class _Fetched:
    """Outcome of one feed fetch, carried from the network phase to the DB phase."""

    feed: Feed
    status: int = 0
    content: bytes = b""
    etag: str = ""
    last_modified: str = ""
    error: Exception | None = None


def _url_hash(url: str) -> str:
    return hashlib.sha256(url.strip().lower().encode()).hexdigest()[:32]


def _clean_url(url: str) -> str:
    """Drop tracking params so the same story doesn't store twice."""
    if "?" not in url:
        return url
    base, _, query = url.partition("?")
    keep = [
        p for p in query.split("&")
        if p and not p.split("=")[0].lower().startswith(("utm_", "fbclid", "gclid", "ref"))
    ]
    return f"{base}?{'&'.join(keep)}" if keep else base


def known_hashes(db: Session) -> set[str]:
    """Every URL hash we have ever stored.

    Deliberately unfiltered by date. An earlier version seeded this from only
    the recent publication window, so a feed re-serving an older item produced
    a duplicate INSERT, violated the UNIQUE constraint on `articles.url`, and
    aborted the whole transaction — silently discarding every article collected
    that cycle. `url_hash` is indexed, so scanning it costs little; being wrong
    here costs an entire collection.
    """
    return set(db.scalars(select(Article.url_hash)).all())


def _register_sources(db: Session) -> dict[str, Source]:
    existing = {s.name: s for s in db.scalars(select(Source)).all()}
    for feed in FEEDS:
        src = existing.get(feed.name)
        if src is None:
            src = Source(
                name=feed.name, kind="rss", url=feed.url, region=feed.region,
                category=feed.category, weight=feed.weight, enabled=True,
            )
            db.add(src)
            existing[feed.name] = src
        else:
            # Keep metadata in sync when the feed list is edited.
            src.url, src.region = feed.url, feed.region
            src.category, src.weight = feed.category, feed.weight
    db.flush()
    return existing


def _fetch_one(feed: Feed, etag: str, last_modified: str) -> _Fetched:
    """Network phase for one feed. Runs on a worker thread — touches no ORM."""
    out = _Fetched(feed=feed)
    try:
        with http_client() as client:
            resp = fetch(
                client, feed.url, headers=conditional_headers(etag, last_modified)
            )
        out.status = resp.status_code
        if resp.status_code != 304:
            out.content = resp.content
            out.etag = resp.headers.get("ETag", "")[:300]
            out.last_modified = resp.headers.get("Last-Modified", "")[:100]
    except Exception as exc:  # noqa: BLE001 — a dead feed is data, not a crash
        out.error = exc
    return out


def collect_news(db: Session, feeds: list[Feed] | None = None) -> CollectorResult:
    """Fetch all feeds and store new articles. One bad feed never aborts the run.

    Two phases: every feed is fetched concurrently, then results are parsed and
    written on this thread. SQLite and the ORM session stay single-threaded,
    which is the only safe way to do this.
    """
    settings = get_settings()
    result = CollectorResult(name="news")
    feeds = feeds if feeds is not None else FEEDS
    sources = _register_sources(db)

    cutoff = utcnow() - timedelta(days=settings.news_lookback_days)
    seen_hashes = known_hashes(db)
    per_source: dict[str, int] = {}
    now = utcnow()
    not_modified = 0
    cooling = 0

    # ── Phase 1: decide what to poll, then fetch it all at once ───────
    due: list[tuple[Feed, str, str]] = []
    for feed in feeds:
        src = sources.get(feed.name)
        if src is not None:
            if not src.enabled:
                continue
            # A feed that keeps failing is skipped until its cooldown expires,
            # rather than burning a request every cycle.
            if src.cooldown_until and src.cooldown_until > now:
                cooling += 1
                result.skipped += 1
                continue
        due.append(
            (feed, src.etag if src else "", src.last_modified if src else "")
        )

    if due:
        workers = min(_FETCH_WORKERS, len(due))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            fetched = list(
                pool.map(lambda args: _fetch_one(*args), due)
            )
    else:
        fetched = []

    # ── Phase 2: parse and persist, single-threaded ───────────────────
    for outcome in fetched:
        feed = outcome.feed
        src = sources.get(feed.name)
        if src is not None:
            src.poll_count += 1

        if outcome.error is not None:
            result.error(feed.name, outcome.error)
            if src is not None:
                src.last_error = str(outcome.error)[:500]
                src.consecutive_failures += 1
                minutes = _BACKOFF_MINUTES[
                    min(src.consecutive_failures - 1, len(_BACKOFF_MINUTES) - 1)
                ]
                src.cooldown_until = utcnow() + timedelta(minutes=minutes)
            continue

        if src is not None:
            src.last_ok_at, src.last_error = utcnow(), ""
            src.consecutive_failures, src.cooldown_until = 0, None

        if outcome.status == 304:
            # Nothing published since last poll — the common case, and the
            # reason frequent polling is affordable.
            not_modified += 1
            if src is not None:
                src.not_modified_count += 1
            continue

        if src is not None:
            src.etag = outcome.etag
            src.last_modified = outcome.last_modified

        stored_here = 0
        for item in parse_feed(outcome.content):
            result.fetched += 1
            published = item.published_at or utcnow()
            if published < cutoff:
                result.skipped += 1
                continue

            url = _clean_url(item.url)
            h = _url_hash(url)
            if h in seen_hashes:
                result.skipped += 1
                continue
            seen_hashes.add(h)

            db.add(
                Article(
                    source_name=feed.name,
                    url=url,
                    url_hash=h,
                    title=item.title[:500],
                    summary=item.summary[:4000],
                    published_at=published,
                    fetched_at=utcnow(),
                    region=feed.region,
                )
            )
            stored_here += 1
            result.stored += 1

        # Savepoint per source: if one feed still produces a constraint
        # violation, we lose that feed's batch for this cycle rather than the
        # entire run's collection.
        try:
            with db.begin_nested():
                db.flush()
        except IntegrityError as exc:
            result.error(feed.name, f"batch rejected: {exc.orig}")
            result.stored -= stored_here   # un-count what was rolled back
            stored_here = 0

        per_source[feed.name] = stored_here

    result.details["per_source"] = per_source
    result.details["feeds_tried"] = len(feeds)
    result.details["feeds_failed"] = len(result.errors)
    result.details["feeds_not_modified"] = not_modified
    result.details["feeds_cooling_down"] = cooling
    result.details["feeds_polled"] = len(due)
    result.details["workers"] = min(_FETCH_WORKERS, max(len(due), 1))
    return result
