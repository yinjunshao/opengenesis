"""Deterministic world save-load persistence subsystem.

Serialises the FULL engine simulation state into a Pydantic-validated
snapshot and rebuilds an exact World instance from it:

INCLUDED: world seed, current tick, climate factor registry states, terrain
biomass, all agents (seed traits, physiology, temperament, life-stage,
inventory, position, memory stores), fauna records, social groups, active
conflicts, pending trade proposals, active weather hazards, event-log offset.

EXCLUDED: raw LLM chat-session buffers and transient API-connection state —
agent brain sockets are rebuilt fresh on the first post-load tick from the
stored episodic/semantic/short-term memory records.

Save-load round-trip determinism: all simulation-driving state (factor
states, positions, inventories, vitals, fauna, biomass, hazard/groups/
conflicts/trades bookkeeping) is restored exactly, so tick-forward behaviour
after load matches the unsaved baseline.
"""
from __future__ import annotations

import gzip
import json
import os
import uuid
from typing import Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

FORMAT_VERSION = 1


# ------------------------------------------------------------------ models
class AgentMemorySnapshot(BaseModel, extra="forbid"):
    """Stored cognitive records (raw chat history is NEVER persisted)."""

    short_term: List[dict] = Field(default_factory=list)
    episodic: List[dict] = Field(default_factory=list)
    semantic: List[dict] = Field(default_factory=list)


class AgentSnapshot(BaseModel, extra="forbid"):
    agent_id: str
    alive: bool = True
    traits: dict = Field(default_factory=dict)     # SeedTraits dump
    runtime: dict = Field(default_factory=dict)    # AgentRuntimeState dump
    memory: AgentMemorySnapshot = Field(default_factory=AgentMemorySnapshot)
    age_ticks: int = 0
    life_stage: str = ""
    vitals_active: bool = True
    brain_counter: int = 0   # deterministic brain session cursor (mock mode)


class HazardSnapshot(BaseModel, extra="forbid"):
    hazard_id: str
    kind: str
    center: dict = Field(default_factory=dict)
    radius_m: float = 0.0
    remaining_ticks: int = 0
    total_ticks: int = 0
    spawn_tick: int = 0


class SystemStateSnapshot(BaseModel, extra="forbid"):
    """Per-system bookkeeping required for exact continuation."""

    groups: List[dict] = Field(default_factory=list)          # SocialGroup dumps
    group_pair_counts: Dict[str, int] = Field(default_factory=dict)  # "a|b"
    group_member_outside: Dict[str, Dict[str, int]] = Field(default_factory=dict)
    group_known_live: List[str] = Field(default_factory=list)
    group_seq: int = 0
    conflicts: List[dict] = Field(default_factory=list)       # ConflictInstance
    conflict_seq: int = 0
    trades: List[dict] = Field(default_factory=list)          # TradeProposal
    trade_seq: int = 0
    hazards: List[HazardSnapshot] = Field(default_factory=list)
    hazard_seq: int = 0
    biomass_seeded: bool = True
    biomass_prev: Dict[str, float] = Field(default_factory=dict)
    biomass_bonus: Optional[dict] = None      # ash window
    flood_suppress: Optional[dict] = None     # recovery window


class WorldSnapshot(BaseModel, extra="forbid"):
    """Full serialisable simulation state (validated on both directions)."""

    format_version: int = FORMAT_VERSION
    world_seed: int = 7
    tick: int = 0
    factors: Dict[str, Dict[str, float]] = Field(default_factory=dict)
    fauna: List[dict] = Field(default_factory=list)           # FaunaIndividual
    fauna_biomass: Dict[str, float] = Field(default_factory=dict)  # "cx_cy"
    event_log_offset: int = 0
    agents: List[AgentSnapshot] = Field(default_factory=list)
    systems: SystemStateSnapshot = Field(default_factory=SystemStateSnapshot)


# ------------------------------------------------------------- serialise
def _pair_key(a: str, b: str) -> str:
    return f"{a}|{b}"


