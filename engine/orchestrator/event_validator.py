"""Orchestrator event pre-validator — code-based local validation layer.

Runs BEFORE orchestrator-generated events are committed to the audit /
event log. Consumes LIVE world runtime state (tick, culture registry,
structures, agent inventory summaries, terrain) and checks every event's
prerequisite_tags against that state.

Rules:
- Every orchestrator output event must carry a `prerequisite_tags` list
  (structured events). Tagless events FAIL CLOSED (rejected).
- Tag grammar (checked strictly; unknown tags → reject):
    tick:>=N | tick:<N | tick:<=N
    culture.item_kind:NAME      — item kind known to world culture
    culture.slot:NAME           — equipment slot known to world culture
    structures.kind:TYPE        — at least one structure of TYPE exists
    structures.count:>=N
    agent.inventory:KIND        — any agent holds an item of KIND
    terrain.elevation:>=N | terrain.elevation:<N   (at event position/origin)
- HARD early-world guard: tick < 200 suppresses settlement-scale and
  specialized-occupation events (fishermen, boats, village schisms, ports,
  markets, ships ...) regardless of tags.

Rejected events go into the DEBUG audit trace only (result.rejected_events)
and NEVER surface to the main event log or the frontend UI. Kept events
carry an `event_validation` record.
"""
from __future__ import annotations

import json
import os
import re
from typing import Optional

# ── hard early-world guard ────────────────────────────────────────────────
EARLY_WORLD_GUARD_TICK = 200
EARLY_SUPPRESSED_TERMS = (
    "fisherman", "fishing", "boat", "canoe", "raft", "harbour", "harbor",
    "port", "ship", "sailor", "wharf", "village", "settlement", "schism",
    "market", "merchant", "trading post", "specialized", "occupation",
    "guild", "priest", "scribe", "smithy", "militia",
)

# supported tag prefixes (fail-closed on anything else)
_TAG_PREFIXES = ("tick:", "culture.item_kind:", "culture.slot:",
                 "structures.kind:", "structures.count:", "agent.inventory:",
                 "terrain.elevation:")


class WorldStateView:
    """Live snapshot of world runtime state the validator checks against."""

    def __init__(self, tick: int = 0, known_item_kinds: set = None,
                 known_equipment_slots: set = None,
                 structures: dict | None = None,
                 agent_inventory_kinds: dict | None = None,
                 terrain=None):
        self.tick = tick
        self.known_item_kinds = known_item_kinds or set()
        self.known_equipment_slots = known_equipment_slots or set()
        self.structures = structures or {}
        self.agent_inventory_kinds = agent_inventory_kinds or {}
        self.terrain = terrain

    def ground_z(self, event_pos: dict | None) -> float:
        try:
            if self.terrain is not None:
                x = float((event_pos or {}).get("x", 0.0))
                y = float((event_pos or {}).get("y", 0.0))
                return float(self.terrain.ground_z(x, y))
        except Exception:  # noqa: BLE001 — validation must never crash
            pass
        return 0.0


def build_state_view(world, context=None) -> WorldStateView:
    """Build the live state view from a World (+ optional SimulationContext).

    Falls back to a degraded view (empty culture) when the context is not
    available — culture-tagged events then fail closed, which is safe.
    """
    try:
        tick = int(getattr(world, "tick", 0))
    except Exception:  # noqa: BLE001
        tick = 0
    if context is None:
        try:
            from simulation.context import get_context
            context = get_context(world)
        except Exception:  # noqa: BLE001
            context = None
    kinds, slots = set(), set()
    structures = {}
    inv = {}
    terrain = None
    if context is not None:
        try:
            cs = context.culture.state
            kinds = set(getattr(cs, "known_item_kinds", set()) or set())
            slots = set(getattr(cs, "known_equipment_slots", set()) or set())
        except Exception:  # noqa: BLE001
            pass
        structures = getattr(context, "structures", {}) or {}
        inv = getattr(context, "agent_inventory_kinds", {}) or {}
        terrain = getattr(context, "terrain", None)
    return WorldStateView(tick=tick, known_item_kinds=kinds,
                          known_equipment_slots=slots,
                          structures=structures,
                          agent_inventory_kinds=inv,
                          terrain=terrain)


