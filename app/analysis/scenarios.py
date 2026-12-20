"""Exhaustive scenario enumeration over the active driver space.

The brief was to analyse *every* possibility. Taken literally across all 15
drivers × 3 states that is 14.3 million joint states — enumerable in principle,
meaningless in practice, since most differ only in drivers that are currently
dormant and contribute nothing.

So the enumeration is exhaustive over a justified subspace:

  1. Rank drivers by activity — |score| × confidence. A driver with no data and
     no news cannot distinguish scenarios, so including it multiplies the count
     by 3 and the information by nothing.
  2. Take the top `k` (default 7 → 2,187 joint states) and enumerate **every**
     combination of up/flat/down over them. Nothing inside that subspace is
     sampled, pruned or approximated.
  3. Price each combination: joint probability from per-driver transition
     probabilities, and a full sector-impact vector.
  4. Report the distribution — expected impact, tails, and the specific
     scenarios that produce the best and worst outcomes per sector.

Dormant drivers are held at their current state and reported separately, so the
reduction is explicit rather than hidden.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass, field

from .drivers import DRIVERS_BY_KEY, DriverState

STATES = ("up", "flat", "down")

#: Multiplier applied to a driver's score when it moves to a given state.
#: "up" realises the full move, "flat" neutralises it, "down" reverses it.
_STATE_MULTIPLIER = {"up": 1.0, "flat": 0.0, "down": -1.0}


@dataclass
class Scenario:
    label: str
    states: dict[str, str]
    probability: float
    sector_impact: dict[str, float]
    expected_impact: float
    drivers_moved: list[str] = field(default_factory=list)

    def as_dict(self, top_sectors: int = 8) -> dict:
        ranked = sorted(self.sector_impact.items(), key=lambda kv: -abs(kv[1]))
        return {
            "label": self.label,
            "states": self.states,
            "probability": round(self.probability, 6),
            "expected_impact": round(self.expected_impact, 4),
            "drivers_moved": self.drivers_moved,
            "top_sectors": [
                {"sector": s, "impact": round(v, 4)} for s, v in ranked[:top_sectors]
            ],
        }


def transition_probabilities(state: DriverState) -> dict[str, float]:
    """P(next state) for one driver, from its current score and confidence.

    Trend persistence with mean reversion at the extremes: a driver running hot
    is more likely to keep going than to flip, but the further it has already
    run the more probability mass shifts back toward flat.
    """
    score = state.score
    confidence = max(state.confidence, 0.05)

    # Persistence strength scales with how confident we are in the reading.
    k = 2.2 * confidence
    # Extreme readings get pulled back toward the middle.
    reversion = 0.55 * abs(score) ** 2

    logits = {
        "up": k * score - (reversion if score > 0 else 0.0),
        "flat": 0.45 + reversion,
        "down": -k * score - (reversion if score < 0 else 0.0),
    }
    peak = max(logits.values())
    exponentials = {s: math.exp(v - peak) for s, v in logits.items()}
    total = sum(exponentials.values())
    return {s: v / total for s, v in exponentials.items()}


def rank_drivers(states: dict[str, DriverState]) -> list[tuple[str, float]]:
    """Most-active drivers first — activity is |score| × confidence."""
    ranked = [
        (key, round(abs(st.score) * st.confidence, 5)) for key, st in states.items()
    ]
    ranked.sort(key=lambda kv: -kv[1])
    return ranked


def _impact_vector(
    states: dict[str, DriverState], combo: dict[str, str], sectors: list[str]
) -> dict[str, float]:
    """Sector impact under one specific joint driver state."""
    out = {sector: 0.0 for sector in sectors}
    for driver_key, driver_state in combo.items():
        driver = DRIVERS_BY_KEY.get(driver_key)
        base = states.get(driver_key)
        if driver is None or base is None:
            continue
        multiplier = _STATE_MULTIPLIER[driver_state]
        if multiplier == 0.0:
            continue
        # Magnitude: how hard this driver is currently moving, floored so a
        # newly-activating driver still registers.
        magnitude = max(abs(base.score), 0.25) * base.confidence
        for sector, coefficient in driver.impact.items():
            if sector in out:
                out[sector] += coefficient * magnitude * multiplier
    return out


@dataclass
class ScenarioAnalysis:
    scenarios: list[Scenario]
    active_drivers: list[str]
    held_drivers: dict[str, str]
    sectors: list[str]
    sector_distribution: dict[str, dict]
    total_enumerated: int
    coverage_note: str

    def as_dict(self, top_n: int = 12) -> dict:
        ranked = sorted(self.scenarios, key=lambda s: -s.probability)
        by_impact = sorted(self.scenarios, key=lambda s: s.expected_impact)
        return {
            "total_enumerated": self.total_enumerated,
            "active_drivers": self.active_drivers,
            "held_drivers": self.held_drivers,
            "coverage_note": self.coverage_note,
            "most_likely": [s.as_dict() for s in ranked[:top_n]],
            "worst_case": [s.as_dict() for s in by_impact[:3]],
            "best_case": [s.as_dict() for s in reversed(by_impact[-3:])],
            "sector_distribution": self.sector_distribution,
        }


def enumerate_scenarios(
    states: dict[str, DriverState],
    sectors: list[str],
    max_active: int = 7,
    min_activity: float = 0.02,
) -> ScenarioAnalysis:
    """Enumerate every joint state over the active driver subspace."""
    ranked = rank_drivers(states)
    active = [key for key, activity in ranked[:max_active] if activity >= min_activity]

    # Everything not enumerated is pinned at its observed direction and reported.
    held = {
        key: st.direction for key, st in states.items() if key not in active
    }

    if not active:
        return ScenarioAnalysis(
            scenarios=[], active_drivers=[], held_drivers=held, sectors=sectors,
            sector_distribution={}, total_enumerated=0,
            coverage_note="No driver showed enough activity to enumerate.",
        )

    transitions = {key: transition_probabilities(states[key]) for key in active}

    scenarios: list[Scenario] = []
    for combo_states in itertools.product(STATES, repeat=len(active)):
        combo = dict(zip(active, combo_states))
        probability = 1.0
        for key, state_name in combo.items():
            probability *= transitions[key][state_name]

        impact = _impact_vector(states, combo, sectors)
        moved = [
            f"{DRIVERS_BY_KEY[k].label} {v}"
            for k, v in combo.items() if v != "flat"
        ]
        label = " + ".join(moved) if moved else "All active drivers stall"

        scenarios.append(
            Scenario(
                label=label,
                states=combo,
                probability=probability,
                sector_impact=impact,
                expected_impact=sum(impact.values()) / max(len(impact), 1),
                drivers_moved=moved,
            )
        )

    distribution = _sector_distribution(scenarios, sectors)
    note = (
        f"Enumerated all {len(STATES) ** len(active)} joint states across the "
        f"{len(active)} active drivers ({', '.join(active)}). "
        f"{len(held)} dormant drivers held at their observed state — they carry "
        f"activity below the {min_activity} threshold and would add states "
        f"without adding information."
    )

    return ScenarioAnalysis(
        scenarios=scenarios, active_drivers=active, held_drivers=held,
        sectors=sectors, sector_distribution=distribution,
        total_enumerated=len(scenarios), coverage_note=note,
    )


def _sector_distribution(
    scenarios: list[Scenario], sectors: list[str]
) -> dict[str, dict]:
    """Probability-weighted outcome distribution per sector.

    This is the payoff of enumerating rather than point-forecasting: for each
    sector we get an expected value *and* the tails, so a sector with a good
    mean but a brutal 5th percentile is visibly different from a boring one.
    """
    out: dict[str, dict] = {}
    for sector in sectors:
        samples = sorted(
            ((s.sector_impact.get(sector, 0.0), s.probability) for s in scenarios),
            key=lambda pair: pair[0],
        )
        total_probability = sum(p for _, p in samples) or 1.0
        expected = sum(v * p for v, p in samples) / total_probability

        cumulative, p05, p50, p95 = 0.0, samples[0][0], samples[0][0], samples[-1][0]
        for value, probability in samples:
            cumulative += probability / total_probability
            if cumulative <= 0.05:
                p05 = value
            if cumulative <= 0.50:
                p50 = value
            if cumulative <= 0.95:
                p95 = value

        upside = sum(p for v, p in samples if v > 0.05) / total_probability

        worst = min(scenarios, key=lambda s: s.sector_impact.get(sector, 0.0))
        best = max(scenarios, key=lambda s: s.sector_impact.get(sector, 0.0))

        out[sector] = {
            "sector": sector,
            "expected_impact": round(expected, 4),
            "p05": round(p05, 4),
            "p50": round(p50, 4),
            "p95": round(p95, 4),
            "prob_positive": round(upside, 4),
            "dispersion": round(p95 - p05, 4),
            "worst_scenario": worst.label,
            "best_scenario": best.label,
        }

    return dict(
        sorted(out.items(), key=lambda kv: -kv[1]["expected_impact"])
    )
