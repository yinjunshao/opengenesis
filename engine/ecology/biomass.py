"""Terrain seasonal biomass cycle subsystem.

Per-chunk wild-plant biomass driven by the CALIBRATED seasonal envelope
(formulas.season_mult / season_window), modulated by precipitation and
soil moisture (drought suppression), with per-tick decay and typed events:

    biomass.growth_surge | biomass.winter_dieback |
    biomass.depleted    | biomass.drought_stress

Integration contract (additive, NEVER breaks other subsystems):
- The biomass store IS `world.fauna_biomass` (dict[(cx, cy), float]) — the
  SAME chunk-keyed dict fauna grazing already reads/writes, so the existing
  herbivore birth hysteresis and starvation/migration logic automatically
  key off seasonal biomass. Grazing subtraction gets `grazing_damage_coeff`.
- `tick_biomass` runs AFTER the climate factor step and BEFORE the fauna
  tick (idempotent per world tick; NEVER raises).
- Initial distribution is seed-deterministic per (world.seed, chunk).
- All events route through emit_code_event (validator-gated).
"""
from __future__ import annotations

import math
import hashlib
from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple

try:
    from spatial.perception import _factor_scalar
except Exception:  # noqa: BLE001 — never hard-fail on import order
    def _factor_scalar(world, factor_id: str, default: float = 1.0) -> float:  # type: ignore
        try:
            return float(getattr(world, factor_id, default) or default)
        except Exception:  # noqa: BLE001
            return default


def season_mult(day: int) -> float:
    """Calibrated growing-season envelope 0..1 (northern hemisphere)."""
    return 0.5 + 0.5 * math.sin(2 * math.pi * (int(day) - 80) / 365.0)


def season_name(day: int) -> str:
    """Coarse season label from day-of-year (for typed events)."""
    d = int(day) % 365
    if 60 <= d <= 151:
        return "spring"
    if 152 <= d <= 243:
        return "summer"
    if 244 <= d <= 334:
        return "autumn"
    return "winter"


@dataclass
class BiomassConfig:
    """All tunables live here — no hard-coded magic values elsewhere."""

    baseline_biomass: float = 40.0        # per-chunk mean at seed time
    per_chunk_variance: float = 0.35      # seed distribution spread (±)
    min_biomass: float = 0.0
    max_biomass: float = 100.0
    growth_rate: float = 0.012            # fractional growth per tick
    decay_rate: float = 0.004             # fractional decay per tick
    # calibrated seasonal registry (spring>summer>autumn>>winter) — layered
    # ON TOP of the continuous season_mult envelope
    seasonal_multipliers: Dict[str, float] = field(default_factory=lambda: {
        "spring": 1.35, "summer": 1.50, "autumn": 0.85, "winter": 0.25})
    drought_threshold: float = 0.35       # moisture below → drought stress
    drought_suppression_factor: float = 0.25   # growth multiplier when dry
    depleted_threshold: float = 2.0       # biomass ≤ → biomass.depleted
    surge_threshold: float = 1.30         # combined seasonal growth mult ≥ → surge
    grazing_damage_coeff: float = 1.0     # multiplies fauna graze subtraction
    forage_yield: float = 1.0             # wild-plant units granted per forage
    forage_consumption: float = 2.0       # biomass subtracted per forage
    forage_min_biomass: float = 5.0       # below → forage rejected (depleted)


