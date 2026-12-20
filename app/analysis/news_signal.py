"""Aggregate enriched articles into per-theme and per-region signal.

Three corrections are applied before anything is averaged, because raw headline
counts are badly biased:

  recency   a three-day-old story should not weigh the same as this morning's
  duplicates one wire story republished six times gets one vote, not six
  authority  a curated outlet's market report outranks an aggregator hit

What comes out is a sentiment number per theme that the driver layer can trust.
"""

from __future__ import annotations

import math
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from .._compat import utcnow
from ..collectors.feeds import FEEDS
from ..models import Article

SOURCE_WEIGHTS: dict[str, float] = {feed.name: feed.weight for feed in FEEDS}

#: Sentiment half-life in hours — a story is worth half as much a day later.
HALF_LIFE_HOURS = 24.0


def _recency_weight(age_hours: float) -> float:
    return 0.5 ** (max(age_hours, 0.0) / HALF_LIFE_HOURS)


def theme_sentiment(
    db: Session,
    lookback_hours: int = 72,
    region: str | None = None,
    min_relevance: float = 0.0,
) -> dict[str, dict]:
    """Weighted sentiment per theme over the recent window."""
    cutoff = utcnow() - timedelta(hours=lookback_hours)
    stmt = select(Article).where(
        Article.published_at >= cutoff,
        Article.enriched_at.is_not(None),
        Article.dup_of.is_(None),          # cluster heads only
    )
    if region:
        stmt = stmt.where(Article.region == region)
    articles = db.scalars(stmt).all()

    buckets: dict[str, dict] = {}
    now = utcnow()

    for article in articles:
        if article.relevance < min_relevance or not article.themes:
            continue
        age_hours = (now - article.published_at).total_seconds() / 3600.0
        weight = (
            _recency_weight(age_hours)
            * SOURCE_WEIGHTS.get(article.source_name, 1.0)
            * max(article.sentiment_conf, 0.15)
            * (0.4 + 0.6 * article.relevance)
        )
        for theme in article.themes:
            bucket = buckets.setdefault(
                theme,
                {"theme": theme, "count": 0, "weight": 0.0, "weighted_sum": 0.0,
                 "positive": 0, "negative": 0, "neutral": 0, "top": []},
            )
            bucket["count"] += 1
            bucket["weight"] += weight
            bucket["weighted_sum"] += article.sentiment * weight
            if article.sentiment > 0.15:
                bucket["positive"] += 1
            elif article.sentiment < -0.15:
                bucket["negative"] += 1
            else:
                bucket["neutral"] += 1
            bucket["top"].append(
                (abs(article.sentiment) * weight, article.id, article.title,
                 article.sentiment, article.source_name)
            )

    for bucket in buckets.values():
        bucket["weighted_sentiment"] = round(
            bucket["weighted_sum"] / bucket["weight"], 4
        ) if bucket["weight"] else 0.0
        # Agreement: 1.0 when every article points the same way.
        total = max(bucket["positive"] + bucket["negative"], 1)
        bucket["agreement"] = round(
            abs(bucket["positive"] - bucket["negative"]) / total, 4
        )
        bucket["top"].sort(reverse=True)
        bucket["headlines"] = [
            {"id": aid, "title": title, "sentiment": round(sent, 3), "source": src}
            for _, aid, title, sent, src in bucket["top"][:5]
        ]
        del bucket["top"], bucket["weighted_sum"]
        bucket["weight"] = round(bucket["weight"], 4)

    return dict(sorted(buckets.items(), key=lambda kv: -kv[1]["count"]))


def region_sentiment(db: Session, lookback_hours: int = 72) -> dict[str, dict]:
    """Overall tone per market — the headline number for a dashboard."""
    cutoff = utcnow() - timedelta(hours=lookback_hours)
    articles = db.scalars(
        select(Article).where(
            Article.published_at >= cutoff,
            Article.enriched_at.is_not(None),
            Article.dup_of.is_(None),
        )
    ).all()

    out: dict[str, dict] = {}
    now = utcnow()
    for article in articles:
        age_hours = (now - article.published_at).total_seconds() / 3600.0
        weight = _recency_weight(age_hours) * max(article.sentiment_conf, 0.15)
        bucket = out.setdefault(
            article.region,
            {"region": article.region, "count": 0, "weight": 0.0,
             "weighted_sum": 0.0, "positive": 0, "negative": 0},
        )
        bucket["count"] += 1
        bucket["weight"] += weight
        bucket["weighted_sum"] += article.sentiment * weight
        if article.sentiment > 0.15:
            bucket["positive"] += 1
        elif article.sentiment < -0.15:
            bucket["negative"] += 1

    for bucket in out.values():
        bucket["sentiment"] = round(
            bucket["weighted_sum"] / bucket["weight"], 4
        ) if bucket["weight"] else 0.0
        bucket["weight"] = round(bucket["weight"], 4)
        del bucket["weighted_sum"]
    return out


def surprises(db: Session, lookback_hours: int = 48, limit: int = 15) -> list[dict]:
    """Stories that are both strongly-toned and highly relevant — the ones a
    human would actually stop on."""
    cutoff = utcnow() - timedelta(hours=lookback_hours)
    articles = db.scalars(
        select(Article).where(
            Article.published_at >= cutoff,
            Article.enriched_at.is_not(None),
            Article.dup_of.is_(None),
        )
    ).all()

    scored = [
        (
            abs(a.sentiment) * a.sentiment_conf * (0.3 + 0.7 * a.relevance)
            * _recency_weight((utcnow() - a.published_at).total_seconds() / 3600.0),
            a,
        )
        for a in articles
        if a.relevance >= 0.3 and abs(a.sentiment) >= 0.3
    ]
    scored.sort(key=lambda pair: -pair[0])

    return [
        {
            "id": a.id, "title": a.title, "source": a.source_name,
            "region": a.region, "published_at": a.published_at.isoformat(),
            "sentiment": round(a.sentiment, 3), "relevance": round(a.relevance, 3),
            "themes": a.themes, "tickers": a.tickers, "url": a.url,
            "impact_score": round(score, 4),
        }
        for score, a in scored[:limit]
    ]


def coverage(db: Session, lookback_hours: int = 72) -> dict:
    """Sanity metrics — is the corpus broad enough to draw conclusions from?"""
    cutoff = utcnow() - timedelta(hours=lookback_hours)
    rows = db.execute(
        select(Article.source_name, Article.region, Article.dup_of)
        .where(Article.published_at >= cutoff)
    ).all()

    by_source: dict[str, int] = {}
    by_region: dict[str, int] = {}
    dupes = 0
    for source_name, region, dup_of in rows:
        by_source[source_name] = by_source.get(source_name, 0) + 1
        by_region[region] = by_region.get(region, 0) + 1
        if dup_of is not None:
            dupes += 1

    # Shannon evenness across sources — low means one feed dominates the view.
    total = sum(by_source.values())
    if total and len(by_source) > 1:
        entropy = -sum(
            (c / total) * math.log(c / total) for c in by_source.values() if c
        )
        diversity = round(entropy / math.log(len(by_source)), 4)
    else:
        diversity = 0.0

    return {
        "window_hours": lookback_hours,
        "articles": total,
        "unique_after_dedupe": total - dupes,
        "duplicates": dupes,
        "sources_active": len(by_source),
        "source_diversity": diversity,
        "by_region": dict(sorted(by_region.items(), key=lambda kv: -kv[1])),
        "by_source": dict(sorted(by_source.items(), key=lambda kv: -kv[1])),
    }
