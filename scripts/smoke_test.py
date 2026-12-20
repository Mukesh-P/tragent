#!/usr/bin/env python
"""End-to-end check that every layer works. No network, no API key needed.

Seeds a temporary database with synthetic data, then exercises enrichment,
features, drivers, scenarios, the engine and the API routes. Exits non-zero on
the first failure.

    .venv/bin/python scripts/smoke_test.py
"""

from __future__ import annotations

import math
import os
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Point at a throwaway database before anything imports the engine.
_TMP = Path(tempfile.mkdtemp(prefix="tragent-smoke-"))
os.environ["DATABASE_URL"] = f"sqlite:///{_TMP / 'smoke.db'}"

# Force the no-key path. This suite promises to run without network or
# credentials, so its result must not depend on whether the developer happens
# to have a key in .env — otherwise the agent-unavailable check silently starts
# testing a live API call instead. An env var outranks the dotenv file.
os.environ["ANTHROPIC_API_KEY"] = ""

from app._compat import utcnow  # noqa: E402
from app.analysis.drivers import ALL_SECTORS, read_driver_states, sector_impact  # noqa: E402
from app.analysis.engine import build_view, persist_view, summarise  # noqa: E402
from app.analysis.features import compute_features  # noqa: E402
from app.analysis.news_signal import theme_sentiment  # noqa: E402
from app.analysis import rules  # noqa: E402
from app.analysis.scenarios import enumerate_scenarios, transition_probabilities  # noqa: E402
from app.analysis.scoring import rating, to_algotra_scale, verdict  # noqa: E402
from app.collectors.calendar import collect_calendar  # noqa: E402
from app.collectors.feeds import parse_feed  # noqa: E402
from app.database import init_db, session_scope  # noqa: E402
from app.models import Article, Quote  # noqa: E402
from app.nlp.enrich import enrich_pending, enrich_text, score_sentiment  # noqa: E402
from app.services.algotra_bridge import IntegrationDisabled, push_overlay, sector_overlay  # noqa: E402

PASSED = 0


def check(label: str, condition: bool, detail: str = "") -> None:
    global PASSED
    if condition:
        PASSED += 1
        print(f"  ok    {label}")
    else:
        print(f"  FAIL  {label}  {detail}")
        raise SystemExit(1)


# ── 1. Feed parsing ───────────────────────────────────────────────────

RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel>
<item><title>Brent crude surges 5% on OPEC+ supply cut</title>
<link>https://example.com/a</link>
<description>Oil &amp; gas rallied.</description>
<pubDate>Mon, 10 Aug 2026 09:00:00 GMT</pubDate></item>
</channel></rss>"""

ATOM = b"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>Gold hits record high</title>
<link href="https://example.com/b"/>
<summary>Bullion rallied.</summary>
<published>2026-08-10T10:00:00Z</published></entry></feed>"""


def test_parsing() -> None:
    print("\n[1] feed parsing")
    rss = parse_feed(RSS)
    check("RSS 2.0 parsed", len(rss) == 1 and "Brent" in rss[0].title)
    check("RSS entities decoded", "&" in rss[0].summary)
    check("RSS date parsed", rss[0].published_at is not None)
    atom = parse_feed(ATOM)
    check("Atom parsed", len(atom) == 1 and atom[0].url == "https://example.com/b")
    check("malformed input is survivable", parse_feed(b"<not xml") == [])

    # Guard against advertising a compression we cannot decode. That failure is
    # silent — 200 OK, undecodable bytes, zero articles parsed, no error — so it
    # gets a test rather than a comment.
    from app.collectors.base import _ACCEPT_ENCODING, browser_headers

    advertised = {e.strip() for e in _ACCEPT_ENCODING.split(",")}
    decodable = {"gzip", "deflate"}
    for name, codec in (("brotli", "br"), ("brotlicffi", "br"),
                        ("zstandard", "zstd")):
        try:
            __import__(name)
            decodable.add(codec)
        except ImportError:
            pass
    check("only decodable encodings advertised",
          advertised <= decodable, f"{advertised} > {decodable}")
    check("browser headers look coherent",
          {"User-Agent", "Accept", "Accept-Encoding", "Accept-Language"}
          <= set(browser_headers()))


