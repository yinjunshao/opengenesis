"""Simulation-layer Pydantic schemas.

AgentAuditRecord is the canonical schema for per-agent tick audit entries
(tick_audit.jsonl). The transcript fields are OPT-IN: they are present in
serialized records only when the process-wide flag
`wrapper.config.config.dump_llm_transcripts` is True.
"""
from typing import Any, Optional

from pydantic import BaseModel, Field


class ItemInstance(BaseModel, extra="forbid"):
    """One physical item instance (in an agent inventory or on the ground).

    visual_descriptor is the semantic string used in perception text — raw
    coordinate/stat data never enters agent prompts.
    """

    uid: str
    kind: str
    display_name: str
    visual_descriptor: str  # used for perception text
    is_wearable: bool = False
    can_hold: bool = True
    weight: float = Field(default=0.5, ge=0.0)
    organic_decay_rate: float = Field(
        default=0.0, ge=0.0,
        description=">0 = rots over ticks (decay_progress advances per tick); "
                    "0 = durable, never rots")
    invented_by_agent: Optional[str] = None
    invented_tick: Optional[int] = None
    decay_progress: float = Field(default=0.0, ge=0.0, le=1.0)


class WorldObject(BaseModel, extra="forbid"):
    """An item placed on the ground in the world (visible to perception)."""

    uid: str
    position: dict[str, float] = Field(description="{'x': float, 'y': float} meters")
    item: ItemInstance
    footprint_radius: float = Field(default=0.5, ge=0.0)
    placed_by: Optional[str] = None
    placed_tick: int = 0


class AdoptionRecord(BaseModel, extra="forbid"):
    """Culture adoption record for one pioneered item kind."""

    first_pioneer: str
    first_tick: int
    adopt_agent_ids: set[str] = Field(default_factory=set)


class WorldCultureState(BaseModel, extra="forbid"):
    """World-level cultural knowledge registry state."""

    known_equipment_slots: set[str] = Field(default_factory=set)
    known_item_kinds: set[str] = Field(default_factory=set)
    item_adoption: dict[str, AdoptionRecord] = Field(default_factory=dict)


class AgentPublicState(BaseModel, extra="forbid"):
    """Publicly observable agent state (perception reads ONLY this).

    Private inventory is NEVER part of this model — perception cannot leak it.
    """

    agent_id: str
    position: dict[str, float] = Field(default_factory=lambda: {"x": 0.0, "y": 0.0})
    # dynamic body-slot -> equipped item (public/observable slots only)
    visible_equipment: dict[str, ItemInstance] = Field(default_factory=dict)


class AgentRuntimeState(BaseModel, extra="forbid"):
    """Per-agent runtime simulation state (position / inventory / equipment).

    All coordinates are continuous float meters — pixel scaling is a frontend
    concern only.
    """

    position: dict[str, float] = Field(default_factory=lambda: {"x": 0.0, "y": 0.0})
    vision_radius_base: float = Field(default=25.0, ge=1.0)
    # innate birth baselines from the user trait tuner (trait → multiplier,
    # 1.0 = neutral). Applied ONLY to user-spawned agents at construction —
    # native NPC agents stay seed-deterministic. Never mutates global config.
    innate_traits: dict[str, float] = Field(default_factory=dict)
    movement_intent: Optional[str] = None
    # hunting mishaps (dangerous prey) — additive, never fatal
    injuries: int = Field(default=0, ge=0)
    # vital-homeostat runtime bookkeeping (alive flag + per-tick penalties)
    alive: bool = Field(default=True)
    vital_penalties: dict = Field(default_factory=dict)
    # inventory & equipment
    inventory: list[ItemInstance] = Field(default_factory=list)
    inventory_max_weight: float = Field(default=20.0, ge=0.0)
    inventory_current_weight: float = Field(default=0.0, ge=0.0)
    visible_equipment: dict[str, Optional[ItemInstance]] = Field(default_factory=dict)

    def weight(self) -> float:
        return round(sum(i.weight for i in self.inventory), 4)


class AgentAuditRecord(BaseModel, extra="forbid"):
    """One per-tick audit entry for an agent lifecycle."""

    tick: int
    agent_id: str
    valid: bool = False
    action: Optional[dict[str, Any]] = None
    reflection: Optional[str] = None
    outcome: str = ""
    error: Optional[str] = None
    error_kind: str = ""
    brain_diagnostics: dict[str, Any] = Field(default_factory=dict)

    # truncation/retry metrics
    last_finish_reason: str = ""
    brain_truncated_count: int = 0
    brain_retry_count: int = 0

    # ── spatial / inventory / culture audit snapshot (additive) ──
    position: Optional[dict[str, float]] = None
    inventory_summary: Optional[list[dict[str, Any]]] = None
    visible_equipment: Optional[dict[str, Optional[str]]] = None
    world_objects_snapshot: Optional[dict[str, Any]] = None
    perception_snippet: Optional[str] = None

    # ── transcript fields: present ONLY when dump_llm_transcripts=True ──
    # (serialize with exclude_none=True to omit them when the flag is off)
    # Full system/user/assistant conversation as sent to the model (or as
    # accumulated in the session) at this tick.
    llm_chat_history: Optional[list[dict[str, Any]]] = None
    # Raw model text before JSON parsing. Empty string for truncated /
    # exhausted-retry cases (partial text is never stored).
    llm_raw_completion: Optional[str] = None
    # Completion status marker: "ok" | "truncated" | "retries_exhausted".
    llm_status: Optional[str] = None
    # Debug-only: FULL private inventory dump (only under transcript flag).
    inventory_full: Optional[list[dict[str, Any]]] = None


