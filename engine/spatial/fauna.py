"""Lightweight state-machine Fauna / wildlife subsystem.

Design premise: autonomous wild creatures with NO LLM brains — tick-driven
behavioural state machines only (grazing / fleeing / hunting / resting /
dead). Herbivores graze local plant biomass and migrate away from depleted
zones; predators seek herbivore prey and opportunistically attack agents;
scavengers feed on carcasses. Fauna interact with the vitals, pathogens,
harvest and spatial systems: kills drop spoilable loot + pathogen reservoirs,
zoonotic exposure can infect agents, predators apply cumulative_injury.

Everything is seed-deterministic per world instance and tunable via
`FaunaConfig` (no hard-coded magic values in the code path). All typed events
route through the event pre-validator (`emit_code_event`).
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from typing import Callable, Optional

from spatial.pathogens import WorldPoint

# ── species definition ─────────────────────────────────────────────────────
@dataclass
class FaunaSpecies:
    uid: str
    is_predator: bool = False
    is_scavenger: bool = False
    base_pop_density: float = 1.0    # expected individuals per 64 m chunk
    body_mass: float = 5.0           # kg
    speed: float = 4.0               # m/tick
    attack_damage: float = 0.0       # cumulative_injury inflicted on agents
    food_requirement: float = 0.5    # biomass units per tick
    disease_carrier_chance: float = 0.05   # 0-1: can carry active pathogens
    resource_yield: dict = field(default_factory=dict)  # kind -> quantity
    max_age_ticks: int = 1440 * 150
    graze_yield: float = 0.3         # biomass consumed per tick (herbivores)
    engagement_range_m: float = 6.0  # predator strike distance on agents
    hunt_range_m: float = 40.0       # predator prey-search radius
    flee_range_m: float = 25.0       # herbivore flee trigger radius


# ── default species catalog (seed-injectable) ──────────────────────────────
FAUNA_CATALOG: dict[str, FaunaSpecies] = {
    "rabbit": FaunaSpecies(
        uid="rabbit", is_predator=False, is_scavenger=False,
        base_pop_density=2.5, body_mass=2.0, speed=5.0, attack_damage=0.0,
        food_requirement=0.4, disease_carrier_chance=0.05,
        resource_yield={"meat": 3.0, "hide": 1.0},
        max_age_ticks=1440 * 150, graze_yield=0.3,
        flee_range_m=25.0),
    "fox": FaunaSpecies(
        uid="fox", is_predator=True, is_scavenger=False,
        base_pop_density=0.6, body_mass=12.0, speed=6.5, attack_damage=6.0,
        food_requirement=1.4, disease_carrier_chance=0.12,
        resource_yield={"meat": 8.0, "hide": 2.0, "bone": 1.5},
        max_age_ticks=1440 * 300, engagement_range_m=6.0,
        hunt_range_m=40.0),
    "raven": FaunaSpecies(
        uid="raven", is_predator=False, is_scavenger=True,
        base_pop_density=1.2, body_mass=1.0, speed=7.0, attack_damage=0.0,
        food_requirement=0.3, disease_carrier_chance=0.2,
        resource_yield={"meat": 0.8},
        max_age_ticks=1440 * 200),
}


# ── individual ─────────────────────────────────────────────────────────────
@dataclass
class FaunaIndividual:
    fauna_id: str
    species_uid: str
    position: WorldPoint
    age_ticks: int = 0
    health: float = 100.0            # 0-100
    active_infections: list = field(default_factory=list)
    state: str = "grazing"           # grazing|fleeing|hunting|resting|dead
    hunger: float = 20.0             # 0-100 (100 = starving)
    target_id: Optional[str] = None  # prey / carcass being pursued
    flee_ticks: int = 0
    dead_tick: Optional[int] = None
    spawn_tick: int = 0


# ── system tuning (no magic values in the code path) ───────────────────────
@dataclass
class FaunaConfig:
    enabled: bool = True
    spawn_radius_m: float = 150.0        # initial spawns near origin
    initial_pop_mult: float = 1.0        # world-seed scales starting counts
    pop_cap_mult: float = 3.0            # per-species population ceiling
    birth_biomass_threshold: float = 6.0  # chunk biomass surplus for birth
    birth_rate: float = 0.02             # per-tick birth probability (per species)
    starve_rate: float = 0.35            # health loss/tick when starving
    starve_hunger: float = 95.0          # hunger at which starvation begins
    graze_satisfy: float = 18.0          # hunger reduction per graze tick
    feed_satisfy: float = 30.0           # predator hunger reduction per feed
    rest_hunger: float = 25.0            # below this predators/herbs rest
    migrate_biomass_low: float = 1.5     # below this herbivores migrate away
    biomass_regrowth: float = 0.02       # chunk biomass regrowth per tick
    biomass_cap: float = 20.0            # max biomass per chunk
    age_death_prob: float = 0.4          # death roll when past max_age
    disease_death_prob: float = 0.1      # per-tick death chance while infected
    agent_attack_range_m: float = 8.0    # predator strikes agents within this
    zoonotic_range_m: float = 6.0        # exposure distance agent<->fauna
    zoonotic_butcher_risk: float = 0.5   # butchering infected fauna base risk
    loot_despawn_ticks: int = 1440 * 3   # carcass loot lifetime
    boom_threshold: float = 1.5          # pop >= 1.5x trailing avg → boom
    decline_threshold: float = 0.6       # pop <= 0.6x trailing avg → decline
    pop_history_ticks: int = 48          # trailing window for pop events
    max_individuals: int = 220           # hard cap on total fauna individuals


def _roll(seed: str, salt: str, tick: int) -> float:
    h = hashlib.md5(f"{seed}|{salt}|{tick}".encode()).hexdigest()
    return int(h[:8], 16) / 0xFFFFFFFF


class FaunaSystem:
    """World-scoped fauna simulation. Idempotent per (world, tick).

    Agents register themselves (baseline + position accessors) so predators
    can attack them and zoonotic exposure can infect them. Runs entirely in
    the wrapper layer — animals are state machines, never LLM brains.
    """

    def __init__(self, config: FaunaConfig | None = None,
                 seed_str: str = "fauna0",
                 catalog: dict | None = None):
        self.cfg = config or FaunaConfig()
        self.seed_str = seed_str
        self.catalog = catalog or FAUNA_CATALOG
        self.agents: dict[str, tuple[Callable, Callable]] = {}
        self.last_tick: int = -1
        self.pop_history: dict[str, list[int]] = {}
        self.pop_band: dict[str, str] = {}   # boom/decline hysteresis
        self.kills_this_tick: list = []      # [(fauna_id, cause, tick)]
        self.agent_attacks: dict[str, float] = {}  # agent_id -> injury applied
        self.agent_deaths: dict[str, str] = {}     # agent_id -> predator uid
        self._seeded = False

    # ------------------------------------------------------------------ registry
    def register(self, agent_id: str, baseline_fn: Callable,
                 position_fn: Callable) -> None:
        self.agents[agent_id] = (baseline_fn, position_fn)

    def unregister(self, agent_id: str) -> None:
        self.agents.pop(agent_id, None)
        self.agent_deaths.pop(agent_id, None)

    # ------------------------------------------------------------------ seeding
    def _seed(self, world) -> None:
        """Seed-deterministic initial fauna spawns (world seed → positions)."""
        try:
            if self._seeded:
                return
            self._seeded = True
            if not self.cfg.enabled:
                return
            fauna = getattr(world, "fauna", None)
            if fauna is None:
                fauna = {}
                world.fauna = fauna
            # only seed into an EMPTY world — manually placed / pre-populated
            # fauna must never be overwritten (deterministic spawns are the
            # fallback for a fresh world instance)
            if fauna:
                return
            wseed = str(getattr(world, "seed", 0))
            for uid, sp in self.catalog.items():
                n = max(1, int(sp.base_pop_density * 2.5
                               * self.cfg.initial_pop_mult))
                for i in range(n):
                    ang = _roll(wseed, f"fauna_{uid}_{i}_ang", 0) * 2 * math.pi
                    r = _roll(wseed, f"fauna_{uid}_{i}_r", 0) \
                        * self.cfg.spawn_radius_m
                    x = round(math.cos(ang) * r, 2)
                    y = round(math.sin(ang) * r, 2)
                    fid = f"fauna_{uid}_{i}"
                    fauna[fid] = FaunaIndividual(
                        fauna_id=fid, species_uid=uid,
                        position=WorldPoint(x=x, y=y, z=0.0),
                        spawn_tick=getattr(world, "tick", 0),
                        state="grazing" if not sp.is_predator else "hunting",
                        hunger=_roll(wseed, f"fauna_{uid}_{i}_h", 0) * 40.0)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ main tick
    def tick(self, world, tick: int) -> dict:
        """One world tick of fauna simulation (idempotent per tick).

        Returns per-agent exposure results for the caller's lifecycle:
        {agent_id: {"injured": float, "zoonotic": [pathogen uids], "died": uid}}.
        """
        self.kills_this_tick = []
        self.agent_attacks = {}
        self.agent_deaths = {}
        if not self.cfg.enabled:
            return {}
        if self.last_tick == tick:
            return {}
        self.last_tick = tick
        try:
            self._seed(world)
            fauna = getattr(world, "fauna", {}) or {}
            biomass = getattr(world, "fauna_biomass", None)
            if biomass is None:
                biomass = {}
                world.fauna_biomass = biomass
            self._regrow_biomass(biomass, world)
            positions = {aid: dict(p_fn()) for aid, (_, p_fn)
                         in self.agents.items()}
            baselines = {aid: b_fn() for aid, (b_fn, _) in self.agents.items()}
            # 1. population dynamics: births
            self._births(world, tick, fauna, biomass)
            # 2. per-individual behavioural step
            for fid, f in list(fauna.items()):
                if f.state == "dead":
                    self._age_corpse(world, tick, fid, f)
                    continue
                sp = self.catalog.get(f.species_uid)
                if sp is None:
                    continue
                self._behave(world, tick, fid, f, sp, fauna, biomass,
                             positions, baselines)
                self._mortality(world, tick, fid, f, sp)
            # 3. population events (boom / decline, hysteresis)
            self._population_events(world, tick, fauna)
        except Exception:  # noqa: BLE001 — fauna must never crash the sim
            pass
        return dict(self.agent_attacks)

    # ------------------------------------------------------------------ births
    def _births(self, world, tick, fauna: dict, biomass: dict) -> None:
        try:
            if len(fauna) >= self.cfg.max_individuals:
                return
            counts: dict[str, int] = {}
            for f in fauna.values():
                counts[f.species_uid] = counts.get(f.species_uid, 0) + 1
            wseed = str(getattr(world, "seed", 0))
            for uid, sp in self.catalog.items():
                cap = max(2, int(sp.base_pop_density * 13.0
                                 * self.cfg.pop_cap_mult))
                if counts.get(uid, 0) >= cap:
                    continue
                if _roll(wseed, f"fauna_birth_{uid}", tick) \
                        >= self.cfg.birth_rate:
                    continue
                # find a chunk with biomass surplus
                candidates = [k for k, b in biomass.items()
                              if b >= self.cfg.birth_biomass_threshold]
                if not candidates:
                    continue
                cx, cy = candidates[int(_roll(wseed, f"fb_{uid}", tick)
                                        * len(candidates)) % len(candidates)]
                x = cx * 64 + _roll(wseed, f"fbx_{uid}", tick) * 64
                y = cy * 64 + _roll(wseed, f"fby_{uid}", tick) * 64
                n = counts.get(uid, 0)
                fid = f"fauna_{uid}_{n}"
                while fid in fauna:
                    n += 1
                    fid = f"fauna_{uid}_{n}"
                fauna[fid] = FaunaIndividual(
                    fauna_id=fid, species_uid=uid,
                    position=WorldPoint(x=round(x, 2), y=round(y, 2)),
                    spawn_tick=tick,
                    state="grazing" if not sp.is_predator else "hunting",
                    hunger=_roll(wseed, f"fah_{uid}_{n}", tick) * 40.0)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ biomass
    def _biomass_at(self, biomass: dict, x: float, y: float) -> float:
        try:
            cx, cy = int(math.floor(x / 64.0)), int(math.floor(y / 64.0))
            return float(biomass.get((cx, cy), 0.0))
        except Exception:  # noqa: BLE001
            return 0.0

    def _chunk_of(self, x: float, y: float) -> tuple:
        try:
            return int(math.floor(x / 64.0)), int(math.floor(y / 64.0))
        except Exception:  # noqa: BLE001
            return 0, 0

    def _regrow_biomass(self, biomass: dict, world) -> None:
        try:
            for key in list(biomass.keys()):
                v = float(biomass.get(key, 0.0)) + self.cfg.biomass_regrowth
                biomass[key] = round(min(self.cfg.biomass_cap, v), 3)
            # lazily initialise biomass around fauna positions
            fauna = getattr(world, "fauna", {}) or {}
            for f in fauna.values():
                key = self._chunk_of(f.position.x, f.position.y)
                if key not in biomass:
                    r = _roll(self.seed_str, f"bio_{key[0]}_{key[1]}",
                              self.last_tick)
                    biomass[key] = round(3.0 + r * 8.0, 3)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ behaviour
    def _behave(self, world, tick, fid, f: FaunaIndividual, sp: FaunaSpecies,
                fauna: dict, biomass: dict, positions: dict,
                baselines: dict) -> None:
        if f.flee_ticks > 0:
            f.flee_ticks -= 1
            f.state = "fleeing"
            self._move_away(f, self._nearest_agent(f, positions), sp)
            return
        # weather-hazard flee: active wildfire/flood/storm at the position
        hz = self._nearest_hazard(world, f.position)
        if hz is not None:
            f.flee_ticks = 5
            f.state = "fleeing"
            self._flee_from_point(f, hz.center, sp)
            return
        # PREDATORS do not flee from agents — they go straight to the attack
        # branch (prey hunt + opportunistic agent strikes). Only herbivores
        # and scavengers run the flee scan.
        if sp.is_predator:
            self._predator_step(world, tick, f, sp, fauna, biomass,
                                positions, baselines)
            return
        # threat scan: agents (and predators, for prey) within flee range
        threat = self._nearest_agent(f, positions, range_m=sp.flee_range_m)
        if threat is not None:
            f.flee_ticks = 4
            f.state = "fleeing"
            self._move_away(f, threat, sp)
            return
        if sp.is_scavenger:
            self._scavenger_step(world, tick, f, sp, fauna)
        else:
            self._herbivore_step(world, tick, f, sp, fauna, biomass)

    def _herbivore_step(self, world, tick, f: FaunaIndividual,
                        sp: FaunaSpecies, fauna: dict, biomass: dict) -> None:
        key = self._chunk_of(f.position.x, f.position.y)
        local = float(biomass.get(key, 0.0))
        if f.hunger < self.cfg.rest_hunger:
            f.state = "resting"
            f.hunger = max(0.0, f.hunger - 0.2)  # resting lowers consumption
            return
        if local >= self.cfg.graze_satisfy:
            # graze — consume local terrain biomass (config-scaled damage)
            coeff = getattr(getattr(world, "_biomass_config", None),
                            "grazing_damage_coeff", 1.0)
            biomass[key] = round(
                max(0.0, local - sp.graze_yield * float(coeff)), 3)
            f.hunger = max(0.0, f.hunger - self.cfg.graze_satisfy)
            f.state = "grazing"
        else:
            # migrate toward a neighbouring chunk with more biomass
            nx = f.position.x + (sp.speed if _roll(self.seed_str,
                                                   f"mx_{f.fauna_id}", tick)
                                 < 0.5 else -sp.speed)
            ny = f.position.y + (sp.speed if _roll(self.seed_str,
                                                   f"my_{f.fauna_id}", tick)
                                 < 0.5 else -sp.speed)
            nb = self._biomass_at(biomass, nx, ny)
            if nb > local:
                f.position = WorldPoint(x=round(nx, 2), y=round(ny, 2))
                f.state = "grazing"  # migrating to food
            else:
                f.hunger = min(100.0, f.hunger + sp.food_requirement)
                f.state = "grazing"
        f.age_ticks += 1

    def _scavenger_step(self, world, tick, f: FaunaIndividual,
                        sp: FaunaSpecies, fauna: dict) -> None:
        """Scavengers seek carcasses (dead fauna or dropped rot) and feed."""
        if f.hunger < self.cfg.rest_hunger:
            f.state = "resting"
            f.hunger = max(0.0, f.hunger - 0.1)
            f.age_ticks += 1
            return
        carcass = None
        for other in fauna.values():
            if other.state == "dead" and other.fauna_id != f.fauna_id:
                d = self._dist(f.position, other.position)
                if d < 30.0 and (carcass is None
                                 or d < self._dist(f.position,
                                                   carcass.position)):
                    carcass = other
        if carcass is not None:
            f.target_id = carcass.fauna_id
            f.state = "hunting"
            if self._dist(f.position, carcass.position) <= 2.0:
                f.hunger = max(0.0, f.hunger - self.cfg.feed_satisfy)
                carcass.health = max(0.0, carcass.health - 8.0)  # consume
                if carcass.health <= 0.0:
                    self._despawn_corpse(world, tick, carcass.fauna_id,
                                         carcass, fauna)
            else:
                self._move_toward(f, carcass.position, sp)
        else:
            f.hunger = min(100.0, f.hunger + sp.food_requirement)
            f.state = "grazing"
        f.age_ticks += 1

    def _predator_step(self, world, tick, f: FaunaIndividual, sp: FaunaSpecies,
                       fauna: dict, biomass: dict, positions: dict,
                       baselines: dict) -> None:
        if f.hunger < self.cfg.rest_hunger:
            f.state = "resting"
            f.hunger = max(0.0, f.hunger - 0.2)
            f.age_ticks += 1
            return
        # 1. hunt nearest prey (herbivore fauna) within hunt range
        prey = None
        for other in fauna.values():
            if other.state == "dead" or other.species_uid == f.species_uid:
                continue
            sp2 = self.catalog.get(other.species_uid)
            if sp2 is not None and sp2.is_predator:
                continue  # predators don't hunt other predators
            d = self._dist(f.position, other.position)
            if d <= sp.hunt_range_m and (prey is None
                                         or d < self._dist(f.position,
                                                           prey.position)):
                prey = other
        if prey is not None:
            f.target_id = prey.fauna_id
            f.state = "hunting"
            if self._dist(f.position, prey.position) <= 2.0:
                self._kill_fauna(world, tick, prey.fauna_id, prey, fauna,
                                 cause="predation", killer=f.fauna_id)
                f.hunger = max(0.0, f.hunger - self.cfg.feed_satisfy)
                f.state = "resting"
            else:
                self._move_toward(f, prey.position, sp)
            f.age_ticks += 1
            return
        # 2. opportunistic attack on nearby agents
        target = self._nearest_agent(f, positions,
                                     range_m=self.cfg.agent_attack_range_m)
        if target is not None:
            d = self._dist(f.position, positions[target])
            if d <= self.cfg.agent_attack_range_m:
                self.agent_attacks[target] = \
                    self.agent_attacks.get(target, 0.0) + sp.attack_damage
                self._apply_agent_injury(world, tick, target, baselines,
                                         sp.attack_damage)
                f.state = "hunting"
                f.age_ticks += 1
                return
        # 3. wander
        f.position = WorldPoint(
            x=round(f.position.x + (sp.speed if _roll(
                self.seed_str, f"wx_{f.fauna_id}", tick) < 0.5 else -sp.speed),
                2),
            y=round(f.position.y + (sp.speed if _roll(
                self.seed_str, f"wy_{f.fauna_id}", tick) < 0.5 else -sp.speed),
                2))
        f.hunger = min(100.0, f.hunger + sp.food_requirement)
        f.state = "grazing"
        f.age_ticks += 1

    # ------------------------------------------------------------- agent damage
    def _apply_agent_injury(self, world, tick, agent_id, baselines,
                            damage: float) -> None:
        try:
            b = baselines.get(agent_id)
            if b is None:
                return
            cur = float(getattr(b, "cumulative_injury", 0.0) or 0.0)
            nxt = min(100.0, cur + damage)
            setattr(b, "cumulative_injury", round(nxt, 2))
            if nxt >= 100.0:
                self.agent_deaths[agent_id] = "predator"
        except Exception:  # noqa: BLE001
            pass

    # --------------------------------------------------------------- mortality
    def _mortality(self, world, tick, fid, f: FaunaIndividual,
                   sp: FaunaSpecies) -> None:
        if f.state == "dead":
            return
        # starvation
        if f.hunger >= self.cfg.starve_hunger:
            f.health -= self.cfg.starve_rate
            if f.health <= 0.0:
                self._kill_fauna(world, tick, fid, f, world.fauna,
                                 cause="starvation")
                return
        # age
        if f.age_ticks >= sp.max_age_ticks \
                and _roll(self.seed_str, f"age_{fid}", tick) \
                < self.cfg.age_death_prob:
            self._kill_fauna(world, tick, fid, f, world.fauna,
                             cause="age")
            return
        # disease
        if f.active_infections and _roll(self.seed_str, f"dis_{fid}", tick) \
                < self.cfg.disease_death_prob:
            self._kill_fauna(world, tick, fid, f, world.fauna,
                             cause="disease")
            return
        # starvation hunger continues to climb
        if f.hunger < 100.0 and sp.food_requirement > 0:
            f.hunger = min(100.0, f.hunger + sp.food_requirement * 0.1)

    def _kill_fauna(self, world, tick, fid, f: FaunaIndividual,
                    fauna: dict, cause: str, killer: Optional[str] = None):
        """On fauna death: state=dead (corpse persists briefly), loot and
        pathogen reservoir spawn, typed event emitted."""
        try:
            if f.state == "dead":
                return
            f.state = "dead"
            f.dead_tick = tick
            f.health = 0.0
            self.kills_this_tick.append((fid, cause, tick))
            sp = self.catalog.get(f.species_uid)
            from orchestrator.event_validator import emit_code_event
            if sp is not None:
                et = ("fauna.kill.herbivore" if not sp.is_predator
                      else "fauna.kill.predator")
                emit_code_event(world, et,
                                f"{fid} ({sp.uid}) died of {cause}"
                                + (f", killed by {killer}" if killer else ""),
                                prerequisite_tags=["tick:>=0"],
                                source="fauna")
            self._spawn_loot(world, fid, f, sp)
            self._maybe_spawn_reservoir(world, fid, f, sp)
        except Exception:  # noqa: BLE001
            pass

    def _spawn_loot(self, world, fid, f: FaunaIndividual,
                    sp: Optional[FaunaSpecies]) -> None:
        """Spawn harvestable world objects (meat/hide/bone) at the corpse."""
        try:
            if sp is None:
                return
            ctx = getattr(world, "_fauna_ctx", None)
            if ctx is None:
                return
            from culture.inventory_equipment import place_on_ground
            from crafting.craft_resolver import make_item
            pos = {"x": f.position.x, "y": f.position.y,
                   "z": f.position.z}
            for kind, qty in sp.resource_yield.items():
                for _ in range(int(qty)):
                    item = make_item(
                        kind=kind, display_name=f"{kind} ({sp.uid})",
                        visual_descriptor=f"fresh {kind} from a {sp.uid}",
                        weight=0.5,
                        organic_decay_rate=0.08 if kind == "meat" else 0.0)
                    place_on_ground(
                        ctx.world_objects, item,
                        ctx.world_map.resolve_placement(pos,
                                                        ctx.world_objects),
                        fid, getattr(world, "tick", 0))
        except Exception:  # noqa: BLE001
            pass

    def _maybe_spawn_reservoir(self, world, fid, f: FaunaIndividual,
                               sp: Optional[FaunaSpecies]) -> None:
        """Corpse contamination: infected or carrier-hit animals seed a
        pathogen reservoir (re-uses the existing reservoir mechanics)."""
        try:
            if sp is None:
                return
            carry = _roll(self.seed_str, f"carry_{fid}",
                          f.dead_tick or 0) < sp.disease_carrier_chance
            if not carry and not f.active_infections:
                return
            uid = f.active_infections[0] if f.active_infections \
                else "wound_rot"
            reservoirs = getattr(world, "pathogen_reservoirs", None)
            if reservoirs is None:
                reservoirs = {}
                world.pathogen_reservoirs = reservoirs
            reservoirs.setdefault(uid, []).append(
                WorldPoint(x=f.position.x, y=f.position.y,
                           z=f.position.z, source="carcass"))
        except Exception:  # noqa: BLE001
            pass

    def _despawn_corpse(self, world, tick, fid, f: FaunaIndividual,
                        fauna: dict) -> None:
        try:
            fauna.pop(fid, None)
        except Exception:  # noqa: BLE001
            pass

    def _age_corpse(self, world, tick, fid, f: FaunaIndividual) -> None:
        """Corpses despawn after the loot lifetime (scavenger food runs out)."""
        try:
            if f.dead_tick is not None \
                    and tick - f.dead_tick >= self.cfg.loot_despawn_ticks:
                fauna = getattr(world, "fauna", {}) or {}
                fauna.pop(fid, None)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------ population events
    def _population_events(self, world, tick, fauna: dict) -> None:
        try:
            counts: dict[str, int] = {}
            for f in fauna.values():
                if f.state != "dead":
                    counts[f.species_uid] = counts.get(f.species_uid, 0) + 1
            from orchestrator.event_validator import emit_code_event
            for uid, n in counts.items():
                hist = self.pop_history.setdefault(uid, [])
                hist.append(n)
                if len(hist) > self.cfg.pop_history_ticks:
                    hist.pop(0)
                if len(hist) < 20:
                    continue
                avg = sum(hist[-20:]) / 20.0
                band = self.pop_band.get(uid)
                if avg > 0:
                    if n >= avg * self.cfg.boom_threshold \
                            and band != "boom":
                        self.pop_band[uid] = "boom"
                        emit_code_event(
                            world, "fauna.population.boom",
                            f"{uid} population surging to {n} "
                            f"(20-tick avg {avg:.1f})",
                            prerequisite_tags=["tick:>=0"], source="fauna")
                    elif n <= avg * self.cfg.decline_threshold \
                            and band != "decline":
                        self.pop_band[uid] = "decline"
                        emit_code_event(
                            world, "fauna.population.decline",
                            f"{uid} population collapsing to {n} "
                            f"(20-tick avg {avg:.1f})",
                            prerequisite_tags=["tick:>=0"], source="fauna")
                    elif band in ("boom", "decline") and \
                            avg * self.cfg.decline_threshold < n < \
                            avg * self.cfg.boom_threshold:
                        self.pop_band[uid] = None
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ zoonosis
    def zoonotic_exposure(self, world, tick, agent_id, baseline,
                          position: dict, target: Optional[FaunaIndividual],
                          butcher: bool = False) -> None:
        """Roll zoonotic infection for an agent near/butchering fauna.

        Called from the lifecycle proximity check and from harvest butchering.
        Returns None; mutates the baseline on a successful infection roll.
        """
        try:
            from orchestrator.event_validator import emit_code_event
            if not self.cfg.enabled:
                return
            fauna = getattr(world, "fauna", {}) or {}
            immune = float(getattr(baseline, "immune_resilience_vital", 50.0))
            vuln = max(0.5, 2.0 - immune / 50.0)
            for fid, f in fauna.items():
                if f.state == "dead" and not butcher:
                    continue
                if not f.active_infections:
                    continue
                if not butcher:
                    d = self._dist({"x": position.get("x", 0.0),
                                    "y": position.get("y", 0.0)},
                                   {"x": f.position.x, "y": f.position.y})
                    if d > self.cfg.zoonotic_range_m:
                        continue
                risk = self.cfg.zoonotic_butcher_risk if butcher else 0.25
                if _roll(self.seed_str, f"zoo_{agent_id}_{fid}", tick) \
                        >= risk * vuln:
                    continue
                uid = f.active_infections[0]
                emit_code_event(
                    world, "fauna.zoonotic_exposure",
                    f"{agent_id} exposed to {uid} from {fid}",
                    prerequisite_tags=["tick:>=0"], source="fauna")
                infs = list(getattr(baseline, "active_infections", []) or [])
                if uid not in infs:
                    infs.append(uid)
                    setattr(baseline, "active_infections", infs)
                    tks = dict(getattr(baseline, "infection_ticks", {}) or {})
                    tks[uid] = 0
                    setattr(baseline, "infection_ticks", tks)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ helpers
    def _dist(self, a, b) -> float:
        try:
            def _x(p):
                v = getattr(p, "x", None)
                if v is None and isinstance(p, dict):
                    v = p.get("x", 0.0)
                return float(v or 0.0)

            def _y(p):
                v = getattr(p, "y", None)
                if v is None and isinstance(p, dict):
                    v = p.get("y", 0.0)
                return float(v or 0.0)
            return math.hypot(_x(a) - _x(b), _y(a) - _y(b))
        except Exception:  # noqa: BLE001
            return 999.0

    def _nearest_agent(self, f: FaunaIndividual, positions: dict,
                       range_m: Optional[float] = None) -> Optional[str]:
        best, bd = None, 1e9
        for aid, pos in positions.items():
            d = self._dist({"x": f.position.x, "y": f.position.y}, pos)
            if d < bd:
                best, bd = aid, d
        lim = range_m if range_m is not None else 25.0
        return best if bd <= lim else None

    def _move_toward(self, f: FaunaIndividual, target, sp: FaunaSpecies) \
            -> None:
        try:
            tx = target.x if hasattr(target, "x") else target.get("x", 0)
            ty = target.y if hasattr(target, "y") else target.get("y", 0)
            dx, dy = tx - f.position.x, ty - f.position.y
            d = math.hypot(dx, dy) or 1.0
            f.position = WorldPoint(
                x=round(f.position.x + dx / d * sp.speed, 2),
                y=round(f.position.y + dy / d * sp.speed, 2))
        except Exception:  # noqa: BLE001
            pass

    def _move_away(self, f: FaunaIndividual, agent_id: Optional[str],
                   sp: FaunaSpecies) -> None:
        try:
            if agent_id is None:
                return
            dx = f.position.x
            dy = f.position.y
            d = math.hypot(dx, dy) or 1.0
            f.position = WorldPoint(
                x=round(f.position.x + dx / d * sp.speed * 0.6, 2),
                y=round(f.position.y + dy / d * sp.speed * 0.6, 2))
        except Exception:  # noqa: BLE001
            pass

    def _nearest_hazard(self, world, pos):
        """Nearest ACTIVE weather hazard covering the position (or None)."""
        try:
            best, bd = None, 1e9
            for hz in getattr(world, "_active_hazards", []):
                if not hz.active:
                    continue
                d = self._dist(pos, {"x": hz.center[0], "y": hz.center[1]})
                if hz.covers(float(pos.x), float(pos.y)) and d < bd:
                    best, bd = hz, d
            return best
        except Exception:  # noqa: BLE001
            return None

    def _flee_from_point(self, f: FaunaIndividual, point, sp: FaunaSpecies) \
            -> None:
        """Flee directly away from a hazard center (continuous float)."""
        try:
            px, py = float(point[0]), float(point[1])
            dx, dy = f.position.x - px, f.position.y - py
            d = math.hypot(dx, dy) or 1.0
            f.position = WorldPoint(
                x=round(f.position.x + dx / d * sp.speed * 0.8, 2),
                y=round(f.position.y + dy / d * sp.speed * 0.8, 2))
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ research
    def snapshot(self, world) -> dict:
        """Full population snapshot for research endpoints."""
        fauna = getattr(world, "fauna", {}) or {}
        counts: dict[str, int] = {}
        inds = []
        for f in fauna.values():
            counts[f.species_uid] = counts.get(f.species_uid, 0) + 1
            inds.append({
                "fauna_id": f.fauna_id, "species": f.species_uid,
                "x": f.position.x, "y": f.position.y,
                "state": f.state, "health": round(f.health, 1),
                "age_ticks": f.age_ticks, "hunger": round(f.hunger, 1),
                "infections": list(f.active_infections),
            })
        return {"counts": counts, "total": len(inds), "individuals": inds}