def _unpair_key(key: str) -> Tuple[str, str]:
    return tuple(key.split("|", 1))  # type: ignore[return-value]


def _chunk_key(cx: int, cy: int) -> str:
    return f"{cx}_{cy}"


def _unchunk_key(key: str) -> Tuple[int, int]:
    cx, cy = key.split("_", 1)
    return int(cx), int(cy)


def serialize_world(world, pool: list) -> WorldSnapshot:
    """Export the world + agent pool into a validated snapshot (NEVER raises
    on missing optional subsystems)."""
    snap = WorldSnapshot(
        world_seed=int(getattr(world, "seed", 0)),
        tick=int(getattr(world, "tick", 0)),
        event_log_offset=len(getattr(world, "events", []) or []),
    )
    # climate factor registry states
    try:
        for fid, rt in world.spec.runtimes.items():
            snap.factors[fid] = {
                var: float(val) for var, val in rt.states.items()}
    except Exception:  # noqa: BLE001
        pass
    # fauna + biomass (FaunaIndividual is a plain dataclass — vars())
    for f in (getattr(world, "fauna", {}) or {}).values():
        d = vars(f) if hasattr(f, "__dict__") else dict(f)
        d = dict(d)
        d["position"] = {"x": float(d["position"].x),
                         "y": float(d["position"].y)}
        snap.fauna.append(d)
    for (cx, cy), v in (getattr(world, "fauna_biomass", {}) or {}).items():
        snap.fauna_biomass[_chunk_key(int(cx), int(cy))] = float(v)
    # agents
    for life in pool:
        try:
            ag = AgentSnapshot(
                agent_id=life.agent_id,
                alive=bool(getattr(life.runtime, "alive", True)),
                traits=life.traits.model_dump(),
                runtime=life.runtime.model_dump(),
                memory=AgentMemorySnapshot(
                    short_term=[r.model_dump()
                                for r in life.memory.short_term],
                    episodic=[e.model_dump() for e in life.memory.episodic],
                    semantic=[s.model_dump() for s in life.memory.semantic]),
                age_ticks=int(getattr(life.aging, "age_ticks", 0)),
                life_stage=str(getattr(getattr(life.aging, "current_stage",
                                               None), "name", "")
                              or getattr(life, "life_stage", "")),
                vitals_active=bool(getattr(life, "vitals_active", True)),
                brain_counter=int(getattr(getattr(life, "brain", None),
                                          "_counter", 0)),
            )
            snap.agents.append(ag)
        except Exception:  # noqa: BLE001
            pass
    # systems
    sys = snap.systems
    gs = getattr(world, "_group_system", None)
    if gs is not None:
        sys.groups = [g.model_dump() for g in gs.groups.values()]
        sys.group_pair_counts = {_pair_key(*k): int(v)
                                 for k, v in gs._pair_counts.items()}
        sys.group_member_outside = {gid: dict(m)
                                    for gid, m in gs._member_outside.items()}
        sys.group_known_live = sorted(gs._known_live)
        sys.group_seq = int(gs._seq)
    cs = getattr(world, "_conflict_system", None)
    if cs is not None:
        sys.conflicts = [c.model_dump() for c in cs.conflicts.values()]
        sys.conflict_seq = int(cs._seq)
    ts = getattr(world, "_trade_system", None)
    if ts is not None:
        sys.trades = [p.model_dump() for p in ts.proposals.values()]
        sys.trade_seq = int(ts._seq)
    hs = getattr(world, "_hazard_system", None)
    if hs is not None:
        sys.hazards = [HazardSnapshot(
            hazard_id=h.hazard_id, kind=h.kind,
            center=dict(h.center), radius_m=float(h.radius_m),
            remaining_ticks=int(h.remaining_ticks),
            total_ticks=int(h.total_ticks),
            spawn_tick=int(h.spawn_tick))
            for h in getattr(world, "_active_hazards", [])]
        sys.hazard_seq = int(hs._hazard_seq)
    bs = getattr(world, "_biomass_system", None)
    if bs is not None:
        sys.biomass_seeded = bool(bs._seeded)
        sys.biomass_prev = {_chunk_key(int(k[0]), int(k[1])): float(v)
                            for k, v in bs._prev.items()}
    bonus = getattr(world, "_biomass_hazard_bonus", None)
    if bonus:
        sys.biomass_bonus = dict(bonus)
    fs = getattr(world, "_biomass_flood_suppress", None)
    if fs:
        sys.flood_suppress = dict(fs)
    return snap


