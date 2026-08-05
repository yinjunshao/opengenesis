"""OpenGenesis wrapper — Pydantic schemas for all agent data types.

All models use strict validation (extra='forbid'). Enum types have frozen values.
Schemas are the single source of truth for serialization between wrapper modules.
"""
from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, field_validator


# ------------------------------------------------------------------ seed traits
class PhysiologyBaseline(BaseModel, extra="forbid"):
    """Birth multipliers applied to Tier-0 physio/psych factor deltas.

    All values are centred at 1.0 (no modulation). Values <1 weaken the factor;
    values >1 amplify it (more hunger, faster fatigue, stronger fear response).
    Range clamped to [0.5, 2.0] by the generator.
    """
    metabolism: float = Field(default=1.0, ge=0.5, le=2.0,
                              description="hunger rate multiplier (physio.energy_balance)")
    thermal_tolerance: float = Field(default=1.0, ge=0.5, le=2.0,
                                     description="resistance to heat/cold (physio.thermoregulation)")
    sleep_requirement: float = Field(default=1.0, ge=0.5, le=2.0,
                                     description="fatigue accumulation rate (physio.fatigue)")
    strength: float = Field(default=1.0, ge=0.5, le=2.0,
                            description="physical capability scalar (02-capability)")
    immune_resilience: float = Field(default=1.0, ge=0.5, le=2.0,
                                     description="wound healing / infection resistance")
    pain_sensitivity: float = Field(default=1.0, ge=0.5, le=2.0,
                                    description="amplifies stress from physical damage")


class TemperamentBaseline(BaseModel, extra="forbid"):
    """Big-5-adjacent temperament multipliers modulating psych factor responses.

    Values at 1.0 = population mean. Higher values produce stronger shift in that
    direction (e.g. high neuroticism → larger fear/stress spikes from the same
    threat event). Drifts slowly over many ticks via environmental pressure
    (see seed_traits._apply_trait_drift).
    Range [0.3, 2.5].
    """
    sociability: float = Field(default=1.0, ge=0.3, le=2.5)
    curiosity: float = Field(default=1.0, ge=0.3, le=2.5)
    risk_aversion: float = Field(default=1.0, ge=0.3, le=2.5)
    aggression_baseline: float = Field(default=1.0, ge=0.3, le=2.5)
    neuroticism: float = Field(default=1.0, ge=0.3, le=2.5)

    def to_dict(self):
        return self.model_dump()


class CongenitalAnomaly(BaseModel, extra="forbid"):
    """Low-probability birth-time anomaly (deterministic from seed)."""
    name: str
    description: str
    physio_mods: dict[str, float] = Field(default_factory=dict)
    temper_mods: dict[str, float] = Field(default_factory=dict)
    age_multiplier: float = Field(default=1.0, ge=0.2, le=5.0)

# moved to module scope (Pydantic v2 rejects non-field class-attrs on BaseModel)
ANOMALY_CATALOG: list[dict[str, Any]] = [
    {"name": "circadian drift", "description": "Sleep requirement fluctuates +-30% over days; "
     "fatigue accumulate rate is 1.3x baseline.",
     "physio_mods": {"sleep_requirement": 1.3}},
    {"name": "cold-blooded", "description": "Heat loss rate is permanently 1.4x baseline + "
     "shiver response is 0.7x. Winter is dangerous.",
     "physio_mods": {"thermal_tolerance": 0.7}},
    {"name": "hyperalgesia", "description": "Pain sensitivity 2.0x baseline. Injury events "
     "produce stronger fear / stress spikes.",
     "physio_mods": {"pain_sensitivity": 2.0}},
    {"name": "fragile constitution", "description": "Immune resilience 0.6x + wound healing "
     "half rate. Disease and injury are far more dangerous.",
     "physio_mods": {"immune_resilience": 0.6}, "age_multiplier": 0.6},
    {"name": "iron body", "description": "Lifespan multiplier 2.0x. Immune and healing +10%.",
     "physio_mods": {"immune_resilience": 1.1}, "age_multiplier": 2.0},
    {"name": "deep introvert", "description": "Sociability 0.4x. Loneliness stress is 1.5x stronger "
     "but social need replenishes faster from brief contact.",
     "temper_mods": {"sociability": 0.4}},
]

class SeedTraits(BaseModel, extra="forbid"):
    """Full birth-baseline set for one agent, deterministically generated from a seed hex string."""
    seed: str = Field(min_length=8, description="hex seed string (at least 8 chars)")
    physiology: PhysiologyBaseline
    temperament: TemperamentBaseline
    congenital_anomalies: list[CongenitalAnomaly] = Field(default_factory=list)
    longevity_baseline: float = Field(default=1.0, ge=0.2, le=5.0)
    created_tick: int = 0

    def to_summary(self):
        return {
            "seed": self.seed[:12] + "...",
            "physiology": self.physiology.model_dump(),
            "temperament": self.temperament.model_dump(),
            "anomalies": [a.name for a in self.congenital_anomalies],
            "longevity_baseline": self.longevity_baseline,
        }


