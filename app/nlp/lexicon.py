"""A finance-specific sentiment lexicon and the vocabulary Tragent matches on.

General-purpose sentiment models mis-read market copy: "crude slumps" is bad for
crude and *good* for Indian equities; "aggressive tightening" is negative
regardless of the word "aggressive". So the weights below are scored from the
perspective of *the asset the sentence is about*, and `analysis/drivers.py`
handles the sign-flipping into sector impact.

Weights are -1.0 (maximally bearish) to +1.0 (maximally bullish).
"""

from __future__ import annotations

# ── Directional / price language ──────────────────────────────────────
BULLISH: dict[str, float] = {
    "surge": 0.8, "surges": 0.8, "surged": 0.8, "soar": 0.85, "soars": 0.85,
    "soared": 0.85, "rally": 0.7, "rallies": 0.7, "rallied": 0.7, "jump": 0.65,
    "jumps": 0.65, "jumped": 0.65, "climb": 0.55, "climbs": 0.55, "climbed": 0.55,
    "rise": 0.5, "rises": 0.5, "rose": 0.5, "gain": 0.5, "gains": 0.5,
    "gained": 0.5, "advance": 0.45, "advances": 0.45, "advanced": 0.45,
    "surging": 0.8, "rallying": 0.7, "rebound": 0.6, "rebounds": 0.6,
    "rebounded": 0.6, "recover": 0.5, "recovers": 0.5, "recovered": 0.5,
    "recovery": 0.5, "upbeat": 0.6, "optimism": 0.6, "optimistic": 0.6,
    "bullish": 0.8, "outperform": 0.7, "outperforms": 0.7, "outperformed": 0.7,
    "beat": 0.65, "beats": 0.65, "record high": 0.8, "all-time high": 0.85,
    "lifetime high": 0.85, "upgrade": 0.7, "upgrades": 0.7, "upgraded": 0.7,
    "buy rating": 0.7, "overweight": 0.6, "accumulate": 0.5, "strong": 0.45,
    "robust": 0.55, "resilient": 0.5, "expansion": 0.5, "expanding": 0.5,
    "boost": 0.6, "boosts": 0.6, "boosted": 0.6, "boom": 0.7, "booming": 0.7,
    "breakout": 0.65, "momentum": 0.4, "inflow": 0.6, "inflows": 0.6,
    "buying": 0.5, "accelerate": 0.5, "accelerates": 0.5, "accelerating": 0.5,
    "improve": 0.5, "improves": 0.5, "improved": 0.5, "improving": 0.5,
    "exceed": 0.6, "exceeds": 0.6, "exceeded": 0.6, "profit": 0.45,
    "profits": 0.45, "surplus": 0.45, "stimulus": 0.55, "easing": 0.5,
    "rate cut": 0.7, "rate cuts": 0.7, "dovish": 0.65, "tailwind": 0.6,
    "tailwinds": 0.6, "revival": 0.55, "turnaround": 0.55, "green shoots": 0.5,
    "bumper": 0.6, "multi-year high": 0.7, "hits high": 0.7,
    "winning streak": 0.55, "extends gains": 0.6, "snaps losing streak": 0.6,
    "pares losses": 0.45, "trims losses": 0.45, "off lows": 0.4,
}

