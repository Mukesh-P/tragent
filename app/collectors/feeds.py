"""The news source list, and a dependency-free RSS/Atom parser.

Sources are chosen to cover the four things that actually move Indian equities:
domestic market/economy reporting, crude & energy, global macro (Fed, dollar,
rates), and policy/geopolitics. Google News RSS queries fill the gaps left by
outlets that retired their public feeds — they are keyless and stable.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from xml.etree import ElementTree as ET


@dataclass(frozen=True)
class Feed:
    name: str
    url: str
    region: str      # india | us | singapore | malaysia | global
    category: str    # markets | economy | energy | metals | policy | geopolitics
    weight: float = 1.0


# Google News locale codes per region we cover.
_LOCALES = {
    "IN": ("en-IN", "IN", "IN:en"),
    "US": ("en-US", "US", "US:en"),
    "SG": ("en-SG", "SG", "SG:en"),
    "MY": ("en-MY", "MY", "MY:en"),
}


def _gnews(query: str, region: str = "IN") -> str:
    """Google News RSS search — keyless, and the most reliable generic feed."""
    hl, gl, ceid = _LOCALES.get(region, _LOCALES["US"])
    q = query.replace(" ", "+")
    return f"https://news.google.com/rss/search?q={q}&hl={hl}&gl={gl}&ceid={ceid}"


FEEDS: list[Feed] = [
    # ── India: markets & economy ──────────────────────────────────────
    Feed("ET Markets", "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms",
         "india", "markets", 1.2),
    Feed("ET Economy",
         "https://economictimes.indiatimes.com/news/economy/rssfeeds/1373380680.cms",
         "india", "economy", 1.2),
    Feed("Moneycontrol Business", "https://www.moneycontrol.com/rss/business.xml",
         "india", "markets", 1.1),
    Feed("Moneycontrol Market Reports", "https://www.moneycontrol.com/rss/marketreports.xml",
         "india", "markets", 1.1),
    Feed("Business Standard Markets",
         "https://www.business-standard.com/rss/markets-106.rss", "india", "markets", 1.1),
    Feed("BusinessLine Markets",
         "https://www.thehindubusinessline.com/markets/feeder/default.rss",
         "india", "markets", 1.0),
    Feed("Livemint Markets", "https://www.livemint.com/rss/markets", "india", "markets", 1.0),
    Feed("Livemint Economy", "https://www.livemint.com/rss/economy", "india", "economy", 1.0),

    # ── Energy / crude ────────────────────────────────────────────────
    Feed("OilPrice.com", "https://oilprice.com/rss/main", "global", "energy", 1.3),
    Feed("Crude oil news", _gnews("crude oil price OPEC when:2d", "US"),
         "global", "energy", 1.2),
    Feed("OPEC news", _gnews("OPEC+ production quota when:7d", "US"),
         "global", "energy", 1.2),
    Feed("India oil imports", _gnews("India crude oil imports refiners when:7d", "IN"),
         "india", "energy", 1.2),
    Feed("Natural gas news", _gnews("natural gas prices LNG when:3d", "US"),
         "global", "energy", 0.9),

    # ── Global macro ──────────────────────────────────────────────────
    Feed("Fed policy", _gnews("Federal Reserve interest rate decision when:7d", "US"),
         "us", "economy", 1.2),
    Feed("US inflation", _gnews("US CPI inflation report when:7d", "US"),
         "us", "economy", 1.1),
    Feed("Dollar index", _gnews("dollar index DXY treasury yields when:3d", "US"),
         "global", "economy", 1.0),
    Feed("Global recession watch", _gnews("global growth outlook IMF recession when:7d", "US"),
         "global", "economy", 0.9),

    # ── India policy & flows ──────────────────────────────────────────
    Feed("RBI press releases", "https://www.rbi.org.in/pressreleases_rss.xml",
         "india", "policy", 1.4),
    Feed("RBI policy news", _gnews("RBI monetary policy repo rate when:7d", "IN"),
         "india", "policy", 1.3),
    Feed("India inflation", _gnews("India CPI WPI inflation data when:7d", "IN"),
         "india", "economy", 1.2),
    Feed("FII DII flows", _gnews("FII DII flows Indian equities when:3d", "IN"),
         "india", "markets", 1.2),
    Feed("Rupee", _gnews("rupee USDINR exchange rate when:3d", "IN"),
         "india", "economy", 1.1),
    Feed("India budget & policy", _gnews("India government policy budget reform when:7d", "IN"),
         "india", "policy", 1.0),

    # ── Precious & industrial metals ──────────────────────────────────
    Feed("Gold news", _gnews("gold price forecast bullion when:2d", "US"),
         "global", "metals", 1.2),
    Feed("Silver news", _gnews("silver price industrial demand when:3d", "US"),
         "global", "metals", 1.1),
    Feed("India gold demand",
         _gnews("India gold demand import duty jewellery when:7d", "IN"),
         "india", "metals", 1.1),
    Feed("Central bank gold buying",
         _gnews("central bank gold reserves buying when:7d", "US"),
         "global", "metals", 1.0),
    Feed("Base metals", _gnews("copper aluminium zinc LME prices when:3d", "US"),
         "global", "metals", 0.9),
    Feed("Bullion market", _gnews("gold silver bullion COMEX LBMA when:2d", "US"),
         "global", "metals", 1.0),
    Feed("Mining.com", "https://www.mining.com/feed/", "global", "metals", 0.9),

    # ── United States: markets in detail ──────────────────────────────
    Feed("CNBC US markets",
         "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=15839069",
         "us", "markets", 1.2),
    Feed("CNBC economy",
         "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=20910258",
         "us", "economy", 1.1),
    Feed("MarketWatch top stories",
         "https://feeds.content.dowjones.io/public/rss/mw_topstories", "us", "markets", 1.1),
    Feed("Yahoo Finance", "https://finance.yahoo.com/news/rssindex", "us", "markets", 1.0),
    Feed("Nasdaq original", "https://www.nasdaq.com/feed/rssoutbound?category=Markets",
         "us", "markets", 0.9),
    Feed("US earnings season", _gnews("S&P 500 earnings results guidance when:3d", "US"),
         "us", "markets", 1.1),
    Feed("US jobs data", _gnews("US nonfarm payrolls jobs report when:7d", "US"),
         "us", "economy", 1.1),
    Feed("Big tech & AI capex", _gnews("Nvidia Microsoft AI capex datacenter when:3d", "US"),
         "us", "markets", 1.0),

    # ── Singapore ─────────────────────────────────────────────────────
    Feed("Straits Times business",
         "https://www.straitstimes.com/news/business/rss.xml", "singapore", "markets", 1.1),
    Feed("Business Times Singapore",
         _gnews("Singapore STI stocks market when:3d", "SG"), "singapore", "markets", 1.1),
    Feed("MAS policy", _gnews("Monetary Authority of Singapore policy SGD when:7d", "SG"),
         "singapore", "policy", 1.2),
    Feed("Singapore economy", _gnews("Singapore GDP exports inflation when:7d", "SG"),
         "singapore", "economy", 1.0),
    Feed("Singapore energy hub", _gnews("Singapore bunker fuel oil trading hub when:7d", "SG"),
         "singapore", "energy", 0.9),

    # ── Malaysia ──────────────────────────────────────────────────────
    Feed("Malay Mail Money", "https://www.malaymail.com/feed/rss/money",
         "malaysia", "markets", 1.1),
    Feed("Free Malaysia Today Business",
         "https://www.freemalaysiatoday.com/category/business/feed/",
         "malaysia", "markets", 1.0),
    Feed("Malaysia corporate news",
         _gnews("Malaysia listed company earnings results when:3d", "MY"),
         "malaysia", "markets", 1.0),
    Feed("Malaysia markets", _gnews("Bursa Malaysia KLCI stocks when:3d", "MY"),
         "malaysia", "markets", 1.1),
    Feed("Bank Negara policy",
         _gnews("Bank Negara Malaysia OPR ringgit policy when:7d", "MY"),
         "malaysia", "policy", 1.2),
    Feed("Malaysia palm oil & energy",
         _gnews("Malaysia palm oil Petronas LNG exports when:7d", "MY"),
         "malaysia", "energy", 1.1),
    Feed("Malaysia economy", _gnews("Malaysia GDP inflation trade data when:7d", "MY"),
         "malaysia", "economy", 1.0),

    # ── Asia-wide (spillover into all four markets) ───────────────────
    Feed("Asia markets", _gnews("Asian shares markets close when:2d", "SG"),
         "global", "markets", 1.0),
    Feed("China growth", _gnews("China economy stimulus PMI when:7d", "SG"),
         "global", "economy", 1.1),

    # ── Geopolitics (the fat tail for crude) ──────────────────────────
    Feed("Middle East risk", _gnews("Middle East oil supply disruption when:3d", "US"),
         "global", "geopolitics", 1.2),
    Feed("Trade & tariffs", _gnews("tariffs trade war export controls when:7d", "US"),
         "global", "geopolitics", 1.0),
    Feed("Shipping & straits", _gnews("Strait of Hormuz Malacca shipping tanker when:7d", "SG"),
         "global", "geopolitics", 1.0),
]


# ── Parsing ───────────────────────────────────────────────────────────

_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "dc": "http://purl.org/dc/elements/1.1/",
    "content": "http://purl.org/rss/1.0/modules/content/",
}

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def strip_html(text: str) -> str:
    """RSS descriptions are HTML fragments; we only ever want the words."""
    if not text:
        return ""
    text = _TAG_RE.sub(" ", text)
    for entity, char in (
        ("&amp;", "&"), ("&quot;", '"'), ("&#39;", "'"),
        ("&lt;", "<"), ("&gt;", ">"), ("&nbsp;", " "), ("&apos;", "'"),
    ):
        text = text.replace(entity, char)
    return _WS_RE.sub(" ", text).strip()


def _parse_date(raw: str | None) -> datetime | None:
    if not raw:
        return None
    raw = raw.strip()
    try:  # RFC 822 — the RSS norm
        dt = parsedate_to_datetime(raw)
        return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt
    except (TypeError, ValueError):
        pass
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ",
                "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(raw, fmt)
            return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt
        except ValueError:
            continue
    return None


def _text(elem, path: str, default: str = "") -> str:
    node = elem.find(path, _NS)
    if node is None:
        return default
    return (node.text or "").strip() or default


@dataclass
class FeedItem:
    title: str
    url: str
    summary: str
    published_at: datetime | None


def parse_feed(xml_bytes: bytes) -> list[FeedItem]:
    """Parse RSS 2.0 or Atom into FeedItems. Returns [] on unparseable input."""
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return []

    items: list[FeedItem] = []

    # RSS 2.0 / RDF
    for node in root.iter("item"):
        title = strip_html(_text(node, "title"))
        link = _text(node, "link")
        if not link:  # some RDF feeds put the URL in guid
            link = _text(node, "guid")
        summary = strip_html(_text(node, "description") or _text(node, "content:encoded"))
        published = _parse_date(
            _text(node, "pubDate") or _text(node, "dc:date") or None
        )
        if title and link:
            items.append(FeedItem(title, link, summary, published))

    # Atom
    for node in root.iter(f"{{{_NS['atom']}}}entry"):
        title = strip_html(_text(node, "atom:title"))
        link_node = node.find("atom:link", _NS)
        link = link_node.get("href", "") if link_node is not None else ""
        summary = strip_html(
            _text(node, "atom:summary") or _text(node, "atom:content")
        )
        published = _parse_date(
            _text(node, "atom:published") or _text(node, "atom:updated") or None
        )
        if title and link:
            items.append(FeedItem(title, link, summary, published))

    return items
