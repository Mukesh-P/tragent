"""Turn raw articles into structured signal: sentiment, themes, entities, dupes.

Sentiment is lexicon-based on purpose — it is deterministic, costs nothing, and
is auditable line by line, so a surprising number can always be traced to the
words that produced it. The LLM agent layer reads these numbers rather than
re-deriving them, which keeps token spend proportional to *reasoning* rather
than to re-reading the corpus.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Article
from .entities import extract_actors, extract_tickers, infer_region
from .lexicon import (
    HEDGES,
    INTENSIFIERS,
    LEXICON,
    NEGATORS,
    REVERSAL_PATTERNS,
    THEMES,
)

_REVERSAL_RE = [
    (re.compile(pattern), weight) for pattern, weight in REVERSAL_PATTERNS
]

_TOKEN_RE = re.compile(r"[a-z0-9$&+%-]+")
_STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with", "at",
    "by", "from", "as", "is", "are", "was", "were", "be", "been", "it", "its",
    "this", "that", "these", "those", "after", "over", "amid", "says", "said",
    "new", "up", "down", "may", "will", "has", "have", "had", "but", "not",
}


@dataclass
class Enrichment:
    sentiment: float = 0.0
    confidence: float = 0.0
    relevance: float = 0.0
    themes: list[str] = field(default_factory=list)
    entities: list[str] = field(default_factory=list)
    tickers: list[str] = field(default_factory=list)
    sectors: list[str] = field(default_factory=list)
    region: str = "global"
    matched: list[tuple[str, float]] = field(default_factory=list)


def _tokens(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


def score_sentiment(text: str) -> tuple[float, float, list[tuple[str, float]]]:
    """Return (score in -1..1, confidence in 0..1, the terms that drove it).

    Handles three things a bag-of-words misses: negation ("fails to rally"),
    intensity ("sharply lower" vs "edged lower"), and hedging ("may cut rates"),
    which reduces confidence without changing direction.
    """
    lowered = text.lower()
    if not _tokens(lowered):
        return 0.0, 0.0, []

    matched: list[tuple[str, float]] = []
    total = 0.0
    remaining = lowered

    # Reversal patterns first — they span intervening words ("snap a 4-week
    # rally") and must claim the text before "rally" is scored on its own.
    for pattern, weight in _REVERSAL_RE:
        hit = pattern.search(remaining)
        while hit:
            matched.append((hit.group(0), weight))
            total += weight
            remaining = remaining[: hit.start()] + " " + remaining[hit.end():]
            hit = pattern.search(remaining)

    # Multi-word phrases score next and are then *removed* from the text, so
    # "supply glut" scores once as a phrase rather than twice (phrase + "glut"),
    # and "rate cut" is never read as the bearish "cut".
    for phrase, weight in sorted(LEXICON.items(), key=lambda kv: -len(kv[0])):
        if " " not in phrase:
            continue
        while phrase in remaining:
            remaining = remaining.replace(phrase, " ", 1)
            total += weight
            matched.append((phrase, weight))

    tokens = _tokens(remaining)
    for i, token in enumerate(tokens):
        weight = LEXICON.get(token)
        if weight is None:
            continue

        # Negation reads backwards only — "fails to rally", not "rally to fails".
        preceding = tokens[max(0, i - 3):i]
        if any(w in NEGATORS for w in preceding):
            weight = -weight * 0.85  # negation flips but softens

        # Intensity attaches on either side: "sharply lower" and "falls sharply"
        # are the same claim.
        nearby = preceding[-2:] + tokens[i + 1:i + 3]
        for w in nearby:
            if w in INTENSIFIERS:
                weight *= INTENSIFIERS[w]
                break

        total += weight
        matched.append((token, round(weight, 3)))

    if not matched:
        return 0.0, 0.0, []

    # Squash to -1..1 — a headline with six bearish words isn't six times as
    # bearish as one, it's just clearly bearish.
    score = math.tanh(total / 2.5)

    hedged = sum(1 for t in tokens if t in HEDGES)
    density = len(matched) / max(len(tokens), 1)
    confidence = min(1.0, 0.35 + density * 3.0) * (0.55 if hedged >= 2 else
                                                   0.78 if hedged == 1 else 1.0)

    return round(score, 4), round(confidence, 4), matched[:12]


def detect_themes(text: str) -> list[str]:
    haystack = f" {text.lower()} "
    found = [
        theme for theme, phrases in THEMES.items()
        if any(phrase in haystack for phrase in phrases)
    ]
    return found


def score_relevance(themes: list[str], tickers: list[str], region: str) -> float:
    """How much should this article influence a trading view at all?"""
    score = 0.0
    score += min(len(themes), 4) * 0.15          # on-topic themes
    score += min(len(tickers), 4) * 0.12         # names we can act on
    if region in {"india", "us", "singapore", "malaysia"}:
        score += 0.2                             # a market we cover
    high_value = {"crude", "gold", "rates_us", "rates_india", "inflation",
                  "currency", "flows", "growth"}
    score += 0.15 * len(set(themes) & high_value)
    return round(min(score, 1.0), 4)


def enrich_text(title: str, summary: str, default_region: str = "global") -> Enrichment:
    """Full enrichment for one article. Title is weighted 2x — headlines carry
    the editorial judgement; body copy dilutes it."""
    blob = f"{title}. {title}. {summary}"
    sentiment, confidence, matched = score_sentiment(blob)
    themes = detect_themes(blob)
    tickers, sectors = extract_tickers(blob)
    actors = extract_actors(blob)
    region = infer_region(blob, default_region)

    return Enrichment(
        sentiment=sentiment,
        confidence=confidence,
        relevance=score_relevance(themes, tickers, region),
        themes=themes,
        entities=actors,
        tickers=tickers,
        sectors=sectors,
        region=region,
        matched=matched,
    )


# ── Near-duplicate detection ──────────────────────────────────────────


def _signature(title: str) -> frozenset[str]:
    return frozenset(t for t in _tokens(title) if t not in _STOPWORDS and len(t) > 2)


def _jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def mark_duplicates(db: Session, window_days: int = 4, threshold: float = 0.62) -> int:
    """Cluster near-identical headlines so one wire story counts once.

    The same Reuters copy runs in six outlets; without this, sentiment for a
    single event gets six votes and swamps genuinely independent reporting.
    The earliest article in a cluster is the head; the rest point at it.
    """
    from .._compat import utcnow

    cutoff = utcnow() - timedelta(days=window_days)
    articles = db.scalars(
        select(Article)
        .where(Article.published_at >= cutoff)
        .order_by(Article.published_at.asc())
    ).all()

    heads: list[tuple[int, frozenset[str]]] = []
    marked = 0
    for article in articles:
        sig = _signature(article.title)
        if len(sig) < 3:
            continue
        match_id = next(
            (hid for hid, hsig in heads if _jaccard(sig, hsig) >= threshold), None
        )
        if match_id is None:
            heads.append((article.id, sig))
            if article.dup_of is not None:
                article.dup_of = None
        elif article.dup_of != match_id:
            article.dup_of = match_id
            marked += 1
    db.flush()
    return marked


def enrich_pending(db: Session, limit: int = 2000, reenrich: bool = False) -> dict:
    """Enrich every article that hasn't been processed yet."""
    from .._compat import utcnow

    stmt = select(Article)
    if not reenrich:
        stmt = stmt.where(Article.enriched_at.is_(None))
    articles = db.scalars(stmt.order_by(Article.published_at.desc()).limit(limit)).all()

    theme_counts: dict[str, int] = {}
    for article in articles:
        e = enrich_text(article.title, article.summary, article.region)
        article.sentiment = e.sentiment
        article.sentiment_conf = e.confidence
        article.relevance = e.relevance
        article.themes = e.themes
        article.entities = e.entities
        article.tickers = e.tickers
        article.sectors = e.sectors
        article.region = e.region
        article.enriched_at = utcnow()
        for theme in e.themes:
            theme_counts[theme] = theme_counts.get(theme, 0) + 1
    db.flush()

    duplicates = mark_duplicates(db)
    return {
        "enriched": len(articles),
        "duplicates_marked": duplicates,
        "themes": dict(sorted(theme_counts.items(), key=lambda kv: -kv[1])),
    }
