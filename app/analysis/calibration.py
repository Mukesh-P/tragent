"""Test the driver coefficients against what prices actually did.

`drivers.py` asserts things like "rising crude helps Oil & Gas by +0.75 and
hurts Aviation by -0.80". Those are reasoned priors, not measurements. This
module measures the ones that can be measured, so the model can be argued with
using evidence instead of intuition.

**Method.** The coefficients make a *relative* claim — "this sector outperforms
when that driver rises" — so the regression is on excess returns, not raw ones:

    excess_t = sector_return_t − benchmark_return_t
    excess_t = alpha + beta · driver_return_t + e_t

Regressing raw sector returns would mostly recover market beta and tell us
nothing about the driver. Subtracting the benchmark isolates the driver-specific
sensitivity the coefficient is actually claiming.

**What a result means.** We compare the *sign* of the fitted beta to the sign of
the prior, and report the t-statistic. A sign match with a significant t is
evidence the mechanism is real. A confident sign *mismatch* is the interesting
case: either the prior is wrong, or the window is unrepresentative.

**What it does not mean.** This is one ~13-month window of daily data, in
sample, with no correction for multiple comparisons. Daily co-movement also
measures a faster relationship than the 3-15 day horizon the drivers describe.
Treat a contradiction as a prompt to re-examine the prior, not as proof it is
wrong — and never as a reason to fit coefficients to this sample.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from sqlalchemy.orm import Session

from .drivers import DRIVERS_BY_KEY
from .features import load_closes

#: Sector -> (price series that proxies it, benchmark to net out, proxy quality).
#:
#: The proxy must be an **equity** series, because the coefficients describe what
#: happens to companies' earnings and multiples. Testing an equity-sector prior
#: against a commodity-futures ETF (DBB, USO) compares two different things and
#: manufactures contradictions: of course a copper futures ETF co-moves with
#: copper, but that says nothing about whether Tata Steel outperforms.
#:
#: Sectors with no honest equity proxy are deliberately absent and reported as
#: untestable, rather than tested badly.
SECTOR_PROXIES: dict[str, tuple[str, str, str]] = {
    # Direct: the proxy *is* the sector.
    "US Technology":     ("us_tech", "sp500", "direct"),
    "US Financials":     ("us_financials", "sp500", "direct"),
    "US Materials":      ("us_materials", "sp500", "direct"),
    "US Industrials":    ("us_industrials", "sp500", "direct"),
    "US Energy":         ("energy_sector_us", "sp500", "direct"),
    "US Utilities":      ("us_utilities", "sp500", "direct"),
    "US Metals":         ("steel", "sp500", "direct"),

    # Loose: same economic exposure, different universe. A contradiction here
    # may be the proxy rather than the prior, and is labelled as such.
    "Oil & Gas":         ("energy_sector_us", "sp500", "loose"),
    "Metals":            ("steel", "sp500", "loose"),
    "Mining":            ("gold_miners", "sp500", "loose"),
    # STI and KLCI are both heavily bank-weighted (DBS/OCBC/UOB; Maybank/CIMB),
    # so the index is a fair stand-in for the banking sector in those markets.
    "SG Banking":        ("sti", "em_broad", "loose"),
    "MY Banking":        ("klci", "em_broad", "loose"),
}

#: Sectors we deliberately do NOT test, and why. Being explicit here stops a
#: future reader assuming the omission was an oversight.
NO_HONEST_PROXY: dict[str, str] = {
    "Banking": "India-specific; EPI/INDA are broad-market, not bank baskets",
    "IT Services": "Indian IT has no listed proxy among the tracked series",
    "NBFC": "no listed proxy",
    "Aviation": "no listed proxy",
    "Oil Marketing": "no listed proxy; US refiners behave differently",
    "MY Plantation": "palm_oil series is Yahoo-only and currently degraded",
    "Paints": "no listed proxy",
    "FMCG": "US staples (XLP) is a poor stand-in for Indian FMCG",
}

#: Driver -> the single price series that best represents its *move*.
#: `sign` flips series that move opposite to the driver they measure (TLT rises
#: when yields fall, so rising TLT means the rates driver is falling).
DRIVER_PROXIES: dict[str, tuple[str, int]] = {
    "crude": ("brent", 1),
    "gold": ("gold", 1),
    "silver": ("silver", 1),
    "base_metals": ("copper", 1),
    "dollar": ("dxy", 1),
    "rupee": ("usdinr", 1),
    "us_rates": ("us_treasury_long", -1),
    "risk_appetite": ("vix", -1),
    "ai_capex": ("semis", 1),
}

MIN_OBSERVATIONS = 60


@dataclass
class Fit:
    sector: str
    driver: str
    prior: float
    beta: float
    t_stat: float
    r_squared: float
    observations: int
    proxy: str
    proxy_quality: str

    @property
    def significant(self) -> bool:
        """|t| > 2 — the conventional bar, and about right for n≈250."""
        return abs(self.t_stat) > 2.0

    @property
    def sign_agrees(self) -> bool:
        return (self.prior > 0) == (self.beta > 0)

    @property
    def verdict(self) -> str:
        if not self.significant:
            return "inconclusive"
        return "confirms" if self.sign_agrees else "CONTRADICTS"

    def as_dict(self) -> dict:
        return {
            "sector": self.sector, "driver": self.driver,
            "prior_coefficient": self.prior, "fitted_beta": round(self.beta, 4),
            "t_stat": round(self.t_stat, 2),
            "r_squared": round(self.r_squared, 4),
            "observations": self.observations,
            "proxy": self.proxy, "proxy_quality": self.proxy_quality,
            "verdict": self.verdict,
        }


def _returns(db: Session, key: str) -> dict[str, float]:
    """date -> daily simple return."""
    dates, closes, _ = load_closes(db, key)
    out: dict[str, float] = {}
    for i in range(1, len(closes)):
        if closes[i - 1]:
            out[dates[i]] = float(closes[i] / closes[i - 1] - 1.0)
    return out


def _ols(x: np.ndarray, y: np.ndarray) -> tuple[float, float, float]:
    """Univariate OLS with intercept. Returns (beta, t_stat, r_squared)."""
    n = len(x)
    if n < 3 or x.std() == 0:
        return 0.0, 0.0, 0.0

    x_centred = x - x.mean()
    y_centred = y - y.mean()
    beta = float((x_centred @ y_centred) / (x_centred @ x_centred))
    alpha = float(y.mean() - beta * x.mean())

    predicted = alpha + beta * x
    residuals = y - predicted
    ss_res = float(residuals @ residuals)
    ss_tot = float(y_centred @ y_centred)
    r_squared = 1.0 - ss_res / ss_tot if ss_tot > 0 else 0.0

    # Standard error of the slope under homoskedasticity.
    dof = n - 2
    if dof <= 0:
        return beta, 0.0, r_squared
    residual_var = ss_res / dof
    se = float(np.sqrt(residual_var / (x_centred @ x_centred))) if residual_var > 0 else 0.0
    t_stat = beta / se if se > 0 else 0.0
    return beta, t_stat, r_squared


def calibrate(db: Session, lookback: int = 400) -> list[Fit]:
    """Fit every (driver, sector) pair for which both proxies have data."""
    cache: dict[str, dict[str, float]] = {}

    def rets(key: str) -> dict[str, float]:
        if key not in cache:
            cache[key] = _returns(db, key)
        return cache[key]

    fits: list[Fit] = []

    for sector, (proxy, benchmark, quality) in SECTOR_PROXIES.items():
        sector_r, bench_r = rets(proxy), rets(benchmark)
        if not sector_r or not bench_r:
            continue

        for driver_key, (driver_series, sign) in DRIVER_PROXIES.items():
            driver = DRIVERS_BY_KEY.get(driver_key)
            if driver is None:
                continue
            prior = driver.impact.get(sector)
            if prior is None:
                continue

            driver_r = rets(driver_series)
            if not driver_r:
                continue

            shared = sorted(set(sector_r) & set(bench_r) & set(driver_r))[-lookback:]
            if len(shared) < MIN_OBSERVATIONS:
                continue

            excess = np.array([sector_r[d] - bench_r[d] for d in shared])
            moves = np.array([driver_r[d] * sign for d in shared])
            beta, t_stat, r_squared = _ols(moves, excess)

            fits.append(
                Fit(
                    sector=sector, driver=driver_key, prior=prior, beta=beta,
                    t_stat=t_stat, r_squared=r_squared, observations=len(shared),
                    proxy=proxy, proxy_quality=quality,
                )
            )

    fits.sort(key=lambda f: -abs(f.t_stat))
    return fits


def evidence_index(fits: list[Fit]) -> dict[str, dict[str, dict]]:
    """driver -> sector -> the evidence status of that coefficient.

    Deliberately does *not* replace any coefficient with its fitted beta.
    Refitting priors to the same 275-day window they were tested on is
    overfitting with extra steps: the model would then agree with this sample
    by construction and tell us nothing. The point is to let a reader — and the
    agent — see which coefficients have support and which are still assertions.
    """
    index: dict[str, dict[str, dict]] = {}
    for fit in fits:
        index.setdefault(fit.driver, {})[fit.sector] = {
            "status": fit.verdict,
            "fitted_beta": round(fit.beta, 4),
            "t_stat": round(fit.t_stat, 2),
            "r_squared": round(fit.r_squared, 4),
            "proxy": fit.proxy,
            "proxy_quality": fit.proxy_quality,
        }
    return index


def coefficient_confidence(fits: list[Fit]) -> dict[str, str]:
    """A one-word confidence label per driver, from its tested coefficients."""
    by_driver: dict[str, list[Fit]] = {}
    for fit in fits:
        by_driver.setdefault(fit.driver, []).append(fit)

    labels: dict[str, str] = {}
    for driver, driver_fits in by_driver.items():
        significant = [f for f in driver_fits if f.significant]
        if not significant:
            labels[driver] = "untested"
            continue
        agreeing = sum(1 for f in significant if f.sign_agrees)
        rate = agreeing / len(significant)
        if rate >= 0.8:
            labels[driver] = "supported"
        elif rate >= 0.5:
            labels[driver] = "mixed"
        else:
            labels[driver] = "contradicted"
    return labels


def summarise(fits: list[Fit]) -> dict:
    """Headline agreement statistics, plus what could not be tested at all."""
    significant = [f for f in fits if f.significant]
    confirms = [f for f in significant if f.sign_agrees]
    contradicts = [f for f in significant if not f.sign_agrees]

    tested = {(f.sector, f.driver) for f in fits}
    untested = [
        (sector, driver.key)
        for driver in DRIVERS_BY_KEY.values()
        for sector in driver.impact
        if (sector, driver.key) not in tested
    ]

    # Direct-proxy results are the trustworthy ones; loose proxies carry proxy
    # error as well as model error, so report the two separately.
    direct = [f for f in significant if f.proxy_quality == "direct"]
    direct_confirms = [f for f in direct if f.sign_agrees]

    return {
        "pairs_tested": len(fits),
        "significant": len(significant),
        "confirms": len(confirms),
        "contradicts": len(contradicts),
        "agreement_rate": round(len(confirms) / len(significant), 3)
        if significant else None,
        "direct_proxy_significant": len(direct),
        "direct_proxy_agreement": round(len(direct_confirms) / len(direct), 3)
        if direct else None,
        "sectors_without_proxy": NO_HONEST_PROXY,
        "pairs_untestable": len(untested),
        "coverage": round(len(fits) / (len(fits) + len(untested)), 3)
        if fits or untested else 0.0,
        "caveat": (
            "One in-sample window of daily returns. Daily co-movement is a "
            "faster relationship than the 3-15 day horizon the coefficients "
            "describe, and no correction is applied for multiple comparisons. "
            "Indicative, not confirmatory — and not a reason to fit "
            "coefficients to this sample."
        ),
    }
