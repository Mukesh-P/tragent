"""Price providers, each returning the same normalised daily bar shape.

No single free provider covers futures, indices, ETFs and FX *and* stays
reachable from every network. Yahoo has the best native coverage but rate-limits
shared/datacenter IPs hard; Nasdaq serves US-listed proxies reliably;
Frankfurter (ECB) serves FX. `collect_series` walks the chain per series and
records which provider actually answered, so a blocked provider degrades the
data source rather than the run.

Every function raises on failure — the caller decides whether to fall through.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from .base import fetch, http_client

_YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
_NASDAQ = "https://api.nasdaq.com/api/quote/{symbol}/historical"
_FRANKFURTER = "https://api.frankfurter.app/{start}..{end}"


class ProviderError(RuntimeError):
    """A provider could not serve this series. Try the next one."""


# ── Circuit breaker ───────────────────────────────────────────────────
# Some networks are blocked wholesale by a provider (Yahoo 429s every request
# from shared IPs). Without this, a 55-series run spends minutes retrying a
# provider that will never answer. After `_TRIP_AFTER` consecutive failures we
# stop calling it for the rest of the process and fall straight through.

_TRIP_AFTER = 4
_failures: dict[str, int] = {}


def _tripped(provider: str) -> bool:
    return _failures.get(provider, 0) >= _TRIP_AFTER


def _record(provider: str, ok: bool) -> None:
    _failures[provider] = 0 if ok else _failures.get(provider, 0) + 1


def reset_breakers() -> None:
    """Clear the trip state — call between long-lived scheduled runs."""
    _failures.clear()


def breaker_status() -> dict[str, int]:
    return dict(_failures)


def _bar(day: str, o: float, h: float, l: float, c: float, v: float = 0.0) -> dict:
    return {"date": day, "open": o, "high": h, "low": l, "close": c, "volume": v}


# ── Yahoo Finance ─────────────────────────────────────────────────────


def _yahoo_range(days: int) -> str:
    for limit, token in ((5, "5d"), (31, "1mo"), (93, "3mo"), (186, "6mo"),
                         (370, "1y"), (740, "2y"), (1850, "5y")):
        if days <= limit:
            return token
    return "10y"


def fetch_yahoo(symbol: str, days: int) -> list[dict]:
    """Native futures / indices / FX / equities. Best coverage, flakiest access."""
    if _tripped("yahoo"):
        raise ProviderError("yahoo: circuit open (provider unreachable from this network)")

    params = {"range": _yahoo_range(days), "interval": "1d", "includePrePost": "false"}
    try:
        with http_client(headers={"Accept": "application/json"}) as client:
            payload = fetch(client, _YAHOO.format(symbol=symbol), params=params).json()
    except Exception as exc:  # noqa: BLE001
        _record("yahoo", ok=False)
        raise ProviderError(f"yahoo {symbol}: {exc}") from exc
    _record("yahoo", ok=True)

    chart = (payload or {}).get("chart") or {}
    if chart.get("error"):
        raise ProviderError(f"yahoo {symbol}: {chart['error']}")
    results = chart.get("result") or []
    if not results:
        raise ProviderError(f"yahoo {symbol}: empty result")

    node = results[0]
    stamps = node.get("timestamp") or []
    quote = ((node.get("indicators") or {}).get("quote") or [{}])[0]
    opens, highs = quote.get("open") or [], quote.get("high") or []
    lows, closes = quote.get("low") or [], quote.get("close") or []
    volumes = quote.get("volume") or []

    bars: list[dict] = []
    for i, ts in enumerate(stamps):
        close = closes[i] if i < len(closes) else None
        if close is None:  # market holidays come back as nulls
            continue

        def at(seq, idx=i, fallback=close):
            val = seq[idx] if idx < len(seq) else None
            return float(val) if val is not None else float(fallback)

        bars.append(
            _bar(
                datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d"),
                at(opens), at(highs), at(lows), float(close),
                float(volumes[i]) if i < len(volumes) and volumes[i] else 0.0,
            )
        )
    if not bars:
        raise ProviderError(f"yahoo {symbol}: no usable bars")
    return bars


# ── Nasdaq (US-listed proxies) ────────────────────────────────────────


def _num(raw: object) -> float | None:
    """Nasdaq formats numbers as '$1,234.50' / '26,729.16' / '--'."""
    if raw is None:
        return None
    text = str(raw).replace("$", "").replace(",", "").strip()
    if not text or text in {"--", "N/A"}:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def fetch_nasdaq(symbol: str, asset_class: str, days: int) -> list[dict]:
    """US-listed ETFs, stocks and a few indices. Reliable from most networks."""
    if _tripped("nasdaq"):
        raise ProviderError("nasdaq: circuit open (provider unreachable from this network)")

    end = date.today()
    start = end - timedelta(days=days)
    params = {
        "assetclass": asset_class,
        "fromdate": start.isoformat(),
        "todate": end.isoformat(),
        "limit": 9999,
    }
    try:
        with http_client(headers={"Accept": "application/json"}) as client:
            payload = fetch(
                client, _NASDAQ.format(symbol=symbol), params=params
            ).json()
    except Exception as exc:  # noqa: BLE001
        _record("nasdaq", ok=False)
        raise ProviderError(f"nasdaq {symbol}: {exc}") from exc
    _record("nasdaq", ok=True)

    rows = (
        ((payload or {}).get("data") or {}).get("tradesTable") or {}
    ).get("rows") or []
    if not rows:
        raise ProviderError(f"nasdaq {symbol}: no rows")

    bars: list[dict] = []
    for row in rows:
        close = _num(row.get("close"))
        if close is None:
            continue
        try:
            day = datetime.strptime(row["date"], "%m/%d/%Y").strftime("%Y-%m-%d")
        except (KeyError, ValueError):
            continue
        bars.append(
            _bar(
                day,
                _num(row.get("open")) or close,
                _num(row.get("high")) or close,
                _num(row.get("low")) or close,
                close,
                _num(row.get("volume")) or 0.0,
            )
        )
    if not bars:
        raise ProviderError(f"nasdaq {symbol}: no usable bars")
    bars.sort(key=lambda b: b["date"])
    return bars


# ── Frankfurter (ECB reference FX) ────────────────────────────────────


def fetch_fx(base: str, quote: str, days: int) -> list[dict]:
    """Daily FX from the ECB. Close-only — open/high/low mirror the close."""
    end = date.today()
    start = end - timedelta(days=days)
    url = _FRANKFURTER.format(start=start.isoformat(), end=end.isoformat())
    try:
        with http_client(headers={"Accept": "application/json"}) as client:
            payload = fetch(
                client, url, params={"base": base, "symbols": quote}
            ).json()
    except Exception as exc:  # noqa: BLE001
        raise ProviderError(f"fx {base}{quote}: {exc}") from exc

    rates = (payload or {}).get("rates") or {}
    bars: list[dict] = []
    for day, values in sorted(rates.items()):
        value = values.get(quote)
        if value is None:
            continue
        v = float(value)
        bars.append(_bar(day, v, v, v, v, 0.0))
    if not bars:
        raise ProviderError(f"fx {base}{quote}: no rates returned")
    return bars
