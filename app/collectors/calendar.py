"""The forward calendar: what is scheduled to move markets, and when.

These are *computed* from known recurrence rules rather than scraped, so the
calendar works offline and never breaks on a site redesign. It covers the
recurring catalysts for all four markets we track plus the global crude complex.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Event
from .base import CollectorResult


@dataclass(frozen=True)
class Recurring:
    key: str
    name: str
    region: str
    importance: str
    affects: tuple[str, ...]
    #: "weekly:<weekday>" (0=Mon) | "monthly:<day>" | "monthly_nth:<weekday>:<n>"
    rule: str
    notes: str = ""


RECURRING: list[Recurring] = [
    # ── Global energy ─────────────────────────────────────────────────
    Recurring("eia_stocks", "EIA weekly crude inventories", "us", "high",
              ("crude", "energy"), "weekly:2",
              "Wednesday 10:30 ET. Largest scheduled weekly mover of WTI."),
    Recurring("baker_hughes", "Baker Hughes US rig count", "us", "medium",
              ("crude", "energy"), "weekly:4",
              "Friday. Leading indicator of US shale supply."),
    Recurring("opec_mmr", "OPEC Monthly Oil Market Report", "global", "high",
              ("crude", "energy"), "monthly:12",
              "Demand/supply balance revisions."),
    Recurring("iea_omr", "IEA Oil Market Report", "global", "high",
              ("crude", "energy"), "monthly:15", ""),

    # ── United States ─────────────────────────────────────────────────
    Recurring("us_cpi", "US CPI inflation", "us", "high",
              ("rates", "dollar", "inflation"), "monthly:12",
              "Drives Fed expectations, the dollar, and global risk appetite."),
    Recurring("us_nfp", "US non-farm payrolls", "us", "high",
              ("rates", "dollar"), "monthly_nth:4:1",
              "First Friday of the month."),
    Recurring("us_ppi", "US PPI", "us", "medium", ("inflation", "rates"), "monthly:14", ""),
    Recurring("us_retail_sales", "US retail sales", "us", "medium",
              ("growth", "rates"), "monthly:16", ""),
    Recurring("fomc", "US FOMC rate decision", "us", "high",
              ("rates", "dollar", "gold"), "monthly_nth:2:3",
              "Approximate — FOMC meets 8x/year, not monthly. Verify the exact date."),

    # ── India ─────────────────────────────────────────────────────────
    Recurring("india_cpi", "India CPI inflation", "india", "high",
              ("inflation", "rates_india"), "monthly:12", ""),
    Recurring("india_wpi", "India WPI inflation", "india", "medium",
              ("inflation", "rates_india"), "monthly:14", ""),
    Recurring("india_iip", "India industrial production (IIP)", "india", "medium",
              ("growth",), "monthly:12", ""),
    Recurring("rbi_mpc", "RBI monetary policy (MPC)", "india", "high",
              ("rates_india", "rupee"), "monthly_nth:4:1",
              "Approximate — MPC meets bi-monthly. Verify the exact date."),
    Recurring("india_trade", "India monthly trade balance", "india", "medium",
              ("rupee", "crude"), "monthly:15",
              "Oil is ~25% of India's import bill — crude feeds straight through."),
    Recurring("nse_expiry", "NSE monthly F&O expiry", "india", "medium",
              ("volatility",), "monthly_nth:3:-1",
              "Last Thursday — elevated intraday volatility."),

    # ── Singapore ─────────────────────────────────────────────────────
    Recurring("sg_cpi", "Singapore CPI", "singapore", "medium",
              ("inflation",), "monthly:23", ""),
    Recurring("sg_nodx", "Singapore non-oil domestic exports (NODX)", "singapore", "high",
              ("growth", "trade"), "monthly:17",
              "The cleanest read on Asian trade momentum."),
    Recurring("mas_policy", "MAS monetary policy statement", "singapore", "high",
              ("sgd", "rates"), "monthly_nth:0:2",
              "Approximate — MAS reviews semi-annually (Apr/Oct). Verify."),

    # ── Malaysia ──────────────────────────────────────────────────────
    Recurring("my_cpi", "Malaysia CPI", "malaysia", "medium", ("inflation",), "monthly:24", ""),
    Recurring("bnm_opr", "Bank Negara OPR decision", "malaysia", "high",
              ("ringgit", "rates"), "monthly_nth:3:1",
              "Approximate — BNM meets 6x/year. Verify."),
    Recurring("mpob_palm", "MPOB palm oil stocks", "malaysia", "medium",
              ("palm_oil", "softs"), "monthly:10",
              "Drives plantation names and the ringgit's commodity link."),

    # ── China (spillover into all four) ───────────────────────────────
    Recurring("china_pmi", "China official PMI", "global", "high",
              ("growth", "metals", "crude"), "monthly:1",
              "Sets the tone for industrial metals and Asian risk appetite."),
]


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date | None:
    """n-th `weekday` of the month; n=-1 means the last one."""
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    days = [first + timedelta(days=offset + 7 * i) for i in range(6)]
    days = [d for d in days if d.month == month]
    if not days:
        return None
    try:
        return days[-1] if n == -1 else days[n - 1]
    except IndexError:
        return None


def _occurrences(rule: str, start: date, end: date) -> list[date]:
    kind, _, rest = rule.partition(":")
    out: list[date] = []

    if kind == "weekly":
        weekday = int(rest)
        cursor = start + timedelta(days=(weekday - start.weekday()) % 7)
        while cursor <= end:
            out.append(cursor)
            cursor += timedelta(days=7)

    elif kind == "monthly":
        day = int(rest)
        year, month = start.year, start.month
        while date(year, month, 1) <= end:
            try:
                candidate = date(year, month, day)
            except ValueError:  # e.g. day 31 in February
                candidate = None
            if candidate and start <= candidate <= end:
                out.append(candidate)
            month = month % 12 + 1
            year = year + 1 if month == 1 else year

    elif kind == "monthly_nth":
        weekday_s, _, n_s = rest.partition(":")
        weekday, n = int(weekday_s), int(n_s)
        year, month = start.year, start.month
        while date(year, month, 1) <= end:
            candidate = _nth_weekday(year, month, weekday, n)
            if candidate and start <= candidate <= end:
                out.append(candidate)
            month = month % 12 + 1
            year = year + 1 if month == 1 else year

    return out


def collect_calendar(db: Session, horizon_days: int = 90) -> CollectorResult:
    """Materialise the next `horizon_days` of scheduled catalysts."""
    result = CollectorResult(name="calendar")
    today = date.today()
    end = today + timedelta(days=horizon_days)

    have = {
        (key, day)
        for key, day in db.execute(select(Event.key, Event.date)).all()
    }

    for rec in RECURRING:
        for occurrence in _occurrences(rec.rule, today, end):
            iso = occurrence.isoformat()
            result.fetched += 1
            if (rec.key, iso) in have:
                result.skipped += 1
                continue
            db.add(
                Event(
                    key=rec.key, name=rec.name, date=iso, region=rec.region,
                    importance=rec.importance, affects=list(rec.affects), notes=rec.notes,
                )
            )
            have.add((rec.key, iso))
            result.stored += 1
    db.flush()

    result.details["rules"] = len(RECURRING)
    result.details["horizon_days"] = horizon_days
    return result
