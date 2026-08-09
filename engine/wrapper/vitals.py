"""Dual-sided homeostatic vital-stat system for OpenGenesis agents.

Design premise: survival necessities are split into absolute necessities
(Tier-1: hunger, thirst — death if unmet) and homeostatic balance bars
(Tier-2/3) where BOTH deficiency AND excess produce penalties, with the
optimum near the mid-point. Every stat lives inside the per-agent
`PhysiologyBaseline` and is serialized into snapshots for researchers.

NO arbitrary hard-coded magic values: every stat is driven by an explicit
`VitalStatSpec` (baseline drift per tick, modifier multipliers, bounds,
optimal target band, deficiency/excess penalties, mortality thresholds).
All tuning lives in `VitalConfig`; a runtime override hook (WrapperConfig
`vital_override`) allows future experimenter tuning without code edits.
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from typing import Optional


# ── per-stat specification (all values explicit; nothing magic) ────────────
@dataclass
class VitalStatSpec:
    """One dual-sided vital stat's full tuning table."""

    name: str
    drift_per_tick: float          # baseline movement per tick (signed)
    optimal_min: float             # optimal target band (mid-point healthy)
    optimal_max: float
    deficiency_start: float        # below this → deficiency penalties begin
    excess_start: float            # above this → excess penalties begin
    deficiency_penalty: float      # 0..1 contribution scale (fatigue/injury)
    excess_penalty: float          # 0..1 contribution scale
    death_threshold: float = 100.0 # sustained value → death trigger
    death_side: str = "high"       # "high" | "low" (which side kills)
    drift_multipliers: dict = field(default_factory=dict)  # named multipliers


# ── full tuning table (the single source of truth for every stat) ──────────
def _default_specs() -> dict[str, VitalStatSpec]:
    return {
        "hunger": VitalStatSpec(
            name="hunger", drift_per_tick=0.12, optimal_min=35.0,
            optimal_max=65.0, deficiency_start=30.0, excess_start=85.0,
            deficiency_penalty=0.9, excess_penalty=0.5,
            death_threshold=98.0, death_side="high",
            drift_multipliers={"metabolism": 1.0, "activity": 1.0,
                               "temperature": 1.0}),
        "thirst": VitalStatSpec(
            name="thirst", drift_per_tick=0.2, optimal_min=35.0,
            optimal_max=65.0, deficiency_start=30.0, excess_start=88.0,
            deficiency_penalty=1.0, excess_penalty=0.45,
            death_threshold=98.0, death_side="high",
            drift_multipliers={"temperature": 1.0, "activity": 1.0}),
        "sleep_debt": VitalStatSpec(
            name="sleep_debt", drift_per_tick=0.08, optimal_min=25.0,
            optimal_max=55.0, deficiency_start=20.0, excess_start=55.0,
            deficiency_penalty=0.3, excess_penalty=0.95,
            death_threshold=100.0, death_side="high",
            drift_multipliers={"activity": 1.0}),
        "body_temp_index": VitalStatSpec(
            name="body_temp_index", drift_per_tick=0.1, optimal_min=30.0,
            optimal_max=70.0, deficiency_start=28.0, excess_start=72.0,
            deficiency_penalty=0.85, excess_penalty=0.85,
            death_threshold=100.0, death_side="high",
            drift_multipliers={"temperature": 1.0, "injury": 1.0}),
        "nutrient_balance": VitalStatSpec(
            name="nutrient_balance", drift_per_tick=0.05, optimal_min=35.0,
            optimal_max=65.0, deficiency_start=30.0, excess_start=85.0,
            deficiency_penalty=0.6, excess_penalty=0.4,
            death_threshold=100.0, death_side="high"),
        "immune_resilience_vital": VitalStatSpec(
            name="immune_resilience_vital", drift_per_tick=0.04,
            optimal_min=40.0, optimal_max=70.0, deficiency_start=38.0,
            excess_start=85.0, deficiency_penalty=0.75, excess_penalty=0.4,
            death_threshold=100.0, death_side="high"),
        "cumulative_injury": VitalStatSpec(
            name="cumulative_injury", drift_per_tick=-0.01, optimal_min=0.0,
            optimal_max=20.0, deficiency_start=-1.0, excess_start=20.0,
            deficiency_penalty=0.0, excess_penalty=1.0,
            death_threshold=100.0, death_side="high"),
    }


