"""Simulation context: the shared wiring hub for spatial / culture / crafting.

One SimulationContext is bound per World (WeakKeyDictionary singleton) so all
agents on the same world automatically share: the WorldMap, the CultureRegistry,
the ground world_objects store, the other-agents' public-state registry, the
PerceptionEngine and the CraftResolver — plus the 3D extensions: infinite
terrain, vertical structures, physics (ballistics/propulsion) and the research
registry — no explicit wiring needed by callers.
"""
from __future__ import annotations

import json
import os
import weakref
from dataclasses import dataclass, field
from typing import Optional

from crafting.craft_resolver import CraftResolver
from culture.culture_registry import CultureRegistry
from research.research_registry import ResearchRegistry
from simulation.schemas import AgentPublicState, StructureInstance, WorldObject
from spatial.perception import PerceptionEngine, _factor_scalar
from spatial.physics import PhysicsResolver
from spatial.terrain import (
    SURFACE_BOG,
    SURFACE_DEEP_WATER,
    SURFACE_DRY_SOIL,
    SURFACE_MUD,
    SURFACE_QUICKSAND,
    SURFACE_ROCK,
    SURFACE_SAND,
    SURFACE_SHALLOW_WATER,
    TerrainChunkSystem,
)
from spatial.world_map import WorldMap


def _hash_scalar(seed: str, salt: str, tick: int) -> float:
    """Deterministic [0,1) scalar from (seed, salt, tick) — wildlife rolls."""
    import hashlib
    h = hashlib.md5(f"{seed}|{salt}|{tick}".encode()).hexdigest()
    return int(h[:8], 16) / 0xFFFFFFFF


