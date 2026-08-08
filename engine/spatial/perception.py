"""Perception pipeline: per-agent, per-tick semantic observation.

Inputs (agent state, position, world state, world_objects, other agents'
PUBLIC state only) → semantic natural-language observation text for prompt
injection. Raw coordinate arrays NEVER enter agent prompts.

Privacy invariant: other agents' private inventory is never readable — only
AgentPublicState (position + visible_equipment) is consumed. The perceiving
agent's OWN private inventory is likewise never included in its observation.

Cultural gating: an equipped item in a slot the world culture does NOT yet
know (slot not in culture.known_equipment_slots) is INVISIBLE to perception
— the concept has not been invented yet.

VISION OCCLUSION (FUTURE EXTENSION — NOT IMPLEMENTED):
  Extension points are marked with `# [OCCLUSION]`. Occlusion filtering
  (terrain/line-of-sight blocking) is intentionally NOT executed.
"""
from __future__ import annotations

import math

from culture.culture_registry import CultureRegistry
from simulation.schemas import AgentPublicState, AgentRuntimeState
from spatial.world_map import WorldMap
from wrapper.config import config


def _factor_scalar(world, factor_id: str, default: float = 1.0) -> float:
    """Best-effort scalar from a factor's state dict (graceful fallback)."""
    try:
        states = world.factor_states(factor_id)
        if not states:
            return default
        for key in ("value", "final"):
            if key in states:
                v = states[key]
                if isinstance(v, (int, float)):
                    return float(v)
        for v in states.values():
            if isinstance(v, (int, float)):
                return float(v)
    except Exception:  # noqa: BLE001 — perception must never crash the sim
        return default
    return default