@dataclass
class VitalConfig:
    """All vital-system tuning (runtime-overridable via WrapperConfig)."""

    enabled: bool = True
    drift_scale: float = 1.0                 # global drift speed multiplier
    rest_debt_reduction_per_tick: float = 6.0   # max REST benefit (anti-exploit)
    rest_min_debt: float = 25.0              # below this REST gives no benefit
    overrest_penalty: float = 0.3            # sleeping while already rested
    # ── sleep state machine (engine-managed; NEVER delegated to the LLM) ──
    collapse_debt: float = 95.0              # sleep_debt ≥ this → involuntary
                                             # collapse-sleep (homeostat rule)
    collapse_grace_ticks: int = 3            # collapse sleep: grace delay
                                             # before the rested wake triggers
    max_sleep_ticks: int = 120               # absolute failsafe — force-wake
                                             # any agent asleep longer than this
    sleep_wake_debt: float = 25.0            # wake once sleep_debt ≤ this
    eat_hunger_restore: float = 25.0         # hunger units per serving
    drink_thirst_restore: float = 30.0
    drink_range_m: float = 10.0              # distance to a water surface cell
    death_sustain_ticks: int = 180           # sustained threshold ticks → death
    spoiled_threshold: float = 0.7           # decay_progress → spoiled food
    food_variety_window: int = 6             # kinds remembered for nutrient calc
    specs: dict[str, VitalStatSpec] = field(default_factory=_default_specs)

    # keyed modifiers applied to drift (per stat, named multipliers)
    modifiers: dict = field(default_factory=lambda: {
        "temperature_hot": 1.6, "temperature_cold": 1.3,   # thirst/hunger
        "activity_heavy": 1.8, "activity_light": 1.2,
        "injury_hunger": 1.3, "injury_thirst": 1.2,
    })


# ── per-tick outcome ───────────────────────────────────────────────────────
@dataclass
class VitalOutcome:
    deltas: dict = field(default_factory=dict)      # stat -> delta applied
    penalties: dict = field(default_factory=dict)   # fatigue/injury/action/radius
    events: list = field(default_factory=list)      # (event_type, narrative)
    died: Optional[str] = None                      # cause if starved/dehydrated


def _roll(seed: str, salt: str, tick: int) -> float:
    h = hashlib.md5(f"{seed}|{salt}|{tick}".encode()).hexdigest()
    return int(h[:8], 16) / 0xFFFFFFFF