# ══════════════════════════════════════════════════════════════════════════
# 3D spatial extension (ADDITIVE — existing 2D {x, y} dicts remain valid;
# positions are plain dicts, so a "z" key flows through old consumers
# untouched, and new consumers default z to 0.0 when absent).
# ══════════════════════════════════════════════════════════════════════════

def pos3(x: float, y: float, z: float = 0.0) -> dict[str, float]:
    """Build a 3D position triplet (float meters, continuous)."""
    return {"x": round(float(x), 3), "y": round(float(y), 3), "z": round(float(z), 3)}


class StructureFeature(BaseModel, extra="forbid"):
    """A semantic custom feature on a structure (hole, opening, smooth surface...).

    NO polygon/mesh data — only numeric semantic parameters, exactly as the
    agent/orchestrator described them. Rendering and high-fidelity geometry
    are delegated to external researcher tooling.
    """

    kind: str = "feature"        # "hole" | "opening" | "window" | "arch" | ...
    label: str = ""
    # position relative to the structure base (meters)
    position: dict[str, float] = Field(
        default_factory=lambda: {"x": 0.0, "y": 0.0, "z": 1.0})
    width: float = Field(default=0.5, ge=0.0)
    height: float = Field(default=0.5, ge=0.0)
    depth: float = Field(default=0.3, ge=0.0)
    intensity: float = Field(default=1.0, ge=0.0,
                             description="enlargement/severity factor (storms mutate)")
    description: str = ""


class MaterialQuantity(BaseModel, extra="forbid"):
    """One material line in a structure's manifest (no geometry)."""

    material_kind: str
    quantity: int = Field(ge=0)
    unit_weight: float = Field(default=1.0, ge=0.0)


class StructureFloor(BaseModel, extra="forbid"):
    """One vertical level of a stackable structure."""

    index: int = Field(ge=0)
    z_elevation: float = Field(ge=0.0, description="top elevation of this floor, meters")
    footprint_radius: float = Field(default=1.5, ge=0.0)
    materials: dict[str, int] = Field(default_factory=dict)
    kind: str = Field(default="story", description="foundation | story | roof")


class StructureInstance(BaseModel, extra="forbid"):
    """A vertical stackable construction (tower, shelter, ...) in the world.

    Semantic-parameter model: numeric dimensions + lean + custom features +
    material manifest. NO polygon/mesh data is stored — the exterior
    descriptor (exterior_nl_descriptor) is what agents perceive, and full
    parameter data is exported for external reconstruction.
    """

    uid: str
    kind: str                    # "tower" | "shelter" | "scaffold" | ...
    display_name: str
    # base position: x/y = footprint center, z = ground elevation at base
    position: dict[str, float]
    floors: list[StructureFloor] = Field(default_factory=list)
    height_m: float = Field(default=1.0, ge=0.0)
    exterior_visual: str = Field(default="a rough construction",
                                 description="perception text for nearby agents")
    built_by: Optional[str] = None
    built_tick: int = 0
    # ── semantic parameters (simplified plausibility — no mesh geometry) ──
    width_m: float = Field(default=2.0, ge=0.0)
    depth_m: float = Field(default=2.0, ge=0.0)
    lean_angle_deg: float = Field(default=0.0, ge=0.0, le=90.0)
    lean_direction_deg: float = Field(default=0.0, ge=0.0, le=360.0)
    custom_features: list[StructureFeature] = Field(default_factory=list)
    material_manifest: list[MaterialQuantity] = Field(default_factory=list)
    structural_risk_score: float = Field(default=0.0, ge=0.0, le=1.0,
                                         description="assigned by orchestrator "
                                                     "craft validation / damage sampling")
    exterior_nl_descriptor: Optional[str] = Field(
        default=None, description="human-readable description injected into "
                                  "perception for nearby agents (falls back to "
                                  "exterior_visual)")

    def story_count(self) -> int:
        return max(0, len(self.floors) - 1)

    def feature_summary(self) -> str:
        """Compact semantic annotation for frontend/audit (e.g. '2 holes')."""
        if not self.custom_features:
            return ""
        counts: dict[str, int] = {}
        for f in self.custom_features:
            counts[f.kind] = counts.get(f.kind, 0) + 1
        return ", ".join(f"{n} {k}" + ("s" if n > 1 else "")
                         for k, n in counts.items())


