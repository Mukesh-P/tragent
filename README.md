# Tragent

A markets research agent. It collects news and price data across **India, the
United States, Singapore and Malaysia** plus the global commodity, currency and
rates complex — crude, **gold, silver**, industrial metals, the dollar, US and
local interest rates — scores it into causal *drivers*, enumerates the full
scenario space those drivers can produce, and reasons over the result with
Claude.

Built to plug into the **Algotra** project later. It uses Algotra's scoring
conventions today so the two speak the same numeric language, but the
integration itself is **deliberately switched off** (`ALGOTRA_ENABLED=false`).

> **Research only.** Tragent produces analysis, never orders. It does not size
> positions, set stops, or place trades. As in Algotra: a high score means
> "strong on these factors relative to peers, right now" — **not** a prediction,
> and nothing here has been validated against a cost-aware backtest.

---

## Quick start

```bash
make setup            # venv + dependencies + .env
make collect          # one-off fetch, enrich, analyse  (~3 min cold)
make watch            # STAY LIVE — poll continuously, Ctrl-C to stop
make report           # the market view          (no API key needed)
make live             # is the watcher keeping up?
```

### Two ways to run the agent

**A. Through Claude Code — uses your existing subscription, no API key.**
Tragent runs as an MCP server; the reasoning happens in your Claude Code session
and Tragent supplies the data, driver states, scenarios and evidence.

```bash
claude          # from this directory — it reads .mcp.json automatically
```

Then just ask: *"What's moving markets today?"*, *"How much should I trust your
sector rankings?"*, *"What does rising crude do to Indian OMCs?"*

**B. Standalone via the Anthropic API — needs credit on a Developer Platform
account.** A Claude.ai Pro/Max subscription cannot fund this; they are separate
products. Add `ANTHROPIC_API_KEY` to `.env`:

```bash
make brief                                  # agent-written daily brief
make ask Q="What does rising crude do to Indian OMCs?"
make serve                                  # REST API on :8100, docs at /docs
make test                                   # 69-check offline smoke test
```

Everything except the agent works without an API key.

---

## How it works

```
 collectors/        nlp/              analysis/                 agent/
 ──────────         ────              ────────                  ─────
 ~55 RSS feeds  ─▶  sentiment    ─┐
 55 price series ▶  themes        ├▶ driver states ─▶ sector impact ─▶ Claude
 macro (FRED/EIA) ▶ entities      │        │                  │        + tools
 event calendar ─▶  dedupe       ─┘        └─▶ scenario space ─┘
```

**1. Collect.** ~55 news feeds across the four markets plus energy, metals,
macro and geopolitics; ~55 market series; a computed calendar of scheduled
catalysts; optional FRED/EIA macro.

**2. Enrich.** Every article gets a finance-specific sentiment score (with
negation, intensity, hedging and reversal-phrase handling), theme tags, ticker
and sector mapping, and near-duplicate clustering so one wire story republished
six times counts once.

**3. Drivers.** Price momentum and news sentiment fuse into 15 causal drivers
(crude, gold, silver, base metals, dollar, rupee, US rates, India rates,
inflation, growth, risk appetite, FII flows, geopolitics, AI capex, palm oil).
Each carries a stated economic mechanism, so every number can be argued with.

**4. Scenarios.** The active drivers are enumerated **exhaustively** — every
combination of up/flat/down, typically 2,187 joint states — each priced with a
joint probability and a full sector-impact vector. That yields an expected
outcome *and* the tails (`p05`, `p95`) per sector, so a good mean with an ugly
downside is visibly different from a steady one.

**5. Agent.** Claude Opus 5 with eleven tools over the computed view. It
interrogates and challenges the numbers rather than re-reading the corpus, which
keeps token spend proportional to reasoning rather than to news volume.

---

## Staying live

`make watch` keeps the corpus current up to the present moment. Each layer
refreshes at the rate its source actually changes:

| Layer | Interval | Cost per cycle |
|---|---|---|
| News (55 feeds, concurrent) | 10 min | **~3s** |
| Enrich + re-analyse | only when something new arrived | ~1s |
| Prices (55 series, concurrent) | hourly | ~16s |
| Macro, calendar | daily | seconds |

Three behaviours make continuous polling sustainable rather than abusive:

- **Conditional GET.** Feeds get `If-None-Match` / `If-Modified-Since` and
  answer `304 Not Modified` when nothing has published — a few hundred bytes
  instead of a 100 KB body. This is what makes a 10-minute cadence polite.