class PerceptionEngine:
    """Renders observation text for one agent given the shared world context."""

    def __init__(self, world_map: WorldMap, culture: CultureRegistry):
        self.world_map = world_map
        self.culture = culture
        # [OCCLUSION] reserved: occlusion filter callable will be attached here
        # when line-of-sight lands; today it is None and NO filtering happens.
        self.occlusion_filter = None

    # ------------------------------------------------------------------ radius
    def effective_vision_radius(self, world, rt: AgentRuntimeState) -> float:
        """Base radius modulated by climate.lux, physio.fatigue, alertness,
        and the vital-homeostat sleep-debt penalty (perception shrink)."""
        base = rt.vision_radius_base or config.agent_base_vision_radius
        lux = _factor_scalar(world, "climate.lux", default=1.0)
        fatigue = _factor_scalar(world, "physio.fatigue", default=0.0)
        # psych.alertness has no direct factor; closest proxies first, else 1.0
        alert = _factor_scalar(world, "psych.alertness", default=1.0)
        if alert == 1.0:
            alert = _factor_scalar(world, "psych.curiosity", default=1.0)
        # light modulates strongly (dim → poor vision); fatigue/alertness ±20%
        light_factor = 0.35 + 0.65 * min(1.0, max(0.0, lux))
        state_factor = max(0.4, 1.0 - 0.2 * fatigue) * max(0.5, min(1.5, alert))
        # sleep deprivation / vital stress shrinks perception
        vital = getattr(rt, "vital_penalties", {}) or {}
        radius_pen = float(vital.get("radius", 0.0) or 0.0)
        vital_factor = max(0.3, 1.0 - radius_pen)
        return round(base * light_factor * state_factor * vital_factor, 2)

    # ------------------------------------------------------------------ collect
    def _collect(self, agent_id: str, world, rt: AgentRuntimeState,
                 position: dict[str, float], radius: float,
                 world_objects: dict,
                 agents_public: dict[str, AgentPublicState]) -> dict:
        """Gather entities within Euclidean distance <= radius (no occlusion)."""
        found = {"agents": [], "objects": [], "landmarks": []}
        # [OCCLUSION] each candidate below would additionally pass through
        # self.occlusion_filter(observer_pos, target_pos, world) here — NOT
        # implemented; all candidates are currently visible within radius.
        for aid, pub in agents_public.items():
            if aid == agent_id:
                continue  # skip self
            d = math.hypot(pub.position["x"] - position["x"],
                           pub.position["y"] - position["y"])
            if d <= radius:
                found["agents"].append(pub)
        for obj in world_objects.values():
            d = math.hypot(obj.position["x"] - position["x"],
                           obj.position["y"] - position["y"])
            if d <= radius:
                found["objects"].append(obj)
        for lm in self.world_map.landmarks:
            d = math.hypot(lm.x - position["x"], lm.y - position["y"])
            if d <= radius + lm.radius:  # landmark is extended, not a point
                found["landmarks"].append(lm)
        return found

    # ------------------------------------------------------------------ render
    def _render_agents(self, pubs: list[AgentPublicState]) -> list[str]:
        lines = []
        for pub in pubs:
            parts = [f"{pub.agent_id} nearby"]
            # PUBLIC slots only — visible_equipment is the ONLY observable
            # agent field. Private inventory is structurally unreachable here.
            seen_slots = []
            for slot, item in pub.visible_equipment.items():
                if item is None:
                    continue
                if not self.culture.knows_slot(slot):
                    continue  # cultural concept not yet invented → invisible
                seen_slots.append(f"{slot} carries a {item.visual_descriptor}")
            if seen_slots:
                parts.append("; ".join(seen_slots))
            lines.append("- " + "; ".join(parts))
        return lines

    def _render_objects(self, objects: list) -> list[str]:
        # include the short object reference id so the LLM can point at the
        # exact object: "... (obj_00000042_...) 11 m away"
        return [f"- on the ground: {obj.item.visual_descriptor} "
                f"({obj.uid})" for obj in objects]

    def _render_landmarks(self, landmarks: list) -> list[str]:
        return [f"- {lm.name} ({lm.type}) in view" for lm in landmarks]

    # ------------------------------------------------------------------ 3D
    def _render_structures(self, structures: list) -> list[str]:
        lines = []
        for st in structures:
            desc = st.exterior_nl_descriptor or st.exterior_visual
            lines.append(
                f"- {desc} rises {len(st.floors)} floor(s), "
                f"about {st.height_m:.1f} m tall")
        return lines

    def _render_research(self, records: list) -> list[str]:
        lines = []
        for rec in records:
            lines.append(f"- Scientific observation ({rec.category}): "
                         f"{rec.title} — {rec.summary}")
        return lines

    def _render_native(self, native: dict) -> list[str]:
        lines = []
        for v in native.get("vegetation", []):
            if v.exhausted or v.size <= 0:
                lines.append(f"- A {v.kind} of {v.species}, cut over — "
                             f"nothing left to harvest ({v.uid})")
            elif v.max_size > 0 and v.size <= v.max_size // 2:
                lines.append(f"- A {v.kind} of {v.species}, mostly cut-over, "
                             f"few stems left ({v.size}) ({v.uid})")
            else:
                lines.append(f"- A {v.kind} of {v.species} ({v.size} stems) "
                             f"grows nearby ({v.uid})")
        for d in native.get("deposits", []):
            if d.exhausted or d.quantity <= 0:
                lines.append(f"- An empty {d.kind}, exhausted — "
                             f"nothing remains ({d.uid})")
            else:
                lines.append(f"- A {d.kind} glitters in the ground "
                             f"({d.quantity} units visible) ({d.uid})")
        for h in native.get("herds", []):
            if h.state == "fleeing":
                lines.append(f"- A {h.kind} of {h.species} is fleeing "
                             f"in panic from a recent hunt! ({h.uid})")
            else:
                lines.append(f"- A {h.kind} of {h.species} ({h.size} head) "
                             f"is {h.state} nearby ({h.uid})")
        return lines

    def _biomass_terrain_line(self, world, position: dict) -> list[str]:
        """Nearby terrain biomass condition (seasonal wild-plant cycle)."""
        try:
            sys_ = getattr(world, "_biomass_system", None)
            if sys_ is None:
                return []
            cx = int(float(position.get("x", 0.0)) // 64.0)
            cy = int(float(position.get("y", 0.0)) // 64.0)
            b = sys_.chunk_biomass(world, cx, cy)
            if b >= sys_.cfg.forage_min_biomass * 2:
                return ["- Nearby terrain: high wild-plant biomass"]
            if b <= sys_.cfg.depleted_threshold:
                return ["- Nearby terrain: biomass depleted by grazing"]
            return ["- Nearby terrain: sparse wild-plant growth"]
        except Exception:  # noqa: BLE001
            return []

    def _render_terrain(self, position: dict, terrain) -> list[str]:
        try:
            z = terrain.ground_z(position.get("x", 0.0), position.get("y", 0.0))
            lines = [f"- The ground here lies at {z:.1f} m elevation."]
            cell = terrain.surface_at(float(position.get("x", 0.0)),
                                      float(position.get("y", 0.0)))
            mat = getattr(cell, "surface_material", "dry_soil")
            depth = getattr(cell, "material_depth", 0.0)
            lines.append(f"- The surface underfoot is {mat}"
                         + (f" ({depth:.1f} m deep)"
                            if depth >= 0.3 and mat != "dry_soil" else "")
                         + ".")
            return lines
        except Exception:  # noqa: BLE001
            return []

    # ------------------------------------------------------------------ perceive
    def perceive(self, agent_id: str, world, rt: AgentRuntimeState,
                 world_objects: dict,
                 agents_public: dict[str, AgentPublicState],
                 structures: dict | None = None,
                 research=None, terrain=None, native=None) -> str:
        """Full perception pass → semantic observation text (never raises).

        `structures` (dict uid->StructureInstance), `research`
        (ResearchRegistry), `terrain` (TerrainChunkSystem) and `native`
        (dict with vegetation/deposits/herds) are optional extension inputs —
        callers without them get the base behaviour.
        """
        try:
            position = rt.position or {"x": 0.0, "y": 0.0}
            radius = self.effective_vision_radius(world, rt)
            found = self._collect(agent_id, world, rt, position, radius,
                                  world_objects, agents_public)
            lines = [f"Your effective vision radius is {radius:.1f} m."]
            if found["agents"]:
                lines.append("Other beings you can see:")
                lines.extend(self._render_agents(found["agents"]))
            if found["objects"]:
                lines.append("Objects on the ground you can see:")
                lines.extend(self._render_objects(found["objects"]))
            if found["landmarks"]:
                lines.append("Landmarks in view:")
                lines.extend(self._render_landmarks(found["landmarks"]))
            # 3D: structures within radius (exterior visibility)
            if structures:
                near = []
                for st in structures.values():
                    d = math.hypot(st.position["x"] - position.get("x", 0.0),
                                   st.position["y"] - position.get("y", 0.0))
                    if d <= radius + 5.0:
                        near.append(st)
                if near:
                    lines.append("Structures you can see:")
                    lines.extend(self._render_structures(near))
            # 3D: terrain elevation line
            if terrain is not None:
                lines.extend(self._render_terrain(position, terrain))
                lines.extend(self._biomass_terrain_line(world, position))
            # weather-hazard zone text (active wildfire/flood/storm)
            hsys = getattr(world, "_hazard_system", None)
            if hsys is not None:
                zone = hsys.zone_text(world, position)
                if zone:
                    lines.append(zone)
            # social-group membership line
            gsys = getattr(world, "_group_system", None)
            if gsys is not None:
                grp = gsys.group_of(agent_id)
                if grp is not None:
                    lines.append(f"- You are a member of {grp.group_id} "
                                 f"social-group ({len(grp.member_agent_ids)} "
                                 f"members).")
            # active-conflict situational text for group members
            csys = getattr(world, "_conflict_system", None)
            if csys is not None:
                ctext = csys.zone_text(world, agent_id)
                if ctext:
                    lines.append(ctext)
            # native world content (vegetation / deposits / wildlife)
            if native:
                nlines = self._render_native(native)
                if nlines:
                    lines.append("Native life and resources you can see:")
                    lines.extend(nlines)
            # research knowledge spread (cultural observation diffusion)
            if research is not None:
                try:
                    recs = research.recent(position=position, radius=radius,
                                           limit=2)
                    if recs:
                        lines.append("Scientific observations you recall:")
                        lines.extend(self._render_research(recs))
                except Exception:  # noqa: BLE001
                    pass
            if len(lines) == 1:
                lines.append("Nothing else notable within sight.")
            return "\n".join(lines)
        except Exception:  # noqa: BLE001 — perception degradation is graceful
            return "Your senses return nothing (perception degraded)."
