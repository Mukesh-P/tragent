"""Rule gates applied after scoring, before anything is published.

A score computed from thin, stale or one-sided evidence is not the same object
as one computed from broad agreement, even when the number is identical. These
rules make that difference visible and, where warranted, force the conviction
down rather than leaving the reader to discover the weakness themselves.

Every rule attaches a named flag with a plain-English reason, so a suppressed
call can always be traced to the rule that suppressed it. Nothing here silently
deletes a view — it downgrades and explains.

Follows Algotra's house stance: be conservative by default, prefer a visibly
weak signal over a confidently wrong one, and never present a ranking as a
prediction.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

# ── Thresholds ────────────────────────────────────────────────────────

#: A driver carried purely by news needs at least this many de-duplicated
#: articles before it may push a sector off neutral.
MIN_ARTICLES_FOR_STANCE = 8

#: Price data older than this is treated as stale — markets close for holidays,
#: but a week of silence means the provider stopped answering.
MAX_QUOTE_AGE_DAYS = 7

#: Above this share from a single driver, a sector view is one bet, not a blend.
CONCENTRATION_LIMIT = 0.70

#: Price and news pointing opposite ways by more than this is a real divergence.
DIVERGENCE_GAP = 0.45

#: A high-importance scheduled event this close is enough to widen uncertainty.
EVENT_WINDOW_DAYS = 5

#: Conviction ceiling once any downgrade flag fires.
FLAGGED_CONVICTION_CAP = 0.45


@dataclass
class Flag:
    rule: str
    severity: str   # info | warn
    message: str
    downgrades: bool = False

    def as_dict(self) -> dict:
        return {
            "rule": self.rule, "severity": self.severity,
            "message": self.message, "downgrades": self.downgrades,
        }


# ── Individual rules ──────────────────────────────────────────────────


def _thin_evidence(rec: dict, states: dict) -> Flag | None:
    """R1 — a stance resting on a news-only driver with few articles."""
    if rec["stance"] == "neutral":
        return None
    contributors = rec.get("drivers") or []
    if not contributors:
        return None

    news_only_thin = []
    for contribution in contributors:
        state = states.get(contribution["driver"])
        if state is None:
            continue
        # A driver with no price series is carried by news alone.
        if state["market_score"] == 0.0 and state["news_volume"] < MIN_ARTICLES_FOR_STANCE:
            news_only_thin.append(
                f"{contribution['driver_label']} ({state['news_volume']} articles)"
            )

    if not news_only_thin:
        return None
    return Flag(
        rule="thin_evidence",
        severity="warn",
        message=(
            "Rests on news-only drivers with sparse coverage: "
            + ", ".join(news_only_thin)
            + f". Below the {MIN_ARTICLES_FOR_STANCE}-article floor, sentiment is "
            "as likely to reflect one outlet's framing as a real shift."
        ),
        downgrades=True,
    )


def _single_driver(rec: dict) -> Flag | None:
    """R2 — the whole view is one driver wearing a portfolio's clothes."""
    contributors = rec.get("drivers") or []
    if len(contributors) < 1:
        return None
    magnitudes = [abs(c["contribution"]) for c in contributors]
    total = sum(magnitudes)
    if total <= 0:
        return None
    share = max(magnitudes) / total
    if share < CONCENTRATION_LIMIT:
        return None
    dominant = max(contributors, key=lambda c: abs(c["contribution"]))
    return Flag(
        rule="single_driver",
        severity="warn",
        message=(
            f"{share:.0%} of this view comes from {dominant['driver_label']} "
            "alone. It is one bet on one driver, not a diversified read — if "
            "that driver turns, the whole stance turns with it."
        ),
        downgrades=True,
    )


def _divergence(rec: dict, states: dict) -> Flag | None:
    """R3 — the tape and the narrative disagree on a driver behind this view."""
    diverging = []
    for contribution in rec.get("drivers") or []:
        state = states.get(contribution["driver"])
        if state is None:
            continue
        market, news = state["market_score"], state["news_score"]
        if market == 0.0 or news == 0.0:
            continue
        if market * news < 0 and abs(market - news) > DIVERGENCE_GAP:
            diverging.append(
                f"{state['label']} (price {market:+.2f} vs news {news:+.2f})"
            )
    if not diverging:
        return None
    return Flag(
        rule="price_news_divergence",
        severity="info",
        message=(
            "Price action and news sentiment disagree on: "
            + "; ".join(diverging)
            + ". Divergence like this usually resolves toward the tape, but it "
            "is the most informative thing on the screen — worth understanding "
            "before acting on either side."
        ),
    )