- **Event bursts.** Within the day of a high-importance catalyst (RBI, Fed, CPI,
  EIA inventories) the news interval drops to ~2 minutes. That is when the
  stories that move markets actually land.
- **Quiet backoff.** A cycle that finds nothing stretches the next interval, up
  to 6×. A dead Sunday costs a fraction of a Wednesday afternoon, with no
  calendar logic.

Failing feeds back off on their own schedule (5 min → 20 min → 1 h → 4 h → 12 h)
instead of being retried every cycle, and a file lock stops two watchers writing
the same database.

**Why not every second?** RSS feeds publish on the order of ~15 minutes, price
bars are daily, and the analysis horizon is 3–15 days. Per-second polling would
return identical bytes thousands of times and get the IP rate-limited off every
source — it is an execution-system requirement, not a research one.

Check on it any time:

```bash
make live      # freshness_seconds, last cycle, struggling feeds
```

`freshness_seconds` is the number to alert on. If it exceeds ~3× your news
interval, the watcher is wedged or dead.

**Running it 24/7 on a spare Android phone:** see
[`deploy/termux/README.md`](deploy/termux/README.md) — `setup.sh` handles
install, boot-restart and a watchdog.

---

## Algotra compatibility

Tragent publishes on **Algotra's scale and vocabulary**, mirroring
`Algotra/backend/app/services/scoring.py`:

| Convention | Value |
|---|---|
| Scale | `100 + 15 × z(factor)` — 100 = average, 15 points = 1 std |
| `GOOD_SCORE` | 120 (strong) |
| `EXIT_SCORE` | 100 (below = weak) |
| `verdict()` | `good` / `neutral` / `bad` |
| `rating()` | Avoid < Neutral < Hold < Buy < Strong Buy at 88 / 100 / 110 / 125 |
| Caveat | Ranking signal, not a prediction — carried on every published stance |

Scores are z-scored cross-sectionally across the sectors in each pass, exactly
as Algotra z-scores across its stock universe.

Inspect the handoff payload without enabling anything:

```bash
curl localhost:8100/api/analysis/overlay
```

`app/services/algotra_bridge.py` defines the contract and **refuses every call**
while `ALGOTRA_ENABLED=false`. When you do connect it, the natural seam is
Algotra's `scoring.py`, taking Tragent's sector stance as one additional
weighted factor so the existing technical score stays independently auditable.

---

## Does it work? — read this before trusting anything below

Two different questions, two different answers.

**The mechanisms mostly hold.** `make calibrate` regresses each sector's excess
return on each driver: **91% of measurable coefficients have the sign the model
claims** (89% restricted to direct proxies). The strongest are exactly the ones
the model leans on — AI capex→US Technology (t=25.9, R²=0.71), gold→Mining
(t=25.1), crude→US Energy (t=15.7).

**The assembled ranking does not.** `make scorecard` walks forward through
history, scoring sectors using only data available on each date, then measures
the next 5/15/30 days:

```
horizon   dates   preds       IC      t   hit rate
     5d     148    1332  +0.0003   +0.0     50.0%
    15d     138    1242  -0.0617   -0.5     45.1%
    30d     123    1107  -0.2017   -1.2     41.6%
```

An information coefficient near zero means the sector ordering carried **no
predictive information**. Nothing is statistically significant in either
direction, but the ranking is certainly not demonstrated to work, and the sign
is consistently negative at longer horizons — consistent with sector momentum
mean-reverting over these windows.

**This is not being tuned away.** Flipping signs or refitting coefficients to
138 in-sample dates from one market regime would manufacture agreement and prove
nothing. The result is reported, surfaced to the agent through
`get_track_record`, and left standing.

What the test *cannot* cover: news sentiment can't be reconstructed for past
dates, so this evaluates only the price-driven half. The live system knows more.
Whether that helps is what forward tracking is for — every watcher cycle records
the day's predictions to `sector_snapshots` and grades them 15 days later. That
needs months before it means anything, which is why it starts now.

**What to take from this.** The individual mechanisms are the trustworthy part:
"rising crude pressures oil marketing margins" has economics and measurement
behind it. "Oil Marketing scores 73, therefore it underperforms" does not.

```bash
make scorecard     # the table above, plus returns by predicted stance
make calibrate     # coefficient-level evidence
```

---

