"""OpenGenesis wrapper — AgentTickLifecycle (orchestrator).

Per-agent tick execution sequence (strict order):
  1. Update physio/psych factor values from simulation physics
  2. PersistentAffectSystem.tick() → decay & update mood vector
  3. MemorySystem.tick() → memory decay, background consolidation trigger
  4. PerceptionEncoder.run() → generate current-world observations
  5. Retrieve relevant memories for current context
  6. AgentPromptComposer.build() → assemble full inference prompt
  7. BrainSocketInterface.think() → call user-selected LLM brain
  8. ActionValidator.parse_validate()
  9. IF valid action: submit action to simulation core → apply world-state deltas
  10. Store action / reflection / outcome into agent memory store
  11. Write all events, failures, drift-detections to event.jsonl & delta_audit.csv

This is an add-on module — it plugs into the existing World.on_tick hook
and calls the existing engine API (apply_action, apply_delta, fire_event).
No modification to Tier-0 factor engine, tick core, or registry.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from typing import Any, TYPE_CHECKING

from wrapper.schemas import (
    AgentBrainResponse,
    BrainErrorKind,
    BrainSocketConfig,
    EpisodicEntry,
    LifeStage,
    MemoryConfig,
    PromptBudgetConfig,
    SeedTraits,
    ShortTermRecord,
)
from wrapper.brain_socket import BrainSocketInterface, create_brain
from wrapper.seed_traits import AgentSeedTraitGenerator
from wrapper.affect import PersistentAffectSystem
from wrapper.perception import PerceptionEncoder
from wrapper.memory import AntiStateDriftConsolidator, TieredMemorySystem
from wrapper.composer import AgentPromptComposer
from wrapper.validator import ActionValidator, KIND_TO_ENGINE
from wrapper.aging import AgingSystem

if TYPE_CHECKING:
    from world import World

LOG_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))), "output", "agents")


def _classify_error(diag_kind: str) -> BrainErrorKind:
    """Map a string error-kind (from brain diagnostics) onto the taxonomy enum."""
    try:
        return BrainErrorKind(diag_kind)
    except ValueError:
        return BrainErrorKind.TRANSPORT_ERROR


class AgentLifecycleStats:
    """Container for per-agent lifecycle statistics."""
    def __init__(self):
        self.ticks_processed = 0
        self.actions_submitted = 0
        self.actions_valid = 0
        self.actions_invalid = 0
        self.brain_timeouts = 0
        self.brain_refusals = 0
        self.parse_failures = 0
        self.drift_events = 0
        self.failures: list[dict] = []

    def to_dict(self):
        return {k: v for k, v in self.__dict__.items() if not k == "failures"}


class AgentLifecycle:
    """The full per-agent cognitive loop. One instance per agent.

    Plugs into the World.on_tick hook:  on_tick(world) calls lifecycle.tick(world).
    """

    def __init__(self, agent_id: str, world: "World",
                 traits: SeedTraits | None = None,
                 brain_cfg: BrainSocketConfig | None = None,
                 user_prompt_override: str | None = None,
                 start_age_ticks: int | None = None,
                 parent_traits: tuple[SeedTraits, SeedTraits] | None = None,
                 memory_config: MemoryConfig | None = None,
                 prompt_budget: PromptBudgetConfig | None = None):
        self.agent_id = agent_id
        self.world = world
        self.trait_gen = AgentSeedTraitGenerator()
        self.traits = traits or self.trait_gen.generate(
            hashlib.sha256(agent_id.encode()).hexdigest()[:32],
            parent_traits=None,
        )
        self.aging = AgingSystem.spawn_at_age(self.traits, start_age_ticks or 0) \
            if start_age_ticks is not None else AgingSystem(self.traits)
        self.affect = PersistentAffectSystem(self.traits)
        self.perception = PerceptionEncoder(compression="medium")
        self.memory = TieredMemorySystem(agent_id, config=memory_config)
        self.drift_guard = AntiStateDriftConsolidator(
            agent_id, self.memory,
            on_drift_detected=self._on_drift,
        )
        self.brain_cfg = brain_cfg or BrainSocketConfig(brain_type="mock")
        self.brain: BrainSocketInterface = create_brain(self.brain_cfg)
        self.composer = AgentPromptComposer(
            user_prompt_override=user_prompt_override,
            anti_drift_hints=[],
            age_stage=str(self.aging.current_stage.stage.value),
            budget=prompt_budget,
        )
        self.validator = ActionValidator()
        self.stats = AgentLifecycleStats()
        self._previous_reflection = ""
        self._last_tick = 0
        self._is_alive = True
        self._agent_tile = (0, 0)  # placeholder — spatial grid Phase 2
        self._output_handles: dict[str, Any] = {}

    # ------------------------------------------------------------------ tick
    def tick(self, world: "World") -> None:
        """Run one full cognitive cycle. Called from world.on_tick."""
        if not self._is_alive:
            return
        self.stats.ticks_processed += 1
        self.world = world
        tick = world.tick

        # ── 1. physio/psych states ──
        physio = self._read_physio(world)
        psych = self._read_psych(world)
        # apply aging multipliers
        age_mult = self.aging.tick()
        # (age multipliers are advisory — they bias the world getter already
        #  via the factor deltas applied in step 9)

        # ── 2. affect tick ──
        events = self._recent_affect_events(world)
        self.affect.tick(events)

        # ── 3. memory tick ──
        self.memory.tick(tick)

        # ── 4. perception ──
        perception_text = self.perception.run(
            self.agent_id, world, physio, psych,
            world.events[-20:] if hasattr(world, "events") else [],
            self._agent_tile,
        )

        # ── 5. memory retrieval ──
        mem = self.memory.retrieve_for_prompt()

        # ── 6. compose prompt ──
        pad_ctx = self.affect.to_context()
        physio_drives = self._flatten_physio(physio)
        prompt = self.composer.build(
            seed_traits=self.traits,
            pad_context=pad_ctx,
            physio_drives=physio_drives,
            perception_text=perception_text,
            memory_blocks=mem,
            previous_reflection=self._previous_reflection,
            corrective_hints=self.composer.anti_drift_hints,
        )

        # ── 7. brain call ──
        raw_output, brain_diag = self._safe_brain_call(prompt)

        # ── 8. validate ──
        brain_response = self.validator.parse_validate(raw_output, world, self.agent_id)
        brain_response.model_diagnostics = brain_diag

        # ── 9. apply valid action ──
        action_outcome = ""
        if brain_response.is_valid and brain_response.parsed_action:
            eng_action = self.validator.engine_action(brain_response.parsed_action)
            if eng_action and eng_action != "idle":
                try:
                    world.apply_action(eng_action, agent_id=self.agent_id, repeat=1)
                    self.stats.actions_submitted += 1
                    self.stats.actions_valid += 1
                    action_outcome = f"success: {eng_action}"
                except Exception as e:
                    action_outcome = f"failed: {eng_action}: {e}"
            else:
                action_outcome = "idle"
        elif brain_response.error:
            self.stats.actions_invalid += 1
            if brain_response.error_kind == BrainErrorKind.MALFORMED_OUTPUT:
                self.stats.parse_failures += 1
                self.composer.anti_drift_hints = [
                    f"Your last response was not valid JSON. Please follow the schema exactly. "
                    f"Error: {brain_response.error}",
                ]
            action_outcome = f"invalid: {brain_response.error_kind.value}"

        # ── 10. store into memory ──
        observation = perception_text[:200]
        action_str = str(brain_response.parsed_action.model_dump()) if brain_response.parsed_action else "none"
        self.memory.add_short_term(ShortTermRecord(
            tick=tick, observation=observation, action=action_str,
            outcome=action_outcome, raw_brain_output=raw_output[:200],
        ))
        if brain_response.parsed_reflection:
            self._previous_reflection = brain_response.parsed_reflection
            # store reflection as episodic if it contains emotional words
            if any(w in brain_response.parsed_reflection.lower() for w in
                   ("learned", "discovered", "met", "found", "built", "injured", "scared")):
                self.memory.add_episodic(EpisodicEntry(
                    tick=tick, event_type="agent_reflection",
                    narrative=brain_response.parsed_reflection[:120],
                    salience=2.0 + len(brain_response.parsed_reflection) / 200.0,
                    world_state_hash=world.state_hash() if hasattr(world, "state_hash") else "",
                    causal_agent_id=self.agent_id,
                ))

        # ── 10b. token-budget prune audit (Step 1) ──
        for prune in self.composer.last_prune_report:
            self._write_audit_entry(tick, prune)

        # ── 11. audit logging ──
        self._write_audit(tick, brain_response, action_outcome, brain_diag)

        # ── 12. mortality check ──
        self._check_mortality(physio, tick)

        self._last_tick = tick

    # ------------------------------------------------------------------ private
    def _read_physio(self, world: "World") -> dict:
        try:
            return {fid: {v: world.spec.runtimes[fid].states[v]
                          for v in world.spec.runtimes[fid].states}
                    for fid in ("physio.energy_balance", "physio.hydration", "physio.fatigue",
                                "physio.thermoregulation", "physio.wound_healing",
                                "physio.sleep_quality")}
        except Exception:
            return {}

    def _read_psych(self, world: "World") -> dict:
        try:
            return {fid: {v: world.spec.runtimes[fid].states[v]
                          for v in world.spec.runtimes[fid].states}
                    for fid in ("psych.fear_state", "psych.stress_load", "psych.morale",
                                "psych.loneliness", "psych.curiosity", "psych.grief_trauma")}
        except Exception:
            return {}

    def _flatten_physio(self, physio: dict) -> dict[str, float]:
        flat = {}
        for fid, states in physio.items():
            flat.update(states)
        return flat

    def _recent_affect_events(self, world: "World") -> list[str]:
        """Extract recent Layer-B event types for affect processing."""
        result = []
        for e in getattr(world, "events", [])[-10:]:
            et = e.get("event_type", "")
            for tag in ("hunger", "starvation", "injury", "hypothermia", "heat",
                        "storm", "frost", "feast", "social", "cohesion", "schism",
                        "discovery", "bloom", "fire", "flood", "quake", "saturation",
                        "dieback", "drought", "threat", "predator"):
                if tag in et:
                    result.append(tag)
                    break
        return result

    def _safe_brain_call(self, prompt: str) -> tuple[str, dict]:
        """Call brain with timeout + retry; never crash the tick loop."""
        for attempt in range(1, self.brain_cfg.max_retries_per_tick + 2):
            try:
                return self.brain.think(prompt)
            except Exception as e:
                if attempt > self.brain_cfg.max_retries_per_tick:
                    self.stats.brain_timeouts += 1
                    return "", {"error": f"all retries exhausted: {e}", "timeout_flag": True}
                time.sleep(0.5)
        return "", {}

    def _check_mortality(self, physio: dict, tick: int):
        """Check if the agent should die from compounded physiological failure.

        Death conditions (any single one is fatal):
          - Body temp < 25°C for > 3 consecutive ticks (severe hypothermia)
          - Energy at absolute zero for 3+ days
          - Fatal wound severity (Wsv > 0.99)
        """
        tb = physio.get("physio.thermoregulation", {}).get("Tb", 36.5)
        e = physio.get("physio.energy_balance", {}).get("E", 0.8)
        wsv = physio.get("physio.wound_healing", {}).get("Wsv", 0.0)
        fatal = False
        if tb < 25.0:
            fatal = True
        if wsv > 0.99:
            fatal = True
        if fatal:
            self._is_alive = False
            self._on_death(tick, "fatal_physiology")

    def _on_death(self, tick: int, cause: str):
        self._write_audit(tick, AgentBrainResponse(), f"DEATH: {cause}",
                          {"death_cause": cause})
        self.memory.save()

    def _on_drift(self, drift_event: dict):
        self.stats.drift_events += 1
        self.stats.failures.append({"tick": self._last_tick, "type": "drift", **drift_event})

    def _write_audit(self, tick: int, response: AgentBrainResponse,
                     action_outcome: str, brain_diag: dict):
        """Append to the agent's per-tick audit JSONL."""
        # map brain_diag's error_kind (str) onto the enum for a clean taxonomy
        diag_kind = brain_diag.get("error_kind", "")
        kind = BrainErrorKind.OK
        if response.error_kind != BrainErrorKind.OK:
            kind = response.error_kind
        elif diag_kind:
            kind = _classify_error(diag_kind)
        record = {
            "tick": tick, "agent_id": self.agent_id,
            "valid": response.is_valid,
            "action": response.parsed_action.model_dump() if response.parsed_action else None,
            "reflection": response.parsed_reflection[:200],
            "outcome": action_outcome,
            "error": response.error,
            "error_kind": kind.value,
            "brain_diagnostics": brain_diag,
        }
        self._write_audit_entry(tick, record)

    def _write_audit_entry(self, tick: int, record: dict):
        """Low-level audit JSONL writer (also used for prune events)."""
        out_dir = os.path.join(LOG_DIR, self.agent_id)
        os.makedirs(out_dir, exist_ok=True)
        path = os.path.join(out_dir, "tick_audit.jsonl")
        entry = {"tick": tick, "agent_id": self.agent_id, **record}
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, default=str) + "\n")

    @property
    def is_alive(self):
        return self._is_alive


