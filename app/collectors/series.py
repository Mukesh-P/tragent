"""The tracked market universe, and the provider chain that fills it.

Everything Tragent reasons about numerically lives here: energy, precious and
industrial metals, currencies, rates, volatility, and the four equity markets we
cover (India, US, Singapore, Malaysia).

Each series names up to three ways to source it, tried in order:

    yahoo   native symbol (futures, indices, FX) — best fidelity
    nasdaq  US-listed proxy (ETF/stock)          — most reliable access
    fx      ECB currency pair                    — FX only

So `gold` prefers COMEX futures (GC=F) and falls back to GLD, the gold ETF —
different absolute level, same signal. `provider` on each stored Quote records
which one answered, so analysis can tell a futures print from a proxy.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Quote
from .base import CollectorResult
from .providers import ProviderError, fetch_fx, fetch_nasdaq, fetch_yahoo


@dataclass(frozen=True)
class Series:
    key: str
    label: str
    group: str
    region: str = "global"
    #: Sign convention for "risk-on for Indian/Asian equities". +1 = rising is
    #: supportive, -1 = rising is a headwind, 0 = context only.
    risk_sign: int = 0
    yahoo: str | None = None
    nasdaq: tuple[str, str] | None = None  # (symbol, assetclass)
    fx: tuple[str, str] | None = None      # (base, quote)
    note: str = ""


SERIES: list[Series] = [
    # ── Energy ────────────────────────────────────────────────────────
    Series("wti", "WTI Crude", "energy", "global", -1,
           yahoo="CL=F", nasdaq=("USO", "etf"), note="India imports ~85% of its crude"),
    Series("brent", "Brent Crude", "energy", "global", -1,
           yahoo="BZ=F", nasdaq=("BNO", "etf"), note="The benchmark India actually pays"),
    Series("natgas", "Natural Gas", "energy", "global", -1,
           yahoo="NG=F", nasdaq=("UNG", "etf")),
    Series("gasoline", "RBOB Gasoline", "energy", "global", -1,
           yahoo="RB=F", nasdaq=("UGA", "etf")),
    Series("energy_sector_us", "US Energy Sector", "energy", "us", 0,
           yahoo="XLE", nasdaq=("XLE", "etf")),
    Series("oil_services", "Oil Services", "energy", "us", 0, nasdaq=("OIH", "etf")),

    # ── Precious metals ───────────────────────────────────────────────
    Series("gold", "Gold", "metals", "global", 0,
           yahoo="GC=F", nasdaq=("GLD", "etf"),
           note="Safe haven + India's second-largest import after crude"),
    Series("silver", "Silver", "metals", "global", 0,
           yahoo="SI=F", nasdaq=("SLV", "etf"),
           note="Half precious, half industrial — tracks gold and PMI both"),
    Series("platinum", "Platinum", "metals", "global", 0,
           yahoo="PL=F", nasdaq=("PPLT", "etf")),
    Series("palladium", "Palladium", "metals", "global", 0,
           yahoo="PA=F", nasdaq=("PALL", "etf")),
    Series("gold_miners", "Gold Miners", "metals", "us", 0,
           yahoo="GDX", nasdaq=("GDX", "etf"), note="Levered read on the gold trend"),
    Series("silver_miners", "Silver Miners", "metals", "us", 0, nasdaq=("SIL", "etf")),

    # ── Industrial metals & softs ─────────────────────────────────────
    Series("copper", "Copper", "metals", "global", 1,
           yahoo="HG=F", nasdaq=("CPER", "etf"), note="The classic global growth proxy"),
    Series("base_metals", "Base Metals Basket", "metals", "global", 1,
           nasdaq=("DBB", "etf")),
    Series("steel", "Steel Producers", "metals", "us", 1, nasdaq=("SLX", "etf")),
    Series("palm_oil", "Crude Palm Oil", "softs", "malaysia", 0,
           yahoo="FCPO=F", note="Malaysia's key export commodity"),
    Series("agriculture", "Agriculture Basket", "softs", "global", 0, nasdaq=("DBA", "etf")),

    # ── Currencies ────────────────────────────────────────────────────
    Series("dxy", "US Dollar Index", "fx", "us", -1,
           yahoo="DX-Y.NYB", nasdaq=("UUP", "etf"),
           note="A strong dollar pressures every emerging market we track"),
    Series("usdinr", "USD/INR", "fx", "india", -1,
           yahoo="USDINR=X", fx=("USD", "INR")),
    Series("usdsgd", "USD/SGD", "fx", "singapore", -1,
           yahoo="SGD=X", fx=("USD", "SGD")),
    Series("usdmyr", "USD/MYR", "fx", "malaysia", -1,
           yahoo="MYR=X", fx=("USD", "MYR")),
    Series("usdjpy", "USD/JPY", "fx", "global", 0, yahoo="JPY=X", fx=("USD", "JPY")),
    Series("usdcny", "USD/CNY", "fx", "global", -1, yahoo="CNY=X", fx=("USD", "CNY")),
    Series("eurusd", "EUR/USD", "fx", "global", 0, yahoo="EURUSD=X", fx=("EUR", "USD")),

    # ── Rates & volatility ────────────────────────────────────────────
    Series("us10y", "US 10Y Yield", "rates", "us", -1, yahoo="^TNX"),
    Series("us_treasury_long", "US 20Y+ Treasuries", "rates", "us", 0,
           yahoo="TLT", nasdaq=("TLT", "etf"), note="Inverse read on long-end yields"),
    Series("us_hy_credit", "US High Yield Credit", "rates", "us", 1,
           nasdaq=("HYG", "etf"), note="Credit stress shows up here first"),
    Series("vix", "CBOE VIX", "vol", "us", -1, yahoo="^VIX", nasdaq=("VIXY", "etf")),
    Series("india_vix", "India VIX", "vol", "india", -1, yahoo="^INDIAVIX",
           note="No US-listed proxy — needs Yahoo reachability"),

    # ── India equities ────────────────────────────────────────────────
    Series("nifty", "Nifty 50", "equity", "india", 1,
           yahoo="^NSEI", nasdaq=("INDA", "etf")),
    Series("sensex", "BSE Sensex", "equity", "india", 1, yahoo="^BSESN"),
    Series("bank_nifty", "Nifty Bank", "equity", "india", 1, yahoo="^NSEBANK"),
    Series("india_smallcap", "India Small Cap", "equity", "india", 1,
           nasdaq=("SMIN", "etf")),
    Series("india_earnings", "India Earnings Weighted", "equity", "india", 1,
           nasdaq=("EPI", "etf")),

    # ── US equities (index + sector detail) ───────────────────────────
    Series("sp500", "S&P 500", "equity", "us", 1, yahoo="^GSPC", nasdaq=("SPY", "etf")),
    Series("nasdaq_comp", "Nasdaq Composite", "equity", "us", 1,
           yahoo="^IXIC", nasdaq=("COMP", "index")),
    Series("nasdaq100", "Nasdaq 100", "equity", "us", 1,
           yahoo="^NDX", nasdaq=("QQQ", "etf")),
    Series("dow", "Dow Jones Industrial", "equity", "us", 1,
           yahoo="^DJI", nasdaq=("DIA", "etf")),
    Series("russell2000", "Russell 2000", "equity", "us", 1,
           yahoo="^RUT", nasdaq=("IWM", "etf")),
    Series("us_tech", "US Technology", "equity", "us", 1,
           yahoo="XLK", nasdaq=("XLK", "etf")),
    Series("us_financials", "US Financials", "equity", "us", 1,
           yahoo="XLF", nasdaq=("XLF", "etf")),
    Series("us_materials", "US Materials", "equity", "us", 1,
           yahoo="XLB", nasdaq=("XLB", "etf")),
    Series("us_industrials", "US Industrials", "equity", "us", 1, nasdaq=("XLI", "etf")),
    Series("us_staples", "US Consumer Staples", "equity", "us", 0, nasdaq=("XLP", "etf")),
    Series("us_discretionary", "US Consumer Discretionary", "equity", "us", 1,
           nasdaq=("XLY", "etf")),
    Series("us_healthcare", "US Healthcare", "equity", "us", 0, nasdaq=("XLV", "etf")),
    Series("us_utilities", "US Utilities", "equity", "us", 0, nasdaq=("XLU", "etf")),
    Series("semis", "Semiconductors", "equity", "us", 1,
           yahoo="SOXX", nasdaq=("SOXX", "etf"), note="The AI-capex bellwether"),

    # ── Singapore & Malaysia ──────────────────────────────────────────
    Series("sti", "Straits Times Index", "equity", "singapore", 1,
           yahoo="^STI", nasdaq=("EWS", "etf")),
    Series("klci", "FTSE Bursa Malaysia KLCI", "equity", "malaysia", 1,
           yahoo="^KLSE", nasdaq=("EWM", "etf")),

    # ── Other Asia (spillover context) ────────────────────────────────
    Series("nikkei", "Nikkei 225", "equity", "global", 1,
           yahoo="^N225", nasdaq=("EWJ", "etf")),
    Series("hangseng", "Hang Seng", "equity", "global", 1,
           yahoo="^HSI", nasdaq=("EWH", "etf")),
    Series("china_a", "China Large Cap", "equity", "global", 1,
           yahoo="000001.SS", nasdaq=("FXI", "etf")),
    Series("kospi", "KOSPI", "equity", "global", 1, yahoo="^KS11", nasdaq=("EWY", "etf")),
    Series("em_broad", "Emerging Markets", "equity", "global", 1, nasdaq=("EEM", "etf")),
]

SERIES_BY_KEY: dict[str, Series] = {s.key: s for s in SERIES}


def fetch_one(spec: Series, days: int) -> tuple[list[dict], str]:
    """Walk this series' provider chain. Returns (bars, provider_name)."""
    attempts: list[str] = []

    if spec.yahoo:
        try:
            return fetch_yahoo(spec.yahoo, days), "yahoo"
        except ProviderError as exc:
            attempts.append(str(exc))

    if spec.nasdaq:
        try:
            return fetch_nasdaq(spec.nasdaq[0], spec.nasdaq[1], days), "nasdaq"
        except ProviderError as exc:
            attempts.append(str(exc))

    if spec.fx:
        try:
            return fetch_fx(spec.fx[0], spec.fx[1], days), "ecb"
        except ProviderError as exc:
            attempts.append(str(exc))

    raise ProviderError(f"{spec.key}: all providers failed ({'; '.join(attempts)})")


