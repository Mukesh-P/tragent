"""Map free text onto the things Tragent can act on: tickers, sectors, actors.

Deliberately curated rather than model-driven — a fixed map is auditable, has no
inference cost, and never hallucinates a ticker. The agent layer adds nuance on
top; this layer guarantees a floor.
"""

from __future__ import annotations

import re

# ── Sectors, and the Indian names that sit in them ────────────────────
# ticker -> (display name, sector, aliases matched in text)
INDIA_TICKERS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "RELIANCE": ("Reliance Industries", "Oil & Gas", ("reliance", "ril", "jio")),
    "ONGC": ("ONGC", "Oil & Gas", ("ongc", "oil and natural gas corp")),
    "IOC": ("Indian Oil", "Oil Marketing", ("indian oil", "ioc ", "indianoil")),
    "BPCL": ("BPCL", "Oil Marketing", ("bpcl", "bharat petroleum")),
    "HPCL": ("HPCL", "Oil Marketing", ("hpcl", "hindustan petroleum")),
    "GAIL": ("GAIL", "Gas Utilities", ("gail",)),
    "OIL": ("Oil India", "Oil & Gas", ("oil india",)),
    "HDFCBANK": ("HDFC Bank", "Banking", ("hdfc bank", "hdfcbank")),
    "ICICIBANK": ("ICICI Bank", "Banking", ("icici bank", "icicibank")),
    "SBIN": ("State Bank of India", "Banking", ("state bank of india", "sbi ")),
    "AXISBANK": ("Axis Bank", "Banking", ("axis bank",)),
    "KOTAKBANK": ("Kotak Mahindra Bank", "Banking", ("kotak mahindra", "kotak bank")),
    "BAJFINANCE": ("Bajaj Finance", "NBFC", ("bajaj finance",)),
    "TCS": ("TCS", "IT Services", ("tcs", "tata consultancy")),
    "INFY": ("Infosys", "IT Services", ("infosys", "infy")),
    "WIPRO": ("Wipro", "IT Services", ("wipro",)),
    "HCLTECH": ("HCL Technologies", "IT Services", ("hcl tech", "hcltech")),
    "TECHM": ("Tech Mahindra", "IT Services", ("tech mahindra",)),
    "TATAMOTORS": ("Tata Motors", "Automobile", ("tata motors", "jaguar land rover", "jlr")),
    "MARUTI": ("Maruti Suzuki", "Automobile", ("maruti", "maruti suzuki")),
    "M&M": ("Mahindra & Mahindra", "Automobile", ("mahindra & mahindra", "m&m")),
    "BAJAJ-AUTO": ("Bajaj Auto", "Automobile", ("bajaj auto",)),
    "HEROMOTOCO": ("Hero MotoCorp", "Automobile", ("hero motocorp", "hero moto")),
    "EICHERMOT": ("Eicher Motors", "Automobile", ("eicher", "royal enfield")),
    "TATASTEEL": ("Tata Steel", "Metals", ("tata steel",)),
    "JSWSTEEL": ("JSW Steel", "Metals", ("jsw steel",)),
    "HINDALCO": ("Hindalco", "Metals", ("hindalco", "novelis")),
    "VEDL": ("Vedanta", "Metals", ("vedanta",)),
    "COALINDIA": ("Coal India", "Mining", ("coal india",)),
    "NMDC": ("NMDC", "Mining", ("nmdc",)),
    "HINDUNILVR": ("Hindustan Unilever", "FMCG", ("hindustan unilever", "hul ")),
    "ITC": ("ITC", "FMCG", ("itc ",)),
    "NESTLEIND": ("Nestle India", "FMCG", ("nestle india",)),
    "BRITANNIA": ("Britannia", "FMCG", ("britannia",)),
    "DABUR": ("Dabur", "FMCG", ("dabur",)),
    "ASIANPAINT": ("Asian Paints", "Paints", ("asian paints",)),
    "BERGEPAINT": ("Berger Paints", "Paints", ("berger paints",)),
    "SUNPHARMA": ("Sun Pharma", "Pharma", ("sun pharma",)),
    "DRREDDY": ("Dr Reddy's", "Pharma", ("dr reddy", "dr. reddy")),
    "CIPLA": ("Cipla", "Pharma", ("cipla",)),
    "DIVISLAB": ("Divi's Labs", "Pharma", ("divi's", "divis lab")),
    "ULTRACEMCO": ("UltraTech Cement", "Cement", ("ultratech",)),
    "SHREECEM": ("Shree Cement", "Cement", ("shree cement",)),
    "AMBUJACEM": ("Ambuja Cements", "Cement", ("ambuja",)),
    "GRASIM": ("Grasim", "Cement", ("grasim",)),
    "LT": ("Larsen & Toubro", "Infrastructure", ("larsen & toubro", "l&t")),
    "NTPC": ("NTPC", "Power", ("ntpc",)),
    "POWERGRID": ("Power Grid", "Power", ("power grid", "powergrid")),
    "TATAPOWER": ("Tata Power", "Power", ("tata power",)),
    "ADANIENT": ("Adani Enterprises", "Conglomerate", ("adani enterprises",)),
    "ADANIPORTS": ("Adani Ports", "Logistics", ("adani ports",)),
    "ADANIGREEN": ("Adani Green", "Renewables", ("adani green",)),
    "INDIGO": ("InterGlobe Aviation", "Aviation", ("indigo", "interglobe")),
    "BHARTIARTL": ("Bharti Airtel", "Telecom", ("bharti airtel", "airtel")),
    "DMART": ("Avenue Supermarts", "Retail", ("dmart", "avenue supermarts")),
    "TITAN": ("Titan", "Consumer Durables", ("titan company", "tanishq")),
    "ZOMATO": ("Zomato", "Internet", ("zomato", "eternal ltd")),
}

