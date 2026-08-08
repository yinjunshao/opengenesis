"""Voluntary trade-exchange resolver subsystem.

Facilitates item exchange between AGENTS (and their social groups):
- Valuation, currency invention and value rules are NOT hardcoded — they
  are LLM-authored inside group `shared_knowledge`. The backend only moves
  items and records outcomes.
- Proposals: proposer lists give_items (inventory uids) and receive_items
  (desired item kinds). Expiry after a fixed tick timeout; ownership is
  validated against the live per-agent inventory index published by the
  lifecycle.
- Accept path: seed-deterministic success roll influenced by interpersonal
  proximity, group cohesion and resource stress. On success a
  TradeResolutionDelta physically moves items between inventories.
- Reject / expire: no inventory change; both agents receive explicit
  perception feedback (never silent).
All events route through emit_code_event (validator-gated).
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set
from enum import Enum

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
class TradeStatus(str, Enum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    EXPIRED = "expired"


class TradeProposal(BaseModel, extra="forbid"):
    """One voluntary trade offer. Value/currency rules are LLM-invented."""

    proposal_id: str
    spawn_tick: int
    resolve_tick: Optional[int] = None
    proposer_agent_id: str
    target_agent_id: str
    proposer_group_id: Optional[str] = None
    target_group_id: Optional[str] = None
    give_items: List[str] = Field(default_factory=list)     # inventory uids
    receive_items: List[str] = Field(default_factory=list)  # desired kinds
    status: TradeStatus = TradeStatus.PENDING
    outcome_salt: str = ""   # seed-deterministic resolution salt


class TradeResolutionDelta(BaseModel, extra="forbid"):
    """State-change record applied when a trade resolves."""

    proposal_id: str
    status: str  # accepted | rejected | expired
    resolve_tick: int
    give_agent: str = ""
    receive_agent: str = ""
    moved_give_uids: List[str] = Field(default_factory=list)
    moved_receive_uids: List[str] = Field(default_factory=list)
    give_kinds: List[str] = Field(default_factory=list)   # transferred kinds
    receive_kinds: List[str] = Field(default_factory=list)
    item_descriptors: List[dict] = Field(default_factory=list)  # for grants


# ------------------------------------------------------------------ config
@dataclass
class TradeConfig:
    """All tunables live here — no hard-coded magic values elsewhere."""

    expiry_ticks: int = 96
    base_accept_prob: float = 0.50
    proximity_range_m: float = 20.0
    proximity_bonus: float = 0.20
    cohesion_bonus: float = 0.20
    cohesion_threshold: float = 0.60
    stress_penalty: float = 0.25
    scarcity_biomass_threshold: float = 12.0
    min_accept_prob: float = 0.05
    max_accept_prob: float = 0.95
    max_proposals: int = 32


# ------------------------------------------------------------------ system
class TradeSystem:
    """Tracks trade proposals on the world (world._trade_system; lazy)."""

    def __init__(self, config: Optional[TradeConfig] = None,
                 seed_str: str = "trade0") -> None:
        self.cfg = config or TradeConfig()
        self.seed_str = seed_str
        self.last_tick: int = -1
        self.proposals: Dict[str, TradeProposal] = {}
        self._seq: int = 0
        self.pending_deltas: List[TradeResolutionDelta] = []
        # per-tick transfer + feedback bookkeeping consumed by the lifecycle
        self.transfers: Dict[str, TradeResolutionDelta] = {}
        self.feedback: Dict[str, List[str]] = {}

    # ------------------------------------------------------------ helpers
    def _roll(self, world, salt: str, tick: int) -> float:
        h = hashlib.md5(
            f"{self.seed_str}|{getattr(world, 'seed', 0)}|{salt}|{tick}"
            .encode()).hexdigest()
        return int(h[:8], 16) / 0xFFFFFFFF

    def _emit(self, world, event_type: str, narrative: str) -> None:
        try:
            from orchestrator.event_validator import emit_code_event
            emit_code_event(world, event_type, narrative,
                            prerequisite_tags=["tick:>=0"], source="trade")
        except Exception:  # noqa: BLE001
            pass

    def _group_of(self, world, aid: str) -> Optional[str]:
        gsys = getattr(world, "_group_system", None)
        if gsys is None:
            return None
        g = gsys.group_of(aid)
        return g.group_id if g is not None else None

    def _cohesion_between(self, world, pid: str, tid: str) -> float:
        """Avg cohesion when both are grouped (0.5 otherwise)."""
        gsys = getattr(world, "_group_system", None)
        if gsys is None:
            return 0.5
        ga = gsys.group_of(pid)
        gb = gsys.group_of(tid)
        if ga is not None and gb is not None:
            return (ga.cohesion + gb.cohesion) / 2.0
        return 0.5

    def _scarcity(self, world, aid: str) -> float:
        """0..1 resource stress in the agent's group territory (0 ungrouped)."""
        gsys = getattr(world, "_group_system", None)
        g = gsys.group_of(aid) if gsys is not None else None
        if g is None:
            return 0.0
        biomass = getattr(world, "fauna_biomass", {})
        b = g.territory_bounds
        vals = [v for (cx, cy), v in biomass.items()
                if cx * 64.0 + 32.0 >= b["xmin"]
                and cx * 64.0 + 32.0 <= b["xmax"]
                and cy * 64.0 + 32.0 >= b["ymin"]
                and cy * 64.0 + 32.0 <= b["ymax"]]
        if not vals:
            return 0.0
        avg = sum(vals) / len(vals)
        return round(max(0.0, 1.0 - avg / self.cfg.scarcity_biomass_threshold), 3)

    # ------------------------------------------------------------- propose
    def propose(self, world, tick: int, proposer_agent_id: str,
                target_agent_id: str, give_items: List[str],
                receive_items: List[str]) -> Optional[TradeProposal]:
        """Create a pending proposal (ownership validated later)."""
        if (not proposer_agent_id or not target_agent_id
                or proposer_agent_id == target_agent_id
                or not give_items):
            return None
        if len(self.proposals) >= self.cfg.max_proposals:
            return None
        self._seq += 1
        pid = f"trade_{self._seq:03d}"
        p = TradeProposal(
            proposal_id=pid, spawn_tick=tick,
            proposer_agent_id=proposer_agent_id,
            target_agent_id=target_agent_id,
            proposer_group_id=self._group_of(world, proposer_agent_id),
            target_group_id=self._group_of(world, target_agent_id),
            give_items=list(give_items), receive_items=list(receive_items),
            outcome_salt=f"{proposer_agent_id}|{target_agent_id}|{tick}")
        self.proposals[pid] = p
        return p

    # --------------------------------------------------------------- step
    def step(self, world, agent_positions: Optional[dict] = None) -> None:
        """Advance pending proposals one world tick (NEVER raises)."""
        try:
            tick = int(getattr(world, "tick", 0))
            if tick <= self.last_tick:
                return
            self.last_tick = tick
            self.pending_deltas = []
            self.transfers = {}
            self.feedback = {}
            cfg = self.cfg
            index = getattr(world, "_agent_item_index", {}) or {}

            for pid in list(self.proposals):
                p = self.proposals[pid]
                if p.status != TradeStatus.PENDING:
                    continue
                # ownership validation: proposer must still hold give_items
                held = set(index.get(p.proposer_agent_id, {}))
                missing = [u for u in p.give_items if u not in held]
                if missing:
                    self._resolve(world, tick, p, "rejected",
                                  f"{p.proposer_agent_id} no longer holds "
                                  f"the offered items")
                    continue
                # expiry timeout
                if tick - p.spawn_tick >= cfg.expiry_ticks:
                    self._resolve(world, tick, p, "expired",
                                  "the offer lapsed")
                    continue
                # accept path: seeded roll influenced by proximity / cohesion
                # / resource stress
                prob = cfg.base_accept_prob
                pos = agent_positions or {}
                pp, tp = pos.get(p.proposer_agent_id), pos.get(p.target_agent_id)
                if pp and tp:
                    d = math.hypot(float(pp.get("x", 0)) - float(tp.get("x", 0)),
                                   float(pp.get("y", 0)) - float(tp.get("y", 0)))
                    if d <= cfg.proximity_range_m:
                        prob += cfg.proximity_bonus
                cohesion = self._cohesion_between(world, p.proposer_agent_id,
                                                  p.target_agent_id)
                if cohesion >= cfg.cohesion_threshold:
                    prob += cfg.cohesion_bonus
                prob -= cfg.stress_penalty * self._scarcity(
                    world, p.target_agent_id)
                prob = max(cfg.min_accept_prob,
                           min(cfg.max_accept_prob, prob))
                if self._roll(world, f"accept_{pid}", tick) < prob:
                    self._accept(world, tick, p, index)
                # else: stays pending (target may accept later)

            # prune resolved proposals (kept in history via deltas/events)
            for pid in [k for k, v in self.proposals.items()
                        if v.status != TradeStatus.PENDING]:
                self.proposals.pop(pid, None)
        except Exception:  # noqa: BLE001 — trade state must never crash sim
            pass

    # ----------------------------------------------------------- resolve
    def _accept(self, world, tick: int, p: TradeProposal,
                index: dict) -> None:
        """Move items between inventories + record the delta."""
        held = set(index.get(p.proposer_agent_id, {}))
        if any(u not in held for u in p.give_items):
            self._resolve(world, tick, p, "rejected",
                          f"{p.proposer_agent_id} no longer holds the "
                          f"offered items")
            return
        target_held = index.get(p.target_agent_id, {}) or {}
        # pick target items matching the desired receive kinds (first each)
        def _kind_of(v):
            return v.get("kind") if isinstance(v, dict) else v

        receive_uids, receive_kinds = [], []
        for kind in p.receive_items:
            uid = next((u for u, v in target_held.items()
                        if _kind_of(v) == kind and u not in receive_uids), None)
            if uid is not None:
                receive_uids.append(uid)
                receive_kinds.append(kind)
        # descriptors for the incoming items (granted fresh to the receiver)
        descriptors = []
        for uid in p.give_items:
            d = index.get(p.proposer_agent_id, {}).get(uid)
            if isinstance(d, dict):
                descriptors.append(dict(d))
        delta = TradeResolutionDelta(
            proposal_id=p.proposal_id, status="accepted", resolve_tick=tick,
            give_agent=p.proposer_agent_id, receive_agent=p.target_agent_id,
            moved_give_uids=list(p.give_items),
            moved_receive_uids=receive_uids,
            give_kinds=[_kind_of(index.get(p.proposer_agent_id, {}).get(u))
                        for u in p.give_items],
            receive_kinds=receive_kinds,
            item_descriptors=descriptors)
        self.transfers[p.proposal_id] = delta
        self.pending_deltas.append(delta)
        self.feedback.setdefault(p.proposer_agent_id, []).append(
            f"Your trade with {p.target_agent_id} was accepted.")
        self.feedback.setdefault(p.target_agent_id, []).append(
            f"You accepted a trade with {p.proposer_agent_id}.")
        p.status = TradeStatus.ACCEPTED
        p.resolve_tick = tick
        self._emit(world, "social.trade.accepted",
                   f"{p.proposer_agent_id} and {p.target_agent_id} "
                   f"complete a voluntary trade exchange.")

    def _resolve(self, world, tick: int, p: TradeProposal, status: str,
                 reason: str) -> None:
        p.status = TradeStatus(status)
        p.resolve_tick = tick
        delta = TradeResolutionDelta(
            proposal_id=p.proposal_id, status=status, resolve_tick=tick,
            give_agent=p.proposer_agent_id, receive_agent=p.target_agent_id,
            moved_give_uids=list(p.give_items))
        self.pending_deltas.append(delta)
        self.feedback.setdefault(p.proposer_agent_id, []).append(
            f"Your trade with {p.target_agent_id} was {status} "
            f"({reason}).")
        self.feedback.setdefault(p.target_agent_id, []).append(
            f"A trade proposal from {p.proposer_agent_id} was {status} "
            f"({reason}).")
        ev = {"accepted": "social.trade.accepted",
              "rejected": "social.trade.rejected",
              "expired": "social.trade.expired"}[status]
        self._emit(world, ev,
                   f"A trade between {p.proposer_agent_id} and "
                   f"{p.target_agent_id} {status} — {reason}.")

    # -------------------------------------------------------------- wire
    def summary(self, world, limit: int = 30) -> List[dict]:
        out = []
        for p in sorted(self.proposals.values(),
                        key=lambda p: p.spawn_tick)[-limit:]:
            out.append({
                "proposal_id": p.proposal_id,
                "spawn_tick": p.spawn_tick,
                "resolve_tick": p.resolve_tick,
                "proposer_agent_id": p.proposer_agent_id,
                "target_agent_id": p.target_agent_id,
                "proposer_group_id": p.proposer_group_id,
                "target_group_id": p.target_group_id,
                "give_count": len(p.give_items),
                "receive_items": list(p.receive_items),
                "status": p.status.value,
            })
        return out
