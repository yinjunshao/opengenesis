"""Open-ended, recipe-free crafting resolver.

Flow:
1. Agent intent kind="craft" arrives with target_item description + material
   item uids (from the agent's OWN inventory).
2. Preliminary material check: do the uids exist in the agent's inventory?
   Missing → reject EARLY (audit warning, no LLM call, nothing consumed).
3. Wrap the proposal and send to the WorldOrchestrator for deep plausibility
   validation (no hard-coded recipe tables — validation is the orchestrator's
   job, driven by materials, world conditions and cultural knowledge).
4. APPROVED → consume materials, spawn a new ItemInstance (pioneering fills
   invented_by_agent / invented_tick), land it in the agent's inventory.
   REJECTED → nothing consumed; the verdict reason feeds the agent's
   next-tick perception so it understands WHY the craft failed.
"""
from __future__ import annotations

import hashlib
import uuid
from typing import Optional

from culture.inventory_equipment import (
    make_item,
    remove_item,
)
from orchestrator.orchestrator import WorldOrchestrator
from orchestrator.schemas import CraftProposal, CraftVerdict
from simulation.schemas import (
    AgentRuntimeState,
    ItemInstance,
    MaterialQuantity,
    ResourceDepositInstance,
    StructureFeature,
    StructureFloor,
    StructureInstance,
    VegetationInstance,
    WildlifeHerdInstance,
    pos3,
)

# structure-intent keywords in the target description → vertical construction
STRUCTURE_HINTS = ("tower", "structure", "shelter", "scaffold", "building",
                   "house", "dwelling", "hut")

# ── harvest / hunt tuning (code-based pre-checks; additive knobs) ──
HARVEST_RANGE_M = 12.0            # max distance to a native target
HARVEST_VEG_YIELD = 3             # stems cut per harvest action
HARVEST_DEP_YIELD = 2             # units extracted per harvest action
HUNT_YIELD = 2                    # head taken per hunt action
INJURY_RISK = {"wolf": 0.25, "boar": 0.2}   # dangerous prey injury rolls
DEPOSIT_ITEM_KIND = {"flint_outcrop": "flint", "iron_ore": "iron_ore",
                     "clay_bed": "clay", "stone": "stone"}
FLOOR_HEIGHT_M = 3.0


def _f(value) -> float | None:
    """Float-or-None coercion (graceful on junk intent parameters)."""
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _structure_descriptor(kind: str, floors_n: int, lean_deg: float,
                          features: list) -> str:
    """Human-readable exterior descriptor for perception (semantic, no mesh)."""
    parts = [f"a {kind} of stone and timber, {floors_n} stories tall"]
    if lean_deg and lean_deg > 3.0:
        parts.append(f"leaning {lean_deg:.0f} degrees")
    if features:
        kinds: dict[str, int] = {}
        for f in features:
            kinds[f.kind] = kinds.get(f.kind, 0) + 1
        parts.append("pierced by " + ", ".join(
            f"{n} {k}" + ("s" if n > 1 else "") for k, n in kinds.items()))
    return ", ".join(parts)