def _stale_data(freshness: dict) -> Flag | None:
    """R4 — the price layer stopped updating; every score built on it is old."""
    stale = freshness.get("stale_series") or []
    if not stale:
        return None
    return Flag(
        rule="stale_prices",
        severity="warn",
        message=(
            f"{len(stale)} tracked series have no bar in the last "
            f"{MAX_QUOTE_AGE_DAYS} days ({', '.join(stale[:5])}"
            f"{'…' if len(stale) > 5 else ''}). Driver readings that depend on "
            "them are running on old prices."
        ),
        downgrades=True,
    )


def _event_risk(rec: dict, upcoming: list[dict]) -> Flag | None:
    """R5 — a scheduled catalyst can invalidate this view inside the horizon."""
    driver_keys = {c["driver"] for c in rec.get("drivers") or []}
    if not driver_keys:
        return None

    relevant = [
        event for event in upcoming
        if event["importance"] == "high"
        and driver_keys & set(event.get("affects") or [])
    ]
    if not relevant:
        return None
    soonest = relevant[0]
    return Flag(
        rule="event_risk",
        severity="info",
        message=(
            f"{soonest['name']} lands on {soonest['date']}, inside the next "
            f"{EVENT_WINDOW_DAYS} days, and bears directly on this view's "
            "drivers. Treat anything before that print as provisional."
        ),
    )


def _no_prediction(rec: dict) -> Flag | None:
    """R6 — Algotra's standing caveat, carried onto every published stance."""
    if rec["stance"] == "neutral":
        return None
    return Flag(
        rule="ranking_not_prediction",
        severity="info",
        message=(
            "Relative ranking against the other sectors scored in this pass, "
            "not a forecast of returns. No cost-aware backtest stands behind it."
        ),
    )


# ── Application ───────────────────────────────────────────────────────


def check_freshness(quote_dates: dict[str, str]) -> dict:
    """Which series have gone quiet? `quote_dates` is series -> last bar date.

    `cutoff_date` is the staleness *threshold* (today − MAX_QUOTE_AGE_DAYS): a
    series whose last bar is older is flagged stale. It is NOT how old the data
    is — that's `data_as_of`, the newest bar across the checked series.
    (Algotra once read cutoff_date as the data date, so it always saw a
    7-day-old overlay and zeroed every tilt.)"""
    cutoff = (date.today() - timedelta(days=MAX_QUOTE_AGE_DAYS)).isoformat()
    stale = sorted(k for k, last in quote_dates.items() if last and last < cutoff)
    dates = [d for d in quote_dates.values() if d]
    return {
        "checked": len(quote_dates),
        "stale_series": stale,
        "cutoff_date": cutoff,
        "data_as_of": max(dates) if dates else None,
        "oldest_series_date": min(dates) if dates else None,
    }


def apply(
    recommendations: list[dict],
    states: dict,
    upcoming_events: list[dict],
    freshness: dict,
) -> list[dict]:
    """Annotate every recommendation with its flags and cap flagged conviction."""
    stale_flag = _stale_data(freshness)

    for rec in recommendations:
        flags: list[Flag] = []
        for rule in (
            _thin_evidence(rec, states),
            _single_driver(rec),
            _divergence(rec, states),
            _event_risk(rec, upcoming_events),
            _no_prediction(rec),
        ):
            if rule is not None:
                flags.append(rule)
        if stale_flag is not None:
            flags.append(stale_flag)

        rec["flags"] = [f.as_dict() for f in flags]

        if any(f.downgrades for f in flags):
            rec["conviction_uncapped"] = rec["conviction"]
            rec["conviction"] = round(
                min(rec["conviction"], FLAGGED_CONVICTION_CAP), 4
            )
            rec["downgraded_by"] = [f.rule for f in flags if f.downgrades]

    return recommendations