BEARISH: dict[str, float] = {
    "plunge": -0.85, "plunges": -0.85, "plunged": -0.85, "crash": -0.9,
    "crashes": -0.9, "crashed": -0.9, "slump": -0.75, "slumps": -0.75,
    "slumped": -0.75, "tumble": -0.75, "tumbles": -0.75, "tumbled": -0.75,
    "sink": -0.7, "sinks": -0.7, "sank": -0.7, "drop": -0.55, "drops": -0.55,
    "dropped": -0.55, "fall": -0.5, "falls": -0.5, "fell": -0.5,
    "decline": -0.5, "declines": -0.5, "declined": -0.5, "slide": -0.6,
    "slides": -0.6, "slid": -0.6, "slip": -0.4, "slips": -0.4, "slipped": -0.4,
    "plunging": -0.85, "tumbling": -0.75, "sliding": -0.6, "weaken": -0.55,
    "weakens": -0.55, "weakened": -0.55, "weakness": -0.55, "weak": -0.5,
    "bearish": -0.8, "underperform": -0.7, "underperforms": -0.7,
    "miss": -0.6, "misses": -0.6, "missed": -0.6, "downgrade": -0.7,
    "downgrades": -0.7, "downgraded": -0.7, "sell rating": -0.7,
    "underweight": -0.6, "reduce": -0.4, "record low": -0.75,
    "multi-year low": -0.7, "52-week low": -0.65, "selloff": -0.75,
    "sell-off": -0.75, "correction": -0.6, "bear market": -0.85,
    "recession": -0.8, "slowdown": -0.65, "contraction": -0.7,
    "contracting": -0.7, "shrink": -0.6, "shrinks": -0.6, "shrank": -0.6,
    "loss": -0.55, "losses": -0.55, "deficit": -0.5, "outflow": -0.6,
    "outflows": -0.6, "selling": -0.5, "dumping": -0.7, "slash": -0.6,
    "slashes": -0.6, "slashed": -0.6, "cut forecast": -0.7, "warns": -0.6,
    "warning": -0.6, "warn": -0.6, "concern": -0.45, "concerns": -0.45,
    "worry": -0.5, "worries": -0.5, "fear": -0.6, "fears": -0.6,
    "uncertainty": -0.5, "volatile": -0.4, "volatility": -0.35,
    "rate hike": -0.65, "rate hikes": -0.65, "hawkish": -0.6,
    "tightening": -0.55, "headwind": -0.6, "headwinds": -0.6,
    "pressure": -0.45, "pressured": -0.45, "drag": -0.5, "drags": -0.5,
    "sanctions": -0.55, "conflict": -0.6, "war": -0.65, "attack": -0.65,
    "disruption": -0.6, "disrupted": -0.6, "shutdown": -0.6, "strike": -0.5,
    "default": -0.8, "bankruptcy": -0.85, "fraud": -0.85, "probe": -0.5,
    "investigation": -0.5, "penalty": -0.5, "ban": -0.55, "curb": -0.45,
    "curbs": -0.45, "tariff": -0.5, "tariffs": -0.5, "glut": -0.6,
    "oversupply": -0.65, "stagnation": -0.6, "downturn": -0.7,
    # Phrase forms — matched before single tokens so "fresh low" isn't read as
    # a neutral "low", and "cuts output" isn't read as the bearish "cuts".
    "fresh low": -0.65, "new low": -0.65, "lifetime low": -0.75,
    "hits low": -0.6, "sinks to": -0.7, "slips to": -0.5, "falls to": -0.5,
    "under pressure": -0.55, "profit booking": -0.45, "profit-taking": -0.45,
    "risk off": -0.6, "risk-off": -0.6, "flight to safety": -0.5,
    "supply glut": -0.7, "demand destruction": -0.75, "margin pressure": -0.6,
    "cost pressure": -0.55, "weighs on": -0.5, "drags on": -0.5,
    # Reversal language: a story about a rally *ending* is bearish, even though
    # the word "rally" is in it. These phrases are matched and removed before
    # single tokens are scored, so they override the constituent word.
    "snaps rally": -0.7, "snap rally": -0.7, "ends rally": -0.7,
    "halts rally": -0.65, "snaps winning": -0.6, "losing streak": -0.55,
    "erases gains": -0.65, "gives up gains": -0.6, "trims gains": -0.5,
    "pares gains": -0.5, "off highs": -0.4, "retreat": -0.5,
    "retreats": -0.5, "retreated": -0.5, "temper": -0.4, "tempers": -0.4,
    "tempered": -0.4, "pares": -0.4, "pared": -0.4, "cools": -0.4,
    "cooled": -0.4, "stalls": -0.5, "stalled": -0.5, "reverses": -0.5,
    "reversed": -0.5, "gives back": -0.5, "fizzles": -0.6,
}

LEXICON: dict[str, float] = {**BULLISH, **BEARISH}

