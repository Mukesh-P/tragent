"""Tragent's storage schema.

Five layers, in the order the pipeline fills them:

    Source   -> where a fact came from (RSS feed, Yahoo, EIA, curated calendar)
    Article  -> one news item, enriched with sentiment / themes / entities
    Quote    -> one daily OHLCV bar for a market series (crude, USDINR, Nifty…)
    MacroPoint / Event -> non-price observations and scheduled catalysts
    AnalysisRun -> one pass of the reasoning engine, with its Scenarios,
                   Recommendations and (optionally) the agent transcript

Everything is append-only apart from the enrichment columns on Article, so a
re-run never destroys earlier evidence.
"""

from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base


def _utcnow() -> datetime:
    return datetime.utcnow()


# ── Layer 1: provenance ───────────────────────────────────────────────


class Source(Base):
    """A place facts come from. Weight scales how much its news counts."""

    __tablename__ = "sources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String, unique=True, index=True)
    kind: Mapped[str] = mapped_column(String, index=True)  # rss | market | macro | calendar
    url: Mapped[str] = mapped_column(String, default="")
    region: Mapped[str] = mapped_column(String, default="global")  # india | global | us
    category: Mapped[str] = mapped_column(String, default="general")
    weight: Mapped[float] = mapped_column(Float, default=1.0)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str] = mapped_column(Text, default="")

    # ── Conditional GET ───────────────────────────────────────────────
    # What makes 10-minute polling sustainable: we send these back and the
    # server answers 304 with an empty body when nothing has been published.
    etag: Mapped[str] = mapped_column(String, default="")
    last_modified: Mapped[str] = mapped_column(String, default="")

    # ── Health gating ─────────────────────────────────────────────────
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)
    #: Exponential backoff — a struggling feed is skipped until this passes.
    cooldown_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    poll_count: Mapped[int] = mapped_column(Integer, default=0)
    not_modified_count: Mapped[int] = mapped_column(Integer, default=0)


# ── Layer 2: news ─────────────────────────────────────────────────────


class Article(Base):
    """One news item plus everything Tragent derived from it."""

    __tablename__ = "articles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_name: Mapped[str] = mapped_column(String, index=True)
    url: Mapped[str] = mapped_column(String, unique=True)
    url_hash: Mapped[str] = mapped_column(String, index=True)
    title: Mapped[str] = mapped_column(Text)
    summary: Mapped[str] = mapped_column(Text, default="")
    published_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    region: Mapped[str] = mapped_column(String, default="global", index=True)

    # ── enrichment (nlp/) ─────────────────────────────────────────────
    sentiment: Mapped[float] = mapped_column(Float, default=0.0)      # -1..+1
    sentiment_conf: Mapped[float] = mapped_column(Float, default=0.0)  # 0..1
    relevance: Mapped[float] = mapped_column(Float, default=0.0)       # 0..1
    themes: Mapped[list] = mapped_column(JSON, default=list)           # ["crude", "rates"]
    entities: Mapped[list] = mapped_column(JSON, default=list)         # ["OPEC", "RBI"]
    tickers: Mapped[list] = mapped_column(JSON, default=list)          # ["RELIANCE"]
    sectors: Mapped[list] = mapped_column(JSON, default=list)          # ["Oil & Gas"]
    dup_of: Mapped[int | None] = mapped_column(Integer, nullable=True)  # near-dup cluster head
    enriched_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        Index("ix_articles_pub_region", "published_at", "region"),
        Index("ix_articles_enriched", "enriched_at"),
    )


# ── Layer 3: market series ────────────────────────────────────────────


class Quote(Base):
    """Daily OHLCV bar for a tracked series (crude, USDINR, Nifty, …)."""

    __tablename__ = "quotes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    series: Mapped[str] = mapped_column(String, index=True)  # canonical key, e.g. "brent"
    symbol: Mapped[str] = mapped_column(String)              # provider symbol, e.g. "BZ=F"
    provider: Mapped[str] = mapped_column(String, default="")  # yahoo | nasdaq | ecb
    date: Mapped[str] = mapped_column(String)                # YYYY-MM-DD
    open: Mapped[float] = mapped_column(Float, default=0.0)
    high: Mapped[float] = mapped_column(Float, default=0.0)
    low: Mapped[float] = mapped_column(Float, default=0.0)
    close: Mapped[float] = mapped_column(Float)
    volume: Mapped[float] = mapped_column(Float, default=0.0)

    __table_args__ = (
        UniqueConstraint("series", "date", name="uq_quote_series_date"),
        Index("ix_quotes_series_date", "series", "date"),
    )


class MacroPoint(Base):
    """A non-price observation: CPI print, inventory level, rig count, repo rate."""

    __tablename__ = "macro_points"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    series: Mapped[str] = mapped_column(String, index=True)
    date: Mapped[str] = mapped_column(String)
    value: Mapped[float] = mapped_column(Float)
    unit: Mapped[str] = mapped_column(String, default="")
    source_name: Mapped[str] = mapped_column(String, default="")

    __table_args__ = (
        UniqueConstraint("series", "date", name="uq_macro_series_date"),
    )


class Event(Base):
    """A scheduled catalyst: OPEC+ meeting, RBI MPC, US CPI, EIA inventory."""

    __tablename__ = "events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String, index=True)
    name: Mapped[str] = mapped_column(String)
    date: Mapped[str] = mapped_column(String, index=True)  # YYYY-MM-DD
    region: Mapped[str] = mapped_column(String, default="global")
    importance: Mapped[str] = mapped_column(String, default="medium")  # low|medium|high
    affects: Mapped[list] = mapped_column(JSON, default=list)  # driver keys
    notes: Mapped[str] = mapped_column(Text, default="")

    __table_args__ = (UniqueConstraint("key", "date", name="uq_event_key_date"),)