# ── 2. Sentiment & enrichment ─────────────────────────────────────────


def test_sentiment() -> None:
    print("\n[2] sentiment & enrichment")
    up, _, _ = score_sentiment("Brent crude surges on supply cut")
    down, _, _ = score_sentiment("Brent crude plunges on demand destruction")
    check("bullish copy scores positive", up > 0.2, f"got {up}")
    check("bearish copy scores negative", down < -0.2, f"got {down}")

    negated, _, _ = score_sentiment("Stocks fail to rally as sentiment weakens")
    check("negation handled", negated < 0.2, f"got {negated}")

    sharp, _, _ = score_sentiment("Rupee falls sharply")
    mild, _, _ = score_sentiment("Rupee falls slightly")
    check("intensifiers scale magnitude", abs(sharp) > abs(mild),
          f"{sharp} vs {mild}")

    _, hedged_conf, _ = score_sentiment("Crude may possibly rise if OPEC cuts")
    _, firm_conf, _ = score_sentiment("Crude rose")
    check("hedging lowers confidence", hedged_conf < firm_conf,
          f"{hedged_conf} vs {firm_conf}")

    e = enrich_text("Gold hits record high as Fed signals rate cut", "")
    check("themes detected", "gold" in e.themes and "rates_us" in e.themes,
          str(e.themes))
    e2 = enrich_text("Reliance Industries posts record refining margin", "")
    check("tickers mapped", "RELIANCE" in e2.tickers, str(e2.tickers))
    check("sectors mapped", "Oil & Gas" in e2.sectors, str(e2.sectors))
    e3 = enrich_text("Bursa Malaysia falls as ringgit weakens", "")
    check("region inferred", e3.region == "malaysia", e3.region)

    # Directional regression set — the headline shapes that a naive bag-of-words
    # gets backwards. Each one previously scored the wrong sign.
    tricky = [
        ("European shares snap 4-week rally as oil prices temper gains", "neg"),
        ("Nifty snaps losing streak on FII buying", "pos"),
        ("Sensex snaps three-day winning run", "neg"),
        ("STI ends losing streak as bank shares recover", "pos"),
        ("Crude falls on supply glut and demand destruction", "neg"),
        ("Fed signals rate cut; gold rallies to record high", "pos"),
        ("Sensex erases gains to close flat", "neg"),
        ("Oil pares losses after inventory draw", "pos"),
        ("Infosys cuts FY27 revenue guidance", "neg"),
        ("Maruti raises full-year sales forecast", "pos"),
        ("Copper hits 52-week low as China demand fades", "neg"),
        ("Market fails to sustain morning rally", "neg"),
    ]
    wrong = []
    for text, want in tricky:
        value, _, _ = score_sentiment(text)
        got = "pos" if value > 0.05 else "neg" if value < -0.05 else "flat"
        if got != want:
            wrong.append(f"{text!r} -> {value:+.2f} ({got}, want {want})")
    check(f"reversal headlines scored correctly ({len(tricky)} cases)",
          not wrong, "; ".join(wrong))


# ── 3. Storage, dedupe, features ──────────────────────────────────────


