"""Lightweight social-group foundation subsystem.

Tracks agent bands / small collectives as backend STATE ONLY:
- No culture, laws or customs are hardcoded — those are LLM-invented INSIDE
  `shared_knowledge` (free-form text written by agent brains, never parsed
  or interpreted by the backend).
- Groups SPAWN deterministically when pairs of agents repeatedly interact
  in proximity (proximity-ticks are the interaction proxy).
- Membership: join (proximity + interaction count inside territory),
  leave (prolonged absence outside territory), death-removal, dissolve
  when the last member departs.
- Dynamics (all clamped 0..1): shared hardship (active weather hazards,
  mortality) raises tension and shifts cohesion; resource scarcity raises
  tension; frequent in-group interaction lifts cohesion.
- All lifecycle events route through emit_code_event (validator-gated).
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

from pydantic import BaseModel, Field

try:
    from spatial.perception import _factor_scalar
except Exception:  # noqa: BLE001
    def _factor_scalar(world, factor_id: str, default: float = 1.0) -> float:  # type: ignore
        try:
            return float(getattr(world, factor_id, default) or default)
        except Exception:  # noqa: BLE001
            return default


# ------------------------------------------------------------------ models
class SocialGroup(BaseModel, extra="forbid"):
    """One agent band / collective. shared_knowledge is LLM-authored text."""

    group_id: str
    created_tick: int
    dissolved_tick: Optional[int] = None
    member_agent_ids: Set[str] = Field(default_factory=set)
    territory_bounds: Dict[str, float] = Field(
        default_factory=lambda: {"xmin": 0.0, "ymin": 0.0,
                                 "xmax": 0.0, "ymax": 0.0})
    cohesion: float = 0.5
    tension: float = 0.2
    stratification: float = 0.1
    shared_knowledge: List[str] = Field(default_factory=list)


class GroupMembershipDelta(BaseModel, extra="forbid"):
    """Per-agent membership change record (join/leave/removed/dissolved)."""

    group_id: str
    agent_id: str
    action: str  # join | leave | removed | dissolved
    tick: int


# ------------------------------------------------------------------ config
@dataclass
class SocialGroupConfig:
    """All tunables live here — no hard-coded magic values elsewhere."""

    interaction_range_m: float = 12.0       # proximity = interaction proxy
    formation_interaction_count: int = 6    # pair ticks → group spawn
    join_interaction_count: int = 4         # pair ticks with member → join
    leave_outside_ticks: int = 12           # ticks outside bounds → leave
    bounds_margin_m: float = 8.0            # territory padding
    pair_decay: float = 0.98                # per-tick decay of stale counts
    hardship_tension_delta: float = 0.06    # per hardship tick
    hardship_cohesion_delta: float = 0.03   # direction is deterministic roll
    scarcity_tension_delta: float = 0.04    # per scarcity tick
    scarcity_biomass_threshold: float = 12.0
    interaction_cohesion_delta: float = 0.02  # per in-group pair per tick
    max_groups: int = 24
    max_shared_knowledge_entries: int = 20


# ------------------------------------------------------------------ system
class SocialGroupSystem:
    """Tracks groups on the world (world._group_system; lazy)."""

    def __init__(self, config: Optional[SocialGroupConfig] = None,
                 seed_str: str = "groups0") -> None:
        self.cfg = config or SocialGroupConfig()
        self.seed_str = seed_str
        self.last_tick: int = -1
        self.groups: Dict[str, SocialGroup] = {}   # active groups
        self._pair_counts: Dict[Tuple[str, str], int] = {}
        self._member_outside: Dict[str, Dict[str, int]] = {}
        self._known_live: Set[str] = set()
        self._seq: int = 0
        self.pending_deltas: List[GroupMembershipDelta] = []

    # ------------------------------------------------------------ helpers
    def _roll(self, world, group_id: str, tick: int) -> float:
        h = hashlib.md5(
            f"{self.seed_str}|{getattr(world, 'seed', 0)}|{group_id}|{tick}"
            .encode()).hexdigest()
        return int(h[:8], 16) / 0xFFFFFFFF

    def _emit(self, world, event_type: str, narrative: str) -> None:
        try:
            from orchestrator.event_validator import emit_code_event
            emit_code_event(world, event_type, narrative,
                            prerequisite_tags=["tick:>=0"], source="social")
        except Exception:  # noqa: BLE001
            pass

    def _bounds_of(self, positions: List[Tuple[float, float]]) -> dict:
        xs = [p[0] for p in positions] or [0.0]
        ys = [p[1] for p in positions] or [0.0]
        m = self.cfg.bounds_margin_m
        return {"xmin": round(min(xs) - m, 1), "ymin": round(min(ys) - m, 1),
                "xmax": round(max(xs) + m, 1), "ymax": round(max(ys) + m, 1)}

    def _in_bounds(self, bounds: dict, x: float, y: float,
                   margin: float = 0.0) -> bool:
        return (bounds["xmin"] - margin <= x <= bounds["xmax"] + margin
                and bounds["ymin"] - margin <= y <= bounds["ymax"] + margin)

    def group_of(self, agent_id: str) -> Optional[SocialGroup]:
        for g in self.groups.values():
            if agent_id in g.member_agent_ids:
                return g
        return None

    def member_agents(self, g: SocialGroup) -> List[Tuple[str, float, float]]:
        return []  # positions come from the caller each tick

    # -------------------------------------------------------------- step
    def step(self, world, agent_positions: dict) -> None:
        """One tick of group formation / membership / dynamics (NEVER raises)."""
        try:
            tick = int(getattr(world, "tick", 0))
            if tick <= self.last_tick:
                return
            self.last_tick = tick
            self.pending_deltas = []
            cfg = self.cfg
            live: Set[str] = set(agent_positions)
            pos = {aid: (float(p.get("x", 0.0)), float(p.get("y", 0.0)))
                   for aid, p in agent_positions.items()}

            # 1. death-removal: previously-live agents now absent
            deaths = self._known_live - live
            if deaths:
                for gid in list(self.groups):
                    g = self.groups[gid]
                    for aid in list(g.member_agent_ids):
                        if aid in deaths:
                            g.member_agent_ids.discard(aid)
                            self.pending_deltas.append(GroupMembershipDelta(
                                group_id=gid, agent_id=aid, action="removed",
                                tick=tick))
                            self._emit(
                                world, "social.group.member_leave",
                                f"{aid} of {gid} perished; the band mourns.")
            self._known_live = set(live)

            # 2. pair interaction counts (proximity = interaction proxy)
            pairs = {}
            live_list = sorted(live)
            for i in range(len(live_list)):
                for j in range(i + 1, len(live_list)):
                    a, b = live_list[i], live_list[j]
                    ax, ay = pos[a]
                    bx, by = pos[b]
                    if math.hypot(ax - bx, ay - by) <= cfg.interaction_range_m:
                        key = tuple(sorted((a, b)))
                        n = self._pair_counts.get(key, 0) + 1
                        self._pair_counts[key] = n
                        pairs[key] = n
            # decay ONLY stale pairs (fresh increments survive this tick)
            for key in list(self._pair_counts):
                if key in pairs:
                    continue
                n = self._pair_counts[key] * cfg.pair_decay
                self._pair_counts[key] = n
                if n < 1.0:
                    self._pair_counts.pop(key, None)

            # 3. formation: connected components of strongly-linked pairs
            linked = {k for k, v in pairs.items()
                      if v >= cfg.formation_interaction_count}
            components = self._components(live_list, linked)
            for comp in components:
                if len(comp) < 2:
                    continue
                if any(self.group_of(a) is not None for a in comp):
                    continue
                if len(self.groups) >= cfg.max_groups:
                    break
                self._spawn_group(world, tick, comp, pos)
                for i in range(len(comp)):
                    for j in range(i + 1, len(comp)):
                        self._pair_counts.pop(tuple(sorted((comp[i], comp[j]))),
                                              None)

            # 4. joins: outsiders interacting with members inside territory
            for g in list(self.groups.values()):
                if not g.member_agent_ids:
                    continue
                members = g.member_agent_ids
                for aid in live_list:
                    if self.group_of(aid) is not None:
                        continue
                    if not any(self._pair_counts.get(
                            tuple(sorted((aid, m))), 0)
                            >= cfg.join_interaction_count for m in members):
                        continue
                    x, y = pos[aid]
                    if not self._in_bounds(g.territory_bounds, x, y,
                                           margin=cfg.interaction_range_m):
                        continue
                    g.member_agent_ids.add(aid)
                    self._extend_bounds(g, x, y)
                    self.pending_deltas.append(GroupMembershipDelta(
                        group_id=g.group_id, agent_id=aid, action="join",
                        tick=tick))
                    self._emit(world, "social.group.member_join",
                               f"{aid} joins {g.group_id}.")

            # 5. leaves: members absent from territory too long
            for gid in list(self.groups):
                g = self.groups[gid]
                if not g.member_agent_ids:
                    continue
                out_map = self._member_outside.setdefault(gid, {})
                for aid in list(g.member_agent_ids):
                    if aid not in pos:
                        continue
                    x, y = pos[aid]
                    if self._in_bounds(g.territory_bounds, x, y):
                        out_map[aid] = 0
                    else:
                        out_map[aid] = out_map.get(aid, 0) + 1
                        if out_map[aid] >= cfg.leave_outside_ticks:
                            g.member_agent_ids.discard(aid)
                            out_map.pop(aid, None)
                            self.pending_deltas.append(GroupMembershipDelta(
                                group_id=gid, agent_id=aid, action="leave",
                                tick=tick))
                            self._emit(world, "social.group.member_leave",
                                       f"{aid} wanders away from {gid}.")

            # 6. dynamics: hardship / scarcity / positive interaction
            self._drift(world, tick, pos, deaths)

            # 7. dissolve empty groups
            for gid in list(self.groups):
                g = self.groups[gid]
                if not g.member_agent_ids:
                    g.dissolved_tick = tick
                    self.pending_deltas.append(GroupMembershipDelta(
                        group_id=gid, agent_id="", action="dissolved",
                        tick=tick))
                    self._emit(world, "social.group.dissolved",
                               f"{gid} dissolves as its last member leaves.")
                    self.groups.pop(gid, None)
                    self._member_outside.pop(gid, None)
        except Exception:  # noqa: BLE001 — social state must never crash sim
            pass

    # ---------------------------------------------------------- internals
    def _components(self, nodes: List[str],
                    edges: Set[Tuple[str, str]]) -> List[List[str]]:
        parent = {n: n for n in nodes}

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a, b):
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        for a, b in edges:
            union(a, b)
        comps: Dict[str, List[str]] = {}
        for n in nodes:
            comps.setdefault(find(n), []).append(n)
        return list(comps.values())

    def _spawn_group(self, world, tick: int, members: List[str],
                     pos: dict) -> None:
        self._seq += 1
        gid = f"band_{self._seq - 1}"
        g = SocialGroup(
            group_id=gid, created_tick=tick,
            member_agent_ids=set(members),
            territory_bounds=self._bounds_of([pos[m] for m in members]))
        self.groups[gid] = g
        for m in members:
            self.pending_deltas.append(GroupMembershipDelta(
                group_id=gid, agent_id=m, action="join", tick=tick))
        self._emit(world, "social.group.spawned",
                   f"{gid} forms as {' and '.join(members)} gather "
                   f"repeatedly in proximity.")

    def _extend_bounds(self, g: SocialGroup, x: float, y: float) -> None:
        b = g.territory_bounds
        m = self.cfg.bounds_margin_m
        g.territory_bounds = {
            "xmin": round(min(b["xmin"], x - m), 1),
            "ymin": round(min(b["ymin"], y - m), 1),
            "xmax": round(max(b["xmax"], x + m), 1),
            "ymax": round(max(b["ymax"], y + m), 1)}

    def _drift(self, world, tick: int, pos: dict, deaths: Set[str]) -> None:
        cfg = self.cfg
        hardship = bool(getattr(world, "_active_hazards", None)) or bool(deaths)
        for gid, g in list(self.groups.items()):
            b = g.territory_bounds
            if hardship:
                g.tension = round(min(1.0, g.tension + cfg.hardship_tension_delta), 4)
                down = self._roll(world, gid, tick) < 0.5
                delta = cfg.hardship_cohesion_delta * (-1.0 if down else 1.0)
                g.cohesion = round(
                    min(1.0, max(0.0, g.cohesion + delta)), 4)
            # resource scarcity: low avg biomass inside territory
            biomass = getattr(world, "fauna_biomass", {})
            vals = [v for (cx, cy), v in biomass.items()
                    if cx * 64.0 + 32.0 >= b["xmin"]
                    and cx * 64.0 + 32.0 <= b["xmax"]
                    and cy * 64.0 + 32.0 >= b["ymin"]
                    and cy * 64.0 + 32.0 <= b["ymax"]]
            if vals and sum(vals) / len(vals) < cfg.scarcity_biomass_threshold:
                g.tension = round(min(1.0, g.tension + cfg.scarcity_tension_delta), 4)
            # positive in-group interaction (pairs within range this tick)
            members = sorted(g.member_agent_ids)
            interacting = 0
            for i in range(len(members)):
                for j in range(i + 1, len(members)):
                    key = tuple(sorted((members[i], members[j])))
                    if key in self._pair_counts:
                        interacting += 1
            if interacting:
                g.cohesion = round(
                    min(1.0, g.cohesion + cfg.interaction_cohesion_delta
                        * interacting), 4)
            # stratification drifts slowly with tension (clamped)
            g.stratification = round(
                min(1.0, max(0.0,
                             g.stratification + (g.tension - g.cohesion) * 0.01)),
                4)

    # -------------------------------------------------------------- wire
    def summary(self, world, limit: int = 50) -> List[dict]:
        return [{
            "group_id": g.group_id,
            "created_tick": g.created_tick,
            "member_count": len(g.member_agent_ids),
            "member_agent_ids": sorted(g.member_agent_ids),
            "territory_bounds": dict(g.territory_bounds),
            "cohesion": g.cohesion,
            "tension": g.tension,
            "stratification": g.stratification,
            "shared_knowledge": g.shared_knowledge[
                :self.cfg.max_shared_knowledge_entries],
        } for g in sorted(self.groups.values(),
                          key=lambda g: g.group_id)][:limit]

    def add_shared_knowledge(self, group_id: str, entry: str) -> bool:
        """LLM-authored knowledge entry (backend stores text, never parses)."""
        g = self.groups.get(group_id)
        if g is None or not entry:
            return False
        g.shared_knowledge.append(entry)
        g.shared_knowledge = g.shared_knowledge[
            -self.cfg.max_shared_knowledge_entries:]
        return True