# ── Patterns ──────────────────────────────────────────────────────────
# Some constructions carry intervening words that defeat fixed phrases:
# "snap a 4-week rally", "ends its three-day winning run". These regexes are
# matched and removed before phrase and token scoring, so the reversal reading
# wins over the constituent word ("rally", "gains") it contains.

#: Order matters — patterns are applied top-down and consume the text they
#: match. The bullish "snaps losing streak" must be tested before the bearish
#: "snaps ... streak", or the reversal-of-a-decline reads as a reversal-of-a-rally.
REVERSAL_PATTERNS: tuple[tuple[str, float], ...] = (
    (r"\bsnaps?\s+(?:\w+[-\s]+){0,4}(?:losing|declining|falling|losses)\b", 0.6),
    (r"\bends?\s+(?:\w+[-\s]+){0,4}(?:losing\s+streak|slide|slump|rout)\b", 0.6),
    (r"\bsnaps?\s+(?:\w+[-\s]+){0,4}"
     r"(?:rally|winning\s+streak|winning\s+run|gaining\s+streak|advance)\b", -0.7),
    (r"\bends?\s+(?:\w+[-\s]+){0,4}(?:rally|winning\s+run|winning\s+streak)\b",
     -0.65),
    (r"\bhalts?\s+(?:\w+[-\s]+){0,4}(?:rally|advance|surge)\b", -0.6),
    (r"\bgives?\s+(?:back|up)\s+(?:\w+[-\s]+){0,3}gains\b", -0.6),
    (r"\bfails?\s+to\s+(?:\w+[-\s]+){0,2}(?:rally|recover|sustain|hold)\b", -0.6),
    (r"\bcuts?\s+(?:\w+[-\s]+){0,3}(?:forecast|guidance|outlook|estimate)s?\b",
     -0.7),
    (r"\braises?\s+(?:\w+[-\s]+){0,3}(?:forecast|guidance|outlook|estimate)s?\b",
     0.7),
    (r"\bhits?\s+(?:\w+[-\s]+){0,3}(?:record|all-time|lifetime)\s+high\b", 0.8),
    (r"\bhits?\s+(?:\w+[-\s]+){0,3}(?:record|multi-year|52-week)\s+low\b", -0.75),
)


# ── Modifiers ─────────────────────────────────────────────────────────
NEGATORS = {
    "not", "no", "never", "none", "without", "fails", "fail", "failed",
    "unlikely", "denies", "denied", "deny", "rules out", "avoided", "avoids",
    "halted", "cancels", "cancelled", "canceled", "isn't", "aren't", "wasn't",
    "weren't", "won't", "doesn't", "didn't", "cannot", "can't",
}

INTENSIFIERS = {
    "sharply": 1.4, "steeply": 1.4, "massively": 1.5, "dramatically": 1.45,
    "significantly": 1.3, "substantially": 1.3, "strongly": 1.25, "heavily": 1.3,
    "deeply": 1.3, "record": 1.35, "unprecedented": 1.5, "sudden": 1.2,
    "slightly": 0.6, "marginally": 0.55, "modestly": 0.65, "mildly": 0.6,
    "somewhat": 0.7, "slight": 0.6, "mild": 0.6, "a bit": 0.6, "edged": 0.55,
}

# Hedging language means the writer isn't asserting the move — cut confidence.
HEDGES = {
    "may", "might", "could", "possibly", "perhaps", "likely", "expected",
    "forecast", "outlook", "projected", "if", "should", "would", "potential",
    "speculation", "rumour", "rumor", "reportedly", "considering", "weighing",
    "plans", "proposal", "proposed",
}