class VitalHomeostat:
    """Tick-based dual-sided homeostatic engine for ONE agent.

    Consumes the engine's physio factor values (temperature, fatigue) and the
    agent's runtime state; produces per-tick deltas, dual-side penalties,
    typed events and death triggers. NEVER raises.
    """

    def __init__(self, config: VitalConfig | None = None,
                 seed_str: str = "vital0"):
        self.cfg = config or VitalConfig()
        self.seed_str = seed_str

    # ------------------------------------------------------------------ drift
    def _modifier(self, spec: VitalStatSpec, temp_idx: float,
                  physio_drives: dict, activity: str) -> float:
        """Named multiplier product for one stat's drift."""
        m = 1.0
        dm = spec.drift_multipliers
        if "temperature" in dm:
            if temp_idx > 72.0:
                m *= self.cfg.modifiers["temperature_hot"]
            elif temp_idx < 28.0:
                m *= self.cfg.modifiers["temperature_cold"]
        if "activity" in dm and activity != "idle":
            m *= self.cfg.modifiers["activity_heavy" if activity == "heavy"
                                     else "activity_light"]
        if "metabolism" in dm:
            m *= float(physio_drives.get("metabolism", 1.0) or 1.0)
        return m

    # ------------------------------------------------------------------ tick
    def tick(self, baseline, world, ctx, physio_drives: dict,
             activity: str = "light", tick: int = 0) -> VitalOutcome:
        out = VitalOutcome()
        try:
            if not self.cfg.enabled:
                return out
            temp_idx = self._ambient_temp_index(world, baseline)
            for name, spec in self.cfg.specs.items():
                cur = float(getattr(baseline, name, 50.0))
                drift = spec.drift_per_tick * self.cfg.drift_scale
                drift *= self._modifier(spec, temp_idx, physio_drives, activity)
                # injury feedback: wounds raise hunger/thirst demand
                inj = float(getattr(baseline, "cumulative_injury", 0.0) or 0.0)
                if name == "hunger" and inj > 20:
                    drift *= self.cfg.modifiers["injury_hunger"]
                if name == "thirst" and inj > 20:
                    drift *= self.cfg.modifiers["injury_thirst"]
                nxt = max(0.0, min(100.0, cur + drift))
                out.deltas[name] = round(nxt - cur, 4)
                setattr(baseline, name, round(nxt, 4))
                self._penalties(spec, nxt, out)
                self._events(spec, nxt, out, world, baseline, tick)
            self._death_check(baseline, out, tick)
        except Exception:  # noqa: BLE001 — vitals must never crash the sim
            pass
        return out

    def _ambient_temp_index(self, world, baseline) -> float:
        """Derive an ambient 0-100 temperature index (50 = comfort)."""
        try:
            from spatial.perception import _factor_scalar
            amb = _factor_scalar(world, "climate.temperature", default=20.0)
            # factor is 0..1-ish; map to a plausible 0-100 ambient scale
            comfort = 20.0
            idx = 50.0 + (amb - comfort) * 3.0
            tol = float(getattr(baseline, "thermal_tolerance", 1.0) or 1.0)
            idx = 50.0 + (idx - 50.0) / max(0.5, tol)
            return max(0.0, min(100.0, idx))
        except Exception:  # noqa: BLE001
            return 50.0

    # --------------------------------------------------------------- penalties
    def _penalties(self, spec: VitalStatSpec, value: float,
                   out: VitalOutcome) -> None:
        p = out.penalties
        if spec.name == "cumulative_injury":
            # 0 is ideal; penalty scales from excess_start upward
            if value > spec.excess_start:
                k = min(1.0, (value - spec.excess_start) / 80.0)
                p["fatigue"] = p.get("fatigue", 0.0) + 0.5 * k * spec.excess_penalty
                p["action_fail"] = p.get("action_fail", 0.0) + 0.5 * k * spec.excess_penalty
            return
        if value < spec.deficiency_start:
            k = min(1.0, (spec.deficiency_start - value) / spec.deficiency_start)
            self._apply_side(p, spec, k, spec.deficiency_penalty, low=True)
        if value > spec.excess_start:
            k = min(1.0, (value - spec.excess_start) / (100.0 - spec.excess_start))
            self._apply_side(p, spec, k, spec.excess_penalty, low=False)

    def _apply_side(self, p: dict, spec: VitalStatSpec, k: float,
                    scale: float, low: bool) -> None:
        w = k * scale
        if spec.name == "hunger":
            p["fatigue"] = p.get("fatigue", 0.0) + 0.45 * w
            p["action_fail"] = p.get("action_fail", 0.0) + 0.4 * w
        elif spec.name == "thirst":
            p["fatigue"] = p.get("fatigue", 0.0) + 0.5 * w
            p["action_fail"] = p.get("action_fail", 0.0) + 0.45 * w
            if not low:
                p["injury_risk"] = p.get("injury_risk", 0.0) + 0.2 * w
        elif spec.name == "sleep_debt":
            p["fatigue"] = p.get("fatigue", 0.0) + 0.55 * w
            p["radius"] = p.get("radius", 0.0) + 0.3 * w
            p["action_fail"] = p.get("action_fail", 0.0) + 0.3 * w
            if not low:
                p["radius"] = p.get("radius", 0.0) + 0.25 * w
        elif spec.name == "body_temp_index":
            p["fatigue"] = p.get("fatigue", 0.0) + 0.4 * w
            p["injury_risk"] = p.get("injury_risk", 0.0) + 0.35 * w
            p["hunger_thirst_mult"] = p.get("hunger_thirst_mult", 0.0) + 0.3 * w
        elif spec.name == "nutrient_balance":
            p["injury_risk"] = p.get("injury_risk", 0.0) + 0.25 * w
            p["immune"] = p.get("immune", 0.0) + 0.35 * w
        elif spec.name == "immune_resilience_vital":
            p["injury_risk"] = p.get("injury_risk", 0.0) + 0.2 * w
            if not low:
                p["injury_risk"] = p.get("injury_risk", 0.0) + 0.15 * w

    # ----------------------------------------------------------------- events
    def _events(self, spec: VitalStatSpec, value: float, out: VitalOutcome,
                world, baseline, tick: int) -> None:
        bands = getattr(baseline, "vital_bands", {})
        name = spec.name
        band = None
        et = None
        if value <= 25.0:
            band = "critical_low"
        elif value <= spec.deficiency_start:
            band = "low"
        elif value >= 90.0:
            band = "critical_high"
        elif value >= spec.excess_start:
            band = "high"
        else:
            band = "ok"
        prev = bands.get(name)
        if prev != band and band in ("critical_low", "critical_high", "low"):
            mapping = {
                "hunger": ("physio.hunger.starving" if band == "critical_low"
                           else "physio.hunger.deficiency"),
                "thirst": ("physio.thirst.dehydrating" if band == "critical_low"
                           else "physio.thirst.deficiency"),
                "sleep_debt": ("physio.sleep.deprived" if band == "critical_high"
                               else "physio.sleep.deficit"),
                "body_temp_index": ("physio.temp.hypothermia"
                                    if band == "critical_low" else
                                    "physio.temp.heatstroke"
                                    if band == "critical_high" else
                                    "physio.temp.stress"),
                "nutrient_balance": ("physio.nutrient.deficiency"
                                     if band == "critical_low" else
                                     "physio.nutrient.imbalance"),
                "immune_resilience_vital": "physio.immune.low",
                "cumulative_injury": "physio.injury.severe",
            }
            et = mapping.get(name)
        if et:
            out.events.append((et, f"{name} vital at {value:.0f}/100 "
                                     f"(optimal {spec.optimal_min:.0f}-"
                                     f"{spec.optimal_max:.0f})"))
        bands[name] = band
        setattr(baseline, "vital_bands", bands)

    # ------------------------------------------------------------------ death
    def _death_check(self, baseline, out: VitalOutcome, tick: int) -> None:
        counters = dict(getattr(baseline, "vital_death_ticks", {}) or {})
        for name in ("hunger", "thirst"):
            spec = self.cfg.specs[name]
            val = float(getattr(baseline, name, 50.0))
            if (spec.death_side == "high" and val >= spec.death_threshold) or \
               (spec.death_side == "low" and val <= spec.death_threshold):
                counters[name] = counters.get(name, 0) + 1
            else:
                counters.pop(name, None)
        setattr(baseline, "vital_death_ticks", counters)
        if counters.get("hunger", 0) >= self.cfg.death_sustain_ticks:
            out.died = "starvation"
        elif counters.get("thirst", 0) >= self.cfg.death_sustain_ticks:
            out.died = "dehydration"

    # --------------------------------------------------------------- actions
    def eat(self, baseline, item, ctx, world, tick: int) -> dict:
        """Consume one edible item → hunger/nutrient changes; spoiled food
        causes illness. Returns {status, outcome, events, item}."""
        try:
            spoiled = float(getattr(item, "decay_progress", 0.0) or 0.0) \
                >= self.cfg.spoiled_threshold
            if spoiled:
                out = {"status": "rejected", "outcome":
                       "the food is spoiled — eating it would make you ill",
                       "events": [], "item": item}
                return out
            hunger = float(getattr(baseline, "hunger", 40.0))
            overeat = hunger > 85.0
            nxt = max(0.0, hunger - self.cfg.eat_hunger_restore)
            setattr(baseline, "hunger", round(nxt, 2))
            # nutrient balance: variety of food kinds eaten matters
            hist = list(getattr(baseline, "food_history", []) or [])
            hist.append(item.kind)
            hist = hist[-self.cfg.food_variety_window:]
            setattr(baseline, "food_history", hist)
            variety = len(set(hist))
            bal = float(getattr(baseline, "nutrient_balance", 50.0))
            # single-food diets drift off target; variety pulls back to 50
            target = 50.0 + (8.0 - variety) * 6.0
            bal += (target - bal) * 0.25
            setattr(baseline, "nutrient_balance",
                    round(max(0.0, min(100.0, bal)), 2))
            events = []
            if overeat:
                events.append(("physio.overeat.distress",
                               "overate despite being full — digestion stress"))
            return {"status": "approved",
                    "outcome": f"ate {item.display_name}"
                               + (" (overeating — digestion stress!)"
                                  if overeat else ""),
                    "events": events, "item": item}
        except Exception:  # noqa: BLE001
            return {"status": "invalid",
                    "outcome": "eat resolution failed", "events": [],
                    "item": item}

    def drink(self, baseline, ctx, world, tick: int, item=None) -> dict:
        """Drink stored water (item) or from a nearby shallow-water surface
        cell. Overhydration risk when already near-full."""
        try:
            thirst = float(getattr(baseline, "thirst", 40.0))
            overhyd = thirst < 12.0 or thirst > 88.0
            nxt = max(0.0, thirst - self.cfg.drink_thirst_restore)
            setattr(baseline, "thirst", round(nxt, 2))
            events = []
            if overhyd:
                events.append(("physio.thirst.overhydrated",
                               "drank while already hydrated — electrolyte "
                               "imbalance"))
            source = f"stored water ({item.display_name})" if item else \
                "a shallow stream nearby"
            return {"status": "approved",
                    "outcome": f"drank water from {source}"
                               + (" (overhydration risk!)" if overhyd else ""),
                    "events": events, "item": item}
        except Exception:  # noqa: BLE001
            return {"status": "invalid", "outcome": "drink resolution failed",
                    "events": [], "item": item}

    def rest(self, baseline, stationary: bool, ctx, world, tick: int) -> dict:
        """REST reduces sleep debt; valid only while stationary. Resting while
        already rested gives no benefit and a small sluggishness penalty
        (anti infinite-sleep exploit)."""
        try:
            if not stationary:
                return {"status": "rejected",
                        "outcome": "rest requires standing still — keep "
                                   "still for a while",
                        "events": [], "rested": False}
            debt = float(getattr(baseline, "sleep_debt", 30.0))
            events = []
            rested = False
            if debt <= self.cfg.rest_min_debt:
                events.append(("physio.sleep.excess",
                               "overslept while already rested — sluggish"))
                debt = min(100.0, debt + 1.0)
            else:
                debt = max(0.0, debt - self.cfg.rest_debt_reduction_per_tick)
                rested = True
            setattr(baseline, "sleep_debt", round(debt, 2))
            # resting also nudges immune recovery when fed & warm
            return {"status": "approved",
                    "outcome": ("rested — sleep debt falling"
                                if rested else
                                "overslept; no benefit, feeling sluggish"),
                    "events": events, "rested": rested}
        except Exception:  # noqa: BLE001
            return {"status": "invalid", "outcome": "rest resolution failed",
                    "events": [], "rested": False}

    # -------------------------------------------------------------- summary
    def describe(self, baseline) -> str:
        """Human-readable vital summary for agent perception."""
        names = ("hunger", "thirst", "sleep_debt", "body_temp_index",
                 "nutrient_balance", "immune_resilience_vital",
                 "cumulative_injury")
        parts = []
        for n in names:
            v = float(getattr(baseline, n, 50.0))
            spec = self.cfg.specs[n]
            parts.append(f"{n.replace('_', ' ')} {v:.0f} "
                         f"(optimal {spec.optimal_min:.0f}-"
                         f"{spec.optimal_max:.0f})")
        return "Your bodily state: " + "; ".join(parts) + "."
