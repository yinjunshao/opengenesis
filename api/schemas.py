"""OpenGenesis API layer — no core engine files are modified by anything in api/.

Wire-transfer Pydantic models for WebSocket delta messages and REST payloads.

PRIVACY INVARIANT: WebSocket payloads carry ONLY public observable state
(AgentPublicState). Private inventory never appears on the wire — the full
audit report (which may contain debug-only private data under the transcript
flag) is available exclusively via the REST download endpoint.
"""
from __future__ import annotations

from enum import Enum
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


class SimStatus(str, Enum):
    """Backend simulation status as seen by clients."""

    IDLE = "idle"
    RUNNING = "running"
    STOPPED = "stopped"


# ------------------------------------------------------------------ status
class StatusMessage(BaseModel):
    type: Literal["status"] = "status"
    status: SimStatus
    tick: int = 0
    ticks_limit: int = 0
    message: str = ""


class ErrorMessage(BaseModel):
    type: Literal["error"] = "error"
    message: str = ""


# ------------------------------------------------------------------ deltas
class AgentDelta(BaseModel):
    """Public-only agent update: position, visible equipment, movement intent,
    vital-stat summary (research-visible; private inventory stays off-wire).

    visible_equipment: slot -> item KIND (no item internals, no inventory).
    """

    agent_id: str
    position: dict[str, float] = Field(description="float meters, continuous")
    visible_equipment: dict[str, str] = Field(default_factory=dict)
    # public-only carried projection: item KIND → count. Raw private
    # inventory (item internals/decay/props) is NEVER serialised to
    # spectator websocket streams — owners fetch it via a dedicated
    # authenticated endpoint instead.
    visible_carried: dict[str, int] = Field(default_factory=dict)
    movement_intent: Optional[str] = None
    vitals: Optional[dict] = None   # dual-sided homeostat bars (0-100)
    alive: bool = True


class WorldObjectDelta(BaseModel):
    action: Literal["add", "update", "remove"]
    uid: str
    position: Optional[dict[str, float]] = None
    visual_descriptor: Optional[str] = None


class StructureDelta(BaseModel):
    """Vertical stackable structure update (3D, semantic parameters)."""

    action: Literal["add", "update", "remove"]
    uid: str
    kind: Optional[str] = None
    display_name: Optional[str] = None
    position: Optional[dict[str, float]] = None  # x/y/z meters
    height_m: Optional[float] = None
    floors: Optional[int] = None
    # ── semantic parameters (frontend renders annotations, not mesh) ──
    width_m: Optional[float] = None
    depth_m: Optional[float] = None
    lean_angle_deg: Optional[float] = None
    lean_direction_deg: Optional[float] = None
    risk_score: Optional[float] = None
    features: Optional[list[dict]] = None  # StructureFeature dumps
    material_manifest: Optional[list[dict]] = None
    exterior_nl_descriptor: Optional[str] = None


class ProjectileDelta(BaseModel):
    """A moving ballistic object or fueled craft (3D trajectory point)."""

    uid: str
    kind: str                       # e.g. "thrown_rock" | "rocket"
    craft: bool = False             # True for propelled craft
    position: dict[str, float]      # x/y/z meters
    state: str = "flying"           # flying|impacted|landed|near_miss|ascending|...
    action: Literal["add", "update", "remove"] = "update"


class NativeEntityDelta(BaseModel):
    """A native world entity (vegetation / resource deposit / wildlife herd)."""

    action: Literal["add", "update", "remove"] = "update"
    uid: str
    category: Literal["vegetation", "deposit", "herd"]
    kind: str                       # "grove" | "flint_outcrop" | "deer_herd" ...
    position: dict[str, float]      # x/y/z meters
    size: Optional[float] = None    # stems / units / headcount
    label: Optional[str] = None     # human-readable sprite label


class ViewportBounds(BaseModel):
    """Frontend camera viewport (world meters) — used to request terrain."""

    minX: float
    maxX: float
    minY: float
    maxY: float


class LandmarkWire(BaseModel):
    name: str
    type: str
    x: float
    y: float
    z: float = 0.0
    radius: float


class TerrainChunkWire(BaseModel):
    """One 64 m terrain chunk (8x8 height grid + per-cell surface materials).

    Only viewport/agent-adjacent chunks are serialized — the infinite terrain
    is NEVER transmitted in full.
    """

    cx: int
    cy: int
    grid: list
    surfaces: Optional[list] = None
    biomass: float = 0.0  # seasonal wild-plant biomass for this chunk


# ------------------------------------------------------------------ events
class EventMessage(BaseModel):
    """One event line: engine events, notable highlights, craft verdicts."""

    tick: int = 0
    event_type: str = "event"  # "event" | "highlight" | "craft_verdict" | ...
    payload: dict[str, Any] = Field(default_factory=dict)