## Are the coefficients real?

The driver coefficients started as reasoned priors. `make calibrate` tests the
ones that can be tested, by regressing each sector's **excess** return (sector
minus benchmark) on the driver's return — excess, because the coefficients make
a relative claim, and raw returns would just recover market beta.

Current result on ~13 months of daily data:

```
31 pairs tested · 23 significant · 91% agreement with the priors
Restricted to direct proxies (no proxy error): 89% across 9 results
```

The strongest relationships are the ones the model leans on hardest — AI capex →
US Technology (t=25.9, R²=0.71), gold → Mining (t=25.1), crude → US Energy
(t=15.7). Two priors are contradicted and are documented rather than quietly
patched.

**The priors are deliberately not refitted to this window.** Fitting them to the
same 275 days they were tested on would make the model agree with the sample by
construction and prove nothing. Instead the evidence is surfaced: every driver
carries a `supported` / `mixed` / `contradicted` / `untested` label, and the
agent sees per-coefficient status through `get_driver_detail`, so an untested
coefficient is visibly an assertion rather than a finding.

169 pairs remain untestable — Indian IT services, NBFCs, aviation and others
have no listed proxy among the tracked series. `NO_HONEST_PROXY` in
`calibration.py` names them and says why, so the gaps are explicit rather than
looking like oversights.

```bash
make calibrate                    # the table above, with contradictions explained
curl localhost:8100/api/calibration
```

---

## Rules the engine enforces

Beyond scoring, six gates run before anything is published. Each attaches a
named flag with a plain-English reason; three can force conviction down to a
0.45 ceiling. Nothing is silently deleted — it is downgraded and explained.

| Rule | Fires when | Effect |
|---|---|---|
| `thin_evidence` | A stance rests on a news-only driver with < 8 de-duplicated articles | **Downgrades** |
| `single_driver` | > 70% of a sector's score comes from one driver | **Downgrades** |
| `stale_prices` | A tracked series has no bar in 7 days | **Downgrades** |
| `price_news_divergence` | Price and news disagree by > 0.45 on a driver | Flags |
| `event_risk` | A high-importance scheduled catalyst hits within 5 days | Flags |
| `ranking_not_prediction` | Any non-neutral stance | Flags |

Thresholds live at the top of `app/analysis/rules.py` and are meant to be tuned.

---

## Data sources

All keyless by default. Price data walks a **provider chain** — Yahoo (native
futures/indices) → Nasdaq (US-listed proxy) → ECB/Frankfurter (FX) — with a
circuit breaker, so a provider that blocks your network degrades the source
rather than the run. Every stored bar records which provider served it.

Optional free keys (`FRED_API_KEY`, `EIA_API_KEY`) add US macro series and
weekly crude inventories. Without them those collectors report `skipped`, and
nothing else changes.

---

## Layout

```
app/
  collectors/   feeds, news, price providers, macro, event calendar
  nlp/          lexicon, sentiment, entities, enrichment, dedupe
  analysis/     features, drivers, scenarios, scoring, rules, engine
  agent/        tools, prompts, tool-runner loop
  api/          REST routes
  services/     pipeline orchestration, Algotra bridge (disabled)
scripts/        collect.py · report.py · ask.py · smoke_test.py
```

## API

`GET /api/health` · `/catalog` · `/analysis` · `/analysis/overlay` · `/drivers` ·
`/drivers/{key}` · `/sectors` · `/scenarios` · `/news` · `/news/themes` ·
`/series` · `/series/{key}` · `/events` · `/runs`
`POST /api/collect` · `/agent/ask` · `/agent/brief`

Interactive docs at `/docs`.

---

## Known limits

- **Sentiment is lexicon-based**, chosen so every score is auditable and free.
  It handles negation, intensity, hedging and reversal phrasing, but it will
  misread genuine sarcasm and unusual constructions. The agent layer compensates;
  the raw number does not.
- **Driver coefficients are stated priors, not fitted betas.** They encode
  mechanism, not measured elasticity. They are meant to be argued with — that is
  why each one ships with its reasoning.
- **Scenario probabilities come from momentum persistence with mean reversion**,
  not from an options surface. Treat the ranking as meaningful and the absolute
  probability as indicative.
- **India VIX and a few Yahoo-native series have no keyless fallback.** They are
  reported as `degraded`, not as errors.
- **No backtest.** Nothing here has been validated against Algotra's cost model.