# ── Layer 4: reasoning output ─────────────────────────────────────────


class AnalysisRun(Base):
    """One end-to-end pass of the pipeline."""

    __tablename__ = "analysis_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    mode: Mapped[str] = mapped_column(String, default="quant")  # quant | agent
    question: Mapped[str] = mapped_column(Text, default="")
    article_count: Mapped[int] = mapped_column(Integer, default=0)
    scenario_count: Mapped[int] = mapped_column(Integer, default=0)
    drivers: Mapped[dict] = mapped_column(JSON, default=dict)  # driver -> state snapshot
    summary: Mapped[str] = mapped_column(Text, default="")
    narrative: Mapped[str] = mapped_column(Text, default="")   # LLM synthesis, if any
    usage: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str] = mapped_column(Text, default="")

    scenarios: Mapped[list["Scenario"]] = relationship(
        back_populates="run", cascade="all, delete-orphan"
    )
    recommendations: Mapped[list["Recommendation"]] = relationship(
        back_populates="run", cascade="all, delete-orphan"
    )


class Scenario(Base):
    """One enumerated possibility: a combination of driver states, priced out."""

    __tablename__ = "scenarios"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("analysis_runs.id"), index=True)
    label: Mapped[str] = mapped_column(String)
    states: Mapped[dict] = mapped_column(JSON, default=dict)   # driver -> "up"|"flat"|"down"
    probability: Mapped[float] = mapped_column(Float, default=0.0)
    horizon_days: Mapped[int] = mapped_column(Integer, default=15)
    sector_impact: Mapped[dict] = mapped_column(JSON, default=dict)  # sector -> score
    expected_impact: Mapped[float] = mapped_column(Float, default=0.0)
    evidence: Mapped[list] = mapped_column(JSON, default=list)  # article ids / series facts

    run: Mapped["AnalysisRun"] = relationship(back_populates="scenarios")


class Recommendation(Base):
    """A stance Tragent is willing to defend, with its evidence trail."""

    __tablename__ = "recommendations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("analysis_runs.id"), index=True)
    scope: Mapped[str] = mapped_column(String, default="sector")  # sector | ticker | macro
    subject: Mapped[str] = mapped_column(String, index=True)      # "Oil & Gas" / "RELIANCE"
    stance: Mapped[str] = mapped_column(String)  # tailwind | headwind | neutral
    conviction: Mapped[float] = mapped_column(Float, default=0.0)  # 0..1
    horizon_days: Mapped[int] = mapped_column(Integer, default=15)
    rationale: Mapped[str] = mapped_column(Text, default="")
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)

    run: Mapped["AnalysisRun"] = relationship(back_populates="recommendations")


# ── Layer 5: agent memory ─────────────────────────────────────────────


class Insight(Base):
    """Something the agent learned and wants to carry into future runs."""

    __tablename__ = "insights"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String, unique=True, index=True)
    content: Mapped[str] = mapped_column(Text)
    tags: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class SectorSnapshot(Base):
    """What the live model predicted on a given day, stored to be graded later.

    The historical backtest can only test the price-driven half of the model —
    news sentiment cannot be reconstructed for dates before the corpus existed.
    These snapshots are the only path to an honest read on the *whole* system,
    and they only become useful with time, so they start accumulating from the
    first watcher cycle rather than when someone remembers to turn them on.
    """

    __tablename__ = "sector_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    date: Mapped[str] = mapped_column(String, index=True)  # YYYY-MM-DD
    sector: Mapped[str] = mapped_column(String, index=True)
    score: Mapped[float] = mapped_column(Float)
    algotra_score: Mapped[float] = mapped_column(Float, default=100.0)
    stance: Mapped[str] = mapped_column(String, default="neutral")
    conviction: Mapped[float] = mapped_column(Float, default=0.0)
    flags: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)

    # ── Filled in later by the grader ─────────────────────────────────
    graded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    horizon_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    forward_excess_return: Mapped[float | None] = mapped_column(Float, nullable=True)
    correct: Mapped[bool | None] = mapped_column(Boolean, nullable=True)

    __table_args__ = (
        UniqueConstraint("date", "sector", name="uq_snapshot_date_sector"),
        Index("ix_snapshot_graded", "graded_at"),
    )


class CollectionRun(Base):
    """One cycle of the watcher — the ledger that makes 24/7 operation legible.

    Without this, a feed that quietly dies at 3am is invisible until someone
    notices the analysis has gone stale.
    """

    __tablename__ = "collection_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    trigger: Mapped[str] = mapped_column(String, default="schedule")  # schedule|event|manual
    tasks: Mapped[list] = mapped_column(JSON, default=list)   # ["news", "analysis"]
    articles_new: Mapped[int] = mapped_column(Integer, default=0)
    quotes_new: Mapped[int] = mapped_column(Integer, default=0)
    feeds_polled: Mapped[int] = mapped_column(Integer, default=0)
    feeds_not_modified: Mapped[int] = mapped_column(Integer, default=0)
    feeds_failed: Mapped[int] = mapped_column(Integer, default=0)
    duration_seconds: Mapped[float] = mapped_column(Float, default=0.0)
    ok: Mapped[bool] = mapped_column(Boolean, default=True)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)


class AgentTurn(Base):
    """Audit trail for one agent tool call — what it asked, what it got."""

    __tablename__ = "agent_turns"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("analysis_runs.id"), index=True)
    seq: Mapped[int] = mapped_column(Integer, default=0)
    tool: Mapped[str] = mapped_column(String, default="")
    tool_input: Mapped[dict] = mapped_column(JSON, default=dict)
    tool_output: Mapped[str] = mapped_column(Text, default="")
    text: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