@dataclass
class SimulationContext:
    """Shared per-world state for the spatial/culture/crafting subsystems."""

    world_map: WorldMap
    culture: CultureRegistry
    # ground object store: uid -> WorldObject (item + float position). The
    # world_objects field from the data model (uid -> item reference) is
    # realized here as WorldObject entries so perception can read positions.
    world_objects: dict[str, WorldObject] = field(default_factory=dict)
    # public observable agent states: agent_id -> AgentPublicState
    agents_public: dict[str, AgentPublicState] = field(default_factory=dict)
    perception: Optional[PerceptionEngine] = None
    craft_resolver: Optional[CraftResolver] = None
    # ── 3D extensions ──
    terrain: Optional[TerrainChunkSystem] = None
    # vertical stackable structures: uid -> StructureInstance
    structures: dict[str, StructureInstance] = field(default_factory=dict)
    physics: Optional[PhysicsResolver] = None
    research: Optional[ResearchRegistry] = None
    # per-world-instance identity: hex seed string (isolates concurrent worlds)
    world_seed: str = ""
    # INTERNAL (never on the wire): agent_id -> set of item KINDS held, updated
    # each tick by the lifecycle — consumed by the orchestrator event
    # validator (prerequisite tag agent.inventory:KIND). Quantities/uid are
    # not tracked here; this is a private-internal summary for validation only.
    agent_inventory_kinds: dict[str, set] = field(default_factory=dict)
    # idempotence guard: physics steps at most once per world tick
    _last_physics_tick: int = -1
    _last_physics_events: list = field(default_factory=list)
    _last_damage_tick: int = -1
    _last_wildlife_tick: int = -1
    _last_fauna_tick: int = -1

    def ensure_perception(self) -> PerceptionEngine:
        if self.perception is None:
            self.perception = PerceptionEngine(self.world_map, self.culture)
        return self.perception

    def ensure_craft_resolver(self, orchestrator=None) -> CraftResolver:
        if self.craft_resolver is None:
            self.craft_resolver = CraftResolver(orchestrator=orchestrator)
        return self.craft_resolver

    def ensure_research(self) -> ResearchRegistry:
        if self.research is None:
            self.research = ResearchRegistry()
        return self.research

    def ensure_physics(self) -> PhysicsResolver:
        if self.physics is None:
            self.physics = PhysicsResolver(self.world_map.terrain,
                                           self.ensure_research())
        return self.physics

    def register_public(self, pub: AgentPublicState) -> None:
        self.agents_public[pub.agent_id] = pub

    # ------------------------------------------------------------------ tick
    def step_physics(self, world) -> list[dict]:
        """Advance all projectiles/crafts — at most once per world tick.

        Called from the per-agent lifecycle tick flow; the tick guard makes
        it a no-op for the 2nd/3rd agent of the same tick.
        """
        tick = int(getattr(world, "tick", 0))
        if tick <= self._last_physics_tick:
            return []
        self._last_physics_tick = tick
        try:
            self._last_physics_events = self.ensure_physics().step(
                world, self.structures, self.agents_public)
        except Exception:  # noqa: BLE001
            self._last_physics_events = []
        return self._last_physics_events

    # ------------------------------------------------------------------ damage
    def step_structures(self, world, orchestrator=None) -> list[dict]:
        """Storm/earthquake damage pass on structures (semantic mutation).

        Detects severe `disaster.stormgen` / `disaster.seismicity` conditions
        (factor threshold OR matching world events), samples each structure's
        structural_risk_score, and on failure MUTATES SEMANTIC PARAMETERS —
        no mesh geometry: lean_angle_deg increases, feature intensity grows,
        and a partial collapse (top floor dropped) triggers when risk is
        extreme. Damage is written to the observations audit. NEVER raises;
        idempotent per world tick.
        """
        tick = int(getattr(world, "tick", 0))
        if tick <= self._last_damage_tick or not self.structures:
            return []
        self._last_damage_tick = tick
        try:
            storm = _factor_scalar(world, "disaster.stormgen", default=0.0)
            quake = _factor_scalar(world, "disaster.seismicity", default=0.0)
            # world-event trigger (engine events carry factor ids + types)
            for ev in getattr(world, "events", []) or []:
                text = (str(ev.get("event_type", "")) + " "
                        + str(ev.get("factor_id", "")) + " "
                        + str(ev.get("narrative", ""))).lower()
                if "storm" in text or "wind" in text:
                    storm = max(storm, 0.75)
                if "earthquake" in text or "seismic" in text or "quake" in text:
                    quake = max(quake, 0.75)
            severity = max(storm, quake)
            if severity < 0.7:
                return []
            events = []
            for st in list(self.structures.values()):
                risk = self._sample_risk(st, world, orchestrator)
                # survival rule: only very solid structures (risk < 0.25)
                # shrug off a mild (< 0.9) storm; everything else takes damage
                if severity < 0.9 and risk < 0.25:
                    continue
                ev = self._mutate_structure(st, world, severity,
                                            storm=storm, quake=quake)
                if ev:
                    events.append(ev)
            return events
        except Exception:  # noqa: BLE001 — damage must never crash the sim
            return []

    def _sample_risk(self, st, world, orchestrator) -> float:
        """Orchestrator samples the structure's risk (LLM) with deterministic
        fallback derived from semantic parameters."""
        try:
            if orchestrator is not None and hasattr(orchestrator,
                                                    "sample_structure_risk"):
                sampled = orchestrator.sample_structure_risk(st, world)
                if sampled is not None:
                    return max(0.0, min(1.0, sampled))
        except Exception:  # noqa: BLE001
            pass
        base = st.structural_risk_score
        lean = st.lean_angle_deg / 90.0 * 0.35
        tall = (len(st.floors) / 12.0) * 0.25
        return max(0.0, min(1.0, base * 0.6 + lean + tall))

    def _mutate_structure(self, st, world, severity, storm=0.0,
                          quake=0.0) -> dict:
        """Semantic-parameter mutation on failure (no mesh involved)."""
        import hashlib
        tick = int(getattr(world, "tick", 0))
        jitter = (int(hashlib.md5(f"{self.world_seed}{st.uid}{tick}".encode())
                      .hexdigest(), 16) % 100) / 100.0
        cause = "storm" if storm >= quake else "earthquake"
        # worsen lean (storm tilts; quake wobbles direction)
        st.lean_angle_deg = round(min(90.0, st.lean_angle_deg + 2.0 + 4.0 * severity), 2)
        st.lean_direction_deg = round((st.lean_direction_deg + 15.0 * (jitter - 0.5)) % 360.0, 2)
        # enlarge features (holes, openings)
        for f in st.custom_features:
            f.intensity = round(min(5.0, f.intensity * (1.1 + 0.2 * severity)), 3)
            f.width = round(min(6.0, f.width * (1.05 + 0.1 * severity)), 3)
        st.structural_risk_score = round(min(1.0, st.structural_risk_score + 0.12), 3)
        collapsed = False
        if st.structural_risk_score > 0.8 and len(st.floors) > 1:
            # partial collapse: drop the top floor
            st.floors.pop()
            st.height_m = round(max(1.0, st.height_m - 3.0), 3)
            collapsed = True
        # audit event (observations dataset)
        rec = {
            "kind": "structure_damage",
            "tick": tick,
            "cause": cause,
            "severity": round(severity, 3),
            "structure_uid": st.uid,
            "collapsed": collapsed,
            "semantic_after": {
                "lean_angle_deg": st.lean_angle_deg,
                "lean_direction_deg": st.lean_direction_deg,
                "structural_risk_score": st.structural_risk_score,
                "floors": len(st.floors),
                "height_m": st.height_m,
                "features": [f.model_dump() for f in st.custom_features],
            },
        }
        try:
            out = getattr(world, "output_dir", None) or "."
            os.makedirs(out, exist_ok=True)
            with open(os.path.join(out, "observations.jsonl"), "a",
                      encoding="utf-8") as fh:
                fh.write(json.dumps(rec, default=str) + "\n")
        except Exception:  # noqa: BLE001
            pass
        return {"type": "structure_damage", "cause": cause, "uid": st.uid,
                "collapsed": collapsed, "lean_angle_deg": st.lean_angle_deg}

    # ------------------------------------------------------------------ surfaces
    def _step_surfaces(self, world, tick: int, precip: float) -> None:
        """Climate-driven surface transitions (drought dries, rain floods).

        Deterministic per (seed, cell, day). Water sources in depressions
        recede in drought and refill under rain; mud/bog/quicksand dry out
        toward dry_soil in droughts and re-wet under heavy rain.
        """
        try:
            if self.terrain is None:
                return
            day = int(tick) // 1440
            drought = precip < 0.25
            wet = precip > 0.75
            if not drought and not wet:
                return  # moderate climate → no transitions
            for (cx, cy), rows in self.terrain.all_loaded_surfaces().items():
                for i in range(8):
                    for j in range(8):
                        cell = rows[i][j]
                        mat = cell.surface_material
                        roll = _hash_scalar(
                            self.world_seed, f"{cx}_{cy}_{i}_{j}", day)
                        if drought:
                            # shallow water recedes → mud; wetlands dry out
                            if mat == SURFACE_SHALLOW_WATER and roll < 0.5:
                                self._mutate(cell, SURFACE_MUD, 0.4, 0.35)
                            elif mat == SURFACE_MUD and roll < 0.4:
                                self._mutate(cell, SURFACE_DRY_SOIL, 0.1, 0.8)
                            elif mat == SURFACE_BOG and roll < 0.45:
                                self._mutate(cell, SURFACE_MUD, 0.3, 0.3)
                            elif mat == SURFACE_QUICKSAND and roll < 0.3:
                                self._mutate(cell, SURFACE_MUD, 0.3, 0.3)
                        elif wet:
                            # rainfall re-wets: dry → mud; mud → bog;
                            # depressions fill back to shallow water
                            if mat == SURFACE_DRY_SOIL and roll < 0.25:
                                self._mutate(cell, SURFACE_MUD, 0.3, 0.3)
                            elif mat == SURFACE_MUD and roll < 0.3:
                                self._mutate(cell, SURFACE_BOG, 0.6, 0.15)
                            elif mat == SURFACE_BOG and roll < 0.2 \
                                    and cell.material_depth > 0.5:
                                self._mutate(cell, SURFACE_SHALLOW_WATER,
                                             0.6, 0.1)
        except Exception:  # noqa: BLE001 — surface transitions never crash
            pass

    def _mutate(self, cell, material: str, depth: float, drainage: float):
        """Rewrite one SurfaceCell's material + properties."""
        cell.surface_material = material
        cell.material_depth = round(depth, 2)
        props = cell.material_properties
        props["drainage"] = drainage
        props["viscosity"] = 0.0
        props["sink_risk"] = 0.0
        props["impassable"] = material == SURFACE_DEEP_WATER
        props["walk_cost_mult"] = {
            SURFACE_MUD: 2.0, SURFACE_BOG: 2.6, SURFACE_QUICKSAND: 3.5,
            SURFACE_SHALLOW_WATER: 3.0, SURFACE_ROCK: 1.4,
        }.get(material, 1.0)

    # ------------------------------------------------------------------ biomass
    def step_biomass(self, world) -> None:
        """Seasonal terrain biomass cycle (idempotent per world tick).

        Runs AFTER the climate factor step and BEFORE the fauna tick so
        herbivore grazing/births see the fresh biomass values. NEVER raises.
        """
        try:
            sys_ = getattr(world, "_biomass_system", None)
            if sys_ is None:
                from ecology.biomass import BiomassSystem, BiomassConfig
                cfg = getattr(world, "_biomass_config", None) or BiomassConfig()
                sys_ = BiomassSystem(config=cfg)
                world._biomass_system = sys_
                world._biomass_config = cfg
            sys_.tick_biomass(world)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------- disasters
    def step_weather_hazards(self, world) -> None:
        """Seed-deterministic weather hazards (wildfire/flood/storm).

        Runs AFTER the biomass step and BEFORE the pathogen step. NEVER
        raises. Exposure bookkeeping lands in world._hazard_system.exposure
        for the lifecycle to apply per-agent vital/injury effects.
        """
        try:
            sys_ = getattr(world, "_hazard_system", None)
            if sys_ is None:
                from disasters.weather_hazards import (
                    WeatherHazardSystem, HazardConfig)
                cfg = getattr(world, "_hazard_config", None) or HazardConfig()
                sys_ = WeatherHazardSystem(config=cfg)
                world._hazard_system = sys_
                world._hazard_config = cfg
            agent_positions = {
                aid: dict(pub.position)
                for aid, pub in self.agents_public.items()}
            sys_.step(world, structures=self.structures,
                      world_objects=self.world_objects,
                      agent_positions=agent_positions)
        except Exception:  # noqa: BLE001
            pass

    # ---------------------------------------------------------------- social
    def step_social_groups(self, world) -> None:
        """Social-group tracking: formation, membership, dynamics, dissolve.

        Runs AFTER the weather-hazard step and BEFORE the pathogen step.
        Agent positions come from the public state (private state never
        leaks). NEVER raises.
        """
        try:
            sys_ = getattr(world, "_group_system", None)
            if sys_ is None:
                from social.groups import SocialGroupSystem, SocialGroupConfig
                cfg = getattr(world, "_group_config", None) or SocialGroupConfig()
                sys_ = SocialGroupSystem(config=cfg)
                world._group_system = sys_
                world._group_config = cfg
            agent_positions = {
                aid: dict(pub.position)
                for aid, pub in self.agents_public.items()}
            sys_.step(world, agent_positions)
        except Exception:  # noqa: BLE001
            pass

    # --------------------------------------------------------------- conflict
    def step_conflicts(self, world) -> None:
        """Inter-group conflict resolution (spawn / truce / violence).

        Runs AFTER the social-group step and BEFORE the pathogen step.
        Casualty bookkeeping lands in world._conflict_system.casualties for
        the lifecycle to apply per-agent injury/death. NEVER raises.
        """
        try:
            sys_ = getattr(world, "_conflict_system", None)
            if sys_ is None:
                from social.conflict import ConflictSystem, ConflictConfig
                cfg = getattr(world, "_conflict_config", None) or ConflictConfig()
                sys_ = ConflictSystem(config=cfg)
                world._conflict_system = sys_
                world._conflict_config = cfg
            sys_.step(world, world_objects=self.world_objects)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ trade
    def step_trading(self, world) -> None:
        """Voluntary trade-exchange resolution (proposals → accept/reject).

        Runs AFTER the conflict step and BEFORE the pathogen step. Transfer
        + feedback bookkeeping lands on world._trade_system for the
        lifecycle to apply per-agent inventory changes. NEVER raises.
        """
        try:
            sys_ = getattr(world, "_trade_system", None)
            if sys_ is None:
                from social.trading import TradeSystem, TradeConfig
                cfg = getattr(world, "_trade_config", None) or TradeConfig()
                sys_ = TradeSystem(config=cfg)
                world._trade_system = sys_
                world._trade_config = cfg
            agent_positions = {
                aid: dict(pub.position)
                for aid, pub in self.agents_public.items()}
            sys_.step(world, agent_positions=agent_positions)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ fauna
    def step_fauna(self, world) -> None:
        """State-machine fauna pass (idempotent per world tick; NEVER raises).

        Lazy-attaches the FaunaSystem to the world (seed-deterministic spawns)
        and runs one behavioural tick: grazing, migration, hunting, predation,
        scavenging, births, mortality, carcass loot + pathogen reservoirs.
        """
        try:
            tick = world.tick
            if tick <= self._last_fauna_tick:
                return
            self._last_fauna_tick = tick
            sys_ = getattr(world, "_fauna_system", None)
            if sys_ is None:
                from spatial.fauna import FaunaSystem
                sys_ = FaunaSystem(seed_str=str(getattr(world, "seed", 0)))
                world._fauna_system = sys_
            world._fauna_ctx = self  # loot placement context
            sys_.tick(world, tick)
        except Exception:  # noqa: BLE001 — fauna never crashes the sim
            pass

    # ------------------------------------------------------------------ wildlife
    def step_wildlife(self, world) -> None:
        """Lightweight per-tick wildlife pass — LOADED chunks only.

        Herds drift within their chunk, suffer deterministic mortality, and
        reproduce when large enough. Idempotent per world tick; NEVER raises.
        """
        tick = int(getattr(world, "tick", 0))
        if tick <= self._last_wildlife_tick or self.terrain is None:
            return
        self._last_wildlife_tick = tick
        try:
            import math
            precip = _factor_scalar(world, "climate.precipitation", 0.5)
            # surface materials mutate with drought/rain climate (loaded
            # chunks only, deterministic per (seed, cell, day))
            self._step_surfaces(world, tick, precip)
            for (cx, cy), contents in self.terrain.all_loaded_biomes().items():
                ox, oy = cx * 64.0, cy * 64.0
                # vegetation regrowth: slow, biome/rainfall-governed, ONLY
                # for non-exhausted groves (cut-over groves stay barren)
                for veg in list(contents.vegetation):
                    if veg.exhausted or veg.size <= 0:
                        continue
                    ceiling = veg.max_size if veg.max_size > 0 else veg.size
                    if veg.size >= ceiling:
                        continue
                    biome_mult = 1.0 if veg.kind == "grove" else 0.6
                    if _hash_scalar(self.world_seed, veg.uid, tick) < \
                            0.004 * biome_mult * (0.4 + precip):
                        veg.size = min(ceiling, veg.size + 1)
                for herd in list(contents.herds):
                    roll = _hash_scalar(self.world_seed, herd.uid, tick)
                    if herd.state == "fleeing":
                        # flee: relocate AWAY from the hunt origin (bigger
                        # step), then settle back to grazing after a few ticks
                        fx = float((herd.flee_from or {}).get("x", herd.position["x"]))
                        fy = float((herd.flee_from or {}).get("y", herd.position["y"]))
                        dx = herd.position["x"] - fx
                        dy = herd.position["y"] - fy
                        norm = math.hypot(dx, dy) or 1.0
                        step = 8.0
                        nx = herd.position["x"] + dx / norm * step
                        ny = herd.position["y"] + dy / norm * step
                        herd.position["x"] = round(min(ox + 60.0, max(ox + 4.0, nx)), 3)
                        herd.position["y"] = round(min(oy + 60.0, max(oy + 4.0, ny)), 3)
                        herd.position["z"] = round(
                            self.terrain.ground_z(herd.position["x"],
                                                  herd.position["y"]), 3)
                        herd.flee_ticks += 1
                        if herd.flee_ticks >= 5:
                            herd.state = "grazing"
                            herd.flee_from = None
                            herd.flee_ticks = 0
                        herd.last_update_tick = tick
                        continue
                    # movement: small drift, kept inside the chunk
                    herd.state = "moving" if roll < 0.3 else "grazing"
                    dx = (roll - 0.5) * 3.0
                    dy = ((roll * 7919) % 1.0 - 0.5) * 3.0
                    nx = min(ox + 60.0, max(ox + 4.0, herd.position["x"] + dx))
                    ny = min(oy + 60.0, max(oy + 4.0, herd.position["y"] + dy))
                    herd.position["x"] = round(nx, 3)
                    herd.position["y"] = round(ny, 3)
                    herd.position["z"] = round(
                        self.terrain.ground_z(nx, ny), 3)
                    # mortality (deterministic per tick)
                    if roll < 0.006 and herd.size > 1:
                        herd.size -= 1
                    # reproduction: large herds grow (cap 16)
                    if herd.size >= 4 and 0.45 < roll < 0.47:
                        herd.size = min(16, herd.size + 1)
                    if herd.size <= 0:
                        contents.herds.remove(herd)
                        continue
                    herd.last_update_tick = tick
        except Exception:  # noqa: BLE001 — wildlife must never crash the sim
            pass

    def collect_native(self, position: dict, radius: float = 40.0) -> dict:
        """Native entities (vegetation/deposits/herds) within radius of a
        position, from LOADED chunks only. Returns {"vegetation": [...],
        "deposits": [...], "herds": [...]}."""
        import math
        out = {"vegetation": [], "deposits": [], "herds": []}
        if self.terrain is None:
            return out
        try:
            px = float(position.get("x", 0.0))
            py = float(position.get("y", 0.0))
            for contents in self.terrain.all_loaded_biomes().values():
                for v in contents.vegetation:
                    if math.hypot(v.position["x"] - px, v.position["y"] - py) <= radius:
                        out["vegetation"].append(v)
                for d in contents.deposits:
                    if math.hypot(d.position["x"] - px, d.position["y"] - py) <= radius:
                        out["deposits"].append(d)
                for h in contents.herds:
                    if math.hypot(h.position["x"] - px, h.position["y"] - py) <= radius:
                        out["herds"].append(h)
        except Exception:  # noqa: BLE001
            pass
        return out

    def flush_audits(self) -> None:
        """Persist open audit handles (terrain chunks, research)."""
        if self.terrain is not None:
            self.terrain.flush_all()
        if self.research is not None:
            self.research.flush_audit()


