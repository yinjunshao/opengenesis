"""Orchestrator-layer Pydantic schemas."""
from typing import Optional

from pydantic import BaseModel, Field


class NotableHighlight(BaseModel, extra="forbid"):
    """A read-only showcase/promotional log entry derived from world state.

    Highlights NEVER mutate simulation state — they are observational logging
    entries only (0-3 per orchestration call; empty array when nothing notable).
    """

    title: str = Field(description="short headline")
    short_blurb: str = Field(description="1-2 sentence narrative")
    tick_context: int = Field(description="current world tick")
    tags: list[str] = Field(default_factory=list, description="keyword list")


class CraftProposal(BaseModel, extra="forbid"):
    """A proposed open-ended craft from one agent (no hard-coded recipes)."""

    agent_id: str
    target_item_kind: str
    material_item_uids: list[str] = Field(default_factory=list)
    current_tick: int = 0
    # ── structure-intent parameters (semantic; optional for small items) ──
    is_structure: bool = False
    # explicit numeric dimensions (meters) — required for custom structures
    dimensions: Optional[dict[str, float]] = None      # {"width": .., "depth": ..}
    floors: Optional[int] = None
    lean_angle_deg: Optional[float] = None
    lean_direction_deg: Optional[float] = None
    # reference to an existing structure (extension instead of fresh build)
    structure_ref_uid: Optional[str] = None
    # semantic custom features: [{"kind": "hole", "width": .., ...}]
    features: Optional[list[dict]] = None


class CraftVerdict(BaseModel, extra="forbid"):
    """Orchestrator's plausibility verdict on a CraftProposal."""

    approved: bool = False
    verdict_reason: str = ""
    is_pioneering: bool = False
    # orchestrator-assigned structural risk 0..1 (custom structures only)
    structural_risk_score: Optional[float] = Field(default=None, ge=0.0, le=1.0)


class OrchestratorResult(BaseModel, extra="forbid"):
    """Structured output of one world-orchestrator LLM call."""

    summary: str = Field(default="", description="brief narrative of current world state")
    directives: list[str] = Field(
        default_factory=list,
        description="suggested directional prompts/guidance for agents")
    world_events: list[str] = Field(
        default_factory=list,
        description="VALIDATED event narratives (post event-validator; "
                    "anachronistic / unmet-prerequisite events are filtered out)")
    notable_highlights: list[NotableHighlight] = Field(
        default_factory=list,
        description="0-3 read-only showcase/promotional highlight entries")
    # ── event pre-validation records (additive) ──
    # per-KEPT-event validation trace (prerequisite_tags + tag checks)
    event_validation: list[dict] = Field(default_factory=list)
    # rejected events → DEBUG audit trace only; never surface to the main
    # event log or frontend UI
    rejected_events: list[dict] = Field(default_factory=list)
    # craft validation IO (filled by validate_craft; None for plain orchestrate)
    craft_proposal: Optional[CraftProposal] = None
    craft_verdict: Optional[CraftVerdict] = None