#: Series are fetched concurrently for the same reason feeds are — 55 sequential
#: provider round trips take ~100s, which makes an hourly refresh feel heavy.
_FETCH_WORKERS = 8


def collect_series(db: Session, keys: list[str] | None = None) -> CollectorResult:
    """Refresh every tracked series through its provider chain.

    Fetches concurrently, then writes on this thread — the ORM session and
    SQLite stay single-threaded.
    """
    settings = get_settings()
    result = CollectorResult(name="series")
    targets = [SERIES_BY_KEY[k] for k in keys if k in SERIES_BY_KEY] if keys else SERIES
    providers_used: dict[str, str] = {}
    degraded: dict[str, str] = {}

    def _fetch(spec: Series):
        """Worker-thread network phase. Returns (spec, bars, provider, error)."""
        try:
            bars, provider = fetch_one(spec, settings.series_lookback_days)
            return spec, bars, provider, None
        except ProviderError as exc:
            return spec, [], "", exc

    workers = min(_FETCH_WORKERS, max(len(targets), 1))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        fetched = list(pool.map(_fetch, targets))

    for spec, bars, provider, error in fetched:
        if error is not None:
            # A series with no keyless fallback (Yahoo-native indices like India
            # VIX) is *degraded*, not broken — the pipeline runs fine without it,
            # so don't report it as a failure the user needs to act on.
            if not spec.nasdaq and not spec.fx:
                degraded[spec.key] = "no keyless fallback; Yahoo unreachable"
            else:
                result.error(spec.key, error)
            continue

        providers_used[spec.key] = provider
        result.fetched += len(bars)
        have = set(db.scalars(select(Quote.date).where(Quote.series == spec.key)).all())

        symbol = (
            spec.yahoo if provider == "yahoo"
            else spec.nasdaq[0] if provider == "nasdaq" and spec.nasdaq
            else f"{spec.fx[0]}{spec.fx[1]}" if spec.fx
            else spec.key
        )
        new = 0
        for bar in bars:
            if bar["date"] in have:
                result.skipped += 1
                continue
            db.add(
                Quote(
                    series=spec.key, symbol=symbol or spec.key, provider=provider,
                    date=bar["date"], open=bar["open"], high=bar["high"],
                    low=bar["low"], close=bar["close"], volume=bar["volume"],
                )
            )
            have.add(bar["date"])
            new += 1
        result.stored += new
        db.flush()

    result.details["providers"] = providers_used
    result.details["series_tried"] = len(targets)
    result.details["series_ok"] = len(providers_used)
    result.details["series_failed"] = len(result.errors)
    result.details["degraded"] = degraded
    return result
