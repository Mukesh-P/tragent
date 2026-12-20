"""Algotra integration — DEFINED BUT DEACTIVATED.

You asked for Tragent to be built standalone for now, with the Algotra hookup
kept for later. This module exists so that hookup is a configuration change
rather than a redesign: it fixes the contract now, while the shapes are fresh.

Nothing here performs I/O against Algotra unless `ALGOTRA_ENABLED=true`, and
every entry point refuses while the flag is false. The flag defaults to false
and nothing else in Tragent sets it.

Planned direction of data flow, when you switch it on:

    Tragent  ──(sector stance, driver states, event risk)──▶  Algotra scoring
    Algotra  ──(cached universe, screened names, positions)──▶  Tragent context

The natural seam on Algotra's side is `backend/app/services/scoring.py`, which
already produces a cross-sectional composite score per stock. Tragent's sector
stance would enter as an additional factor there, with its own weight, so the
existing technical score stays independently auditable.
"""

from __future__ import annotations

from ..config import get_settings


class IntegrationDisabled(RuntimeError):
    """Raised whenever Algotra integration is attempted while switched off."""


def _guard() -> None:
    settings = get_settings()
    if not settings.algotra_enabled:
        raise IntegrationDisabled(
            "Algotra integration is off by design (ALGOTRA_ENABLED=false). "
            "Tragent is standalone until you deliberately enable it."
        )


def symbol_sector_map() -> dict[str, str]:
    """Algotra ticker -> Tragent sector, for the names Tragent can classify.

    Only NSE/BSE symbols, since that is Algotra's universe. A symbol absent from
    this map simply receives no tilt, which is the correct default: Tragent has
    no view on it.
    """
    from ..nlp.entities import INDIA_TICKERS

    return {symbol: sector for symbol, (_name, sector, _aliases)
            in INDIA_TICKERS.items()}


#: Screener.in industry / sector text -> Tragent sector, as ordered keyword
#: rules (first match wins; Algotra tries the stock's *industry* first, then its
#: broader *sector*). This is how Tragent's view reaches the whole Algotra
#: universe — new listings included — instead of only the hand-curated tickers
#: in INDIA_TICKERS, which still take precedence. Coarser than the curated map,
#: so Algotra tags these tilts `sector_source="industry"` for auditing.
#: Order matters: specific phrases sit above the generic words they contain
#: ("refineries" before "oil", "non banking" before "bank").
INDUSTRY_RULES: list[tuple[str, str]] = [
    ("non banking", "NBFC"),
    ("nbfc", "NBFC"),
    ("housing finance", "NBFC"),
    ("microfinance", "NBFC"),
    ("bank", "Banking"),
    ("refiner", "Oil Marketing"),
    ("oil marketing", "Oil Marketing"),
    ("gas transmission", "Gas Utilities"),
    ("lpg/cng/png", "Gas Utilities"),
    ("city gas", "Gas Utilities"),
    ("oil exploration", "Oil & Gas"),
    ("crude oil", "Oil & Gas"),
    ("oil, gas", "Oil & Gas"),
    ("software", "IT Services"),
    ("it enabled", "IT Services"),
    ("information technology", "IT Services"),
    ("computers", "IT Services"),
    ("e-retail", "Internet"),
    ("internet", "Internet"),
    ("cement", "Cement"),
    ("paint", "Paints"),
    ("tyre", "Tyres"),
    ("pharma", "Pharma"),
    ("healthcare", "Pharma"),
    ("fertili", "Chemicals"),
    ("pesticide", "Chemicals"),
    ("agrochemical", "Chemicals"),
    ("chemical", "Chemicals"),
    ("passenger car", "Automobile"),
    ("wheeler", "Automobile"),
    ("auto component", "Automobile"),
    ("automobile", "Automobile"),
    ("coal", "Mining"),
    ("mining", "Metals"),          # Screener's "Metals & Mining" sector is metals-led
    ("minerals", "Mining"),
    ("steel", "Metals"),
    ("iron", "Metals"),
    ("alumin", "Metals"),
    ("copper", "Metals"),
    ("zinc", "Metals"),
    ("metal", "Metals"),
    ("renewable", "Renewables"),
    ("solar", "Renewables"),
    ("wind", "Renewables"),
    ("power", "Power"),
    ("telecom", "Telecom"),
    ("textile", "Textiles"),
    ("garment", "Textiles"),
    ("apparel", "Textiles"),
    ("cotton", "Textiles"),
    ("airline", "Aviation"),
    ("airport", "Aviation"),
    ("aviation", "Aviation"),
    ("shipping", "Logistics"),
    ("logistic", "Logistics"),
    ("port", "Logistics"),
    ("transport", "Logistics"),
    ("consumer durable", "Consumer Durables"),
    ("electronics", "Consumer Durables"),
    ("household appliance", "Consumer Durables"),
    ("fast moving consumer", "FMCG"),
    ("personal care", "FMCG"),
    ("packaged food", "FMCG"),
    ("retail", "Retail"),
    ("civil construction", "Infrastructure"),
    ("construction", "Infrastructure"),
    ("infrastructure", "Infrastructure"),
    ("water", "Utilities"),
    ("utilities", "Utilities"),
]