# ------------------------------------------------------------------ singleton
_CONTEXTS: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()


def build_context(world_map: WorldMap | None = None,
                  culture: CultureRegistry | None = None,
                  orchestrator=None,
                  terrain: TerrainChunkSystem | None = None) -> SimulationContext:
    """Explicitly build a fresh context (tests / custom wiring)."""
    terrain = terrain or TerrainChunkSystem(seed=7)
    wm = world_map or WorldMap(terrain=terrain)
    culture = culture or CultureRegistry()
    ctx = SimulationContext(
        world_map=wm,
        culture=culture,
        perception=PerceptionEngine(wm, culture),
        terrain=terrain,
        research=ResearchRegistry(),
    )
    if orchestrator is not None:
        ctx.ensure_craft_resolver(orchestrator=orchestrator)
    return ctx


def get_context(world, orchestrator=None) -> SimulationContext:
    """Lazy per-world singleton context (shared by all agents on the world).

    TERRAIN IS WORLD-SEED-DERIVED: each WorldInstance gets its own terrain
    (TerrainChunkSystem seeded from world.seed) so multiple simulation
    instances run concurrently and fully isolated. Chunk grids persist to
    <world.output_dir>/terrain on disk.
    """
    ctx = _CONTEXTS.get(world)
    if ctx is None:
        cache_dir = None
        out = getattr(world, "output_dir", None)
        if out:
            cache_dir = os.path.join(out, "terrain")
        seed = int(getattr(world, "seed", 7) or 7)
        ctx = build_context(orchestrator=orchestrator,
                            terrain=TerrainChunkSystem(seed=seed,
                                                       cache_dir=cache_dir))
        ctx.world_seed = f"{seed:016x}"
        _CONTEXTS[world] = ctx
    return ctx


def reset_contexts() -> None:
    """Clear the per-world context cache (test isolation)."""
    _CONTEXTS.clear()