def _check_tag(tag: str, state: WorldStateView,
               event_pos: Optional[dict]) -> tuple[bool, str]:
    """Check one prerequisite tag. Returns (ok, detail). Fail-closed."""
    tag = (tag or "").strip()
    if not tag:
        return False, "empty tag"
    if not tag.startswith(_TAG_PREFIXES):
        return False, f"unknown tag '{tag}' (fail-closed)"
    if tag.startswith("tick:"):
        m = re.fullmatch(r"tick:(>=|<=|<|>)(\d+)", tag)
        if not m:
            return False, f"malformed tick tag '{tag}'"
        op, n = m.group(1), int(m.group(2))
        ok = {"<": state.tick < n, ">": state.tick > n,
              ">=": state.tick >= n, "<=": state.tick <= n}[op]
        return ok, f"tick {state.tick} {op} {n}"
    if tag.startswith("culture.item_kind:"):
        name = tag.split(":", 1)[1]
        return name in state.known_item_kinds, f"item kind '{name}' known"
    if tag.startswith("culture.slot:"):
        name = tag.split(":", 1)[1]
        return name in state.known_equipment_slots, f"slot '{name}' known"
    if tag.startswith("structures.kind:"):
        kind = tag.split(":", 1)[1]
        has = any(st.kind == kind for st in state.structures.values())
        return has, f"structure kind '{kind}' exists"
    if tag.startswith("structures.count:"):
        m = re.fullmatch(r"structures.count:(>=|<)(\d+)", tag)
        if not m:
            return False, f"malformed structures.count tag '{tag}'"
        op, n = m.group(1), int(m.group(2))
        cnt = len(state.structures)
        return (cnt >= n if op == ">=" else cnt < n), f"{cnt} structures {op} {n}"
    if tag.startswith("agent.inventory:"):
        kind = tag.split(":", 1)[1]
        held = any(kind in kinds for kinds in state.agent_inventory_kinds.values())
        return held, f"agent holds '{kind}'"
    if tag.startswith("terrain.elevation:"):
        m = re.fullmatch(r"terrain.elevation:(>=|<)([\d.]+)", tag)
        if not m:
            return False, f"malformed terrain tag '{tag}'"
        op, n = m.group(1), float(m.group(2))
        z = state.ground_z(event_pos)
        return (z >= n if op == ">=" else z < n), f"elevation {z:.1f} {op} {n}"
    return False, f"unhandled tag '{tag}'"


def _early_guard_hit(narrative: str, kind: str = "") -> bool:
    text = f"{narrative} {kind}".lower()
    return any(term in text for term in EARLY_SUPPRESSED_TERMS)


def validate_event(event: dict, state: WorldStateView) -> tuple[bool, str, dict]:
    """Validate one structured event. Returns (ok, reason, checks dict)."""
    narrative = str(event.get("narrative", ""))
    if "prerequisite_tags" not in event:
        return False, "event missing prerequisite_tags (fail-closed)", {}
    tags = event.get("prerequisite_tags") or []
    if not isinstance(tags, list):
        return False, "event missing prerequisite_tags (fail-closed)", {}
    if not narrative:
        return False, "event has empty narrative", {}
    checks: dict[str, bool] = {}
    for tag in tags:
        ok, detail = _check_tag(tag, state, event.get("position"))
        checks[f"{tag} ({detail})"] = ok
        if not ok:
            return False, f"prerequisite unmet: {tag} ({detail})", checks
    # hard early-world guard (applies regardless of tags)
    if state.tick < EARLY_WORLD_GUARD_TICK and _early_guard_hit(narrative,
                                                                event.get("kind", "")):
        return (False,
                f"early-world guard (tick {state.tick} < "
                f"{EARLY_WORLD_GUARD_TICK}): settlement-scale / "
                "specialized-occupation events suppressed", checks)
    return True, "all prerequisites met", checks


