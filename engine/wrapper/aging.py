"""OpenGenesis wrapper — Aging, Lifespan, Birth & Spawn mechanics.

All lifecycle logic is simulation-wrapper code; the LLM only experiences
consequences via its injected state values.

Age stages:  infant (0–4d) → juvenile (4–40d) → prime (40–200d) →
            late (200–300d) → elder (>300d).
These are in sim-days (1 day = 1440 ticks). Configurable.

Design decisions (per the spec's open questions, answered with pragmatic defaults):
  - Infant NPCs with no attached brain: sit INERT (passive world-entity).
    Their physio factors still tick (they can starve, freeze, sicken).
    When a user connects a brain socket via incarnation, the full lifecycle
    activates for that entity.
  - Drop-in agents are forced to JUVENILE minimum age (practical playability).
  - Heritability (in seed_traits module): 30% parent contribution + 70% independent.

Mortality: no hard-coded death-at-fixed-age. Aging raises vulnerability multipliers;
death comes from compounded risk: cold, hunger, injury, sickness, age-related
physiological failure. When an agent dies: brain socket disconnects, memory
store preserved, entity marked deceased in world state (the lifecycle module
handles this via its `is_alive` check and `on_death` callback).
"""
from __future__ import annotations

from wrapper.schemas import AgingProfile, LifeStage, SeedTraits

TICKS_PER_DAY = 1440

# default age boundaries (can be overridden per-world)
DEFAULT_STAGES: list[AgingProfile] = [
    AgingProfile(
        stage=LifeStage.INFANT, ticks_start=0, ticks_end=4 * TICKS_PER_DAY,
        physio_multipliers={"strength": 0.2, "thermal_tolerance": 0.5, "sleep_requirement": 1.5},
        action_restrictions=["build", "experiment"],
        learning_multiplier=1.5, memory_decay_multiplier=1.0,
    ),
    AgingProfile(
        stage=LifeStage.JUVENILE, ticks_start=4 * TICKS_PER_DAY, ticks_end=40 * TICKS_PER_DAY,
        physio_multipliers={"strength": 0.7, "immune_resilience": 0.9},
        learning_multiplier=1.3, memory_decay_multiplier=1.0,
    ),
    AgingProfile(
        stage=LifeStage.PRIME, ticks_start=40 * TICKS_PER_DAY, ticks_end=200 * TICKS_PER_DAY,
        physio_multipliers={},
        learning_multiplier=1.0, memory_decay_multiplier=1.0,
    ),
    AgingProfile(
        stage=LifeStage.LATE, ticks_start=200 * TICKS_PER_DAY, ticks_end=300 * TICKS_PER_DAY,
        physio_multipliers={"strength": 0.85, "immune_resilience": 0.8, "sleep_requirement": 1.2},
        learning_multiplier=0.9, memory_decay_multiplier=1.1,
    ),
    AgingProfile(
        stage=LifeStage.ELDER, ticks_start=300 * TICKS_PER_DAY, ticks_end=10**9,
        physio_multipliers={"strength": 0.6, "immune_resilience": 0.5, "thermal_tolerance": 0.7,
                            "sleep_requirement": 1.4},
        learning_multiplier=0.7, memory_decay_multiplier=1.5,
    ),
]


class AgingSystem:
    """Manages agent age, life stage, and age-based multipliers.

    Call `tick()` each agent tick; the system auto-advances the stage
    and returns the current physio multiplier dict for that tick.
    """

    def __init__(self, traits: SeedTraits, stages: list[AgingProfile] | None = None):
        self.stages = stages or DEFAULT_STAGES
        self.traits = traits
        self.age_ticks = 0
        self.current_stage_idx = 0
        self._death_callback = None

    # ------------------------------------------------------------------ tick
    def tick(self) -> dict[str, float]:
        self.age_ticks += 1
        return self.current_multipliers

    @property
    def current_stage(self) -> AgingProfile:
        idx = 0
        for i, s in enumerate(self.stages):
            if s.ticks_start <= self.age_ticks < s.ticks_end:
                idx = i
                break
        self.current_stage_idx = idx
        return self.stages[idx]

    @property
    def current_multipliers(self) -> dict[str, float]:
        stage = self.current_stage
        base = dict(stage.physio_multipliers)
        # apply congenital anomaly modifiers (birth-time conditions)
        for a in self.traits.congenital_anomalies:
            for k, v in a.physio_mods.items():
                base[k] = base.get(k, 1.0) * v
        return base

    @property
    def is_alive(self) -> bool:
        """Check mortality — called by the lifecycle module.

        The agent dies only when a compound risk crosses a threshold.
        The lifecycle module applies this check after updating physio states.
        Returns False only if a catastrophic failure is detected.
        """
        # For now, the lifecycle module computes mortality from physio states
        # (body temp < 25, energy at 0 for > 3 days, etc.). This is a guard.
        return True

    @property
    def is_elder(self) -> bool:
        return self.current_stage.stage == LifeStage.ELDER

    def can_perform(self, action_kind: str) -> bool:
        restricted = self.current_stage.action_restrictions
        return action_kind not in restricted

    def effective_lifespan_ticks(self) -> int:
        """Estimated lifespan in ticks, scaled by longevity_baseline."""
        base_elder_start = 300 * TICKS_PER_DAY
        return int(base_elder_start * self.traits.longevity_baseline)

    # ------------------------------------------------------------------ spawn helpers
    @staticmethod
    def spawn_infant(traits: SeedTraits, parent_a_traits: SeedTraits | None = None,
                     parent_b_traits: SeedTraits | None = None) -> AgingSystem:
        """Create a newborn AgingSystem for biological birth."""
        return AgingSystem(traits)

    @staticmethod
    def spawn_juvenile(traits: SeedTraits) -> AgingSystem:
        """Create a join-in agent at juvenile minimum age."""
        sys = AgingSystem(traits)
        sys.age_ticks = 4 * TICKS_PER_DAY + 1
        return sys

    @staticmethod
    def spawn_adult(traits: SeedTraits) -> AgingSystem:
        """Drop-in at prime adult age."""
        sys = AgingSystem(traits)
        sys.age_ticks = 40 * TICKS_PER_DAY + 1
        return sys

    @staticmethod
    def spawn_at_age(traits: SeedTraits, age_ticks: int) -> AgingSystem:
        sys = AgingSystem(traits)
        sys.age_ticks = max(4 * TICKS_PER_DAY + 1, age_ticks)  # minimum juvenile
        return sys