def seed(db) -> None:
    now = utcnow()
    headlines = [
        ("Brent crude surges 5% on OPEC+ supply cut", "ET Markets", "global", 0),
        ("Brent crude surges 5% after OPEC+ supply cut", "Moneycontrol Business",
         "global", 1),
        ("Gold hits record high as Fed signals rate cut", "Bullion market", "global", 2),
        ("Silver rallies on solar demand and industrial restocking", "Silver news",
         "global", 3),
        ("Rupee slips to fresh low as dollar index climbs", "ET Economy", "india", 4),
        ("Nifty gains as FII inflows return to Indian equities", "ET Markets",
         "india", 5),
        ("S&P 500 rallies on strong earnings and AI capex guidance",
         "CNBC US markets", "us", 6),
        ("Singapore NODX rises, lifting STI banks", "Straits Times business",
         "singapore", 7),
        ("Bursa Malaysia falls as palm oil stocks disappoint", "Malaysia markets",
         "malaysia", 8),
        ("Copper climbs on China stimulus hopes", "Base metals", "global", 9),
    ]
    for i, (title, source, region, offset) in enumerate(headlines):
        db.add(
            Article(
                source_name=source, url=f"https://example.com/{i}",
                url_hash=f"hash{i}", title=title, summary=title,
                published_at=now - timedelta(hours=offset + 1),
                fetched_at=now, region=region,
            )
        )

    # Two synthetic price series with a known shape: crude trending up,
    # nifty trending up more slowly.
    for key, symbol, start, drift in (
        ("brent", "BZ=F", 70.0, 0.0018),
        ("nifty", "^NSEI", 24000.0, 0.0009),
        ("gold", "GC=F", 2400.0, 0.0012),
        ("usdinr", "USDINR=X", 83.0, 0.0004),
        ("copper", "HG=F", 4.2, 0.0011),
        ("sp500", "^GSPC", 5400.0, 0.0010),
    ):
        price = start
        for d in range(260):
            # Drift dominates; the sine only adds enough wobble to make
            # volatility and z-scores non-degenerate.
            price *= 1.0 + drift + 0.0006 * math.sin(d / 7.0)
            day = (utcnow() - timedelta(days=260 - d)).strftime("%Y-%m-%d")
            db.add(
                Quote(series=key, symbol=symbol, provider="synthetic", date=day,
                      open=price, high=price * 1.004, low=price * 0.996,
                      close=price, volume=1000.0)
            )
    db.flush()


def test_pipeline() -> None:
    print("\n[3] storage, dedupe, features")
    init_db()
    with session_scope() as db:
        seed(db)

    with session_scope() as db:
        stats = enrich_pending(db)
        check("articles enriched", stats["enriched"] == 10, str(stats))
        check("near-duplicate clustered", stats["duplicates_marked"] >= 1,
              f"marked {stats['duplicates_marked']}")

    with session_scope() as db:
        feat = compute_features(db, "brent")
        check("features computed", feat is not None and feat.bars == 260)
        check("uptrend detected", feat.trend == "up", feat.trend)
        check("momentum positive", feat.momentum_score > 0, str(feat.momentum_score))
        check("percentile near top", feat.percentile_1y > 0.8,
              str(feat.percentile_1y))
        check("volatility non-negative", feat.volatility >= 0)

    with session_scope() as db:
        result = collect_calendar(db, horizon_days=45)
        check("calendar materialised", result.stored > 10, str(result.stored))

    # Regression guard: the dedupe seed must not be date-filtered. When it was,
    # a feed re-serving an item older than the window produced a duplicate
    # INSERT, violated UNIQUE(articles.url), and rolled back the entire cycle's
    # collection. Added last so it doesn't perturb the counts above.
    from app.collectors.news import known_hashes

    with session_scope() as db:
        db.add(Article(
            source_name="ET Markets", url="https://example.com/ancient",
            url_hash="ancienthash", title="An old story", summary="",
            published_at=utcnow() - timedelta(days=400),
            fetched_at=utcnow(), region="india",
        ))
        db.flush()
        check("dedupe seed covers articles older than the lookback window",
              "ancienthash" in known_hashes(db))


# ── 4. Drivers & scenarios ────────────────────────────────────────────