# ------------------------------------------------------------------ envelopes
class FaunaWire(BaseModel):
    """Simplified fauna summary: species + count + bounded position subset.

    Never floods the wire with every individual — `individuals` is capped
    (<=8 per species per chunk region) by the worker.
    """

    species: str
    count: int = 0
    individuals: list[dict] = Field(default_factory=list)


class TickMessage(BaseModel):
    """One simulation tick worth of incremental deltas."""

    type: Literal["tick"] = "tick"
    tick: int
    agents: list[AgentDelta] = Field(default_factory=list)
    objects: list[WorldObjectDelta] = Field(default_factory=list)
    structures: list[StructureDelta] = Field(default_factory=list)
    projectiles: list[ProjectileDelta] = Field(default_factory=list)
    terrain_chunks: list[TerrainChunkWire] = Field(default_factory=list)
    native_entities: list[NativeEntityDelta] = Field(default_factory=list)
    fauna: list[FaunaWire] = Field(default_factory=list)
    events: list[EventMessage] = Field(default_factory=list)
    hazards: list = Field(default_factory=list)  # active weather hazards
    groups: list = Field(default_factory=list)  # social-group summary
    conflicts: list = Field(default_factory=list)  # conflict summary
    trades: list = Field(default_factory=list)  # trade proposals
    avatars: list = Field(default_factory=list)  # human avatar agent ids


class SnapshotMessage(BaseModel):
    """Full public world snapshot sent once on new client connect."""

    type: Literal["snapshot"] = "snapshot"
    status: SimStatus
    tick: int = 0
    agents: list[AgentDelta] = Field(default_factory=list)
    objects: list[WorldObjectDelta] = Field(default_factory=list)
    structures: list[StructureDelta] = Field(default_factory=list)
    projectiles: list[ProjectileDelta] = Field(default_factory=list)
    terrain_chunks: list[TerrainChunkWire] = Field(default_factory=list)
    native_entities: list[NativeEntityDelta] = Field(default_factory=list)
    fauna: list[FaunaWire] = Field(default_factory=list)
    biomass: list = Field(default_factory=list)  # [{cx, cy, value}] summary
    hazards: list = Field(default_factory=list)  # active weather hazards
    groups: list = Field(default_factory=list)  # social-group summary
    conflicts: list = Field(default_factory=list)  # conflict summary
    trades: list = Field(default_factory=list)  # trade proposals
    avatars: list = Field(default_factory=list)  # human avatar agent ids
    landmarks: list[LandmarkWire] = Field(default_factory=list)


# ------------------------------------------------------------------ REST
class StartRequest(BaseModel):
    """POST /api/start body — mirrors the demo CLI arguments.

    Secrets (endpoint URL / API key) are NEVER accepted here: they come from
    the OPENGENESIS_API_ENDPOINT / OPENGENESIS_API_KEY environment variables,
    exactly like the CLI smoke harness.
    """

    model: Optional[str] = None
    ticks_limit: int = Field(default=1440, ge=1, le=2_000_000)
    use_llm_orchestrator: bool = False
    dump_llm_transcripts: bool = False
    tick_delay_ms: Optional[int] = Field(default=None, ge=0, le=60000)
    max_context_budget: Optional[int] = Field(default=None, ge=512, le=1000000)
    timeout: Optional[float] = Field(default=None, ge=1.0, le=600.0)
    max_brain_retries: Optional[int] = Field(default=None, ge=0, le=10)
    agent_max_chat_turns: Optional[int] = Field(default=None, ge=1, le=500)
    agent_max_chat_tokens: Optional[int] = Field(default=None, ge=0, le=1000000)
    orc_max_context_tokens: Optional[int] = Field(default=None, ge=64, le=1000000)
    # per-world-instance seed: parallel runs with different seeds are fully
    # isolated (independent terrain heightmaps)
    world_seed: Optional[int] = Field(default=None, ge=0, le=2**31 - 1)
    # ── world-config tuning (map creation): biome preset + abundance /
    # sea-level / amplitude knobs. All deterministic: the same (seed,
    # config) always yields the same world; spawn rolls stay seed-driven.
    biome: Optional[str] = Field(
        default=None, pattern="^(temperate|lush|arid|boreal|barren)$")
    resource_abundance: Optional[float] = Field(default=None, ge=0.2, le=3.0)
    fauna_abundance: Optional[float] = Field(default=None, ge=0.0, le=3.0)
    sea_level: Optional[float] = Field(default=None, ge=0.0, le=4.0)
    amplitude: Optional[float] = Field(default=None, ge=0.4, le=2.5)


class StartResponse(BaseModel):
    ok: bool
    message: str = ""


class WorldLoadRequest(BaseModel):
    """POST /api/world/load body — identifies the snapshot file to load."""

    save_id: str = Field(min_length=1, description="save-file identifier "
                                                   "(from /api/world/save)")