class CraftResolver:
    """Resolves craft intents through orchestrator-backed validation."""

    def __init__(self, orchestrator: WorldOrchestrator | None = None):
        # orchestrator is created lazily on first use if not injected
        self._orchestrator = orchestrator

    @property
    def orchestrator(self) -> WorldOrchestrator:
        if self._orchestrator is None:
            self._orchestrator = WorldOrchestrator()
        return self._orchestrator

    # ------------------------------------------------------------------ resolve
    def resolve_craft(self, rt: AgentRuntimeState, agent_id: str,
                      world, parameters: dict,
                      culture_state=None, context=None) -> dict:
        """Full craft resolution. Returns an outcome dict — NEVER raises.

        outcome keys: {"status": "approved"|"rejected"|"invalid",
                       "outcome": narrative str, "verdict": CraftVerdict|None,
                       "item": ItemInstance|None, "structure": StructureInstance|None}

        When the target describes a vertical structure ('tower', ...) and
        `context` (SimulationContext) is provided, an APPROVED verdict spawns
        a stackable StructureInstance in the world instead of an inventory item.
        """
        # 1. extract proposal fields from the intent parameters
        target_kind = str(parameters.get("target_item_kind")
                          or parameters.get("target_item") or "").strip()
        material_uids = parameters.get("material_item_uids") or []
        if isinstance(material_uids, str):
            material_uids = [material_uids]
        material_uids = [str(u) for u in material_uids]
        if not target_kind:
            return self._reject("invalid", None,
                                "craft intent missing target_item_kind")

        # 2. preliminary material check (early reject — no LLM call)
        owned = {item.uid for item in rt.inventory}
        missing = [uid for uid in material_uids if uid not in owned]
        if missing:
            return self._reject(
                "invalid", None,
                f"craft rejected early: materials missing from inventory: {missing}")

        # vertical-structure intent detection ('build a tower', ...)
        is_structure = bool(parameters.get("structure")) or any(
            hint in target_kind for hint in STRUCTURE_HINTS)
        if is_structure and context is None:
            return self._reject(
                "invalid", None,
                "structure construction requires world context")

        # ── semantic structure parameters (custom features / lean / dims) ──
        dims = parameters.get("dimensions") or {}
        if isinstance(dims, dict) and dims:
            dims = {k: float(v) for k, v in dims.items() if k in ("width", "depth")}
        width = _f(dims.get("width"))
        depth = _f(dims.get("depth"))
        floors_n = int(parameters.get("floors") or 0)
        lean_deg = _f(parameters.get("lean_angle_deg"))
        lean_dir = _f(parameters.get("lean_direction_deg"))
        ref_uid = str(parameters.get("structure_ref_uid") or "").strip()
        raw_features = parameters.get("features") or []
        if isinstance(raw_features, str):
            raw_features = []
        custom = bool(dims) or lean_deg is not None or lean_dir is not None \
            or raw_features or bool(ref_uid)

        # ── parameter-completeness rule (custom structures only) ──
        # A custom build needs explicit numeric dimensions OR a reference to
        # an existing structure; missing key parameters → reject with
        # descriptive feedback. Simple small-item crafting needs no dims.
        if is_structure and custom and not ref_uid:
            missing = []
            if width is None or depth is None:
                missing.append("width/depth dimensions")
            if floors_n <= 0:
                missing.append("floor count")
            if missing:
                return self._reject(
                    "invalid", None,
                    "custom structure rejected: missing key dimensions — "
                    + ", ".join(missing)
                    + ". Provide explicit numeric dimensions (width/depth/height "
                      "or floors) or reference an existing structure "
                      "(structure_ref_uid).")

        proposal = CraftProposal(
            agent_id=agent_id, target_item_kind=target_kind,
            material_item_uids=material_uids,
            current_tick=int(getattr(world, "tick", 0)),
            is_structure=is_structure,
            dimensions={"width": width, "depth": depth}
            if (width is not None or depth is not None) else None,
            floors=floors_n if floors_n > 0 else None,
            lean_angle_deg=lean_deg,
            lean_direction_deg=lean_dir,
            structure_ref_uid=ref_uid or None,
            features=raw_features if raw_features else None,
        )

        # 3. orchestrator deep plausibility validation (open-ended)
        verdict = self.orchestrator.validate_craft(proposal, world,
                                                   culture_state=culture_state)

        # 4. apply verdict
        if not verdict.approved:
            return self._reject(
                "rejected", verdict,
                f"craft rejected by orchestrator: {verdict.verdict_reason}")

        # APPROVED: consume materials, then spawn item OR vertical structure
        consumed_kinds: dict[str, int] = {}
        for uid in material_uids:
            ok, it = remove_item(rt, uid)
            if ok and it is not None:
                consumed_kinds[it.kind] = consumed_kinds.get(it.kind, 0) + 1

        if is_structure:
            structure = self._build_structure(
                rt, agent_id, world, target_kind, consumed_kinds,
                parameters, verdict, context,
                width_m=width, depth_m=depth, floors_n=floors_n,
                lean_deg=lean_deg, lean_dir=lean_dir,
                raw_features=raw_features, ref_uid=ref_uid)
            if structure is None:
                return self._reject(
                    "invalid", verdict,
                    "structure construction failed (site elevation unavailable)")
            return {
                "status": "approved", "outcome":
                    f"built {structure.display_name} "
                    f"({len(structure.floors)} floors, {structure.height_m:.1f} m "
                    f"tall, pioneering={verdict.is_pioneering})",
                "verdict": verdict, "item": None, "structure": structure,
            }

        item = make_item(
            kind=target_kind,
            display_name=target_kind.replace("_", " ").title(),
            visual_descriptor=f"a hand-crafted {target_kind.replace('_', ' ')}",
            weight=0.8,
            organic_decay_rate=0.02 if verdict.is_pioneering else 0.0,
            invented_by_agent=agent_id if verdict.is_pioneering else None,
            invented_tick=proposal.current_tick if verdict.is_pioneering else None,
        )
        rt.inventory.append(item)
        rt.inventory_current_weight = rt.weight()
        return {
            "status": "approved", "outcome":
                f"crafted {item.display_name} (pioneering={verdict.is_pioneering})",
            "verdict": verdict, "item": item, "structure": None,
        }

    # ------------------------------------------------------------------ harvest
    def resolve_harvest(self, rt: AgentRuntimeState, agent_id: str, world,
                        parameters: dict, context) -> dict:
        """Harvest/hunt a chunk-embedded native entity (code-based; NEVER
        raises, no LLM involvement).

        Pre-checks (reject with descriptive feedback, consume nothing):
          1. agent within HARVEST_RANGE_M of the target native entity
          2. vegetation/deposit still has yield (not exhausted)
          3. hunt targets must be WildlifeHerdInstance; dangerous prey
             (wolf/boar) roll a small deterministic injury risk

        outcome keys: {"status": "approved"|"rejected"|"invalid",
                       "outcome": narrative str, "event_type": str|None,
                       "items": [ItemInstance...], "target": entity|None}
        """
        import math
        try:
            # ── parameter aliasing (LLM key variations must not silently
            #    break gather): target_uid/target, resource/resource_type are
            #    synonyms; amount/quantity accepted (fixed-yield gather)
            target_uid = str(parameters.get("target_uid")
                             or parameters.get("target") or "").strip()
            resource_kw = str(parameters.get("resource")
                              or parameters.get("resource_type")
                              or parameters.get("target_item") or "").strip()
            # fauna individuals (state-machine wildlife): butcher corpses or
            # hunt living fauna; butchering infected fauna risks zoonosis
            if target_uid.startswith("fauna_"):
                return self._hunt_fauna(rt, agent_id, world, parameters,
                                        context, target_uid)
            # forage: gather wild-plant food from high-biomass terrain —
            # checked BEFORE semantic resolution (the keyword IS the trigger)
            if target_uid in ("forage", "forage_plants", "plants",
                              "wild_plants") or resource_kw in (
                    "forage", "forage plants", "wild plant", "wild plants",
                    "berries", "edible plants", "plants", "wild food",
                    "plant food"):
                return self._forage_food(rt, agent_id, world, context)
            # semantic resolution: no target id, but a resource description
            # → match against nearby visible native entities / fauna
            if not target_uid and resource_kw:
                target_uid = self._resolve_semantic_target(context, world,
                                                           rt, resource_kw)
            if not target_uid:
                return {"status": "invalid",
                        "outcome": "gather intent malformed — need "
                                   "target_uid (or a resource description "
                                   "like 'flint' or 'birch') "
                                   "[malformed_parameters]",
                        "event_type": None, "items": [], "target": None}
            target = self._find_native(context, target_uid)
            if target is None:
                return {"status": "invalid",
                        "outcome": f"gather rejected: no native entity "
                                   f"'{target_uid}' in the world "
                                   f"[target_not_found]",
                        "event_type": None, "items": [], "target": None}
            pos = rt.position or {"x": 0.0, "y": 0.0}
            dist = math.hypot(target.position["x"] - float(pos.get("x", 0.0)),
                              target.position["y"] - float(pos.get("y", 0.0)))
            if dist > HARVEST_RANGE_M:
                return {"status": "rejected",
                        "outcome": f"gather rejected: out of range — "
                                   f"{dist:.1f} m away (need ≤ "
                                   f"{HARVEST_RANGE_M:.0f} m); walk closer "
                                   f"[too_far_away]",
                        "event_type": None, "items": [], "target": target}
            # explicit depletion gate (reason tag, keeps sub-method texts)
            if isinstance(target, (VegetationInstance, ResourceDepositInstance)):
                depleted = (getattr(target, "size", 1) <= 0 if
                            isinstance(target, VegetationInstance)
                            else getattr(target, "quantity", 1) <= 0)
                if depleted:
                    return {"status": "rejected",
                            "outcome": f"gather rejected: {target.kind} is "
                                       f"exhausted — nothing remains "
                                       f"[resource_depleted]",
                            "event_type": None, "items": [],
                            "target": target}
            # category dispatch
            if isinstance(target, VegetationInstance):
                return self._harvest_vegetation(rt, agent_id, world,
                                                parameters, context, target)
            if isinstance(target, ResourceDepositInstance):
                return self._harvest_deposit(rt, agent_id, world,
                                             parameters, context, target)
            if isinstance(target, WildlifeHerdInstance):
                return self._hunt_herd(rt, agent_id, world,
                                       parameters, context, target)
            return {"status": "invalid",
                    "outcome": f"harvest rejected: unsupported target "
                               f"'{target_uid}'",
                    "event_type": None, "items": [], "target": target}
        except Exception as e:  # noqa: BLE001 — harvest must never crash the sim
            return {"status": "invalid",
                    "outcome": f"harvest rejected: resolution failed: {e}",
                    "event_type": None, "items": [], "target": None}

    def _hunt_fauna(self, rt: AgentRuntimeState, agent_id: str, world,
                    parameters: dict, context, target_uid: str) -> dict:
        """Butcher a fauna carcass or hunt a living fauna individual.

        Code-based, deterministic (seed + fauna + tick); never raises.
        Butchering infected fauna exposes the agent to zoonotic disease
        (the lifecycle applies the infection roll — it owns the baseline).
        """
        import math
        try:
            fauna = getattr(world, "fauna", {}) or {}
            f = fauna.get(target_uid)
            if f is None:
                return {"status": "invalid",
                        "outcome": f"harvest rejected: no fauna "
                                   f"'{target_uid}' in the world",
                        "event_type": None, "items": [], "target": None}
            sys_ = getattr(world, "_fauna_system", None)
            sp = sys_.catalog.get(f.species_uid) if sys_ else None
            if sp is None:
                return {"status": "invalid",
                        "outcome": f"harvest rejected: unknown fauna species "
                                   f"'{f.species_uid}'",
                        "event_type": None, "items": [], "target": f}
            pos = rt.position or {"x": 0.0, "y": 0.0}
            dist = math.hypot(f.position.x - float(pos.get("x", 0.0)),
                              f.position.y - float(pos.get("y", 0.0)))
            if dist > HARVEST_RANGE_M:
                return {"status": "rejected",
                        "outcome": f"harvest rejected: out of range — "
                                   f"{dist:.1f} m away (need ≤ "
                                   f"{HARVEST_RANGE_M:.0f} m); walk closer",
                        "event_type": None, "items": [],
                        "target": f, "fauna_target": target_uid}
            from orchestrator.event_validator import emit_code_event
            # ── butcher a carcass ──
            if f.state == "dead":
                items = []
                for kind, qty in sp.resource_yield.items():
                    for _ in range(int(qty)):
                        item = make_item(
                            kind=kind,
                            display_name=f"{kind} ({sp.uid})",
                            visual_descriptor=f"butchered {kind} from "
                                              f"a {sp.uid}",
                            weight=0.5,
                            organic_decay_rate=0.08 if kind == "meat" else 0.0)
                        if self._grant(rt, item):
                            items.append(item)
                return {"status": "approved",
                        "outcome": f"butchered {sp.uid} carcass — "
                                   f"{len(items)} item(s)",
                        "event_type": None, "items": items,
                        "target": f, "fauna_target": target_uid}
            # ── hunt a living fauna individual ──
            h = hashlib.md5(f"{world.seed}|{target_uid}|{world.tick}"
                            .encode()).hexdigest()
            roll = int(h[:8], 16) / 0xFFFFFFFF
            chance = max(0.2, min(0.95, 1.0 - sp.body_mass / 40.0))
            if roll >= chance:
                f.flee_ticks = 5
                f.state = "fleeing"
                return {"status": "rejected",
                        "outcome": f"hunt failed — the {sp.uid} slipped "
                                   f"away ({roll:.2f} vs {chance:.2f})",
                        "event_type": None, "items": [],
                        "target": f, "fauna_target": target_uid}
            # success: kill + yield + fight-back injury for predators
            f.state = "dead"
            f.dead_tick = world.tick
            f.health = 0.0
            et = ("fauna.kill.herbivore" if not sp.is_predator
                  else "fauna.kill.predator")
            emit_code_event(world, et,
                            f"{agent_id} hunted down {target_uid} "
                            f"({sp.uid})",
                            prerequisite_tags=["tick:>=0"], source="fauna")
            items = []
            for kind, qty in sp.resource_yield.items():
                for _ in range(int(qty)):
                    item = make_item(
                        kind=kind,
                        display_name=f"{kind} ({sp.uid})",
                        visual_descriptor=f"fresh {kind} from a {sp.uid}",
                        weight=0.5,
                        organic_decay_rate=0.08 if kind == "meat" else 0.0)
                    if self._grant(rt, item):
                        items.append(item)
            inj = ""
            if sp.attack_damage > 0:
                ih = hashlib.md5(f"{world.seed}|{target_uid}|inj"
                                 .encode()).hexdigest()
                if int(ih[:8], 16) / 0xFFFFFFFF < 0.25:
                    rt.injuries = int(getattr(rt, "injuries", 0) or 0) + 1
                    inj = " — the creature fought back (you are injured)"
            return {"status": "approved",
                    "outcome": f"hunted {sp.uid} — {len(items)} item(s)"
                               f"{inj}",
                    "event_type": et, "items": items,
                    "target": f, "fauna_target": target_uid}
        except Exception as e:  # noqa: BLE001
            return {"status": "invalid",
                    "outcome": f"harvest rejected: fauna resolution "
                               f"failed: {e}",
                    "event_type": None, "items": [], "target": None}

    def resolve_trade(self, rt, agent_id: str, world, parameters: dict,
                      context) -> dict:
        """PROPOSE_TRADE handler: create a pending trade proposal.

        give_items may be item uids OR kinds (resolved to owned uids).
        Valuation/currency rules are NEVER interpreted here. Explicit
        outcome on every path. NEVER raises.
        """
        try:
            target = str(parameters.get("target_agent_id")
                         or parameters.get("target_agent")
                         or parameters.get("target") or "").strip()
            give = parameters.get("give_items") or parameters.get("give") or []
            receive = parameters.get("receive_items") or parameters.get("receive") or []
            if isinstance(give, str):
                give = [give]
            if isinstance(receive, str):
                receive = [receive]
            give = [str(g) for g in give][:8]
            receive = [str(r) for r in receive][:8]
            if not target or not give:
                return {"status": "invalid",
                        "outcome": "trade proposal malformed — need "
                                   "target_agent_id and give_items "
                                   "[malformed_parameters]",
                        "event_type": None, "items": [], "target": None}
            if target == agent_id:
                return {"status": "invalid",
                        "outcome": "trade proposal rejected: cannot trade "
                                   "with yourself",
                        "event_type": None, "items": [], "target": None}
            # resolve give items: accept uids or kinds → owned uids
            owned = {i.uid: i for i in rt.inventory}
            give_uids, seen = [], set()
            for g in give:
                uid = None
                if g in owned and g not in seen:
                    uid = g
                else:
                    match = next((u for u, i in owned.items()
                                  if i.kind == g and u not in seen), None)
                    if match is not None:
                        uid = match
                if uid is not None:
                    give_uids.append(uid)
                    seen.add(uid)
            if not give_uids:
                return {"status": "rejected",
                        "outcome": "trade proposal rejected: you do not "
                                   "hold the offered items "
                                   "[resource_depleted]",
                        "event_type": None, "items": [], "target": None}
            tsys = getattr(world, "_trade_system", None)
            if tsys is None:
                from social.trading import TradeSystem, TradeConfig
                cfg = getattr(world, "_trade_config", None) or TradeConfig()
                tsys = TradeSystem(config=cfg)
                world._trade_system = tsys
                world._trade_config = cfg
            p = tsys.propose(world, int(getattr(world, "tick", 0)),
                             agent_id, target, give_uids, receive)
            if p is None:
                return {"status": "rejected",
                        "outcome": "trade proposal rejected: too many open "
                                   "proposals",
                        "event_type": None, "items": [], "target": None}
            return {"status": "approved",
                    "outcome": f"trade proposal {p.proposal_id} extended "
                               f"to {target}: {len(give_uids)} item(s) for "
                               f"{receive or 'offer'}",
                    "event_type": None, "items": [], "target": None}
        except Exception as exc:  # noqa: BLE001
            return {"status": "invalid",
                    "outcome": f"trade proposal failed: {exc}",
                    "event_type": None, "items": [], "target": None}

    def _forage_food(self, rt, agent_id: str, world, context) -> dict:
        """Forage wild-plant food from the local terrain biomass store.

        Success depends on remaining chunk biomass; a successful forage
        depletes it (grazing_damage-style consumption). Explicit failure
        feedback when the local biomass is exhausted. NEVER raises.
        """
        try:
            from ecology.biomass import BiomassSystem, BiomassConfig
            sys_ = getattr(world, "_biomass_system", None)
            if sys_ is None:
                cfg = getattr(world, "_biomass_config", None) or BiomassConfig()
                sys_ = BiomassSystem(config=cfg)
                world._biomass_system = sys_
                world._biomass_config = cfg
            pos = rt.position or {"x": 0.0, "y": 0.0}
            cx = int(float(pos.get("x", 0.0)) // 64.0)
            cy = int(float(pos.get("y", 0.0)) // 64.0)
            before = sys_.chunk_biomass(world, cx, cy)
            ok, after = sys_.forage(world, pos)
            if not ok:
                return {"status": "rejected",
                        "outcome": "gather rejected: local plant biomass is "
                                   "depleted here [resource_depleted]",
                        "event_type": None, "items": [], "target": None}
            items = []
            granted = 0
            for _ in range(max(1, int(sys_.cfg.forage_yield))):
                item = make_item(kind="wild_plants",
                                 display_name="wild plants",
                                 visual_descriptor="a bundle of edible "
                                                   "wild plants",
                                 weight=0.4, organic_decay_rate=0.1)
                if self._grant(rt, item):
                    granted += 1
                    items.append(item)
            return {"status": "approved",
                    "outcome": f"gathered {granted} wild plants (local plant "
                               f"biomass {before:.0f} → {after:.0f})",
                    "event_type": "biomass.forage", "items": items,
                    "target": None}
        except Exception as exc:  # noqa: BLE001
            return {"status": "invalid",
                    "outcome": f"gather rejected: forage failed: {exc}",
                    "event_type": None, "items": [], "target": None}

    def _resolve_semantic_target(self, context, world, rt, keyword: str) -> str:
        """Match a resource description ('flint', 'birch', 'deer') against
        nearby visible native entities / fauna within perception radius.

        Returns a target uid or "" (no match). NEVER raises.
        """
        try:
            import math
            kw = keyword.lower().strip()
            if not kw:
                return ""
            pos = rt.position or {"x": 0.0, "y": 0.0}
            radius = float(getattr(rt, "vision_radius_base", 30.0) or 30.0)
            best, best_d = "", 1e9
            terr = getattr(context, "terrain", None)
            if terr is not None:
                for (cx, cy), contents in list(
                        getattr(terr, "_biomes", {}).items()):
                    for ent in (list(getattr(contents, "vegetation", []))
                                + list(getattr(contents, "deposits", []))
                                + list(getattr(contents, "herds", []))):
                        hay = (f"{ent.kind} "
                               f"{getattr(ent, 'species', '')} "
                               f"{ent.uid}").lower()
                        if kw not in hay:
                            continue
                        p = ent.position
                        d = math.hypot(float(p["x"]) - float(pos.get("x", 0.0)),
                                       float(p["y"]) - float(pos.get("y", 0.0)))
                        if d <= radius and d < best_d:
                            best, best_d = ent.uid, d
            # fauna species match
            fauna = getattr(world, "fauna", {}) if world is not None else {}
            for fid, f in fauna.items():
                if kw not in f.species_uid.lower() and kw not in fid.lower():
                    continue
                d = math.hypot(float(f.position.x) - float(pos.get("x", 0.0)),
                               float(f.position.y) - float(pos.get("y", 0.0)))
                if d <= radius and d < best_d:
                    best, best_d = fid, d
            return best
        except Exception:  # noqa: BLE001
            return ""

    def _find_native(self, context, uid: str):
        """Locate a native entity by uid (parses chunk coords from the uid;
        falls back to scanning all loaded biomes)."""
        terrain = getattr(context, "terrain", None)
        if terrain is None:
            return None
        parts = uid.split("_")
        if len(parts) >= 4:
            try:
                cx, cy = int(parts[2]), int(parts[3])
                contents = terrain.biome_contents(cx, cy)
                for lst in (contents.vegetation, contents.deposits,
                            contents.herds):
                    for ent in lst:
                        if ent.uid == uid:
                            return ent
            except (ValueError, IndexError):
                pass
        for contents in terrain.all_loaded_biomes().values():
            for lst in (contents.vegetation, contents.deposits, contents.herds):
                for ent in lst:
                    if ent.uid == uid:
                        return ent
        return None

    def _grant(self, rt, item: ItemInstance) -> bool:
        """Add an item to inventory if weight capacity allows."""
        if rt.weight() + item.weight > rt.inventory_max_weight:
            return False
        rt.inventory.append(item)
        rt.inventory_current_weight = rt.weight()
        return True

    def _emit_event(self, world, event_type: str, narrative: str) -> None:
        """Emit a code-triggered harvest event THROUGH the event validator.

        Rejected events (e.g. anachronistic narratives at early ticks) go
        only to the debug rejected_events audit — never the main event log.
        """
        try:
            from orchestrator.event_validator import emit_code_event
            emit_code_event(world, event_type, narrative,
                            prerequisite_tags=["tick:>=0"],
                            source="harvest")
        except Exception:  # noqa: BLE001
            pass

    def _harvest_vegetation(self, rt, agent_id, world, parameters,
                            context, veg: VegetationInstance) -> dict:
        if veg.exhausted or veg.size <= 0:
            return {"status": "rejected",
                    "outcome": f"harvest rejected: this {veg.kind} of "
                               f"{veg.species} is cut over — nothing left",
                    "event_type": None, "items": [], "target": veg}
        take = min(HARVEST_VEG_YIELD, veg.size)
        veg.size -= take
        if veg.size <= 0:
            veg.size = 0
            veg.exhausted = True
        items = []
        for _ in range(take):
            it = make_item(kind="timber",
                           display_name="timber",
                           visual_descriptor=f"a {veg.species} timber",
                           weight=0.6, organic_decay_rate=0.04)
            if not self._grant(rt, it):
                break  # capacity reached — stop granting (source already cut)
            items.append(it)
        self._emit_event(
            world, "resource.forest.harvested",
            f"{agent_id} harvested {take} {veg.species} stems from a "
            f"{veg.kind}"
            + (", leaving it cut over" if veg.exhausted else ""))
        return {"status": "approved",
                "outcome": f"harvested {take} {veg.species} stems "
                           f"({len(items)} timber granted); {veg.size} left",
                "event_type": "resource.forest.harvested",
                "items": items, "target": veg}

    def _harvest_deposit(self, rt, agent_id, world, parameters,
                         context, dep: ResourceDepositInstance) -> dict:
        if dep.exhausted or dep.quantity <= 0:
            return {"status": "rejected",
                    "outcome": f"harvest rejected: this {dep.kind} is "
                               f"exhausted — nothing remains",
                    "event_type": None, "items": [], "target": dep}
        take = min(HARVEST_DEP_YIELD, dep.quantity)
        dep.quantity -= take
        if dep.quantity <= 0:
            dep.quantity = 0
            dep.exhausted = True
        item_kind = DEPOSIT_ITEM_KIND.get(dep.kind, "stone")
        items = []
        for _ in range(take):
            it = make_item(kind=item_kind,
                           display_name=item_kind.replace("_", " "),
                           visual_descriptor=f"raw {item_kind} from "
                                             f"a {dep.kind}",
                           weight=1.0, organic_decay_rate=0.0)
            if not self._grant(rt, it):
                break
            items.append(it)
        if dep.exhausted:
            self._emit_event(
                world, "resource.mineral.deposit_depleted",
                f"{agent_id} emptied a {dep.kind} — the deposit is depleted")
        else:
            self._emit_event(
                world, "resource.mineral.harvested",
                f"{agent_id} extracted {take} {item_kind} from a {dep.kind}")
        return {"status": "approved",
                "outcome": f"extracted {take} {item_kind} "
                           f"({len(items)} granted); {dep.quantity} left"
                           + (" — deposit depleted" if dep.exhausted else ""),
                "event_type": ("resource.mineral.deposit_depleted"
                               if dep.exhausted else "resource.mineral.harvested"),
                "items": items, "target": dep}

    def _hunt_herd(self, rt, agent_id, world, parameters,
                   context, herd: WildlifeHerdInstance) -> dict:
        if herd.size <= 0:
            return {"status": "rejected",
                    "outcome": "hunt rejected: the herd is gone",
                    "event_type": None, "items": [], "target": herd}
        tick = int(getattr(world, "tick", 0))
        # dangerous prey: deterministic injury roll
        risk = INJURY_RISK.get(herd.species, 0.0)
        injured = False
        if risk > 0.0:
            roll = self._roll(context, herd.uid, tick, "injury")
            injured = roll < risk
            if injured:
                rt.injuries += 1
                self._emit_event(
                    world, "wildlife.hunt_injury",
                    f"{agent_id} was injured by a {herd.species} during "
                    f"the hunt (risk {risk:.0%})")
        take = min(HUNT_YIELD, herd.size)
        herd.size -= take
        items = []
        meat = make_item(kind="meat", display_name="meat",
                         visual_descriptor=f"fresh {herd.species} meat",
                         weight=0.5, organic_decay_rate=0.15)
        hide = make_item(kind="hide", display_name="hide",
                         visual_descriptor=f"a {herd.species} hide",
                         weight=0.8, organic_decay_rate=0.03)
        for it in (meat, hide):
            if not self._grant(rt, it):
                break
            items.append(it)
        # flee behaviour: relocate away from the hunter on next wildlife step
        herd.state = "fleeing"
        herd.flee_from = dict(rt.position or {"x": 0.0, "y": 0.0})
        herd.flee_ticks = 0
        herd.last_update_tick = tick
        wiped = herd.size <= 0
        if wiped:
            self._remove_herd(context, herd)
        self._emit_event(
            world, "wildlife.hunt_success",
            f"{agent_id} hunted {take} {herd.species}"
            + (f" from a {herd.kind}" if not wiped else "")
            + (f", wiping out the {herd.kind}" if wiped else "")
            + (f"; the herd flees in panic" if not wiped else ""))
        return {"status": "approved",
                "outcome": f"hunted {take} {herd.species} "
                           f"({len(items)} items); "
                           + ("herd wiped out" if wiped else
                              f"{herd.size} head remain, herd flees")
                           + ("; you were injured!" if injured else ""),
                "event_type": "wildlife.hunt_success",
                "items": items, "target": herd}

    def _remove_herd(self, context, herd) -> None:
        try:
            terrain = getattr(context, "terrain", None)
            if terrain is None:
                return
            parts = herd.uid.split("_")
            if len(parts) >= 4:
                cx, cy = int(parts[2]), int(parts[3])
                contents = terrain.biome_contents(cx, cy)
                if herd in contents.herds:
                    contents.herds.remove(herd)
                    return
            for contents in terrain.all_loaded_biomes().values():
                if herd in contents.herds:
                    contents.herds.remove(herd)
                    return
        except Exception:  # noqa: BLE001
            pass

    def _roll(self, context, uid: str, tick: int, salt: str) -> float:
        """Deterministic [0,1) roll from (world_seed, uid, tick, salt)."""
        import hashlib
        seed = getattr(context, "world_seed", "") or "0"
        h = hashlib.md5(f"{seed}|{uid}|{tick}|{salt}".encode()).hexdigest()
        return int(h[:8], 16) / 0xFFFFFFFF

    # ------------------------------------------------------------------ structure
    def _build_structure(self, rt, agent_id, world, target_kind,
                         consumed_kinds: dict[str, int], parameters,
                         verdict, context,
                         width_m=None, depth_m=None, floors_n=0,
                         lean_deg=None, lean_dir=None,
                         raw_features=None, ref_uid="") -> StructureInstance | None:
        """Spawn a vertical stackable StructureInstance at the agent's site.

        SEMANTIC-PARAMETER MODEL: stores numeric dimensions, lean angle/
        direction and custom features (holes, openings, ...) — NO mesh data.
        structural_risk_score comes from the orchestrator verdict when
        provided, else a deterministic fallback from the semantic params.
        """
        import uuid
        try:
            pos = rt.position or {"x": 0.0, "y": 0.0}
            wx, wy = float(pos.get("x", 0.0)), float(pos.get("y", 0.0))
            wm = context.world_map
            base_z = wm.ground_z(wx, wy)
            # extension of an existing structure: inherit its base parameters
            base_struct = None
            if ref_uid:
                base_struct = context.structures.get(ref_uid)
                if base_struct is not None:
                    base_z = base_struct.position.get("z", base_z)
                    if width_m is None:
                        width_m = base_struct.width_m
                    if depth_m is None:
                        depth_m = base_struct.depth_m
                    if floors_n <= 0:
                        floors_n = len(base_struct.floors)
            if floors_n <= 0:
                # derive from material richness: ~1 floor per 3 material units
                units = sum(consumed_kinds.values())
                floors_n = max(1, min(8, units // 3 or 1))
            width_m = width_m if width_m is not None else 2.0
            depth_m = depth_m if depth_m is not None else 2.0
            lean_deg = lean_deg if lean_deg is not None else (
                base_struct.lean_angle_deg if base_struct else 0.0)
            lean_dir = lean_dir if lean_dir is not None else (
                base_struct.lean_direction_deg if base_struct else 0.0)
            floors = []
            z_cursor = base_z
            for idx in range(floors_n):
                z_cursor += FLOOR_HEIGHT_M
                floors.append(StructureFloor(
                    index=idx,
                    z_elevation=round(z_cursor, 3),
                    footprint_radius=1.5,
                    materials=dict(consumed_kinds),
                    kind="foundation" if idx == 0 else
                         ("roof" if idx == floors_n - 1 else "story"),
                ))
            kind = "tower" if "tower" in target_kind else (
                "shelter" if any(h in target_kind for h in ("shelter", "hut",
                                                            "dwelling", "house"))
                else "structure")
            uid = f"struct_{uuid.uuid4().hex[:10]}"
            # semantic custom features (holes/openings — no geometry)
            features = []
            for rf in raw_features or []:
                if not isinstance(rf, dict):
                    continue
                feat_kind = str(rf.get("kind") or "feature")
                features.append(StructureFeature(
                    kind=feat_kind,
                    label=str(rf.get("label") or ""),
                    position={
                        "x": _f(rf.get("x")) or 0.0,
                        "y": _f(rf.get("y")) or 0.0,
                        "z": _f(rf.get("z")) or 1.0,
                    },
                    width=_f(rf.get("width")) or 0.5,
                    height=_f(rf.get("height")) or 0.5,
                    depth=_f(rf.get("depth")) or 0.3,
                    intensity=_f(rf.get("intensity")) or 1.0,
                    description=str(rf.get("description")
                                    or f"a {feat_kind} in the wall"),
                ))
            # material manifest (no geometry — just quantities)
            manifest = [MaterialQuantity(material_kind=k, quantity=q)
                        for k, q in consumed_kinds.items()]
            # orchestrator-assigned risk, else deterministic fallback
            risk = verdict.structural_risk_score
            if risk is None:
                risk = round(min(1.0, max(0.0,
                               (lean_deg / 90.0) * 0.5
                               + (floors_n / 12.0) * 0.4
                               + sum(f.intensity for f in features) * 0.02)), 3)
            desc = _structure_descriptor(kind, floors_n, lean_deg, features)
            structure = StructureInstance(
                uid=uid,
                kind=kind,
                display_name=f"{target_kind.replace('_', ' ').title()} "
                             f"({floors_n} floors)",
                position=pos3(wx, wy, base_z),
                floors=floors,
                height_m=round(base_z + floors_n * FLOOR_HEIGHT_M, 3),
                exterior_visual=(f"a {kind} of stone and timber, "
                                 f"{floors_n} stories tall"),
                built_by=agent_id,
                built_tick=int(getattr(world, "tick", 0)),
                width_m=round(width_m, 2),
                depth_m=round(depth_m, 2),
                lean_angle_deg=round(max(0.0, min(90.0, lean_deg)), 2),
                lean_direction_deg=round(max(0.0, min(360.0, lean_dir)), 2),
                custom_features=features,
                material_manifest=manifest,
                structural_risk_score=round(max(0.0, min(1.0, risk)), 3),
                exterior_nl_descriptor=desc,
            )
            context.structures[uid] = structure
            return structure
        except Exception:  # noqa: BLE001 — construction degrades gracefully
            return None

    # ------------------------------------------------------------------ helpers
    def _reject(self, status: str, verdict: Optional[CraftVerdict],
                reason: str) -> dict:
        return {"status": status, "outcome": reason, "verdict": verdict,
                "item": None, "structure": None}
