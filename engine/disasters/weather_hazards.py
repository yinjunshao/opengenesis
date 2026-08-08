"""Seed-deterministic weather-disaster subsystem: wildfire, flood, severe storm.

Hazard TRIGGERS are computed from live climate factors (temperature,
precipitation, soil moisture, wind) and resolved with deterministic per-tick
rolls — the same world seed reproduces the identical disaster timeline.

Tick behaviour (runs AFTER the biomass step, BEFORE the pathogen step):
- wildfire:  burns local biomass, burns destructible world-objects, injures
             exposed agents/fauna, raises disaster.fire_index, leaves an ash
             bonus window (biomass regrowth boost) after extinction.
- flood:     washes away low-elevation loose objects, applies hypothermia to
             exposed agents/fauna, suppresses biomass during recovery.
- storm:     fatigue penalty for exposed agents, minor structural damage,
             heavy-precipitation override (narrative only).

All lifecycle events route through emit_code_event (validator-gated).
Continuous float coordinates — hazard areas are (center, radius), never
grid-locked.
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

try:
    from spatial.perception import _factor_scalar
except Exception:  # noqa: BLE001
    def _factor_scalar(world, factor_id: str, default: float = 1.0) -> float:  # type: ignore
        try:
            return float(getattr(world, factor_id, default) or default)
        except Exception:  # noqa: BLE001
            return default


@dataclass
class HazardKindConfig:
    """Per-kind hazard tuning — all numbers live here, never inline."""

    base_prob_per_tick: float
    prob_multipliers: Dict[str, float] = field(default_factory=dict)
    thresholds: Dict[str, float] = field(default_factory=dict)
    min_duration_ticks: int = 4
    max_duration_ticks: int = 16
    radius_min_m: float = 30.0
    radius_max_m: float = 60.0
    # damage / effect coefficients
    biomass_burn_rate: float = 0.0       # wildfire: fraction/tick
    object_damage_chance: float = 0.0    # wildfire/flood: per-object roll
    agent_damage: float = 0.0            # wildfire: cumulative_injury / tick
    fauna_damage: float = 0.0            # health / tick
    vital_penalty: float = 0.0           # flood: body_temp, storm: sleep_debt
    structure_risk_damage: float = 0.0   # storm: risk_score increment
    structure_lean_damage: float = 0.0   # storm: lean_angle_deg increment
    flood_level_m: float = 1.5           # flood: wash objects below this z
    fire_index_boost: float = 0.0        # wildfire: SCC factor raise per tick
    recovery_ticks: int = 0              # post-hazard recovery window
    recovery_mult: float = 1.0           # ash bonus (fire) / suppression (flood)


@dataclass
class HazardConfig:
    """Aggregate hazard tuning (all probabilities, durations, coefficients)."""

    wildfire: HazardKindConfig = field(default_factory=lambda: HazardKindConfig(
        base_prob_per_tick=0.0006,
        prob_multipliers={"drought": 4.0, "heat": 2.5},
        thresholds={"moisture_drought": 0.35, "heat": 0.70},
        min_duration_ticks=6, max_duration_ticks=24,
        radius_min_m=35.0, radius_max_m=55.0,
        biomass_burn_rate=0.35, object_damage_chance=0.30,
        agent_damage=3.0, fauna_damage=4.0,
        fire_index_boost=0.15, recovery_ticks=480, recovery_mult=1.6,
    ))
    flood: HazardKindConfig = field(default_factory=lambda: HazardKindConfig(
        base_prob_per_tick=0.0004,
        prob_multipliers={"precip": 5.0},
        thresholds={"precip_extreme": 0.65},
        min_duration_ticks=8, max_duration_ticks=30,
        radius_min_m=40.0, radius_max_m=60.0,
        object_damage_chance=0.85, fauna_damage=2.0,
        vital_penalty=8.0, flood_level_m=1.5,
        recovery_ticks=720, recovery_mult=0.20,
    ))
    storm: HazardKindConfig = field(default_factory=lambda: HazardKindConfig(
        base_prob_per_tick=0.0008,
        prob_multipliers={"precip": 4.0, "wind": 3.0},
        thresholds={"precip_extreme": 0.60, "wind_extreme": 0.60},
        min_duration_ticks=4, max_duration_ticks=16,
        radius_min_m=45.0, radius_max_m=70.0,
        vital_penalty=6.0, structure_risk_damage=0.05,
        structure_lean_damage=1.5,
    ))


class HazardInstance:
    """One active hazard: continuous float (center, radius) area of effect."""

    __slots__ = ("hazard_id", "kind", "center", "radius_m",
                 "remaining_ticks", "total_ticks", "spawn_tick")

    def __init__(self, hazard_id: str, kind: str, center: Tuple[float, float],
                 radius_m: float, duration: int, spawn_tick: int) -> None:
        self.hazard_id = hazard_id
        self.kind = kind
        self.center = center
        self.radius_m = radius_m
        self.remaining_ticks = duration
        self.total_ticks = duration
        self.spawn_tick = spawn_tick

    @property
    def active(self) -> bool:
        return self.remaining_ticks > 0

    def covers(self, x: float, y: float) -> bool:
        return math.hypot(x - self.center[0], y - self.center[1]) <= self.radius_m

    def to_dict(self) -> dict:
        return {
            "hazard_id": self.hazard_id,
            "kind": self.kind,
            "center": {"x": round(self.center[0], 1),
                       "y": round(self.center[1], 1)},
            "radius_m": round(self.radius_m, 1),
            "remaining_ticks": self.remaining_ticks,
            "total_ticks": self.total_ticks,
        }


class WeatherHazardSystem:
    """Seed-deterministic hazard lifecycle. Attached to the world as
    `world._hazard_system` (lazy); active hazards live in `world._active_hazards`."""

    def __init__(self, config: Optional[HazardConfig] = None,
                 seed_str: str = "weather0") -> None:
        self.cfg = config or HazardConfig()
        self.seed_str = seed_str
        self.last_tick: int = -1
        self._hazard_seq: int = 0
        self.exposure: Dict[str, Dict[str, float]] = {}  # aid → {kind: dmg}

    # ------------------------------------------------------------ rolls
    def _roll(self, world, kind: str, tick: int, salt: str = "") -> float:
        h = hashlib.md5(
            f"{self.seed_str}|{getattr(world, 'seed', 0)}|{kind}|{tick}|{salt}"
            .encode()).hexdigest()
        return int(h[:8], 16) / 0xFFFFFFFF

    def _spawn_center(self, world, kind: str, tick: int) -> Tuple[float, float]:
        """Deterministic continuous-float center in the world region."""
        rx = self._roll(world, kind, tick, "cx")
        ry = self._roll(world, kind, tick, "cy")
        return (round(-512.0 + rx * 1024.0, 1),
                round(-512.0 + ry * 1024.0, 1))

    # ------------------------------------------------------------ step
    def step(self, world, structures: Optional[dict] = None,
             world_objects: Optional[dict] = None,
             agent_positions: Optional[dict] = None) -> None:
        """Advance hazards one world tick (idempotent; NEVER raises)."""
        try:
            tick = int(getattr(world, "tick", 0))
            if tick <= self.last_tick:
                return
            self.last_tick = tick
            hazards = getattr(world, "_active_hazards", None)
            if hazards is None:
                hazards = []
                world._active_hazards = hazards
            self.exposure = {}

            # 1. advance + apply existing hazards
            alive: List[HazardInstance] = []
            for hz in hazards:
                if not hz.active:
                    continue
                self._apply_tick_effects(world, tick, hz, structures,
                                         world_objects, agent_positions)
                hz.remaining_ticks -= 1
                if hz.active:
                    alive.append(hz)
                else:
                    self._on_expire(world, tick, hz)
            world._active_hazards = alive

            # 2. deterministic trigger rolls
            self._maybe_spawn(world, tick, "wildfire", structures,
                              world_objects, agent_positions)
            self._maybe_spawn(world, tick, "flood", structures,
                              world_objects, agent_positions)
            self._maybe_spawn(world, tick, "storm", structures,
                              world_objects, agent_positions)
        except Exception:  # noqa: BLE001 — hazards must never crash the sim
            pass

    # ------------------------------------------------------------ triggers
    def _kind_prob(self, world, kind: str) -> float:
        cfg = getattr(self.cfg, kind)
        p = cfg.base_prob_per_tick
        moisture = _factor_scalar(world, "ecology.soil_moisture", 0.5)
        precip = _factor_scalar(world, "climate.precipitation", 0.5)
        temp = _factor_scalar(world, "climate.temperature", 0.5)
        wind = _factor_scalar(world, "climate.wind", 0.4)
        if kind == "wildfire":
            if moisture < cfg.thresholds.get("moisture_drought", 0.35):
                p *= cfg.prob_multipliers.get("drought", 1.0)
            if temp >= cfg.thresholds.get("heat", 0.70):
                p *= cfg.prob_multipliers.get("heat", 1.0)
        elif kind == "flood":
            if precip >= cfg.thresholds.get("precip_extreme", 0.65):
                p *= cfg.prob_multipliers.get("precip", 1.0)
        elif kind == "storm":
            if precip >= cfg.thresholds.get("precip_extreme", 0.60):
                p *= cfg.prob_multipliers.get("precip", 1.0)
            if wind >= cfg.thresholds.get("wind_extreme", 0.60):
                p *= cfg.prob_multipliers.get("wind", 1.0)
        return p

    def _maybe_spawn(self, world, tick: int, kind: str,
                     structures, world_objects, agent_positions) -> None:
        cfg = getattr(self.cfg, kind)
        prob = self._kind_prob(world, kind)
        if prob <= 0:
            return
        roll = self._roll(world, kind, tick)
        if roll >= prob:
            return
        # spawn: deterministic center, radius and duration
        cx, cy = self._spawn_center(world, kind, tick)
        r = cfg.radius_min_m + self._roll(world, kind, tick, "rad") * (
            cfg.radius_max_m - cfg.radius_min_m)
        dur = cfg.min_duration_ticks + int(self._roll(world, kind, tick,
                                                      "dur") * (
            cfg.max_duration_ticks - cfg.min_duration_ticks))
        self._hazard_seq += 1
        hz = HazardInstance(f"haz_{kind}_{self._hazard_seq:04d}", kind,
                            (cx, cy), round(r, 1), dur, tick)
        world._active_hazards.append(hz)
        ev = {
            "wildfire": ("disaster.wildfire.ignited",
                         "A wildfire ignites amid dry, hot conditions — "
                         "flames spread across the terrain."),
            "flood": ("disaster.flood.begin",
                      "Torrential rains flood the lowlands — water "
                      "sweeps across the region."),
            "storm": ("disaster.storm.begin",
                      "A severe storm lashes the region with rain and "
                      "high winds."),
        }[kind]
        self._emit(world, ev[0], ev[1])
        self._apply_tick_effects(world, tick, hz, structures,
                                 world_objects, agent_positions)

    # ------------------------------------------------------------ effects
    def _apply_tick_effects(self, world, tick: int, hz: HazardInstance,
                            structures, world_objects,
                            agent_positions) -> None:
        cfg = getattr(self.cfg, hz.kind)
        cx, cy = hz.center
        # fauna damage (world-owned)
        for fid, f in list(getattr(world, "fauna", {}).items()):
            if f.state == "dead":
                continue
            if not hz.covers(float(f.position.x), float(f.position.y)):
                continue
            if cfg.fauna_damage > 0:
                f.health = max(0.0, float(getattr(f, "health", 100.0))
                               - cfg.fauna_damage)
            # fauna flee is handled in the fauna behaviour step (hazard scan)
        # agent exposure bookkeeping (lifecycle applies vital/injury effects)
        for aid, pos in (agent_positions or {}).items():
            px, py = pos if isinstance(pos, (tuple, list)) else \
                (pos.get("x", 0.0), pos.get("y", 0.0))
            if hz.covers(float(px), float(py)):
                self.exposure.setdefault(aid, {})[hz.kind] = cfg.agent_damage
        # world-object damage / wash-away
        for uid, obj in list((world_objects or {}).items()):
            p = obj.position
            if not hz.covers(float(p.get("x", 0.0)), float(p.get("y", 0.0))):
                continue
            if hz.kind == "wildfire":
                if cfg.object_damage_chance > 0 and self._roll(
                        world, "burn", tick, uid) < cfg.object_damage_chance:
                    world_objects.pop(uid, None)
                    self._emit(world, "disaster.wildfire.burned",
                               f"A {getattr(obj.item, 'visual_descriptor', 'object')} "
                               f"on the ground is consumed by the fire.")
            elif hz.kind == "flood":
                z = float(p.get("z", 0.0) or 0.0)
                if z < cfg.flood_level_m:
                    world_objects.pop(uid, None)
                    self._emit(world, "disaster.flood.washed",
                               "Rising floodwaters wash a ground object away.")
        # structures (storm: minor damage to simple built structures)
        if hz.kind == "storm":
            for uid, st in list((structures or {}).items()):
                p = st.position
                if not hz.covers(float(p.get("x", 0.0)),
                                 float(p.get("y", 0.0))):
                    continue
                risk = float(getattr(st, "structural_risk_score", 0.0) or 0.0)
                st.structural_risk_score = min(1.0, risk + cfg.structure_risk_damage)
                lean = float(getattr(st, "lean_angle_deg", 0.0) or 0.0)
                st.lean_angle_deg = min(90.0, lean + cfg.structure_lean_damage)
                self._emit(world, "disaster.storm.damage",
                           f"The storm batters {st.display_name} — "
                           f"its frame creaks under the wind.")
        # wildfire: burn local biomass + raise fire_index SCC factor
        if hz.kind == "wildfire":
            store = getattr(world, "fauna_biomass", None)
            if store:
                for (cxk, cyk), b in list(store.items()):
                    ox, oy = cxk * 64.0 + 32.0, cyk * 64.0 + 32.0
                    if not hz.covers(ox, oy):
                        continue
                    store[(cxk, cyk)] = round(
                        max(0.0, float(b or 0.0) * (1.0 - cfg.biomass_burn_rate)),
                        3)
            if cfg.fire_index_boost > 0:
                self._raise_fire_index(world, cfg.fire_index_boost)
        # periodic sub-events (throttled — never event spam)
        if tick % 24 == 0:
            sub = {
                "wildfire": ("disaster.wildfire.burning",
                             "Smoke and flame consume the landscape."),
                "flood": ("disaster.flood.sweeping",
                          "Floodwaters spread across the lowlands."),
                "storm": ("disaster.storm.raging",
                          "Wind and rain batter the region."),
            }[hz.kind]
            self._emit(world, sub[0], sub[1])

    def _on_expire(self, world, tick: int, hz: HazardInstance) -> None:
        cfg = getattr(self.cfg, hz.kind)
        if hz.kind == "wildfire":
            # ash bonus window: biomass regrowth boosted for recovery window
            world._biomass_hazard_bonus = {
                "until": tick + cfg.recovery_ticks, "mult": cfg.recovery_mult}
            self._emit(world, "disaster.wildfire.extinguished",
                       "The wildfire burns out; ash fertilises the soil.")
        elif hz.kind == "flood":
            # recovery period: biomass suppressed while water recedes
            world._biomass_flood_suppress = {
                "until": tick + cfg.recovery_ticks, "mult": cfg.recovery_mult}
            self._emit(world, "disaster.flood.receded",
                       "Floodwaters recede, leaving sodden ground behind.")
        else:
            self._emit(world, "disaster.storm.passed",
                       "The severe storm passes; the winds die down.")

    def _raise_fire_index(self, world, boost: float) -> None:
        try:
            rt = world.spec.runtimes.get("disaster.fire_index")
            if rt is None or not hasattr(rt, "states"):
                return
            cur = float(rt.states.get("final", rt.states.get("value", 0.0)) or 0.0)
            rt.states["final"] = round(min(1.0, cur + boost), 4)
        except Exception:  # noqa: BLE001
            pass

    def _emit(self, world, event_type: str, narrative: str) -> None:
        try:
            from orchestrator.event_validator import emit_code_event
            emit_code_event(world, event_type, narrative,
                            prerequisite_tags=["tick:>=0"], source="disaster")
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------ queries
    def hazards_at(self, world, x: float, y: float) -> List[HazardInstance]:
        return [hz for hz in getattr(world, "_active_hazards", [])
                if hz.covers(float(x), float(y))]

    def zone_text(self, world, position: dict) -> str:
        """Perception line for an agent inside a hazard radius ("" if none)."""
        lines = []
        for hz in self.hazards_at(world, float(position.get("x", 0.0)),
                                  float(position.get("y", 0.0))):
            text = {
                "wildfire": "You are inside an active wildfire zone; "
                            "smoke surrounds you.",
                "flood": "You are inside a flood zone; rising water "
                         "surrounds you.",
                "storm": "You are caught in a severe storm; wind and rain "
                         "lash at you.",
            }[hz.kind]
            lines.append(f"- {text}")
        return "\n".join(lines)

    def summary(self, world) -> List[dict]:
        return [hz.to_dict() for hz in getattr(world, "_active_hazards", [])]