# ── Themes: the drivers Tragent reasons about ─────────────────────────
# theme -> phrases that signal it. Multi-word phrases are matched first.
THEMES: dict[str, tuple[str, ...]] = {
    "crude": (
        "crude", "oil price", "oil prices", "brent", "wti", "opec", "opec+",
        "petroleum", "refinery", "refiner", "refining", "barrel", "bpd",
        "oil output", "oil supply", "oil demand", "diesel", "petrol",
        "gasoline", "crude inventories", "rig count", "shale",
    ),
    "gold": (
        "gold", "bullion", "gold price", "comex gold", "gold etf",
        "gold demand", "gold import", "jewellery", "jewelry", "safe haven",
        "safe-haven", "central bank gold",
    ),
    "silver": (
        "silver", "silver price", "silver demand", "solar demand",
        "industrial silver", "comex silver",
    ),
    "base_metals": (
        "copper", "aluminium", "aluminum", "zinc", "nickel", "lme",
        "base metals", "iron ore", "steel price",
    ),
    "natgas": ("natural gas", "lng", "gas price", "henry hub", "gas supply"),
    "rates_us": (
        "federal reserve", "the fed", "fomc", "fed funds", "powell",
        "us interest rate", "treasury yield", "treasury yields", "bond yield",
        "rate cut", "rate hike", "quantitative", "dot plot",
    ),
    "rates_india": (
        "rbi", "reserve bank of india", "mpc", "repo rate", "reverse repo",
        "crr", "slr", "monetary policy committee", "india rate",
    ),
    "rates_asean": (
        "monetary authority of singapore", "mas policy", "bank negara",
        "bnm", "opr", "sgd neer",
    ),
    "inflation": (
        "inflation", "cpi", "wpi", "ppi", "consumer price", "wholesale price",
        "price rise", "cost of living", "core inflation", "deflation",
        "disinflation",
    ),
    "currency": (
        "rupee", "usdinr", "dollar index", "dxy", "greenback", "ringgit",
        "singapore dollar", "sgd", "myr", "yuan", "renminbi", "yen",
        "exchange rate", "currency", "forex", "devaluation",
    ),
    "flows": (
        "fii", "dii", "fpi", "foreign institutional", "foreign portfolio",
        "domestic institutional", "fund flows", "inflows", "outflows",
        "mutual fund", "sip", "etf flows",
    ),
    "earnings": (
        "earnings", "quarterly results", "q1 results", "q2 results",
        "q3 results", "q4 results", "profit after tax", "revenue growth",
        "guidance", "margin", "ebitda", "net profit", "topline", "bottomline",
    ),
    "growth": (
        "gdp", "economic growth", "pmi", "manufacturing pmi", "services pmi",
        "industrial production", "iip", "factory output", "recession",
        "slowdown", "expansion", "unemployment", "payrolls", "jobs report",
        "retail sales", "nodx", "exports", "trade balance",
    ),
    "geopolitics": (
        "war", "conflict", "sanctions", "military", "attack", "strait of hormuz",
        "strait of malacca", "red sea", "houthi", "geopolitical", "ceasefire",
        "tension", "tensions", "invasion", "border",
    ),
    "trade_policy": (
        "tariff", "tariffs", "trade war", "export ban", "import duty",
        "export controls", "trade deal", "free trade", "wto", "quota",
    ),
    "policy": (
        "budget", "fiscal", "subsidy", "subsidies", "reform", "regulation",
        "gst", "taxation", "income tax", "capex", "divestment",
        "privatisation", "privatization", "sebi", "government scheme",
    ),
    "energy_transition": (
        "renewable", "solar", "wind power", "electric vehicle", "ev sales",
        "battery", "green hydrogen", "net zero", "decarbon", "clean energy",
    ),
    "palm_oil": (
        "palm oil", "cpo", "mpob", "plantation", "edible oil", "vegetable oil",
    ),
    "tech_ai": (
        "artificial intelligence", " ai ", "data centre", "data center",
        "semiconductor", "chip", "chips", "cloud", "gpu", "nvidia",
        "software spending", "it services", "outsourcing",
    ),
    "monsoon": (
        "monsoon", "rainfall", "imd", "kharif", "rabi", "sowing", "drought",
        "agriculture output", "crop",
    ),
    "credit": (
        "npa", "bad loan", "credit growth", "deposit growth", "liquidity",
        "bond market", "corporate bond", "spread", "default risk", "yield curve",
    ),
}