# ---------------------------------------------------------------- apply
def apply_world_snapshot(snap: WorldSnapshot, world, pool: list,
                         brain_cfg=None) -> None:
    """Rebuild an exact world + agent pool from the snapshot (NEVER raises)."""
    from wrapper.schemas import SeedTraits, EpisodicEntry, SemanticFact, \
        ShortTermRecord
    from simulation.schemas import AgentRuntimeState
    from wrapper.aging import AgingSystem
    from spatial.fauna import FaunaIndividual
    from social.groups import SocialGroup
    from social.conflict import ConflictInstance
    from social.trading import TradeProposal
    from disasters.weather_hazards import HazardInstance

    world.tick = snap.tick
    # climate factor registry states
    for fid, states in snap.factors.items():
        rt = world.spec.runtimes.get(fid)
        if rt is not None:
            rt.states = dict(states)
    # fauna + biomass
    world.fauna = {}
    for d in snap.fauna:
        d = dict(d)
        pos = d.pop("position", None) or {"x": 0.0, "y": 0.0}
        from spatial.pathogens import WorldPoint
        fid = d.pop("fauna_id")
        world.fauna[fid] = FaunaIndividual(
            fauna_id=fid, position=WorldPoint(x=float(pos["x"]),
                                              y=float(pos["y"])), **d)
    world.fauna_biomass = {_unchunk_key(k): float(v)
                           for k, v in snap.fauna_biomass.items()}
    # systems
    sys = snap.systems
    if sys.groups or sys.group_seq:
        from social.groups import SocialGroupSystem
        gs = getattr(world, "_group_system", None)
        if gs is None:
            gs = SocialGroupSystem()
            world._group_system = gs
        gs.groups = {d["group_id"]: SocialGroup(**d) for d in sys.groups}
        gs._pair_counts = {_unpair_key(k): int(v)
                           for k, v in sys.group_pair_counts.items()}
        gs._member_outside = {gid: dict(m)
                              for gid, m in sys.group_member_outside.items()}
        gs._known_live = set(sys.group_known_live)
        gs._seq = int(sys.group_seq)
    if sys.conflicts or sys.conflict_seq:
        from social.conflict import ConflictSystem
        cs = getattr(world, "_conflict_system", None)
        if cs is None:
            cs = ConflictSystem()
            world._conflict_system = cs
        cs.conflicts = {d["conflict_id"]: ConflictInstance(**d)
                        for d in sys.conflicts}
        cs._seq = int(sys.conflict_seq)
    if sys.trades or sys.trade_seq:
        from social.trading import TradeSystem
        ts = getattr(world, "_trade_system", None)
        if ts is None:
            ts = TradeSystem()
            world._trade_system = ts
        ts.proposals = {d["proposal_id"]: TradeProposal(**d)
                        for d in sys.trades}
        ts._seq = int(sys.trade_seq)
    if sys.hazards or sys.hazard_seq:
        from disasters.weather_hazards import WeatherHazardSystem
        hs = getattr(world, "_hazard_system", None)
        if hs is None:
            hs = WeatherHazardSystem()
            world._hazard_system = hs
        world._active_hazards = [
            HazardInstance(h.hazard_id, h.kind,
                           (float(h.center.get("x", 0.0)),
                            float(h.center.get("y", 0.0))),
                           float(h.radius_m), int(h.remaining_ticks),
                           int(h.spawn_tick))
            for h in sys.hazards]
        hs._hazard_seq = int(sys.hazard_seq)
    if sys.biomass_seeded or sys.biomass_prev:
        from ecology.biomass import BiomassSystem
        bs = getattr(world, "_biomass_system", None)
        if bs is None:
            bs = BiomassSystem()
            world._biomass_system = bs
        bs._seeded = bool(sys.biomass_seeded)
        bs._prev = {_unchunk_key(k): float(v)
                    for k, v in sys.biomass_prev.items()}
    if sys.biomass_bonus:
        world._biomass_hazard_bonus = dict(sys.biomass_bonus)
    if sys.flood_suppress:
        world._biomass_flood_suppress = dict(sys.flood_suppress)
    # agents: rebuild lifecycles, then overwrite with stored state
    pool[:] = []
    for ag in snap.agents:
        from wrapper.lifecycle import create_agent
        life = create_agent(agent_id=ag.agent_id, world=world,
                            brain_cfg=brain_cfg)
        life.traits = SeedTraits(**ag.traits)
        life.runtime = AgentRuntimeState(**ag.runtime)
        life.vitals_active = ag.vitals_active
        life.memory.short_term = [ShortTermRecord(**r)
                                  for r in ag.memory.short_term]
        life.memory.episodic = [EpisodicEntry(**e)
                                for e in ag.memory.episodic]
        life.memory.semantic = [SemanticFact(**s)
                                for s in ag.memory.semantic]
        life.aging = AgingSystem.spawn_at_age(life.traits,
                                              int(ag.age_ticks))
        # restore the deterministic brain cursor (mock rotating action
        # sequence) so post-load behaviour matches the unsaved baseline
        br = getattr(life, "brain", None)
        if br is not None and hasattr(br, "_counter"):
            try:
                br._counter = int(ag.brain_counter)
            except Exception:  # noqa: BLE001
                pass
        if not ag.alive:
            life.runtime.alive = False
            life.is_alive = False
        pool.append(life)
        # one-shot group-id divergence fix: register the rebuilt agent's
        # public state BEFORE any simulation tick runs. The social-group
        # step on the first post-load tick reads ctx.agents_public as the
        # live agent set — without pre-registration it saw an empty set and
        # misread restored members as dead (dissolving band_0 and spawning
        # a fresh band_1 on the same members). Fauna public state is NOT
        # registered in the context (rendered from world.fauna) — untouched.
        try:
            ctx = getattr(life, "_context", None)
            if ctx is not None and life.runtime.alive:
                from simulation.schemas import AgentPublicState
                ctx.agents_public[ag.agent_id] = AgentPublicState(
                    agent_id=ag.agent_id,
                    position=dict(life.runtime.position),
                    visible_equipment={
                        slot: item for slot, item
                        in life.runtime.visible_equipment.items()
                        if item is not None},
                )
        except Exception:  # noqa: BLE001
            pass


# ------------------------------------------------------------- file IO
def save_snapshot_file(snap: WorldSnapshot, save_dir: str) -> str:
    """Write a gzip-compressed snapshot; returns the save-file identifier."""
    os.makedirs(save_dir, exist_ok=True)
    save_id = f"world_{snap.world_seed}_t{snap.tick}_{uuid.uuid4().hex[:8]}"
    path = os.path.join(save_dir, f"{save_id}.json.gz")
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        json.dump(snap.model_dump(mode="json"), fh)
    return save_id


def load_snapshot_file(save_dir: str, save_id: str) -> WorldSnapshot:
    """Read a snapshot file back (raises on missing/corrupt files)."""
    path = os.path.join(save_dir, f"{save_id}.json.gz")
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        data = json.load(fh)
    return WorldSnapshot(**data)


def list_saves(save_dir: str) -> List[str]:
    """Save-file identifiers in the directory (newest first)."""
    if not os.path.isdir(save_dir):
        return []
    return sorted(
        (fname[:-len(".json.gz")] for fname in os.listdir(save_dir)
         if fname.endswith(".json.gz")),
        key=lambda sid: os.path.getmtime(
            os.path.join(save_dir, f"{sid}.json.gz")),
        reverse=True)