class BiomassSystem:
    """Per-chunk seasonal biomass. Attached to the world as
    `world._biomass_system` (lazy); the store is `world.fauna_biomass`."""

    def __init__(self, config: Optional[BiomassConfig] = None,
                 seed_str: str = "biomass0") -> None:
        self.cfg = config or BiomassConfig()
        self.seed_str = seed_str
        self.last_tick: int = -1
        self._seeded: bool = False
        # bookkeeping for edge-triggered events
        self._prev: Dict[Tuple[int, int], float] = {}
        self.meta: dict = {"season": "spring", "drought": False, "avg": 0.0}

    # ------------------------------------------------------------- seeding
    def _roll(self, world, cx: int, cy: int) -> float:
        """Deterministic per (world.seed, chunk) roll in [0, 1)."""
        h = hashlib.md5(
            f"{self.seed_str}|{getattr(world, 'seed', 0)}|{cx}|{cy}".encode()
        ).hexdigest()
        return int(h[:8], 16) / 0xFFFFFFFF

    def seed_biomass(self, world) -> Dict[Tuple[int, int], float]:
        """Seed-deterministic initial distribution over a chunk region."""
        store = getattr(world, "fauna_biomass", None)
        if store is None:
            store = {}
            world.fauna_biomass = store
        c = self.cfg
        # deterministic region: chunks [-12..12]^2 (25x25 = 625 chunks)
        for cx in range(-12, 13):
            for cy in range(-12, 13):
                if (cx, cy) in store:
                    continue
                r = self._roll(world, cx, cy)
                spread = 1.0 + c.per_chunk_variance * (2.0 * r - 1.0)
                store[(cx, cy)] = round(
                    max(c.min_biomass, min(c.max_biomass,
                                           c.baseline_biomass * spread)), 2)
        self._seeded = True
        self._prev = dict(store)
        return store

    def chunk_biomass(self, world, cx: int, cy: int) -> float:
        store = getattr(world, "fauna_biomass", None)
        if not store:
            self.seed_biomass(world)
            store = world.fauna_biomass
        return float(store.get((cx, cy), 0.0))

    # --------------------------------------------------------------- step
    def tick_biomass(self, world) -> None:
        """Per-tick seasonal growth/decay + typed events (NEVER raises)."""
        try:
            tick = int(getattr(world, "tick", 0))
            if tick <= self.last_tick:
                return
            self.last_tick = tick
            c = self.cfg
            store = getattr(world, "fauna_biomass", None)
            if store is None:
                self.seed_biomass(world)
                store = world.fauna_biomass
            if not self._seeded:
                self.seed_biomass(world)

            day = tick // 1440 if getattr(world, "tick", 0) >= 0 else 0
            sm = season_mult(day)
            season = season_name(day)
            # climate modulation
            precip = _factor_scalar(world, "climate.precipitation", 0.5)
            moisture = _factor_scalar(world, "ecology.soil_moisture", 0.5)
            drought = moisture < c.drought_threshold or precip < 0.15
            season_m = c.seasonal_multipliers.get(season, 1.0)
            growth_mult = sm * season_m * (
                c.drought_suppression_factor if drought else 1.0)
            # post-hazard recovery modifiers (set by the weather-hazard
            # system): ash bonus boosts regrowth; flood suppresses it
            ash = getattr(world, "_biomass_hazard_bonus", None)
            if ash and tick < ash.get("until", 0):
                growth_mult *= float(ash.get("mult", 1.0))
            fs = getattr(world, "_biomass_flood_suppress", None)
            if fs and tick < fs.get("until", 0):
                growth_mult *= float(fs.get("mult", 1.0))

            day_boundary = (tick % 1440) == 0
            surged = False
            for key, b in list(store.items()):
                if b is None or b <= 0:
                    continue
                nb = b * (1.0 + c.growth_rate * growth_mult)
                nb = nb * (1.0 - c.decay_rate)
                nb = round(max(c.min_biomass,
                               min(c.max_biomass, nb)), 3)
                store[key] = nb
                if growth_mult >= c.surge_threshold and nb > b:
                    surged = True
            # drought stress / winter dieback / depleted / growth surge —
            # throttled to day boundaries (never event-spam per tick)
            if day_boundary:
                from orchestrator.event_validator import emit_code_event
                if drought:
                    emit_code_event(
                        world, "biomass.drought_stress",
                        f"Dry conditions suppress plant regrowth across the "
                        f"region (soil moisture {moisture:.2f}).",
                        prerequisite_tags=["tick:>=0"], source="biomass")
                if season == "winter" and sm < 0.25:
                    emit_code_event(
                        world, "biomass.winter_dieback",
                        "Winter dieback: wild-plant biomass falls to its "
                        "annual low as frost sets in.",
                        prerequisite_tags=["tick:>=0"], source="biomass")
                if surged:
                    emit_code_event(
                        world, "biomass.growth_surge",
                        f"A {season} growth surge: wild plants flourish "
                        f"across the terrain.",
                        prerequisite_tags=["tick:>=0"], source="biomass")
            # edge-triggered depletion (any tick, per chunk)
            if self._prev:
                from orchestrator.event_validator import emit_code_event
                for (cx, cy), b in store.items():
                    if b <= c.depleted_threshold < self._prev.get((cx, cy), 0):
                        emit_code_event(
                            world, "biomass.depleted",
                            f"Plant biomass depleted in terrain region "
                            f"({cx},{cy}) — little wild food remains.",
                            prerequisite_tags=["tick:>=0"], source="biomass")
                self._prev = dict(store)
            vals = [b for b in store.values() if b is not None]
            self.meta = {
                "season": season,
                "season_mult": round(sm, 3),
                "drought": bool(drought),
                "precip": round(precip, 3),
                "moisture": round(moisture, 3),
                "avg": round(sum(vals) / len(vals), 2) if vals else 0.0,
            }
        except Exception:  # noqa: BLE001 — biomass must never crash the sim
            pass

    # -------------------------------------------------------------- forage
    def forage(self, world, position: dict) -> Tuple[bool, float]:
        """Agent forage attempt at a world position.

        Returns (ok, biomass_after). On success the local chunk biomass is
        reduced by forage_consumption. NEVER raises.
        """
        try:
            c = self.cfg
            cx = int(float(position.get("x", 0.0)) // 64.0)
            cy = int(float(position.get("y", 0.0)) // 64.0)
            store = getattr(world, "fauna_biomass", None)
            if store is None:
                self.seed_biomass(world)
                store = world.fauna_biomass
            b = float(store.get((cx, cy), 0.0))
            if b < c.forage_min_biomass:
                return False, b
            nb = round(max(c.min_biomass, b - c.forage_consumption), 3)
            store[(cx, cy)] = nb
            return True, nb
        except Exception:  # noqa: BLE001
            return False, 0.0

    def summary(self, world, limit: int = 200) -> list[dict]:
        """Bounded chunk biomass summary for research export."""
        store = getattr(world, "fauna_biomass", None)
        if not store:
            self.seed_biomass(world)
            store = world.fauna_biomass
        out = [{"cx": int(k[0]), "cy": int(k[1]), "value": float(v)}
               for k, v in sorted(store.items(), key=lambda kv: -kv[1])]
        return out[:limit]