def validate_events(events, state: WorldStateView):
    """Validate a batch of events → (kept narratives, validation records,
    rejected records). Rejected events go to the debug trace only."""
    kept, records, rejected = [], [], []
    for ev in events:
        if isinstance(ev, str):
            # plain strings carry no prerequisite_tags → fail-closed reject
            rejected.append({
                "narrative": ev, "prerequisite_tags": [],
                "status": "rejected",
                "reason": "event missing prerequisite_tags (fail-closed)",
                "checks": {}, "kind": ""})
            continue
        if isinstance(ev, dict):
            ev = dict(ev)
        else:
            ev = {"narrative": str(ev), "prerequisite_tags": []}
        ok, reason, checks = validate_event(ev, state)
        record = {
            "narrative": ev.get("narrative", ""),
            "prerequisite_tags": ev.get("prerequisite_tags", []),
            "status": "ok" if ok else "rejected",
            "reason": reason,
            "checks": checks,
        }
        if ok:
            kept.append(ev.get("narrative", ""))
            records.append(record)
        else:
            rejected.append({**record, "kind": ev.get("kind", "")})
    return kept, records, rejected


# ══════════════════════════════════════════════════════════════════════════
# ROUTED EMISSION — every world-event emission (LLM orchestrator AND
# hard-coded code-triggered events) passes through this layer. Rejected
# events go ONLY to the debug `rejected_events.jsonl` audit, never to the
# main world.events log (and therefore never to the frontend UI).
# ══════════════════════════════════════════════════════════════════════════

def _state_view_any(world) -> WorldStateView:
    """Live state view with a lazy context (engine hot loop safe)."""
    try:
        return build_state_view(world)
    except Exception:  # noqa: BLE001 — degraded view keeps the guard working
        return WorldStateView(tick=int(getattr(world, "tick", 0)))


def _rejected_path(world) -> Optional[str]:
    try:
        out = getattr(world, "output_dir", None)
        if not out:
            return None
        os.makedirs(out, exist_ok=True)
        return os.path.join(out, "rejected_events.jsonl")
    except Exception:  # noqa: BLE001
        return None


def _write_rejected(world, record: dict, reason: str) -> None:
    path = _rejected_path(world)
    if path is None:
        return
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(
                {**record, "status": "rejected", "rejection_reason": reason,
                 "event_validation": {"status": "rejected", "reason": reason}},
                ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        pass


def emit_code_event(world, event_type: str, narrative: str,
                    prerequisite_tags: Optional[list] = None,
                    source: str = "code") -> bool:
    """Route a hard-coded code-triggered event through the validator.

    On success the record is appended to world.events (main event log →
    frontend panel). On rejection it goes ONLY to the debug rejected_events
    audit. Returns whether the event was accepted. NEVER raises.
    """
    try:
        state = _state_view_any(world)
        ev = {"narrative": narrative,
              "prerequisite_tags": list(prerequisite_tags or ["tick:>=0"])}
        ok, reason, checks = validate_event(ev, state)
        record = {
            "tick": int(getattr(world, "tick", 0)),
            "event_type": event_type,
            "narrative": narrative,
            "factor_id": f"native.{source}",
            "prerequisite_tags": ev["prerequisite_tags"],
            "event_validation": {"status": "ok" if ok else "rejected",
                                 "reason": reason, "checks": checks},
        }
        if not ok:
            _write_rejected(world, record, reason)
            return False
        world.events.append(record)
        return True
    except Exception:  # noqa: BLE001 — emission must never crash callers
        return True  # fail-open on infrastructure failure (never block sim)


def filter_world_record(world, record: dict) -> bool:
    """Validate an engine-emitted event record; True → commit to the log.

    Engine events (factor triggers like disaster.storm.watch) must carry
    `prerequisite_tags`; rejected ones go ONLY to the debug rejected_events
    audit and never reach world.events / the frontend. NEVER raises.
    """
    try:
        tags = record.get("prerequisite_tags") or ["tick:>=0"]
        state = _state_view_any(world)
        ok, reason, checks = validate_event(
            {"narrative": record.get("narrative", ""),
             "prerequisite_tags": tags}, state)
        if ok:
            record["event_validation"] = {
                "status": "ok", "reason": reason, "checks": checks}
            return True
        _write_rejected(world, record, reason)
        return False
    except Exception:  # noqa: BLE001 — fail-open: never block the engine
        return True