US_TICKERS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "XOM": ("Exxon Mobil", "US Energy", ("exxon", "exxonmobil")),
    "CVX": ("Chevron", "US Energy", ("chevron",)),
    "COP": ("ConocoPhillips", "US Energy", ("conocophillips",)),
    "SLB": ("SLB", "US Energy", ("schlumberger", "slb ")),
    "NVDA": ("NVIDIA", "US Technology", ("nvidia",)),
    "MSFT": ("Microsoft", "US Technology", ("microsoft",)),
    "AAPL": ("Apple", "US Technology", ("apple inc", "iphone")),
    "GOOGL": ("Alphabet", "US Technology", ("alphabet", "google")),
    "AMZN": ("Amazon", "US Technology", ("amazon",)),
    "META": ("Meta Platforms", "US Technology", ("meta platforms", "facebook")),
    "TSLA": ("Tesla", "US Automobile", ("tesla",)),
    "JPM": ("JPMorgan Chase", "US Financials", ("jpmorgan", "jp morgan")),
    "GS": ("Goldman Sachs", "US Financials", ("goldman sachs",)),
    "NEM": ("Newmont", "US Metals", ("newmont",)),
    "FCX": ("Freeport-McMoRan", "US Metals", ("freeport",)),
    "AMD": ("AMD", "US Technology", ("amd ", "advanced micro")),
    "INTC": ("Intel", "US Technology", ("intel",)),
    "BA": ("Boeing", "US Industrials", ("boeing",)),
    "CAT": ("Caterpillar", "US Industrials", ("caterpillar",)),
}

ASEAN_TICKERS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "D05.SI": ("DBS Group", "SG Banking", ("dbs group", "dbs bank")),
    "O39.SI": ("OCBC", "SG Banking", ("ocbc",)),
    "U11.SI": ("UOB", "SG Banking", ("united overseas bank", "uob ")),
    "Z74.SI": ("Singtel", "SG Telecom", ("singtel",)),
    "C6L.SI": ("Singapore Airlines", "SG Aviation", ("singapore airlines", "sia ")),
    "F34.SI": ("Wilmar International", "SG Agri", ("wilmar",)),
    "1155.KL": ("Maybank", "MY Banking", ("maybank",)),
    "1023.KL": ("CIMB Group", "MY Banking", ("cimb",)),
    "5347.KL": ("Tenaga Nasional", "MY Power", ("tenaga",)),
    "6033.KL": ("Petronas Gas", "MY Energy", ("petronas gas",)),
    "PETRONAS": ("Petronas", "MY Energy", ("petronas",)),
    "4197.KL": ("Sime Darby", "MY Plantation", ("sime darby",)),
    "2445.KL": ("Kuala Lumpur Kepong", "MY Plantation", ("kuala lumpur kepong", "klk ")),
}

ALL_TICKERS = {**INDIA_TICKERS, **US_TICKERS, **ASEAN_TICKERS}

# ── Institutions and actors worth tracking by name ────────────────────
ACTORS: dict[str, tuple[str, ...]] = {
    "RBI": ("reserve bank of india", "rbi"),
    "US Federal Reserve": ("federal reserve", "fomc", "the fed"),
    "MAS": ("monetary authority of singapore", "mas "),
    "Bank Negara Malaysia": ("bank negara", "bnm"),
    "OPEC": ("opec", "opec+"),
    "IEA": ("international energy agency", "iea"),
    "EIA": ("energy information administration",),
    "SEBI": ("sebi", "securities and exchange board"),
    "IMF": ("international monetary fund", "imf"),
    "World Bank": ("world bank",),
    "MPOB": ("malaysian palm oil board", "mpob"),
    "PBoC": ("people's bank of china", "pboc"),
    "ECB": ("european central bank", "ecb"),
    "Bank of Japan": ("bank of japan", "boj"),
}

# Region hints from country/market words, used when the feed's own region is
# "global" but the story is really about one market.
REGION_HINTS: dict[str, tuple[str, ...]] = {
    "india": ("india", "indian", "nifty", "sensex", "nse", "bse", "rupee", "mumbai", "rbi"),
    "us": ("united states", "u.s.", "us ", "american", "wall street", "nasdaq",
           "s&p 500", "dow jones", "federal reserve", "washington"),
    "singapore": ("singapore", "straits times", "sti ", "sgx", "mas ", "sgd"),
    "malaysia": ("malaysia", "malaysian", "bursa", "klci", "ringgit",
                 "kuala lumpur", "petronas"),
}

_WORD_BOUNDARY = re.compile(r"[a-z0-9&']+")


def _normalise(text: str) -> str:
    return f" {text.lower()} "


def extract_tickers(text: str) -> tuple[list[str], list[str]]:
    """Return (tickers, sectors) mentioned. Alias matching is substring-on-padded."""
    haystack = _normalise(text)
    tickers: list[str] = []
    sectors: list[str] = []
    for symbol, (_name, sector, aliases) in ALL_TICKERS.items():
        if any(alias in haystack for alias in aliases):
            tickers.append(symbol)
            if sector not in sectors:
                sectors.append(sector)
    return tickers, sectors


def extract_actors(text: str) -> list[str]:
    haystack = _normalise(text)
    return [name for name, aliases in ACTORS.items()
            if any(alias in haystack for alias in aliases)]


def infer_region(text: str, default: str = "global") -> str:
    """Pick the region a story is really about; falls back to the feed's region."""
    haystack = _normalise(text)
    scores = {
        region: sum(haystack.count(hint) for hint in hints)
        for region, hints in REGION_HINTS.items()
    }
    best = max(scores, key=lambda r: scores[r])
    return best if scores[best] > 0 else default