def test_reasoning() -> None:
    print("\n[4] drivers & scenarios")
    with session_scope() as db:
        from app.analysis.features import compute_all

        features = compute_all(db)
        themes = theme_sentiment(db, lookback_hours=72)
        check("theme sentiment produced", len(themes) > 0, str(list(themes)))

        states = read_driver_states(features, themes)
        check("all drivers have a state", len(states) == 15, str(len(states)))
        crude = states["crude"]
        check("crude driver reads up", crude.direction == "up",
              f"{crude.direction} {crude.score}")
        check("crude has evidence", len(crude.evidence) > 0)
        check("mechanism explained", "import" in crude.mechanism.lower())

        sectors = sector_impact(states)
        check("sectors scored", len(sectors) == len(ALL_SECTORS))
        check(
            "rising crude helps upstream over OMCs",
            sectors["Oil & Gas"]["score"] > sectors["Oil Marketing"]["score"],
            f"{sectors['Oil & Gas']['score']} vs {sectors['Oil Marketing']['score']}",
        )

        probs = transition_probabilities(crude)
        check("transition probabilities sum to 1",
              abs(sum(probs.values()) - 1.0) < 1e-9, str(probs))
        check("persistence favours the trend", probs["up"] > probs["down"],
              str(probs))

        analysis = enumerate_scenarios(states, ALL_SECTORS, max_active=5)
        check("scenario space fully enumerated",
              analysis.total_enumerated == 3**len(analysis.active_drivers),
              f"{analysis.total_enumerated} for {len(analysis.active_drivers)} drivers")
        total_p = sum(s.probability for s in analysis.scenarios)
        check("joint probabilities sum to 1", abs(total_p - 1.0) < 1e-6,
              f"sum={total_p}")
        check("distribution has tails",
              all("p05" in v and "p95" in v
                  for v in analysis.sector_distribution.values()))


# ── 5. Engine & persistence ───────────────────────────────────────────


def test_engine() -> None:
    print("\n[5] engine & persistence")
    with session_scope() as db:
        view = build_view(db)
        check("view built", view.scenarios.total_enumerated > 0)
        check("recommendations produced", len(view.recommendations) > 0)
        check("summary readable", len(summarise(view)) > 60)
        check("corpus reported", view.corpus["articles"] == 10,
              str(view.corpus["articles"]))

        run = persist_view(db, view)
        check("run persisted", run.id is not None)

        # ── Algotra parity ────────────────────────────────────────────
        check("verdict thresholds match Algotra",
              verdict(125) == "good" and verdict(105) == "neutral"
              and verdict(95) == "bad")
        check("rating ladder matches Algotra",
              rating(130) == "Strong Buy" and rating(115) == "Buy"
              and rating(102) == "Hold" and rating(90) == "Neutral"
              and rating(80) == "Avoid")
        scaled = to_algotra_scale([-2.0, 0.0, 2.0])
        check("scale is 100-centred", abs(scaled[1] - 100.0) < 1e-6, str(scaled))
        check("scale is 15 points per std",
              abs((scaled[2] - scaled[1]) - 15.0 * 1.2247) < 0.5, str(scaled))
        check("every recommendation carries the Algotra scale",
              all("algotra_score" in r and "verdict" in r and "rating" in r
                  for r in view.recommendations))

        # ── Rule gates ────────────────────────────────────────────────
        check("every recommendation carries flags",
              all("flags" in r for r in view.recommendations))
        check("caveat attached to published scale",
              "not a prediction" in view.as_dict()["scale"]["caveat"].lower())
        capped = [r for r in view.recommendations if r.get("downgraded_by")]
        check("downgraded views are conviction-capped",
              all(r["conviction"] <= rules.FLAGGED_CONVICTION_CAP for r in capped),
              f"{len(capped)} downgraded")

        stale = rules.check_freshness({"brent": "1999-01-01", "gold": "2999-01-01"})
        check("staleness rule detects old series",
              stale["stale_series"] == ["brent"], str(stale))

        # ── Calibration ───────────────────────────────────────────────
        from app.analysis.calibration import (
            NO_HONEST_PROXY,
            SECTOR_PROXIES,
            calibrate,
            coefficient_confidence,
            evidence_index,
        )

        fits = calibrate(db)
        check("calibration runs on seeded data", isinstance(fits, list))
        check("no sector is both proxied and declared unproxiable",
              not (set(SECTOR_PROXIES) & set(NO_HONEST_PROXY)),
              str(set(SECTOR_PROXIES) & set(NO_HONEST_PROXY)))
        # Guards the methodology: an equity-sector prior must not be tested
        # against a commodity-futures ETF.
        commodity_series = {"base_metals", "agriculture", "palm_oil", "gold",
                            "silver", "copper", "brent", "wti", "natgas"}
        check("proxies are equities, not commodity futures",
              not ({p for p, _, _ in SECTOR_PROXIES.values()} & commodity_series),
              str({p for p, _, _ in SECTOR_PROXIES.values()} & commodity_series))
        if fits:
            check("fits carry a verdict",
                  all(f.verdict in {"confirms", "CONTRADICTS", "inconclusive"}
                      for f in fits))
            index = evidence_index(fits)
            check("evidence index keyed by driver then sector",
                  all(isinstance(v, dict) for v in index.values()))
            labels = set(coefficient_confidence(fits).values())
            check("confidence labels are from the known set",
                  labels <= {"supported", "mixed", "contradicted", "untested"},
                  str(labels))

        # ── Walk-forward backtest ─────────────────────────────────────
        from app.analysis.backtest import backtest_universe
        from app.analysis.tracking import grade, record, record_card

        universe = backtest_universe()
        check("backtest universe excludes unscored sectors",
              all(any(s in d.impact for d in __import__(
                  "app.analysis.drivers", fromlist=["DRIVERS"]).DRIVERS)
                  for s in universe))
        proxies = [p for p, _, _ in universe.values()]
        check("backtest universe has no duplicate proxies",
              len(proxies) == len(set(proxies)), str(proxies))

        # ── Forward tracking ──────────────────────────────────────────
        written = record(db, view)
        check("snapshots recorded", written > 0, str(written))
        check("re-recording the same day is idempotent",
              record(db, view) == 0)
        outcome = grade(db)
        check("grading runs without error", "graded" in outcome, str(outcome))
        card = record_card(db)
        check("track record reports honestly when empty",
              card["graded_predictions"] == 0
              and card["status"] == "accumulating", str(card))

        overlay = sector_overlay(view)
        check("overlay shaped for Algotra",
              overlay["schema"] == "tragent.sector_overlay.v2")
        check("overlay carries sectors", len(overlay["sectors"]) > 0)
        check("overlay uses the Algotra scale",
              overlay["scale"]["good_score"] == 120.0
              and all(s.get("algotra_score") is not None
                      for s in overlay["sectors"].values()))

    try:
        push_overlay(view)
        check("Algotra push refused while disabled", False, "it did not refuse")
    except IntegrationDisabled:
        check("Algotra push refused while disabled", True)


