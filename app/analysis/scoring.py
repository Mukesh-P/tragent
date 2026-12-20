"""Algotra-compatible scoring scale.

Tragent reasons internally on a -1..+1 impact scale, which is natural for
summing driver coefficients. Algotra expresses everything on a **100-centred
z-score scale** where 100 is average and one standard deviation is 15 points,
with a fixed vocabulary of verdicts and analyst ratings.

Two systems that describe the same market in different units will produce
contradictory-sounding output the moment they sit on one screen. So Tragent
converts before it publishes: the numbers below are computed with Algotra's
formula, cross the same thresholds, and use the same words.

Mirrors `Algotra/backend/app/services/scoring.py`:

    score   = 100 + 15 · z(factor)
    GOOD    = 120   (strong)
    EXIT    = 100   (weak)
    ratings = Avoid | Neutral | Hold | Buy | Strong Buy  at 88 / 100 / 110 / 125

The same honest caveat applies here as there, and for the same reason: a high
score means "strong on these factors relative to peers, right now" — it is a
ranking signal, not a prediction, and nothing in Tragent has been validated
against a cost-aware backtest.
"""

from __future__ import annotations

import numpy as np

# ── Algotra's constants, replicated exactly ───────────────────────────
SCORE_CENTRE = 100.0
SCORE_PER_STD = 15.0

GOOD_SCORE = 120.0   # >= this = strong
EXIT_SCORE = 100.0   # < this = weak

#: Analyst-style rating words, worst -> best. Same order as Algotra.
RATING_ORDER = ["Avoid", "Neutral", "Hold", "Buy", "Strong Buy"]

#: Momentum-mode thresholds from Algotra's `rating(score, mode="momentum")`.
_RATING_THRESHOLDS = ((125.0, "Strong Buy"), (110.0, "Buy"),
                      (100.0, "Hold"), (88.0, "Neutral"))

CAVEAT = (
    "Ranking signal, not a prediction. A high score means strong on these "
    "factors relative to peers right now. Not validated against a cost-aware "
    "backtest — treat as research input only."
)


def verdict(score: float) -> str:
    """Algotra's three-way classification. Identical thresholds."""
    if score >= GOOD_SCORE:
        return "good"
    if score < EXIT_SCORE:
        return "bad"
    return "neutral"


def rating(score: float) -> str:
    """Algotra's analyst-style rating for the 100-centred momentum scale."""
    for threshold, word in _RATING_THRESHOLDS:
        if score >= threshold:
            return word
    return "Avoid"


def zscores(values: list[float]) -> list[float]:
    """Cross-sectional z-score. Zero-variance input returns all zeros.

    Matches Algotra's `_z`: the score is *relative* — a sector only looks strong
    against the other sectors scored in the same pass.
    """
    array = np.asarray(values, dtype=float)
    if array.size == 0:
        return []
    sd = array.std()
    if sd <= 0:
        return [0.0] * array.size
    return [float(v) for v in (array - array.mean()) / sd]


def to_algotra_scale(values: list[float]) -> list[float]:
    """Convert raw impact scores to the 100-centred, 15-per-std scale."""
    return [
        round(SCORE_CENTRE + SCORE_PER_STD * z, 2) for z in zscores(values)
    ]


def apply_scale(recommendations: list[dict]) -> list[dict]:
    """Attach Algotra-scale score, verdict and rating to each recommendation.

    Cross-sectional across the sectors in this pass, exactly as Algotra
    z-scores across its stock universe.
    """
    if not recommendations:
        return recommendations

    scaled = to_algotra_scale([r["score"] for r in recommendations])
    for rec, score in zip(recommendations, scaled):
        rec["algotra_score"] = score
        rec["verdict"] = verdict(score)
        rec["rating"] = rating(score)
    return recommendations