class ProjectileInstance(BaseModel, extra="forbid"):
    """A solid object in ballistic arc flight (gravity-driven, closed-form
    per-tick kinematics — NO rigid-body / finite-element solving)."""

    uid: str
    kind: str = "projectile"     # "thrown_rock" | "spear" | "arrow" | ...
    position: dict[str, float]   # x/y/z meters
    velocity: dict[str, float]   # vx/vy/vz meters per tick
    gravity: float = Field(default=0.5, ge=0.0, description="m/tick^2")
    mass: float = Field(default=1.0, ge=0.01)
    footprint_radius: float = Field(default=0.3, ge=0.0,
                                    description="bounding-volume overlap test")
    launched_by: Optional[str] = None
    launched_tick: int = 0
    trajectory: list[dict[str, float]] = Field(default_factory=list)
    state: str = Field(default="flying",
                       description="flying | impacted | landed | near_miss")
    impact_tick: Optional[int] = None
    impact_position: Optional[dict[str, float]] = None
    max_altitude: float = 0.0
    distance_traveled: float = 0.0


class PropelledCraftInstance(BaseModel, extra="forbid"):
    """A fuel-burning propelled craft (rocket) with thrust/drag/orbit model."""

    uid: str
    kind: str = "rocket"
    position: dict[str, float]
    velocity: dict[str, float]
    fuel: float = Field(default=100.0, ge=0.0)
    fuel_burn_rate: float = Field(default=0.5, ge=0.0, description="fuel/tick")
    thrust_accel: float = Field(default=1.2, ge=0.0, description="m/tick^2 while fueled")
    drag_coeff: float = Field(default=0.002, ge=0.0)
    mass: float = Field(default=10.0, ge=0.1)
    orbital_threshold_speed: float = Field(default=28.0, ge=0.0,
                                           description="m/tick at high altitude")
    launched_by: Optional[str] = None
    launched_tick: int = 0
    trajectory: list[dict[str, float]] = Field(default_factory=list)
    state: str = Field(default="ascending",
                       description="ascending | coasting | orbiting | crashed | landed")
    apogee_tick: Optional[int] = None
    altitude_max: float = 0.0
    orbit_altitude: Optional[float] = None
    crash_position: Optional[dict[str, float]] = None
    distance_traveled: float = 0.0


class ResearchRecord(BaseModel, extra="forbid"):
    """A scientific observation record (auto-generated, cultural knowledge)."""

    uid: str
    category: str = Field(description="terrain | ballistic | propulsion | orbital")
    title: str
    summary: str
    tick: int = 0
    position: dict[str, float] = Field(default_factory=lambda: {"x": 0.0, "y": 0.0, "z": 0.0})
    credit_agent: Optional[str] = None
    data: dict[str, Any] = Field(default_factory=dict)


# ══════════════════════════════════════════════════════════════════════════
# Native world content (embedded in terrain chunks — seed-deterministic).
# These are NATIVE entities: StructureInstance remains exclusively agent-built
# and is never auto-spawned here.
# ══════════════════════════════════════════════════════════════════════════

class VegetationInstance(BaseModel, extra="forbid"):
    """A patch of native vegetation embedded in one terrain chunk."""

    uid: str
    kind: str = "vegetation"     # "grove" | "scrub" | "fern_bed" | ...
    species: str = "trees"
    position: dict[str, float]   # x/y/z meters (within its chunk)
    size: int = Field(default=1, ge=0, description="stem/tree count")
    density: float = Field(default=1.0, ge=0.0)
    max_size: int = Field(default=0, ge=0,
                          description="regrowth ceiling (0 → no cap)")
    exhausted: bool = Field(default=False,
                            description="harvested to zero; no regrowth")


class ResourceDepositInstance(BaseModel, extra="forbid"):
    """A native mineral/resource outcrop embedded in one terrain chunk."""

    uid: str
    kind: str = "deposit"        # "flint_outcrop" | "clay_bed" | "iron_ore" | ...
    position: dict[str, float]
    quantity: int = Field(default=1, ge=0, description="extractable units")
    richness: float = Field(default=1.0, ge=0.0)
    max_quantity: int = Field(default=0, ge=0)
    exhausted: bool = Field(default=False,
                            description="depleted; deposits NEVER regrow")


class WildlifeHerdInstance(BaseModel, extra="forbid"):
    """A native wildlife herd/pack embedded in one terrain chunk."""

    uid: str
    kind: str = "herd"           # "deer_herd" | "wolf_pack" | "boar_sounder"
    species: str = "deer"
    position: dict[str, float]
    size: int = Field(default=1, ge=0, description="headcount")
    state: str = Field(default="grazing",
                       description="grazing | moving | fleeing")
    last_update_tick: int = 0
    flee_from: Optional[dict] = Field(
        default=None,
        description="hunt origin — fleeing herds relocate away from it")
    flee_ticks: int = Field(default=0, ge=0)