def sector_overlay(view) -> dict:
    """The payload Algotra would consume: sector -> stance, score, conviction.

    Scores are already on Algotra's 100-centred scale (100 = average, 15 points
    per standard deviation) and carry Algotra's own `verdict` and `rating`
    vocabulary, so the overlay can be blended into `scoring.py` as an extra
    factor without any unit conversion on that side.

    Pure function over a MarketView — safe to call and inspect while the
    integration is disabled, because it touches nothing outside this process.
    Use it to see exactly what Tragent would hand over.
    """
    from ..analysis import scoring

    return {
        "generated_at": view.generated_at,
        "schema": "tragent.sector_overlay.v2",
        "scale": {
            "convention": "Algotra momentum scale — 100 centre, 15 per std",
            "good_score": scoring.GOOD_SCORE,
            "exit_score": scoring.EXIT_SCORE,
            "ratings": scoring.RATING_ORDER,
        },
        "sectors": {
            rec["sector"]: {
                "algotra_score": rec.get("algotra_score"),
                "verdict": rec.get("verdict"),
                "rating": rec.get("rating"),
                "stance": rec["stance"],
                "raw_score": rec["score"],
                "conviction": rec["conviction"],
                "prob_positive": rec["prob_positive"],
                "downside_p05": rec["downside_p05"],
                "rationale": rec["rationale"],
                "flags": [f["rule"] for f in rec.get("flags", [])],
                "downgraded_by": rec.get("downgraded_by", []),
            }
            for rec in view.recommendations
        },
        "drivers": {
            key: {"direction": d["direction"], "score": d["score"],
                  "confidence": d["confidence"]}
            for key, d in view.drivers.items()
        },
        "data_freshness": view.freshness,
        # Algotra has no sector field on its instruments, so the mapping has to
        # travel with the overlay. Tragent owns it — Algotra should never have
        # to keep a second copy in sync.
        "symbol_sectors": symbol_sector_map(),
        # Fallback for every other stock: Algotra matches its Screener industry
        # (then sector) against these rules. Additive field — older consumers
        # ignore it.
        "industry_rules": [list(r) for r in INDUSTRY_RULES],
        "disclaimer": (
            "Research signal only. Not position sizing, not an order, and not "
            "validated against Algotra's backtest cost model. " + scoring.CAVEAT
        ),
    }


def push_overlay(view) -> dict:
    """Would POST the overlay to Algotra. Refuses while integration is off."""
    _guard()
    raise NotImplementedError(
        "Phase 2. When you enable this, decide first whether Algotra should "
        "pull from Tragent's /api/analysis/overlay endpoint or Tragent should "
        "push — pull is safer, since it keeps Algotra in control of when its "
        "scoring inputs change."
    )


def fetch_universe() -> list[dict]:
    """Would read Algotra's cached instrument universe. Refuses while off."""
    _guard()
    raise NotImplementedError("Phase 2.")
