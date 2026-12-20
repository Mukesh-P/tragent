"""Macro observations that aren't prices: inflation, rates, inventories, rigs.

Every source here is optional — FRED and EIA want a free API key. Without keys
the collector reports `skipped` and the rest of the pipeline runs unchanged; it
just has fewer macro anchors to reason against.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import MacroPoint
from .base import CollectorResult, fetch, http_client

_FRED = "https://api.stlouisfed.org/fred/series/observations"
_EIA = "https://api.eia.gov/v2/petroleum/stoc/wstk/data/"

# FRED series we care about -> (canonical key, unit)
FRED_SERIES: dict[str, tuple[str, str]] = {
    "CPIAUCSL": ("us_cpi_index", "index"),
    "FEDFUNDS": ("us_fed_funds", "percent"),
    "DGS10": ("us_10y_yield", "percent"),
    "DGS2": ("us_2y_yield", "percent"),
    "UNRATE": ("us_unemployment", "percent"),
    "T10Y2Y": ("us_10y_2y_spread", "percent"),
    "DTWEXBGS": ("us_dollar_broad", "index"),
    "PAYEMS": ("us_nonfarm_payrolls", "thousands"),
    "INDPRO": ("us_industrial_production", "index"),
    "DCOILWTICO": ("wti_spot", "usd_bbl"),
    "GOLDAMGBD228NLBM": ("gold_lbma", "usd_oz"),
    "SLVPRUSD": ("silver_lbma", "usd_oz"),
    "EXINUS": ("inr_usd_official", "inr"),
    "EXSIUS": ("sgd_usd_official", "sgd"),
    "EXMAUS": ("myr_usd_official", "myr"),
}


def _store(db: Session, series: str, date: str, value: float, unit: str, src: str) -> bool:
    exists = db.scalar(
        select(MacroPoint.id).where(MacroPoint.series == series, MacroPoint.date == date)
    )
    if exists:
        return False
    db.add(MacroPoint(series=series, date=date, value=value, unit=unit, source_name=src))
    return True


def collect_fred(db: Session, limit_per_series: int = 60) -> CollectorResult:
    """US macro from FRED. No key -> clean skip, no error."""
    settings = get_settings()
    result = CollectorResult(name="fred")
    if not settings.fred_api_key:
        result.details["status"] = "skipped: FRED_API_KEY not set"
        return result

    with http_client(headers={"Accept": "application/json"}) as client:
        for fred_id, (key, unit) in FRED_SERIES.items():
            params = {
                "series_id": fred_id,
                "api_key": settings.fred_api_key,
                "file_type": "json",
                "sort_order": "desc",
                "limit": limit_per_series,
            }
            try:
                payload = fetch(client, _FRED, params=params).json()
            except Exception as exc:  # noqa: BLE001
                result.error(fred_id, exc)
                continue

            for obs in payload.get("observations", []):
                raw = obs.get("value")
                if raw in (None, "", "."):
                    result.skipped += 1
                    continue
                result.fetched += 1
                if _store(db, key, obs["date"], float(raw), unit, "FRED"):
                    result.stored += 1
                else:
                    result.skipped += 1
            db.flush()

    result.details["series_tried"] = len(FRED_SERIES)
    return result


def collect_eia(db: Session) -> CollectorResult:
    """US weekly crude stocks — the single biggest scheduled mover of WTI."""
    settings = get_settings()
    result = CollectorResult(name="eia")
    if not settings.eia_api_key:
        result.details["status"] = "skipped: EIA_API_KEY not set"
        return result

    params = {
        "api_key": settings.eia_api_key,
        "frequency": "weekly",
        "data[0]": "value",
        "facets[product][]": "EPC0",          # crude oil
        "facets[duoarea][]": "NUS",           # US total
        "sort[0][column]": "period",
        "sort[0][direction]": "desc",
        "length": 52,
    }
    try:
        with http_client(headers={"Accept": "application/json"}) as client:
            payload = fetch(client, _EIA, params=params).json()
    except Exception as exc:  # noqa: BLE001
        result.error("eia", exc)
        return result

    for row in (payload.get("response") or {}).get("data", []):
        value, period = row.get("value"), row.get("period")
        if value is None or not period:
            result.skipped += 1
            continue
        result.fetched += 1
        if _store(db, "us_crude_stocks", period, float(value), "kbbl", "EIA"):
            result.stored += 1
        else:
            result.skipped += 1
    db.flush()
    return result


def collect_macro(db: Session) -> CollectorResult:
    """Roll FRED + EIA into one result so the pipeline has a single macro step."""
    combined = CollectorResult(name="macro")
    for part in (collect_fred(db), collect_eia(db)):
        combined.fetched += part.fetched
        combined.stored += part.stored
        combined.skipped += part.skipped
        combined.errors.extend(part.errors)
        combined.details[part.name] = part.details
    return combined