# ------------------------------------------------------------------ PAD mood
class PADVector(BaseModel, extra="forbid"):
    """Pleasure / Arousal / Dominance mood vector, continuous [-1, 1]."""
    pleasure: float = Field(default=0.0, ge=-1.0, le=1.0)
    arousal: float = Field(default=0.0, ge=-1.0, le=1.0)
    dominance: float = Field(default=0.0, ge=-1.0, le=1.0)

    def to_context(self):
        labels = {
            "pleasure": ("miserable", "neutral", "joyful"),
            "arousal": ("lethargic", "neutral", "alert/anxious"),
            "dominance": ("submissive/powerless", "neutral", "confident/in-control"),
        }
        parts = []
        for dim in ("pleasure", "arousal", "dominance"):
            v = getattr(self, dim)
            lo, mid, hi = labels[dim]
            word = hi if v > 0.3 else (lo if v < -0.3 else mid)
            parts.append(f"{dim}({v:+.2f}): {word}")
        return " | ".join(parts)


# ------------------------------------------------------------------ memory
class EpisodicEntry(BaseModel, extra="forbid"):
    """A salient event with salience score, tick-stamped."""
    tick: int
    event_type: str
    narrative: str
    salience: float = Field(default=1.0, ge=0.0, le=10.0)
    world_state_hash: str = ""
    causal_agent_id: str = ""
    tags: list[str] = Field(default_factory=list)


class SemanticFact(BaseModel, extra="forbid"):
    """A consolidated high-level belief about the world or self."""
    fact: str
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    source_tick: int = 0
    refuted: bool = False
    consolidation_tick: int = 0


class ShortTermRecord(BaseModel, extra="forbid"):
    """Raw recent tick: observation + action + outcome."""
    tick: int
    observation: str
    action: str
    outcome: str
    raw_brain_output: str = ""


# ------------------------------------------------------------------ action schema
class ActionKind(StrEnum):
    IDLE = "idle"
    MOVE = "move"
    GATHER = "gather"
    BUILD = "build"
    INTERACT = "interact"
    CONSUME = "consume"
    SOCIAL = "social"
    FLEE = "flee"
    REST = "rest"
    EXPERIMENT = "experiment"


class AgentAction(BaseModel, extra="forbid"):
    """The action an agent proposes each tick, parsed from LLM JSON output."""
    kind: ActionKind
    target_id: str | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)


class BrainErrorKind(StrEnum):
    """Discrete error taxonomy for brain-socket failures (Step 4 of the hardening roadmap).

    Each distinct error writes a distinct audit entry so researchers can compare
    model behaviour / provider behaviour across runs.
    """
    OK = "ok"
    TIMEOUT = "timeout"
    CONNECTION_FAILURE = "connection_failure"
    RATE_LIMIT = "rate_limit"
    CONTEXT_WINDOW_EXCEEDED = "context_window_exceeded"
    SAFETY_REFUSAL = "safety_refusal"
    MALFORMED_OUTPUT = "parse_failure"
    INVALID_ACTION = "invalid_action"
    MODEL_UNAVAILABLE = "model_unavailable"
    TRANSPORT_ERROR = "transport_error"


class AgentBrainResponse(BaseModel, extra="forbid"):
    """Raw output from the brain socket + parser result."""
    raw_text: str = ""
    parsed_reflection: str = ""
    parsed_action: AgentAction | None = None
    is_valid: bool = False
    error: str = ""
    error_kind: BrainErrorKind = BrainErrorKind.OK
    model_diagnostics: dict[str, Any] = Field(default_factory=dict)


# ------------------------------------------------------------------ lifespan
class LifeStage(StrEnum):
    INFANT = "infant"
    JUVENILE = "juvenile"
    PRIME = "prime_adult"
    LATE = "late_adult"
    ELDER = "elder"


class AgingProfile(BaseModel, extra="forbid"):
    """Age stage boundaries and per-stage multipliers."""
    stage: LifeStage
    ticks_start: int
    ticks_end: int
    physio_multipliers: dict[str, float] = Field(default_factory=dict)
    action_restrictions: list[str] = Field(default_factory=list)
    learning_multiplier: float = 1.0
    memory_decay_multiplier: float = 1.0


# ------------------------------------------------------------------ brain config
class BrainSocketConfig(BaseModel, extra="forbid"):
    """Configuration for one brain socket (stored encrypted for API keys)."""
    brain_type: str = Field(default="mock", pattern=r"^(mock|remote_api|local_ollama)$")
    endpoint_url: str = ""
    api_key_encrypted: str = ""  # placeholder — real encryption deferred to secrets manager
    model_identifier: str = ""
    generation_params: dict[str, Any] = Field(default_factory=dict)
    remote_request_timeout_seconds: float = 30.0
    max_retries_per_tick: int = 2


class MemoryConfig(BaseModel, extra="forbid"):
    """Per-agent memory tuning knobs (Step 3: replace hard-coded module constants)."""
    max_short_term: int = Field(default=20, ge=4, le=200)
    max_episodic: int = Field(default=500, ge=20, le=5000)
    episodic_decay_rate: float = Field(default=0.0001, gt=0.0, le=0.1)
    episodic_purge_threshold: float = Field(default=0.05, ge=0.0, le=1.0)
    consolidation_interval: int = Field(default=1440, ge=60, le=100000)


class PromptBudgetConfig(BaseModel, extra="forbid"):
    """Token-budget guard configuration (Step 1)."""
    max_context_budget: int = Field(default=16000, ge=512, le=1000000,
                                    description="hard cap on assembled prompt tokens")
    min_episodic_kept: int = Field(default=3, ge=0, le=50,
                                   description="never prune below this many episodic entries")
    min_short_term_kept: int = Field(default=2, ge=0, le=20)
    prune_aggressiveness: str = Field(default="balanced",
                                      pattern=r"^(gentle|balanced|aggressive)$")