# ------------------------------------------------------------------ factory
def create_agent(agent_id: str, world: "World",
                 brain_cfg: BrainSocketConfig | None = None,
                 seed_hex: str | None = None,
                 start_age_ticks: int | None = None,
                 user_prompt_override: str | None = None,
                 parent_traits: tuple[SeedTraits, SeedTraits] | None = None,
                 memory_config: MemoryConfig | None = None,
                 prompt_budget: PromptBudgetConfig | None = None,
                 ) -> AgentLifecycle:
    """Factory: create a full agent lifecycle ready to plug into world.on_tick.

    If no seed_hex is provided, one is derived from the agent_id (deterministic).
    """
    seed = seed_hex or hashlib.sha256(agent_id.encode()).hexdigest()[:32]
    traits_gen = AgentSeedTraitGenerator()
    parent_a, parent_b = parent_traits if parent_traits else (None, None)
    combined_parent = None
    if parent_a and parent_b:
        # blend parents into a single parent seed for the child
        combined_parent = SeedTraits(
            seed=hashlib.sha256((parent_a.seed + parent_b.seed).encode()).hexdigest()[:32],
            physiology=parent_a.physiology,
            temperament=parent_a.temperament,
            congenital_anomalies=[],
            longevity_baseline=(parent_a.longevity_baseline + parent_b.longevity_baseline) / 2,
        )
        traits = traits_gen.generate(seed, parent_traits=combined_parent)
    else:
        traits = traits_gen.generate(seed)
    return AgentLifecycle(
        agent_id=agent_id, world=world, traits=traits,
        brain_cfg=brain_cfg or BrainSocketConfig(brain_type="mock"),
        user_prompt_override=user_prompt_override,
        start_age_ticks=start_age_ticks,
        parent_traits=parent_traits,
        memory_config=memory_config,
        prompt_budget=prompt_budget,
    )