# ── 6. API ────────────────────────────────────────────────────────────


def test_api() -> None:
    print("\n[6] API")
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as client:
        r = client.get("/api/health")
        check("/api/health 200", r.status_code == 200, r.text[:120])
        body = r.json()
        # 10 seeded headlines + the one deliberately-ancient regression fixture.
        check("health reports counts", body["counts"]["articles"] == 11, str(body))
        check("integration reported disabled",
              body["algotra_integration"] == "disabled")

        check("/api/catalog", client.get("/api/catalog").status_code == 200)
        check("/api/drivers", client.get("/api/drivers").status_code == 200)
        check("/api/sectors", client.get("/api/sectors").status_code == 200)
        check("/api/news", client.get("/api/news").status_code == 200)
        check("/api/events", client.get("/api/events").status_code == 200)
        check("/api/series", client.get("/api/series").status_code == 200)
        check("/api/series/brent",
              client.get("/api/series/brent").status_code == 200)
        check("/api/scenarios",
              client.get("/api/scenarios?kind=worst").status_code == 200)
        check("/api/analysis/overlay",
              client.get("/api/analysis/overlay").status_code == 200)

        check("unknown series 404",
              client.get("/api/series/nope").status_code == 404)
        check("unknown driver 404",
              client.get("/api/drivers/nope").status_code == 404)
        check("bad scenario kind 422",
              client.get("/api/scenarios?kind=nope").status_code == 422)

        r = client.post("/api/agent/ask", json={"question": "test question"})
        check("agent reports 503 without a key", r.status_code == 503,
              f"got {r.status_code}")


def main() -> int:
    print("=" * 62)
    print("  TRAGENT SMOKE TEST")
    print("=" * 62)
    test_parsing()
    test_sentiment()
    test_pipeline()
    test_reasoning()
    test_engine()
    test_api()
    print("\n" + "=" * 62)
    print(f"  {PASSED} checks passed")
    print("=" * 62 + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
