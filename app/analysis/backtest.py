"""Does the sector model actually predict anything?

Calibration showed the driver→sector *mechanisms* mostly hold. That is a
different question from whether the assembled system produces sector rankings
worth acting on. This answers the second one.

**Method.** Walk forward through history. At each date, score sectors using only
data available on that date, then measure what those sectors did over the next
`horizon` trading days. Two headline numbers come out:

  Information Coefficient  Spearman rank correlation between the predicted
                           sector ranking and the realised forward ranking,
                           computed per date and averaged. This is the standard
                           measure of whether a ranking has signal. An IC of
                           0.02-0.05 is a genuinely useful equity signal; 0.10+
                           would be extraordinary and should invite suspicion of
                           a lookahead bug rather than celebration.

  Hit rate                 How often a non-neutral stance had the right sign.

**No lookahead.** Every feature at date *t* is computed from `closes[:t+1]`, and
forward returns start at *t+1*. The momentum formula is imported from
`features.py` rather than reimplemented, so the backtest cannot silently score
differently from the live path.

**The honest limitation.** News sentiment cannot be reconstructed historically —
the corpus only goes back days, not months. So this evaluates the *price-driven*
half of the driver model with news held neutral. The live system has more
information than what is tested here; whether that extra information helps is
not something this can tell you, and only a forward track record will.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from sqlalchemy.orm import Session

from .calibration import SECTOR_PROXIES
from .drivers import DRIVERS, DriverState
from .features import load_closes, momentum_from_closes

#: Bars of history required before a date is scoreable.
MIN_LOOKBACK = 120


def backtest_universe() -> dict[str, tuple[str, str, str]]:
    """The sectors that can honestly be evaluated cross-sectionally.

    Two exclusions, both of which would otherwise corrupt the rank correlation:

    * **Sectors no driver touches** always score 0, so they add observations
      that carry no prediction — pure noise in the ranking.
    * **Sectors sharing a price proxy** (US Energy and Oil & Gas both map to
      XLE) have *identical* realised returns but *different* predicted scores.
      A cross-sectional rank correlation reads that as the model disagreeing
      with itself about the same asset. Keep one — the direct proxy where
      there is one.
    """
    from .drivers import DRIVERS as _DRIVERS

    scored = {s for d in _DRIVERS for s in d.impact}
    universe: dict[str, tuple[str, str, str]] = {}
    claimed: dict[tuple[str, str], str] = {}

    # "direct" proxies win a collision over "loose" ones.
    ordered = sorted(
        SECTOR_PROXIES.items(),
        key=lambda kv: 0 if kv[1][2] == "direct" else 1,
    )
    for sector, spec in ordered:
        if sector not in scored:
            continue
        proxy, benchmark, _quality = spec
        key = (proxy, benchmark)
        if key in claimed:
            continue
        claimed[key] = sector
        universe[sector] = spec
    return universe


@dataclass
class Prediction:
    date: str
    sector: str
    score: float
    forward_excess_return: float


@dataclass
class BacktestResult:
    horizon: int
    dates_evaluated: int
    predictions: int
    information_coefficient: float
    ic_std_error: float
    ic_t_stat: float
    hit_rate: float
    by_bucket: dict[str, dict] = field(default_factory=dict)
    per_sector: dict[str, dict] = field(default_factory=dict)
    caveat: str = ""

    def as_dict(self) -> dict:
        return {
            "horizon_days": self.horizon,
            "dates_evaluated": self.dates_evaluated,
            "predictions": self.predictions,
            "information_coefficient": round(self.information_coefficient, 4),
            "ic_std_error": round(self.ic_std_error, 4),
            "ic_t_stat": round(self.ic_t_stat, 2),
            "hit_rate": round(self.hit_rate, 4),
            "by_bucket": self.by_bucket,
            "per_sector": self.per_sector,
            "caveat": self.caveat,
        }


def _spearman(a: np.ndarray, b: np.ndarray) -> float:
    """Rank correlation. Ties get average ranks."""
    if len(a) < 3:
        return 0.0

    def rank(x: np.ndarray) -> np.ndarray:
        order = x.argsort()
        ranks = np.empty_like(order, dtype=float)
        ranks[order] = np.arange(len(x), dtype=float)
        # Average tied ranks so a flat prediction doesn't fake a correlation.
        for value in np.unique(x):
            mask = x == value
            if mask.sum() > 1:
                ranks[mask] = ranks[mask].mean()
        return ranks

    ra, rb = rank(a), rank(b)
    if ra.std() == 0 or rb.std() == 0:
        return 0.0
    return float(np.corrcoef(ra, rb)[0, 1])


def run(db: Session, horizon: int = 15, step: int = 1) -> BacktestResult:
    """Walk-forward evaluation of the price-driven sector model."""
    # Load every series the drivers and sector proxies need, once.
    series_cache: dict[str, tuple[list[str], np.ndarray]] = {}

    def load(key: str) -> tuple[list[str], np.ndarray]:
        if key not in series_cache:
            dates, closes, _ = load_closes(db, key)
            series_cache[key] = (dates, closes)
        return series_cache[key]

    universe = backtest_universe()
    driver_series = {s for d in DRIVERS for s, _ in d.series}
    proxy_series = {p for p, _, _ in universe.values()}
    bench_series = {b for _, b, _ in universe.values()}
    for key in driver_series | proxy_series | bench_series:
        load(key)

    # Work on the trading calendar shared by everything we need, so an index
    # means the same date in every series.
    usable = [k for k in (driver_series | proxy_series | bench_series)
              if len(series_cache[k][1]) > 0]
    if not usable:
        return BacktestResult(horizon, 0, 0, 0.0, 0.0, 0.0, 0.0,
                              caveat="no price data")

    shared_dates = set(series_cache[usable[0]][0])
    for key in usable[1:]:
        shared_dates &= set(series_cache[key][0])
    calendar = sorted(shared_dates)

    if len(calendar) < MIN_LOOKBACK + horizon + 5:
        return BacktestResult(
            horizon, 0, 0, 0.0, 0.0, 0.0, 0.0,
            caveat=f"need >{MIN_LOOKBACK + horizon} shared trading days, "
                   f"have {len(calendar)}",
        )

    # Per-series lookup from date -> close, aligned to the shared calendar.
    aligned: dict[str, np.ndarray] = {}
    for key in usable:
        dates, closes = series_cache[key]
        index = {d: i for i, d in enumerate(dates)}
        aligned[key] = np.array([closes[index[d]] for d in calendar], dtype=float)

    predictions: list[Prediction] = []
    per_date_ic: list[float] = []

    for t in range(MIN_LOOKBACK, len(calendar) - horizon, step):
        # ── Score using ONLY data up to and including index t ─────────
        states: dict[str, DriverState] = {}
        for driver in DRIVERS:
            num, den = 0.0, 0.0
            for series_key, weight in driver.series:
                if series_key not in aligned:
                    continue
                window = aligned[series_key][: t + 1]
                if len(window) < 30:
                    continue
                num += momentum_from_closes(window) * weight
                den += abs(weight)
            score = num / den if den else 0.0
            states[driver.key] = DriverState(
                key=driver.key, label=driver.label, score=score,
                direction="up" if score > 0.12 else "down" if score < -0.12 else "flat",
                # News is unavailable historically, so price carries the whole
                # reading and confidence reflects only that.
                confidence=0.6 if den else 0.0,
                market_score=score, news_score=0.0, news_volume=0,
            )

        scored: list[tuple[str, float, float]] = []
        for sector, (proxy, benchmark, _quality) in universe.items():
            if proxy not in aligned or benchmark not in aligned:
                continue

            total = 0.0
            for driver in DRIVERS:
                coefficient = driver.impact.get(sector)
                state = states.get(driver.key)
                if coefficient is None or state is None or state.direction == "flat":
                    continue
                total += coefficient * state.score * state.confidence

            # ── Realised forward excess return, starting the NEXT bar ──
            proxy_now, proxy_then = aligned[proxy][t], aligned[proxy][t + horizon]
            bench_now, bench_then = aligned[benchmark][t], aligned[benchmark][t + horizon]
            if proxy_now <= 0 or bench_now <= 0:
                continue
            excess = (proxy_then / proxy_now - 1.0) - (bench_then / bench_now - 1.0)
            scored.append((sector, total, excess))

        if len(scored) < 3:
            continue

        for sector, score, excess in scored:
            predictions.append(Prediction(calendar[t], sector, score, excess))

        ic = _spearman(
            np.array([s for _, s, _ in scored]),
            np.array([e for _, _, e in scored]),
        )
        per_date_ic.append(ic)

    if not predictions:
        return BacktestResult(horizon, 0, 0, 0.0, 0.0, 0.0, 0.0,
                              caveat="no scoreable dates")

    ic_array = np.array(per_date_ic)
    ic_mean = float(ic_array.mean())
    # Overlapping horizons make consecutive ICs correlated, so the naive
    # standard error understates uncertainty. Widen it by sqrt(horizon) —
    # a standard, still-imperfect correction for the overlap.
    ic_se = (
        float(ic_array.std(ddof=1) / np.sqrt(len(ic_array) / horizon))
        if len(ic_array) > 1 else 0.0
    )
    ic_t = ic_mean / ic_se if ic_se > 0 else 0.0

    directional = [p for p in predictions if abs(p.score) > 0.05]
    hits = sum(
        1 for p in directional
        if (p.score > 0) == (p.forward_excess_return > 0)
    )
    hit_rate = hits / len(directional) if directional else 0.0

    return BacktestResult(
        horizon=horizon,
        dates_evaluated=len(per_date_ic),
        predictions=len(predictions),
        information_coefficient=ic_mean,
        ic_std_error=ic_se,
        ic_t_stat=ic_t,
        hit_rate=hit_rate,
        by_bucket=_bucket_stats(predictions),
        per_sector=_sector_stats(predictions),
        caveat=(
            "Price-driven half of the model only — news sentiment cannot be "
            "reconstructed historically, so it is held neutral. Overlapping "
            f"{horizon}-day horizons mean observations are not independent. "
            "One market regime, in sample."
        ),
    )


def _bucket_stats(predictions: list[Prediction]) -> dict[str, dict]:
    """Realised return by predicted stance — the readable version of the IC."""
    buckets = {
        "strong tailwind (>0.15)": lambda s: s > 0.15,
        "tailwind (0.05..0.15)": lambda s: 0.05 < s <= 0.15,
        "neutral (-0.05..0.05)": lambda s: -0.05 <= s <= 0.05,
        "headwind (-0.15..-0.05)": lambda s: -0.15 <= s < -0.05,
        "strong headwind (<-0.15)": lambda s: s < -0.15,
    }
    out: dict[str, dict] = {}
    for label, predicate in buckets.items():
        members = [p for p in predictions if predicate(p.score)]
        if not members:
            out[label] = {"n": 0}
            continue
        returns = np.array([p.forward_excess_return for p in members])
        out[label] = {
            "n": len(members),
            "mean_excess_return_pct": round(float(returns.mean()) * 100, 3),
            "median_excess_return_pct": round(float(np.median(returns)) * 100, 3),
            "pct_positive": round(float((returns > 0).mean()), 3),
        }
    return out


def _sector_stats(predictions: list[Prediction]) -> dict[str, dict]:
    by_sector: dict[str, list[Prediction]] = {}
    for p in predictions:
        by_sector.setdefault(p.sector, []).append(p)

    out: dict[str, dict] = {}
    for sector, members in by_sector.items():
        scores = np.array([m.score for m in members])
        returns = np.array([m.forward_excess_return for m in members])
        directional = np.abs(scores) > 0.05
        hit = (
            float(((scores > 0) == (returns > 0))[directional].mean())
            if directional.any() else 0.0
        )
        out[sector] = {
            "n": len(members),
            "hit_rate": round(hit, 3),
            "correlation": round(
                float(np.corrcoef(scores, returns)[0, 1]), 4
            ) if scores.std() > 0 and returns.std() > 0 else 0.0,
        }
    return dict(sorted(out.items(), key=lambda kv: -kv[1]["hit_rate"]))
