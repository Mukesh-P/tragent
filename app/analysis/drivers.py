"""The causal layer: what drives markets, how to read its current state, and
what each driver does to each sector when it moves.

This is the part of Tragent that encodes domain knowledge rather than statistics.
The impact coefficients answer one question: *if this driver rises, what happens
to this sector's earnings or multiple?* They are directional priors, not fitted
betas — their job is to make the reasoning explicit and arguable rather than
hidden inside a model. Every coefficient below has a stated mechanism.

Sign convention: coefficient is the effect of the driver going **UP**.
Range -1 (severe headwind) .. +1 (strong tailwind).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from .features import SeriesFeatures


@dataclass(frozen=True)
class Driver:
    key: str
    label: str
    #: Series whose momentum measures this driver. (series_key, weight)
    series: tuple[tuple[str, float], ...] = ()
    #: News themes whose sentiment measures this driver. (theme, weight)
    themes: tuple[tuple[str, float], ...] = ()
    #: sector -> impact when this driver rises.
    impact: dict[str, float] = field(default_factory=dict)
    mechanism: str = ""


DRIVERS: list[Driver] = [
    Driver(
        key="crude",
        label="Crude oil price",
        series=(("brent", 0.6), ("wti", 0.4)),
        themes=(("crude", 1.0),),
        mechanism=(
            "India imports ~85% of its crude, so a rising barrel is a direct "
            "transfer out of the economy: it widens the current account, weakens "
            "the rupee, raises input costs and imported inflation, and squeezes "
            "any business that burns fuel. Upstream producers and oil-levered "
            "economies are the other side of that trade."
        ),
        impact={
            "Oil & Gas": 0.75, "US Energy": 0.80, "Mining": 0.25,
            "Oil Marketing": -0.55, "Aviation": -0.80, "Paints": -0.65,
            "Automobile": -0.35, "Logistics": -0.45, "Cement": -0.30,
            "FMCG": -0.25, "Chemicals": -0.40, "Tyres": -0.55,
            "Gas Utilities": 0.20, "MY Energy": 0.70, "MY Plantation": 0.30,
            "SG Aviation": -0.75, "Power": -0.20, "Banking": -0.15,
            "IT Services": -0.05, "Pharma": -0.15, "Metals": -0.10,
            "Consumer Durables": -0.20, "Retail": -0.20, "Telecom": -0.05,
        },
    ),
    Driver(
        key="gold",
        label="Gold price",
        series=(("gold", 0.7), ("gold_miners", 0.3)),
        themes=(("gold", 1.0),),
        mechanism=(
            "Gold rises on real-rate declines, dollar weakness and fear. For "
            "India it is also the second-largest import line, so a rally widens "
            "the trade deficit even as it lifts jewellery-linked earnings and "
            "gold-loan collateral values."
        ),
        impact={
            "Metals": 0.30, "Mining": 0.45, "US Metals": 0.65,
            "Consumer Durables": 0.35, "NBFC": 0.30, "Banking": -0.05,
            "IT Services": -0.10, "Automobile": -0.10, "FMCG": -0.05,
            "US Technology": -0.15, "Retail": 0.10,
        },
    ),
    Driver(
        key="silver",
        label="Silver price",
        series=(("silver", 0.7), ("silver_miners", 0.3)),
        themes=(("silver", 1.0),),
        mechanism=(
            "Silver is half monetary, half industrial: it tracks gold on the "
            "safe-haven leg and solar/electronics demand on the industrial leg. "
            "A silver rally without a gold rally is a growth signal, not a fear "
            "signal — which is why it is tracked separately."
        ),
        impact={
            "Mining": 0.40, "US Metals": 0.50, "Metals": 0.30,
            "Renewables": 0.35, "Consumer Durables": 0.20,
            "US Technology": 0.10, "Energy Transition": 0.35,
        },
    ),
    Driver(
        key="base_metals",
        label="Industrial metals",
        series=(("copper", 0.5), ("base_metals", 0.3), ("steel", 0.2)),
        themes=(("base_metals", 1.0),),
        mechanism=(
            "Copper is the cleanest market-priced read on global industrial "
            "demand. Rising base metals lift producer realisations and signal "
            "a growth upcycle, while squeezing metal-consuming manufacturers."
        ),
        impact={
            "Metals": 0.80, "Mining": 0.70, "US Metals": 0.75,
            "Infrastructure": 0.25, "Automobile": -0.30,
            "Consumer Durables": -0.35, "Cement": -0.15, "Power": -0.15,
            "US Industrials": 0.20, "MY Power": -0.15,
        },
    ),
    Driver(
        key="dollar",
        label="US dollar strength",
        series=(("dxy", 1.0),),
        themes=(("currency", 0.6),),
        mechanism=(
            "A stronger dollar tightens global financial conditions. It pulls "
            "portfolio flows out of emerging markets, raises the local cost of "
            "dollar debt and imports, and mechanically pressures dollar-priced "
            "commodities. Exporters who earn in dollars are the exception."
        ),
        impact={
            "IT Services": 0.55, "Pharma": 0.40, "Textiles": 0.35,
            "SG Banking": 0.10, "Banking": -0.30, "NBFC": -0.35,
            "Oil Marketing": -0.40, "Metals": -0.35, "Automobile": -0.20,
            "Aviation": -0.45, "Infrastructure": -0.25, "Power": -0.20,
            "US Technology": -0.10, "US Metals": -0.30, "MY Plantation": -0.20,
            "Conglomerate": -0.25, "Retail": -0.15, "Internet": -0.30,
        },
    ),
    Driver(
        key="rupee",
        label="USD/INR (rupee weakness)",
        series=(("usdinr", 1.0),),
        themes=(("currency", 0.5),),
        mechanism=(
            "A weaker rupee inflates the reported revenue of dollar earners and "
            "the input cost of importers. It is also the transmission channel "
            "through which crude and the dollar reach domestic inflation."
        ),
        impact={
            "IT Services": 0.65, "Pharma": 0.45, "Textiles": 0.40,
            "Oil Marketing": -0.50, "Aviation": -0.65, "Automobile": -0.25,
            "Consumer Durables": -0.30, "Banking": -0.20, "NBFC": -0.25,
            "Chemicals": -0.30, "Paints": -0.35, "Retail": -0.15,
        },
    ),
    Driver(
        key="us_rates",
        label="US interest rates / yields",
        series=(("us10y", 0.6), ("us_treasury_long", -0.4)),
        themes=(("rates_us", 1.0),),
        mechanism=(
            "The global discount rate. Rising US yields compress the multiple on "
            "every long-duration asset, strengthen the dollar, and make EM equity "
            "risk premia look thin — the single most reliable cross-asset driver."
        ),
        impact={
            "US Financials": 0.30, "Banking": 0.15, "SG Banking": 0.25,
            "MY Banking": 0.20, "US Technology": -0.55, "IT Services": -0.35,
            "Internet": -0.60, "NBFC": -0.45, "Infrastructure": -0.40,
            "Power": -0.35, "Renewables": -0.50, "Utilities": -0.40,
            "Metals": -0.25, "Automobile": -0.30, "Consumer Durables": -0.30,
            "US Utilities": -0.45, "Conglomerate": -0.35,
        },
    ),
    Driver(
        key="india_rates",
        label="RBI policy rate / Indian yields",
        series=(),
        themes=(("rates_india", 1.0),),
        mechanism=(
            "Higher domestic rates raise the cost of credit-funded consumption "
            "and capex. Banks gain on repricing spreads in the near term; "
            "NBFCs, autos, housing and infrastructure carry the cost."
        ),
        impact={
            "Banking": 0.25, "NBFC": -0.50, "Automobile": -0.40,
            "Consumer Durables": -0.35, "Infrastructure": -0.40,
            "Cement": -0.30, "Retail": -0.30, "Internet": -0.40,
            "Power": -0.25, "FMCG": -0.15, "IT Services": -0.05,
        },
    ),
    Driver(
        key="inflation",
        label="Inflation",
        series=(),
        themes=(("inflation", 1.0),),
        mechanism=(
            "Inflation squeezes real incomes and gross margins, and forces the "
            "policy response that drives the rates channel. Businesses with "
            "pricing power pass it through; volume-led consumer names cannot."
        ),
        impact={
            "FMCG": -0.45, "Consumer Durables": -0.45, "Retail": -0.40,
            "Automobile": -0.35, "Paints": -0.35, "Cement": -0.20,
            "Banking": -0.15, "NBFC": -0.30, "Metals": 0.20,
            "Oil & Gas": 0.25, "Mining": 0.20, "IT Services": -0.10,
            "Pharma": -0.15, "Aviation": -0.30,
        },
    ),
    Driver(
        key="growth",
        label="Global growth momentum",
        series=(("sp500", 0.3), ("copper", 0.3), ("em_broad", 0.2), ("semis", 0.2)),
        themes=(("growth", 1.0),),
        mechanism=(
            "The cyclical tide. Stronger growth lifts volumes, capacity "
            "utilisation and credit demand; defensives lag because their "
            "earnings were never the constraint."
        ),
        impact={
            "Metals": 0.60, "Mining": 0.55, "Infrastructure": 0.50,
            "Banking": 0.45, "NBFC": 0.40, "Automobile": 0.45,
            "IT Services": 0.35, "US Technology": 0.45, "Logistics": 0.50,
            "SG Banking": 0.40, "MY Banking": 0.35, "Cement": 0.40,
            "Retail": 0.35, "Consumer Durables": 0.35, "Aviation": 0.40,
            "US Industrials": 0.50, "FMCG": 0.10, "Pharma": 0.05,
            "Power": 0.20, "Telecom": 0.10, "SG Aviation": 0.45,
        },
    ),
    Driver(
        key="risk_appetite",
        label="Risk appetite (inverse volatility)",
        series=(("vix", -0.5), ("us_hy_credit", 0.3), ("india_vix", -0.2)),
        themes=(),
        mechanism=(
            "When volatility falls and credit spreads tighten, capital moves out "
            "the risk curve — small caps, high-beta cyclicals and EM flows all "
            "benefit before fundamentals change at all."
        ),
        impact={
            "NBFC": 0.50, "Metals": 0.40, "Infrastructure": 0.45,
            "Internet": 0.55, "Automobile": 0.35, "Banking": 0.35,
            "Retail": 0.30, "US Technology": 0.45, "Conglomerate": 0.40,
            "FMCG": -0.10, "Pharma": -0.10, "Power": -0.05, "Mining": 0.30,
        },
    ),
    Driver(
        key="flows",
        label="Foreign institutional flows into India",
        series=(),
        themes=(("flows", 1.0),),
        mechanism=(
            "FII flows are the marginal buyer of Indian large caps. Sustained "
            "outflows compress multiples in exactly the index-heavy names that "
            "foreign funds own, regardless of domestic fundamentals."
        ),
        impact={
            "Banking": 0.55, "IT Services": 0.45, "NBFC": 0.45,
            "Metals": 0.35, "Automobile": 0.35, "Conglomerate": 0.40,
            "Infrastructure": 0.30, "FMCG": 0.20, "Pharma": 0.20,
            "Internet": 0.45, "Retail": 0.25,
        },
    ),
    Driver(
        key="geopolitics",
        label="Geopolitical stress",
        series=(),
        themes=(("geopolitics", 0.7), ("trade_policy", 0.3)),
        mechanism=(
            "Conflict and trade restriction raise the risk premium on energy and "
            "shipping and lower it on nothing. For our four markets the specific "
            "exposure is chokepoints: Hormuz for crude, Malacca for Asian trade."
        ),
        impact={
            "Oil & Gas": 0.45, "US Energy": 0.40, "Mining": 0.20,
            "Aviation": -0.60, "Logistics": -0.45, "SG Aviation": -0.55,
            "IT Services": -0.25, "Banking": -0.30, "NBFC": -0.35,
            "Automobile": -0.30, "Metals": -0.15, "Retail": -0.25,
            "Internet": -0.35, "SG Banking": -0.30, "Textiles": -0.30,
        },
    ),
    Driver(
        key="ai_capex",
        label="AI / semiconductor capex cycle",
        series=(("semis", 0.7), ("us_tech", 0.3)),
        themes=(("tech_ai", 1.0),),
        mechanism=(
            "The dominant capex cycle of this decade. It pulls Indian IT services "
            "demand (migration and data work), Malaysian and Singaporean "
            "semiconductor assembly, and power/cooling infrastructure with it."
        ),
        impact={
            "US Technology": 0.75, "IT Services": 0.45, "Power": 0.35,
            "Renewables": 0.25, "Metals": 0.20, "Infrastructure": 0.25,
            "SG Technology": 0.55, "MY Technology": 0.55,
            "Telecom": 0.15, "Internet": 0.30,
        },
    ),
    Driver(
        key="palm_oil",
        label="Palm oil / agri commodity prices",
        series=(("palm_oil", 0.6), ("agriculture", 0.4)),
        themes=(("palm_oil", 0.6), ("monsoon", 0.4)),
        mechanism=(
            "Malaysia's swing export and India's largest edible-oil import. "
            "Rising CPO lifts plantation earnings and the ringgit's terms of "
            "trade while raising Indian food inflation and FMCG input costs."
        ),
        impact={
            "MY Plantation": 0.80, "SG Agri": 0.60, "FMCG": -0.40,
            "Retail": -0.20, "MY Banking": 0.15, "Chemicals": -0.20,
        },
    ),
]

DRIVERS_BY_KEY: dict[str, Driver] = {d.key: d for d in DRIVERS}

#: Every sector any driver can touch — the impact-vector coordinate space.
ALL_SECTORS: list[str] = sorted(
    {sector for driver in DRIVERS for sector in driver.impact}
)


@dataclass
class DriverState:
    """Where a driver currently stands, and how sure we are."""

    key: str
    label: str
    #: -1 (falling hard) .. +1 (rising hard)
    score: float
    direction: str          # up | down | flat
    confidence: float       # 0..1
    market_score: float     # the price-based half
    news_score: float       # the sentiment-based half
    news_volume: int
    evidence: list[str] = field(default_factory=list)
    mechanism: str = ""

    def as_dict(self) -> dict:
        return {
            "key": self.key, "label": self.label, "score": self.score,
            "direction": self.direction, "confidence": self.confidence,
            "market_score": self.market_score, "news_score": self.news_score,
            "news_volume": self.news_volume, "evidence": self.evidence,
            "mechanism": self.mechanism,
        }


def read_driver_states(
    features: dict[str, SeriesFeatures],
    theme_sentiment: dict[str, dict],
) -> dict[str, DriverState]:
    """Fuse price momentum and news sentiment into one state per driver.

    Price is weighted higher than news when both exist: the tape is a settled
    fact, sentiment is an opinion about the future. When a driver has no price
    series at all (India rates, FII flows) news carries it alone, and the
    confidence reported reflects that.
    """
    states: dict[str, DriverState] = {}

    for driver in DRIVERS:
        evidence: list[str] = []

        # ── price half ────────────────────────────────────────────────
        market_num, market_den = 0.0, 0.0
        for series_key, weight in driver.series:
            feat = features.get(series_key)
            if feat is None:
                continue
            market_num += feat.momentum_score * weight
            market_den += abs(weight)
            evidence.append(
                f"{feat.label}: {feat.change_1m:+.1f}% 1m, {feat.change_5d:+.1f}% 5d, "
                f"{feat.percentile_1y:.0%} of 1y range ({feat.trend})"
            )
        market_score = market_num / market_den if market_den else 0.0

        # ── news half ─────────────────────────────────────────────────
        news_num, news_den, volume = 0.0, 0.0, 0
        for theme, weight in driver.themes:
            stats = theme_sentiment.get(theme)
            if not stats or not stats.get("count"):
                continue
            news_num += stats["weighted_sentiment"] * weight
            news_den += abs(weight)
            volume += stats["count"]
            evidence.append(
                f"news[{theme}]: {stats['weighted_sentiment']:+.2f} sentiment "
                f"across {stats['count']} articles"
            )
        news_score = news_num / news_den if news_den else 0.0

        has_market, has_news = market_den > 0, news_den > 0
        if has_market and has_news:
            score = 0.65 * market_score + 0.35 * news_score
            confidence = 0.55 + min(volume, 40) / 40 * 0.35
        elif has_market:
            score = market_score
            confidence = 0.6
        elif has_news:
            score = news_score
            confidence = 0.25 + min(volume, 40) / 40 * 0.35
        else:
            score, confidence = 0.0, 0.0
            evidence.append("no data — driver treated as neutral")

        direction = "up" if score > 0.12 else "down" if score < -0.12 else "flat"

        states[driver.key] = DriverState(
            key=driver.key, label=driver.label,
            score=round(float(score), 4), direction=direction,
            confidence=round(float(confidence), 4),
            market_score=round(float(market_score), 4),
            news_score=round(float(news_score), 4),
            news_volume=volume, evidence=evidence[:6],
            mechanism=driver.mechanism,
        )

    return states


def sector_impact(states: dict[str, DriverState]) -> dict[str, dict]:
    """Project current driver states onto every sector.

    Each sector's score is the confidence-weighted sum of the drivers that touch
    it, kept alongside the individual contributions so any number can be
    explained back to the drivers that produced it.
    """
    out: dict[str, dict] = {}
    for sector in ALL_SECTORS:
        total, contributions = 0.0, []
        for driver in DRIVERS:
            coefficient = driver.impact.get(sector)
            if coefficient is None:
                continue
            state = states.get(driver.key)
            if state is None or state.direction == "flat":
                continue
            contribution = coefficient * state.score * state.confidence
            if abs(contribution) < 0.01:
                continue
            total += contribution
            contributions.append(
                {
                    "driver": driver.key,
                    "driver_label": driver.label,
                    "driver_direction": state.direction,
                    "coefficient": coefficient,
                    "contribution": round(contribution, 4),
                }
            )
        contributions.sort(key=lambda c: -abs(c["contribution"]))
        out[sector] = {
            "sector": sector,
            "score": round(total, 4),
            "stance": "tailwind" if total > 0.12 else "headwind" if total < -0.12
            else "neutral",
            "drivers": contributions[:6],
        }
    return out
