"""Quantitative features per series: trend, momentum, volatility, stress.

Everything here is computed from the local Quote cache — no network, so the
agent can call these repeatedly without cost or latency. Values are deliberately
normalised (z-scores, percentiles) so a $80 crude move and a 0.4 rupee move are
comparable inputs to the same scenario engine.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..collectors.series import SERIES_BY_KEY
from ..models import Quote

MIN_BARS = 30


@dataclass
class SeriesFeatures:
    key: str
    label: str
    group: str
    region: str
    provider: str
    bars: int
    last_date: str
    last: float
    change_1d: float
    change_5d: float
    change_1m: float
    change_3m: float
    change_6m: float
    change_1y: float
    #: Position in the trailing 1y range, 0 (low) .. 1 (high).
    percentile_1y: float
    #: Annualised realised volatility from 20d returns.
    volatility: float
    #: How unusual the last 5d move is, in trailing-vol units.
    move_zscore: float
    trend: str        # up | down | sideways
    above_50dma: bool
    above_200dma: bool
    #: -1..+1 composite: where this series sits and where it's heading.
    momentum_score: float

    def as_dict(self) -> dict:
        return asdict(self)


def _pct(series: np.ndarray, lookback: int) -> float:
    if len(series) <= lookback:
        return 0.0
    prior = series[-1 - lookback]
    if prior == 0:
        return 0.0
    return round(float((series[-1] / prior - 1.0) * 100.0), 3)


def momentum_from_closes(closes: np.ndarray) -> float:
    """The -1..+1 momentum composite for a close series.

    Extracted so the historical backtest scores a truncated window with exactly
    the same formula the live path uses. If these ever diverge, the backtest
    stops measuring the thing that actually runs — so there is one definition,
    used by both.
    """
    if len(closes) < 2:
        return 0.0

    returns = np.diff(closes) / np.where(closes[:-1] == 0, np.nan, closes[:-1])
    returns = returns[~np.isnan(returns)]
    vol_window = returns[-20:] if len(returns) >= 20 else returns

    window_1y = closes[-252:] if len(closes) >= 252 else closes
    lo, hi = float(window_1y.min()), float(window_1y.max())
    percentile = 0.5 if hi == lo else (float(closes[-1]) - lo) / (hi - lo)

    change_5d = _pct(closes, 5)
    daily_vol_pct = float(np.std(vol_window) * 100.0) if len(vol_window) > 1 else 0.0
    move_z = 0.0 if daily_vol_pct == 0 else change_5d / (daily_vol_pct * np.sqrt(5))

    return float(
        np.tanh(
            0.35 * (percentile - 0.5) * 2
            + 0.30 * np.tanh(_pct(closes, 21) / 8.0)
            + 0.20 * np.tanh(_pct(closes, 63) / 15.0)
            + 0.15 * np.tanh(move_z / 2.0)
        )
    )


def load_closes(db: Session, key: str) -> tuple[list[str], np.ndarray, str]:
    rows = db.execute(
        select(Quote.date, Quote.close, Quote.provider)
        .where(Quote.series == key)
        .order_by(Quote.date.asc())
    ).all()
    if not rows:
        return [], np.array([]), ""
    dates = [r[0] for r in rows]
    closes = np.array([float(r[1]) for r in rows], dtype=float)
    provider = rows[-1][2] or ""
    return dates, closes, provider


def compute_features(db: Session, key: str) -> SeriesFeatures | None:
    """None when there isn't enough history to say anything honest."""
    spec = SERIES_BY_KEY.get(key)
    dates, closes, provider = load_closes(db, key)
    if spec is None or len(closes) < MIN_BARS:
        return None

    returns = np.diff(closes) / np.where(closes[:-1] == 0, np.nan, closes[:-1])
    returns = returns[~np.isnan(returns)]
    vol_window = returns[-20:] if len(returns) >= 20 else returns
    volatility = float(np.std(vol_window) * np.sqrt(252)) if len(vol_window) > 1 else 0.0

    window_1y = closes[-252:] if len(closes) >= 252 else closes
    lo, hi = float(window_1y.min()), float(window_1y.max())
    percentile = 0.5 if hi == lo else (float(closes[-1]) - lo) / (hi - lo)

    ma50 = float(closes[-50:].mean()) if len(closes) >= 50 else float(closes.mean())
    ma200 = float(closes[-200:].mean()) if len(closes) >= 200 else float(closes.mean())

    change_5d = _pct(closes, 5)
    daily_vol_pct = float(np.std(vol_window) * 100.0) if len(vol_window) > 1 else 0.0
    move_z = 0.0 if daily_vol_pct == 0 else change_5d / (daily_vol_pct * np.sqrt(5))

    change_1m = _pct(closes, 21)
    if change_1m > 2.0 and closes[-1] > ma50:
        trend = "up"
    elif change_1m < -2.0 and closes[-1] < ma50:
        trend = "down"
    else:
        trend = "sideways"

    # Blend: where it sits in its range, plus how hard it's moving.
    # Shared with the backtest so both score identically.
    momentum_score = momentum_from_closes(closes)

    return SeriesFeatures(
        key=key, label=spec.label, group=spec.group, region=spec.region,
        provider=provider, bars=len(closes), last_date=dates[-1],
        last=round(float(closes[-1]), 4),
        change_1d=_pct(closes, 1), change_5d=change_5d, change_1m=change_1m,
        change_3m=_pct(closes, 63), change_6m=_pct(closes, 126),
        change_1y=_pct(closes, 252),
        percentile_1y=round(percentile, 4),
        volatility=round(volatility, 4),
        move_zscore=round(float(move_z), 3),
        trend=trend,
        above_50dma=bool(closes[-1] > ma50),
        above_200dma=bool(closes[-1] > ma200),
        momentum_score=round(momentum_score, 4),
    )


def compute_all(db: Session, keys: list[str] | None = None) -> dict[str, SeriesFeatures]:
    targets = keys or list(SERIES_BY_KEY)
    out: dict[str, SeriesFeatures] = {}
    for key in targets:
        features = compute_features(db, key)
        if features is not None:
            out[key] = features
    return out


def correlation_matrix(
    db: Session, keys: list[str], lookback: int = 120
) -> dict[str, dict[str, float]]:
    """Return-space correlation between series — what actually moves together.

    Computed on the intersection of trading dates so a market holiday in one
    country doesn't silently shift the other's series by a day.
    """
    frames: dict[str, dict[str, float]] = {}
    for key in keys:
        dates, closes, _ = load_closes(db, key)
        if len(closes) < 30:
            continue
        rets = {}
        for i in range(1, len(closes)):
            if closes[i - 1]:
                rets[dates[i]] = closes[i] / closes[i - 1] - 1.0
        frames[key] = rets

    available = list(frames)
    matrix: dict[str, dict[str, float]] = {k: {} for k in available}
    for i, a in enumerate(available):
        for b in available[i:]:
            shared = sorted(set(frames[a]) & set(frames[b]))[-lookback:]
            if len(shared) < 20:
                value = 0.0
            else:
                va = np.array([frames[a][d] for d in shared])
                vb = np.array([frames[b][d] for d in shared])
                if va.std() == 0 or vb.std() == 0:
                    value = 0.0
                else:
                    value = round(float(np.corrcoef(va, vb)[0, 1]), 4)
            matrix[a][b] = value
            matrix[b][a] = value
    return matrix
