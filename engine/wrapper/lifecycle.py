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

import copy
import hashlib
import json
import math
import os
import time
from typing import Any, TYPE_CHECKING

from wrapper.config import config
from wrapper.schemas import (
    ActionKind,
    AgentBrainResponse,
    BrainErrorKind,
    BrainSocketConfig,
    ChatSessionConfig,
    EpisodicEntry,
    LifeStage,
    MemoryConfig,
    PromptBudgetConfig,
    SeedTraits,
    ShortTermRecord,
)
from simulation.context import get_context, SimulationContext
from simulation.schemas import AgentPublicState, AgentRuntimeState
from orchestrator.event_validator import emit_code_event
from culture.inventory_equipment import (
    add_item,
    decay_items,
    equip_item,
    inventory_full,
    inventory_summary,
    make_item,
    place_on_ground,
    remove_item,
    visible_equipment_summary,
)
from wrapper.brain_socket import BrainSocketInterface, create_brain
from wrapper.seed_traits import AgentSeedTraitGenerator
from wrapper.affect import PersistentAffectSystem
from wrapper.perception import PerceptionEncoder
from wrapper.memory import AntiStateDriftConsolidator, TieredMemorySystem
from wrapper.composer import AgentPromptComposer, estimate_tokens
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


TRUNCATION_CORRECTION_NOTE = (
    "Your prior response was truncated and incomplete. "
    "Output full valid JSON matching schema.")

# error kinds eligible for bounded per-tick retry (response was cut off —
# re-sending the same chat_history may yield a complete reply)
RETRYABLE_KINDS = (BrainErrorKind.RESPONSE_TRUNCATED,
                   BrainErrorKind.CONTEXT_WINDOW_EXCEEDED)

# intents resolved by the spatial/culture/crafting subsystem action resolver
# (never mapped onto engine actions)
SUBSYSTEM_ACTION_KINDS = frozenset(
    (ActionKind.MOVE, ActionKind.PLACE, ActionKind.EQUIP,
     ActionKind.CRAFT, ActionKind.LAUNCH, ActionKind.HARVEST,
     ActionKind.EAT, ActionKind.DRINK, ActionKind.REST))

# edible item kinds for the EAT intent (organic items also qualify)
EDIBLE_KINDS = ("meat", "forage", "grain", "berry", "plant", "fruit", "egg")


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
        self.llm_calls = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.history_truncations = 0
        # truncation / retry metrics (exposed via to_dict → smoke stats)
        self.last_finish_reason = ""
        self.brain_truncated_count = 0
        self.brain_retry_count = 0
        # chat-history pruning counter (turn-limit AND token-cap drops)
        self.chat_history_pruned_total = 0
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
                 prompt_budget: PromptBudgetConfig | None = None,
                 session_config: ChatSessionConfig | None = None):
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
        # dual-sided homeostatic vital-stat engine (fields on traits.physiology)
        from wrapper.vitals import VitalConfig, VitalHomeostat
        vcfg = VitalConfig(enabled=config.vital_enabled,
                           drift_scale=config.vital_drift_scale)
        self.vitals = VitalHomeostat(config=vcfg, seed_str=agent_id)
        self.vitals_active = config.vital_enabled  # refined after brain_cfg set
        # always-on world: suspended agents (owner's session disconnected)
        # stop LLM inference and new actions; entity stays in-world
        self.suspended: bool = False
        # ── engine-managed sleep state machine (NEVER delegated to the LLM:
        #    waking is a hard engine rule, not an agent decision) ──
        self.sleeping: bool = False
        self.sleep_mode: str | None = None   # "voluntary" | "collapse" | None
        self._sleep_ticks: int = 0           # ticks in the current sleep cycle
        self._excess_event_emitted: bool = False  # physio.sleep.excess ≤1/session
        # transient admin influence slot (api/admin.py inject_agent_influence):
        # consumed and cleared after exactly ONE cognitive tick; never persists
        self._admin_influence: dict | None = None
        # ── goal-sanity layer (engine-side; zero LLM cost) ──
        # short-term intent-failure history: {action_kind, target_uid, tick,
        # failure_reason}; feeds the failure-loop detector + cooldowns
        self.intent_history: list[dict] = []
        self._intent_cooldowns: dict[tuple, int] = {}   # (kind,target) → ticks
        self._cognition_counter: int = 0    # adaptive cognition throttling
        self._cognition_skipped: bool = False
        self.perception = PerceptionEncoder(compression="medium")
        self.memory = TieredMemorySystem(agent_id, config=memory_config)
        self.drift_guard = AntiStateDriftConsolidator(
            agent_id, self.memory,
            on_drift_detected=self._on_drift,
        )
        self.brain_cfg = brain_cfg or BrainSocketConfig(brain_type="mock")
        # active only for real-brain agents: mock agents cannot consume
        # food/water, so without this gate every long mock run would starve
        # (the mock harness models cognition, not survival consumption)
        self.vitals_active = config.vital_enabled and \
            self.brain_cfg.brain_type != "mock"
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
        self.max_brain_retries = config.max_brain_retries or 2  # bounded per-tick retries (truncation only)

        # ── spatial / culture / crafting runtime state (per agent) ──
        self.runtime = AgentRuntimeState(
            vision_radius_base=config.agent_base_vision_radius)
        self._context: SimulationContext = get_context(world)
        # initial position is 3D: terrain elevation at the origin (so public
        # state always carries an XYZ triplet, even before the first move)
        self.runtime.position = {
            "x": 0.0, "y": 0.0,
            "z": self._context.world_map.ground_z(0.0, 0.0)}
        self._last_observation: str = ""      # spatial perception → next-tick prompt
        self._craft_feedback: str = ""        # rejected-craft reason → next-tick perception
        self._harvest_feedback: str = ""      # rejected-harvest reason → next-tick perception
        self._vital_feedback: str = ""        # rejected eat/drink/rest → perception
        self._prev_position: dict | None = None  # stationary detection for REST
        # anti-stuck-loop: per-agent window of recent failing action signatures
        self._action_window: list = []
        self._anti_loop_note: str = ""        # advisory note for next tick's delta

        # ── pathogen-system registration (world-persistent diseases) ──
        self._register_pathogens()

        # ── chat-session state (per-agent, multi-turn) ──
        self.session_cfg = session_config or ChatSessionConfig()
        self.chat_history: list[dict] = []
        self._last_parse_failed = False
        self._last_truncated = False
        self._llm_transcript: dict | None = None  # opt-in transcript capture
        # static instruction manual goes ONCE as the system message; delta-only
        # user messages follow each tick (massive token reduction vs re-sending
        # the full monolithic prompt every tick)
        self.chat_history.append({
            "role": "system",
            "content": self.composer.build_system_prompt(self.traits),
        })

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

        # ── 6. build delta user message (chat session; no giant re-send) ──
        pad_ctx = self.affect.to_context()
        physio_drives = self._flatten_physio(physio)
        self._last_physio_drives = physio_drives  # subsystem resolver reads drives
        # corrective hints are injected ONLY when the previous tick parse failed
        corrective = (self.composer.anti_drift_hints if self._last_parse_failed else None)
        # truncation correction injected ONLY while the last reply was cut off
        truncation_note = (TRUNCATION_CORRECTION_NOTE if self._last_truncated else None)
        delta = self.composer.build_delta_user_message(
            seed_traits=self.traits,
            pad_context=pad_ctx,
            physio_drives=physio_drives,
            perception_text=perception_text,
            memory_blocks=mem,
            previous_reflection=self._previous_reflection,
            corrective_hints=corrective,
            truncation_note=truncation_note,
            anti_loop_note=self._anti_loop_note,
        )
        # ── 6.1 admin influence injection (TRANSIENT — consumed this tick) ──
        # soft: appended as a high-priority in-world observation (agent may
        # ignore it; LLM-driven). compel: prepended as a top-level admin-only
        # directive for ONE tick — the agent's action output is biased, but
        # the simulation's physics/resolution layers still apply unchanged.
        infl = getattr(self, "_admin_influence", None)
        if infl is not None:
            text = str(infl.get("prompt_text", ""))
            if infl.get("mode") == "compel" and text:
                delta = (
                    "[ADMIN COMPEL DIRECTIVE — SIMULATION DEBUG ONLY]\n"
                    "You must prioritise the following instruction in your "
                    "next action output:\n"
                    f"{text}\n"
                    "This is simulation admin control for debugging purposes."
                    "\n\n" + delta)
            elif text:
                delta = (delta + "\n\n## Admin observation (in-world)\n"
                          + text)
            self._admin_influence = None   # consumed: never persists
        # ── 6.2 goal-sanity feedback (engine-side failure-loop detector +
        #    vital-critical hints) — appended to this tick's prompt context ──
        for note in self._goal_sanity_notes(tick):
            delta = delta + "\n\n" + note
        self._cognition_skipped = False
        self._intent_cooldowns = {k: v - 1 for k, v
                                  in self._intent_cooldowns.items() if v > 1}
        # spatial perception observation from the PREVIOUS tick + any craft
        # rejection feedback — injected into this tick's user prompt
        if self._last_observation:
            delta = (delta + "\n\n## Your current surroundings (from your own senses)\n"
                     + self._last_observation)
        self.chat_history.append({"role": "user", "content": delta})

        # ── 7. brain call (multi-turn) with bounded truncation retry ──
        if getattr(self, "sleeping", False):
            # ENGINE-MANAGED SLEEP gate: while asleep the agent makes NO
            # LLM calls and takes no independent actions — rest is applied
            # by hard engine rules and waking is a hard rule too (rested →
            # wake; absolute max-sleep clamp as failsafe). This eliminates
            # both the permanent-coma state machine lock AND the infinite
            # physio.sleep.excess log spam from rested agents.
            sleep_outcome = self._tick_sleep(world, tick)
            raw_output = ""
            brain_diag = {"retries_exhausted": True, "error_kind": "sleeping",
                          "model": "sleeping", "tokens_used": 0,
                          "prompt_tokens": 0, "completion_tokens": 0,
                          "latency_ms": 0}
            self._llm_transcript = None
            self._sleep_outcome = sleep_outcome
        elif getattr(self, "suspended", False):
            # ALWAYS-ON WORLD suspension gate: the owner's session is gone.
            # No LLM inference and no new actions; the agent still perceives
            # (above) and its vitals/pathogens keep ticking below — it can
            # sicken, starve or die like any resident. Falls into the
            # simulated-idle path (no world change) and records "dormant".
            raw_output = ""
            brain_diag = {"retries_exhausted": True, "error_kind": "suspended",
                          "model": "dormant", "tokens_used": 0,
                          "prompt_tokens": 0, "completion_tokens": 0,
                          "latency_ms": 0}
            self._llm_transcript = None
        elif self._cognition_throttled(tick):
            # ADAPTIVE COGNITION THROTTLING: stable agents (idle, not
            # stressed, no recent failure-loop) skip the LLM call for some
            # sim ticks — sim time keeps advancing and vitals keep ticking.
            # Threat-exposed agents and agents in a detected failure-loop
            # keep full-rate cognition (with goal-sanity warnings).
            self._cognition_skipped = True
            raw_output = ""
            brain_diag = {"retries_exhausted": True, "error_kind": "throttled",
                          "model": "throttled", "tokens_used": 0,
                          "prompt_tokens": 0, "completion_tokens": 0,
                          "latency_ms": 0}
            self._llm_transcript = None
        else:
            raw_output, brain_diag = self._brain_call_with_retry()
        final_kind = (BrainErrorKind.OK if not brain_diag.get("error_kind")
                      else _classify_error(brain_diag["error_kind"]))
        # truncation-correction flag lifecycle: set while cut-off, cleared on a
        # complete reply (ok / parse-failure / invalid-action all mean the model
        # FINISHED — only truncated/context-exceeded responses keep it set)
        if final_kind in (BrainErrorKind.RESPONSE_TRUNCATED,
                          BrainErrorKind.CONTEXT_WINDOW_EXCEEDED):
            self._last_truncated = True
        else:
            self._last_truncated = False
        # Critical: append the assistant turn ONLY for a complete response.
        # Partial/truncated text must NEVER pollute the multi-turn session.
        if raw_output and raw_output.strip():
            self.chat_history.append({"role": "assistant", "content": raw_output})
        self._truncate_chat_history()
        # transcript capture (opt-in via config.dump_llm_transcripts; heavy
        # output). Attached to this tick's audit entry below.
        self._llm_transcript = self._capture_llm_transcript(raw_output, brain_diag)

        # ── 8. validate (or simulated-idle fallback when retries exhausted) ──
        if brain_diag.get("retries_exhausted"):
            # bounded retries used up (or engine-managed sleep/suspension) →
            # fall back to a simulated idle action; no world change, no
            # invalid-action penalty, tick advances normally
            brain_response = AgentBrainResponse(
                raw_text="", error="brain response truncated after retries",
                error_kind=BrainErrorKind.RESPONSE_TRUNCATED)
            action_outcome = ("sleeping — engine-managed rest"
                              if getattr(self, "sleeping", False)
                              else ("dormant (owner offline — no new actions)"
                                    if getattr(self, "suspended", False)
                                    else ("idle (cognition throttled — "
                                          "stable state)"
                                          if getattr(self,
                                                     "_cognition_skipped",
                                                     False)
                                          else "idle (truncated, retries "
                                               "exhausted)")))
            retries_exhausted = True
        else:
            retries_exhausted = False
            brain_response = self.validator.parse_validate(raw_output, world, self.agent_id)
            brain_response.model_diagnostics = brain_diag
            self._last_parse_failed = (brain_response.error_kind
                                       == BrainErrorKind.MALFORMED_OUTPUT)

        # ── 9. apply valid action (skipped entirely for exhausted retries) ──
        if not retries_exhausted:
            if brain_response.is_valid and brain_response.parsed_action:
                if brain_response.parsed_action.kind in SUBSYSTEM_ACTION_KINDS:
                    # spatial/culture/crafting intents — resolved by the
                    # subsystem action resolver (never mapped to engine actions)
                    pa = brain_response.parsed_action
                    tgt = str(pa.target_id
                              or (pa.parameters or {}).get("target_id")
                              or (pa.parameters or {}).get("target")
                              or (pa.parameters or {}).get("item_kind")
                              or (pa.parameters or {}).get("destination")
                              or "")
                    ckey = (str(pa.kind.value if hasattr(pa.kind, "value")
                                else pa.kind), tgt)
                    if ckey in self._intent_cooldowns:
                        # failure-loop cooldown: the exact same intent is
                        # suppressed for a few ticks (stops token burn)
                        self.stats.actions_invalid += 1
                        action_outcome = (
                            f"{pa.kind}{' on ' + tgt if tgt else ''} is on a "
                            "short cooldown after repeated failures — choose "
                            "a different action or target")
                        self._record_intent_failure(pa.kind, tgt,
                                                    "cooldown", tick)
                    else:
                        res = self._resolve_subsystem_action(pa, world, tick)
                        if res["applied"]:
                            self.stats.actions_submitted += 1
                            self.stats.actions_valid += 1
                            action_outcome = res["outcome"]
                        else:
                            # invalid intent: graceful reject + audit warning
                            # + goal-sanity failure trace (feeds the
                            # failure-loop detector)
                            self.stats.actions_invalid += 1
                            action_outcome = res["outcome"]
                            self._record_intent_failure(
                                pa.kind, tgt,
                                res.get("outcome", "rejected"), tick)
                else:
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
            else:
                # success (or silent-empty): clear any stale correction
                self.composer.anti_drift_hints = []

        # ── 9b. anti-stuck-loop tracking (gather/move failure window) ──
        self._track_action_loop(brain_response, action_outcome)

        # ── 10. store into memory ──
        observation = perception_text[:200]
        # enum serialization fix: model_dump(mode="json") renders ActionKind as
        # its string value ('move'), NOT the raw Python enum repr (<ActionKind.MOVE: 'move'>)
        action_str = (json.dumps(brain_response.parsed_action.model_dump(mode="json"))
                      if brain_response.parsed_action else "none")
        self.memory.add_short_term(ShortTermRecord(
            tick=tick, observation=observation, action=action_str,
            outcome=action_outcome, raw_brain_output=(raw_output or "")[:200],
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

        # ── 10c. spatial perception + item decay + public-state broadcast ──
        ctx = self._context
        # organic item decay (config-gated); durable items never rot
        decay_events = decay_items(self.runtime, ctx.world_objects,
                                   enabled=config.item_decay_tick_enable)
        # physics step (ballistics/propulsion) — idempotent per world tick;
        # runs BEFORE perception so trajectory results/research feed the text
        ctx.step_physics(world)
        # storm/earthquake structure damage pass (semantic-parameter mutation)
        ctx.step_structures(world)
        # wildlife pass (loaded chunks only: drift, mortality, reproduction)
        ctx.step_wildlife(world)
        # biomass cycle (seasonal growth/decay) — after climate, before fauna
        ctx.step_biomass(world)
        # weather hazards (wildfire/flood/storm) — after biomass, before
        # the pathogen step; exposure is applied in _tick_hazard_exposure
        ctx.step_weather_hazards(world)
        # social-group tracking (formation/membership/dynamics) — after
        # hazards (hardship feeds tension/cohesion), before pathogens
        ctx.step_social_groups(world)
        # inter-group conflicts (spawn/truce/violence) — after groups,
        # before pathogens; casualties applied in _tick_conflict_exposure
        ctx.step_conflicts(world)
        # voluntary trade exchanges — after conflicts, before pathogens;
        # inventory changes applied in _tick_trade_effects
        ctx.step_trading(world)
        # fauna pass (state-machine wildlife: graze/hunt/flee/scavenge)
        ctx.step_fauna(world)
        # predator attacks + zoonotic proximity exposure this tick
        self._tick_fauna_contact(world, tick)
        # hazard exposure: vitals/injury penalties for agents inside zones
        self._tick_hazard_exposure(world, tick)
        # conflict exposure: casualties for group members in active conflicts
        self._tick_conflict_exposure(world, tick)
        # trade pass: inventory index + transfers + feedback
        self._tick_trade_effects(world, tick)
        # perception: public state ONLY (never private inventory) + craft
        # rejection feedback so the agent understands WHY a craft failed
        obs = ctx.ensure_perception().perceive(
            self.agent_id, world, self.runtime,
            ctx.world_objects, ctx.agents_public,
            structures=ctx.structures,
            research=ctx.ensure_research(),
            terrain=ctx.terrain,
            native=ctx.collect_native(self.runtime.position or {"x": 0, "y": 0},
                                      radius=45.0))
        if self._craft_feedback:
            obs = obs + "\n" + self._craft_feedback
            self._craft_feedback = ""
        if self._harvest_feedback:
            obs = obs + "\n" + self._harvest_feedback
            self._harvest_feedback = ""
        if self._vital_feedback:
            obs = obs + "\n" + self._vital_feedback
            self._vital_feedback = ""
        self._last_observation = obs
        if decay_events:
            self._last_observation = (self._last_observation + "\n"
                                      + f"You notice decay: {len(decay_events)} item(s) rotted away.")
        # ── 10d. vital homeostat: dual-sided stat drift, penalties, death ──
        self._tick_vitals(world, tick, action_outcome)
        # ── 10e. pathogen system: world-persistent disease pass ──
        self._tick_pathogens(world, tick)
        if not self.runtime.alive:
            # dead agent: inventory already dropped; skip public registration
            return
        # register OUR public state so OTHER agents' perception can see us
        ctx.register_public(AgentPublicState(
            agent_id=self.agent_id,
            position=dict(self.runtime.position),
            visible_equipment={slot: item for slot, item
                               in self.runtime.visible_equipment.items()
                               if item is not None},
        ))
        # internal inventory-kind summary for the orchestrator event validator
        # (kind-level only — NEVER serialized to the wire/audit)
        ctx.agent_inventory_kinds[self.agent_id] = {
            item.kind for item in self.runtime.inventory}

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
        """Single-shot compat shim (kept for tests/back-compat)."""
        return self._safe_brain_call_messages([{"role": "user", "content": prompt}])

    def _safe_brain_call_messages(self, messages: list[dict]) -> tuple[str, dict]:
        """Call brain with timeout + retry; never crash the tick loop."""
        for attempt in range(1, self.brain_cfg.max_retries_per_tick + 2):
            try:
                return self.brain.think_messages(messages)
            except Exception as e:
                if attempt > self.brain_cfg.max_retries_per_tick:
                    self.stats.brain_timeouts += 1
                    return "", {"error": f"all retries exhausted: {e}", "timeout_flag": True}
                time.sleep(0.5)
        return "", {}

    def _capture_llm_transcript(self, raw_output: str, brain_diag: dict) -> dict | None:
        """Opt-in transcript capture for the audit trail.

        Only active when config.dump_llm_transcripts is True (heavy output).
        On success: full chat_history (system/user/assistant conversation) +
        raw model text. On truncated / exhausted-retry: raw completion is an
        EMPTY string (partial text is never stored) and status is marked.
        """
        if not config.dump_llm_transcripts:
            return None
        kind = (BrainErrorKind.OK if not brain_diag.get("error_kind")
                else _classify_error(brain_diag["error_kind"]))
        if kind in (BrainErrorKind.RESPONSE_TRUNCATED,
                    BrainErrorKind.CONTEXT_WINDOW_EXCEEDED):
            status = "retries_exhausted" if brain_diag.get("retries_exhausted") else "truncated"
        elif raw_output and raw_output.strip():
            status = "ok"
        else:
            status = "no_completion"
        return {
            "llm_chat_history": copy.deepcopy(self.chat_history),
            "llm_raw_completion": raw_output if raw_output else "",
            "llm_status": status,
        }

    def _resolve_subsystem_action(self, action, world, tick) -> dict:
        """Dispatch spatial/culture/crafting intents. NEVER raises; returns
        {"applied": bool, "outcome": narrative str} — invalid intents are
        rejected gracefully and written into the audit trail as warnings."""
        ctx = self._context
        params = action.parameters or {}
        # vital-stress gate: severe homeostatic deviation can make the agent
        # too weak/confused to act (deterministic per tick)
        pen = getattr(self.runtime, "vital_penalties", {}) or {}
        af = float(pen.get("action_fail", 0.0) or 0.0)
        if af > 0.02:
            import hashlib
            h = hashlib.md5(f"{self.agent_id}|{tick}|vital".encode()).hexdigest()
            if int(h[:8], 16) / 0xFFFFFFFF < min(0.8, af):
                return {"applied": False,
                        "outcome": "too weak and confused to act (vital stress)"}
        try:
            if action.kind == ActionKind.MOVE:
                physio_drives = getattr(self, "_last_physio_drives", None) or {}
                res = ctx.world_map.resolve_movement(
                    self.runtime.position, params,
                    fatigue=float(physio_drives.get("Fg", 0.0) or 0.0),
                    energy=float(physio_drives.get("E", 1.0) or 1.0),
                    world=world)
                self.runtime.position = res["position"]
                self.runtime.movement_intent = (
                    params.get("destination") or params.get("target"))
                self._prev_position = dict(self.runtime.position)
                # surface hazards (bog ankle twist) → runtime injury tally
                if res.get("surface_injury"):
                    self.runtime.injuries += 1
                # goal-sanity: record unreachable/blocked movement failures
                # (feeds the failure-loop detector + cooldowns)
                if res.get("moved") is False:
                    tgt = str(params.get("destination")
                              or params.get("target") or "")
                    self._record_intent_failure(
                        "move", tgt,
                        res.get("narrative", "blocked"), tick)
                outcome = res["narrative"]
                if res.get("distance_remaining") is not None:
                    # partial-progress feedback: the LLM learns it GOT CLOSER
                    # instead of assuming the move did nothing
                    outcome += (f" (got closer — "
                                f"{res['distance_remaining']:.1f} m remaining)")
                return {"applied": True, "outcome": outcome}
            if action.kind == ActionKind.PLACE:
                return self._resolve_place(ctx, params, world, tick)
            if action.kind == ActionKind.EQUIP:
                return self._resolve_equip(ctx, params, world, tick)
            if action.kind == ActionKind.CRAFT:
                return self._resolve_craft(ctx, params, world, tick)
            if action.kind == ActionKind.LAUNCH:
                return self._resolve_launch(ctx, params, world, tick)
            if action.kind == ActionKind.HARVEST:
                return self._resolve_harvest(ctx, params, world, tick)
            if action.kind == ActionKind.PROPOSE_TRADE:
                return self._resolve_trade(ctx, params, world, tick)
            if action.kind == ActionKind.EAT:
                return self._resolve_eat(ctx, params, world, tick)
            if action.kind == ActionKind.DRINK:
                return self._resolve_drink(ctx, params, world, tick)
            if action.kind == ActionKind.REST:
                return self._resolve_rest(ctx, params, world, tick)
            return {"applied": False,
                    "outcome": f"invalid: unhandled subsystem kind {action.kind}"}
        except Exception as e:  # noqa: BLE001 — subsystems must never crash the sim
            return {"applied": False,
                    "outcome": f"invalid: subsystem resolution failed: {e}"}

    def _resolve_place(self, ctx, params, world, tick) -> dict:
        """Place an inventory item on the ground nearby (float meters, no grid)."""
        item = None
        uid = params.get("item_uid")
        if uid:
            item = next((i for i in self.runtime.inventory if i.uid == uid), None)
        if item is None:
            kind = params.get("item_kind")
            item = next((i for i in self.runtime.inventory
                         if i.kind == kind), None) if kind else None
        if item is None:
            if not self.runtime.inventory:
                return {"applied": False, "outcome": "invalid: nothing to place (empty inventory)"}
            item = self.runtime.inventory[0]
        remove_item(self.runtime, item.uid)
        pos = ctx.world_map.resolve_placement(self.runtime.position, ctx.world_objects)
        place_on_ground(ctx.world_objects, item, pos, self.agent_id, tick)
        return {"applied": True,
                "outcome": f"placed {item.display_name} on the ground nearby"}

    def _resolve_equip(self, ctx, params, world, tick) -> dict:
        """Equip an inventory item to a body slot; pioneer unknown cultural slots."""
        uid = params.get("item_uid") or ""
        slot = str(params.get("slot") or "").strip()
        if not slot:
            return {"applied": False, "outcome": "invalid: equip intent missing slot"}
        item = next((i for i in self.runtime.inventory if i.uid == uid), None)
        if item is None:
            return {"applied": False,
                    "outcome": f"invalid: no item {uid} in inventory to equip"}
        # culture: pioneer the slot if never seen; else record adoption
        if not ctx.culture.knows_slot(slot):
            pioneered = ctx.culture.pioneer_equipment(self.agent_id, tick, slot, item)
            note = " (pioneered a new cultural concept!)" if pioneered else ""
        else:
            ctx.culture.record_adoption(self.agent_id, tick, item.kind)
            note = ""
        ok, msg = equip_item(self.runtime, item.uid, slot)
        if not ok:
            return {"applied": False, "outcome": f"invalid: {msg}"}
        return {"applied": True, "outcome": msg + note}

    def _resolve_craft(self, ctx, params, world, tick) -> dict:
        """Route a craft intent into the craft resolver → orchestrator verdict."""
        resolver = ctx.ensure_craft_resolver()
        # upgrade the craft orchestrator to the agent's real brain config when
        # the resolver still holds a lazy default (remote API configured)
        if (self.brain_cfg.brain_type != "mock"
                and resolver._orchestrator is None):
            from orchestrator.orchestrator import WorldOrchestrator
            resolver._orchestrator = WorldOrchestrator(brain_cfg=self.brain_cfg)
        result = resolver.resolve_craft(
            self.runtime, self.agent_id, world, params,
            culture_state=ctx.culture.state, context=ctx)
        if result["status"] == "approved":
            return {"applied": True, "outcome": result["outcome"]}
        # rejected / invalid: nothing consumed; reason feeds next-tick perception
        self._craft_feedback = f"Your craft attempt failed: {result['outcome']}"
        return {"applied": False, "outcome": result["outcome"]}

    def _tick_trade_effects(self, world, tick: int) -> None:
        """Trade pass for THIS agent: publish inventory index, apply
        transfers and feedback (never raises)."""
        try:
            ts = getattr(world, "_trade_system", None)
            if ts is None:
                return
            # publish this agent's inventory index (uid → descriptor) so the
            # trading system can validate ownership of offered items
            idx = {}
            for i in self.runtime.inventory:
                idx[i.uid] = {
                    "kind": i.kind, "display_name": i.display_name,
                    "visual_descriptor": i.visual_descriptor,
                    "weight": i.weight,
                    "organic_decay_rate": i.organic_decay_rate,
                }
            index = getattr(world, "_agent_item_index", None)
            if index is None:
                index = {}
                world._agent_item_index = index
            index[self.agent_id] = idx
            # feedback → observation (never silent)
            fb = ts.feedback.get(self.agent_id)
            if fb:
                self._last_observation += "\n" + "\n".join(fb)
            # apply transfers involving this agent
            for d in ts.transfers.values():
                if d.give_agent == self.agent_id:
                    drop = set(d.moved_give_uids)
                    self.runtime.inventory = [
                        i for i in self.runtime.inventory if i.uid not in drop]
                elif d.receive_agent == self.agent_id:
                    drop = set(d.moved_receive_uids)
                    self.runtime.inventory = [
                        i for i in self.runtime.inventory if i.uid not in drop]
                    for desc in d.item_descriptors:
                        item = make_item(**desc)
                        add_item(self.runtime, item)
        except Exception:  # noqa: BLE001
            pass

    def _resolve_trade(self, ctx, params, world, tick) -> dict:
        """PROPOSE_TRADE → craft-resolver trade handler (code-based)."""
        resolver = ctx.ensure_craft_resolver()
        return resolver.resolve_trade(self.runtime, self.agent_id, world,
                                      params, ctx)

    def _resolve_harvest(self, ctx, params, world, tick) -> dict:
        """Route a harvest/hunt intent into the craft resolver (code-based)."""
        resolver = ctx.ensure_craft_resolver()
        result = resolver.resolve_harvest(
            self.runtime, self.agent_id, world, params, context=ctx)
        # butchering/hunting infected fauna → zoonotic exposure roll
        if result.get("fauna_target") and getattr(self, "vitals_active", False):
            try:
                fsys = getattr(world, "_fauna_system", None)
                if fsys is not None:
                    fsys.zoonotic_exposure(
                        world, tick, self.agent_id, self.traits.physiology,
                        self.runtime.position or {"x": 0, "y": 0},
                        target=result.get("target"), butcher=True)
            except Exception:  # noqa: BLE001
                pass
        if result["status"] == "approved":
            return {"applied": True, "outcome": result["outcome"]}
        # rejected / invalid: nothing consumed; reason feeds next-tick perception
        self._harvest_feedback = f"Your harvest attempt failed: {result['outcome']}"
        return {"applied": False, "outcome": result["outcome"]}

    def _register_pathogens(self) -> None:
        """Register this agent with the world's pathogen AND fauna systems."""
        try:
            from spatial.pathogens import PathogenSystem
            from spatial.fauna import FaunaSystem
            world = self.world
            sys = getattr(world, "_pathogen_system", None)
            if sys is None:
                sys = PathogenSystem(seed_str=str(getattr(world, "seed", 0)))
                world._pathogen_system = sys
            sys.register(self.agent_id,
                         lambda: self.traits.physiology,
                         lambda: dict(self.runtime.position or {}))
            fsys = getattr(world, "_fauna_system", None)
            if fsys is None:
                fsys = FaunaSystem(seed_str=str(getattr(world, "seed", 0)))
                world._fauna_system = fsys
            fsys.register(self.agent_id,
                          lambda: self.traits.physiology,
                          lambda: dict(self.runtime.position or {}))
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ vitals
    def _track_action_loop(self, brain_response, action_outcome: str) -> None:
        """Per-agent sliding window of failing gather/move signatures.

        If the SAME harvest/move action fails 3+ consecutive ticks, set an
        advisory observation note for the next tick's prompt. Purely a
        context hint — the agent keeps full choice; a different action kind
        or a success resets the window.
        """
        try:
            act = brain_response.parsed_action
            if act is None or act.kind not in (ActionKind.HARVEST,
                                               ActionKind.MOVE):
                self._action_window = []
                self._anti_loop_note = ""
                return
            params = act.parameters or {}
            target = str(params.get("target_uid") or params.get("target")
                         or params.get("destination") or "").strip()
            ao = action_outcome or ""
            failed = any(ao.startswith(p) for p in (
                "invalid", "rejected", "failed", "too weak",
                "harvest rejected", "harvest intent", "harvest failed",
                "hunt failed", "gather rejected", "gather intent",
                "gather failed", "out of range", "too far"))
            sig = (act.kind.value, target)
            if not failed:
                self._action_window = []
                self._anti_loop_note = ""
                return
            if self._action_window and self._action_window[-1][:2] != sig:
                self._action_window = []  # different action/target → reset
            self._action_window.append(sig)
            self._action_window = self._action_window[-4:]
            if len(self._action_window) >= 3 and all(
                    w[:2] == self._action_window[0][:2]
                    for w in self._action_window):
                self._anti_loop_note = (
                    "You have repeatedly attempted this action without "
                    "success. Consider changing strategy: move elsewhere, "
                    "try different resource, abandon goal, or pick another "
                    "activity.")
        except Exception:  # noqa: BLE001
            pass

    def _tick_vitals(self, world, tick: int, action_outcome: str) -> None:
        """Dual-sided homeostatic drift + penalties + death (NEVER raises)."""
        if not getattr(self, "vitals_active", False):
            return
        try:
            ctx = self._context
            physio_drives = getattr(self, "_last_physio_drives", {}) or {}
            ao = action_outcome or ""
            activity = "light"
            if any(k in ao for k in ("hunted", "threw", "launched", "walked",
                                     "wandered", "contoured", "sank",
                                     "harvested", "extracted")):
                activity = "heavy"
            elif ao.startswith("rested") or ao == "idle":
                activity = "idle"
            out = self.vitals.tick(
                self.traits.physiology, world, ctx, physio_drives,
                activity=activity, tick=tick)
            self.runtime.vital_penalties = dict(out.penalties)
            # hazard-driven injury accumulation (deterministic roll)
            ir = float(out.penalties.get("injury_risk", 0.0) or 0.0)
            if ir > 0.05:
                from wrapper.vitals import _roll
                if _roll(self.agent_id, "vital_injury", tick) < min(0.5, ir):
                    inj = float(self.traits.physiology.cumulative_injury or 0.0)
                    self.traits.physiology.cumulative_injury = \
                        round(min(100.0, inj + 0.5), 2)
            # typed events (routed through the event pre-validator)
            from orchestrator.event_validator import emit_code_event
            for et, narr in out.events:
                emit_code_event(world, et, narr,
                                prerequisite_tags=["tick:>=0"],
                                source="vitals")
                self._last_observation += f"\nYou feel it: {narr}."
            self._last_observation += "\n" + \
                self.vitals.describe(self.traits.physiology)
            # ── engine-managed involuntary sleep: extreme fatigue →
            #    collapse-sleep (hard homeostat rule, not an LLM decision).
            #    The sleep gate takes over from the NEXT tick (no LLM calls,
            #    hard wake rules below). ──
            if (not getattr(self, "sleeping", False)
                    and float(getattr(self.traits.physiology,
                                      "sleep_debt", 0.0))
                    >= float(self.vitals.cfg.collapse_debt)):
                self.sleeping = True
                self.sleep_mode = "collapse"
                self._sleep_ticks = 0
                self._excess_event_emitted = False
                emit_code_event(
                    world, "physio.fatigue.collapse",
                    "They simply fold to the ground mid-task and sleep "
                    "where they fall.",
                    prerequisite_tags=["tick:>=0"], source="vitals")
                self._last_observation += "\nYou collapse from exhaustion."
            if out.died:
                self._die(world, tick, out.died)
        except Exception:  # noqa: BLE001 — vitals must never crash the sim
            pass

    def _tick_pathogens(self, world, tick: int) -> None:
        """World-persistent disease pass (idempotent per world tick)."""
        if not getattr(self, "vitals_active", False):
            return
        try:
            ctx = self._context
            sys = getattr(world, "_pathogen_system", None)
            if sys is None:
                from spatial.pathogens import PathogenSystem
                sys = PathogenSystem(
                    seed_str=str(getattr(world, "seed", 0)))
                world._pathogen_system = sys
                sys.register(self.agent_id,
                             lambda: self.traits.physiology,
                             lambda: dict(self.runtime.position or {}))
            # personal rot-meat risk: rotting food in inventory
            rot = sum(1 for i in self.runtime.inventory
                      if float(getattr(i, "organic_decay_rate", 0.0) or 0.0)
                      > 0.0
                      and float(getattr(i, "decay_progress", 0.0) or 0.0)
                      >= 0.7)
            self.traits.physiology.rot_meat_count = rot
            res = sys.step(world, tick,
                           terrain=getattr(ctx, "terrain", None)) \
                .get(self.agent_id)
            if not res:
                return
            for et, narr in res.events:
                emit_code_event(world, et, narr,
                                prerequisite_tags=["tick:>=0"],
                                source="pathogens")
                self._last_observation += f"\nYou feel it: {narr}."
            for line in res.symptom_text:
                self._last_observation += f"\n{line}"
            if res.died:
                self._die(world, tick, f"disease:{res.died}")
        except Exception:  # noqa: BLE001 — pathogens never crash the sim
            pass

    def _tick_hazard_exposure(self, world, tick: int) -> None:
        """Apply weather-hazard penalties to THIS agent (never raises).

        wildfire → cumulative_injury; flood → hypothermia (body_temp_index
        drop); storm → fatigue (sleep_debt rise). Exposure is computed by
        the hazard system each tick (world._hazard_system.exposure).
        """
        try:
            hs = getattr(world, "_hazard_system", None)
            if hs is None or not getattr(self, "vitals_active", False):
                return
            exp = hs.exposure.get(self.agent_id, {})
            if not exp:
                return
            b = self.traits.physiology
            notes = []
            if "wildfire" in exp:
                dmg = float(exp["wildfire"])
                b.cumulative_injury = round(
                    min(100.0, float(b.cumulative_injury or 0.0) + dmg), 2)
                notes.append(f"fire exposure (+{dmg:.0f} injury)")
            if "flood" in exp:
                pen = float(exp["flood"])
                b.body_temp_index = round(
                    max(0.0, float(b.body_temp_index or 50.0) - pen), 2)
                notes.append(f"flood hypothermia (body temp −{pen:.0f})")
            if "storm" in exp:
                pen = float(exp["storm"])
                b.sleep_debt = round(
                    min(100.0, float(b.sleep_debt or 0.0) + pen), 2)
                notes.append(f"storm fatigue (sleep debt +{pen:.0f})")
            self._last_observation += (
                "\n" + "; ".join(notes) + " from the weather.")
        except Exception:  # noqa: BLE001
            pass

    def _tick_conflict_exposure(self, world, tick: int) -> None:
        """Apply conflict casualties to THIS agent (never raises).

        injury → cumulative_injury; death → _die(cause="conflict").
        Bookkeeping comes from world._conflict_system.casualties.
        """
        try:
            cs = getattr(world, "_conflict_system", None)
            if cs is None:
                return
            rec = cs.casualties.get(self.agent_id)
            if not rec:
                return
            if float(rec.get("injury", 0.0) or 0.0) > 0:
                b = self.traits.physiology
                b.cumulative_injury = round(
                    min(100.0, float(b.cumulative_injury or 0.0)
                        + float(rec["injury"])), 2)
                self._last_observation += (
                    f"\nYou were wounded in the skirmish "
                    f"(+{rec['injury']:.0f} injury).")
            if float(rec.get("death", 0.0) or 0.0) >= 1.0:
                self._die(world, tick, "conflict")
        except Exception:  # noqa: BLE001
            pass

    def _tick_fauna_contact(self, world, tick: int) -> None:
        """Predator attack feedback, predator deaths, zoonotic exposure and
        nearby-fauna perception for THIS agent (never raises)."""
        try:
            if not getattr(self, "vitals_active", False):
                return
            fsys = getattr(world, "_fauna_system", None)
            if fsys is None:
                return
            dmg = float(fsys.agent_attacks.get(self.agent_id, 0.0) or 0.0)
            if dmg > 0.0:
                self._last_observation += \
                    f"\nA predator struck you! (+{dmg:.0f} cumulative injury)"
            if fsys.agent_deaths.get(self.agent_id):
                self._die(world, tick, "predator")
                return
            # zoonotic proximity exposure from infected fauna
            fsys.zoonotic_exposure(
                world, tick, self.agent_id, self.traits.physiology,
                self.runtime.position or {"x": 0.0, "y": 0.0},
                target=None, butcher=False)
            self._last_observation += self._nearby_fauna_text(fsys)
        except Exception:  # noqa: BLE001
            pass

    def _nearby_fauna_text(self, fsys) -> str:
        """Visible fauna list for the LLM (species, state, distance)."""
        try:
            pos = self.runtime.position or {"x": 0.0, "y": 0.0}
            radius = float(getattr(self.runtime, "vision_radius_base", 25.0)
                           or 25.0)
            fauna = getattr(self.world, "fauna", {}) or {}
            lines = []
            for fid, f in fauna.items():
                if f.state == "dead":
                    continue
                d = math.hypot(f.position.x - float(pos.get("x", 0.0)),
                               f.position.y - float(pos.get("y", 0.0)))
                if d <= radius:
                    sick = " — SICK" if f.active_infections else ""
                    lines.append(f"  • a {f.species_uid} ({f.state}) "
                                 f"{d:.0f} m away{sick}")
            if not lines:
                return ""
            return "\nNearby wildlife:\n" + "\n".join(lines[:6])
        except Exception:  # noqa: BLE001
            return ""

    def _die(self, world, tick: int, cause: str) -> None:
        """Agent death: inventory drops as loose world items; public state
        removed; typed death event emitted (validator-routed)."""
        try:
            self._is_alive = False
            self.runtime.alive = False
            ctx = self._context
            for item in list(self.runtime.inventory):
                remove_item(self.runtime, item.uid)
                place_on_ground(
                    ctx.world_objects, item,
                    ctx.world_map.resolve_placement(self.runtime.position,
                                                    ctx.world_objects),
                    self.agent_id, tick)
            ctx.agents_public.pop(self.agent_id, None)
            # unregister from the pathogen + fauna systems
            p_sys = getattr(world, "_pathogen_system", None)
            if p_sys is not None:
                p_sys.unregister(self.agent_id)
            f_sys = getattr(world, "_fauna_system", None)
            if f_sys is not None:
                f_sys.unregister(self.agent_id)
            from orchestrator.event_validator import emit_code_event
            if cause.startswith("disease:"):
                et = "physio.disease.death"
                narr = (f"{self.agent_id} died of {cause.split(':')[1]} — "
                        f"their belongings were left where they fell")
            elif cause == "predator":
                et = "fauna.kill.agent"
                narr = (f"{self.agent_id} was killed by a predator — "
                        f"their belongings were left where they fell")
            elif cause == "conflict":
                et = "social.conflict.casualty"
                narr = (f"{self.agent_id} fell in the skirmish — "
                        f"their belongings were left where they fell")
            else:
                et = ("physio.starvation.death" if cause == "starvation"
                      else "physio.dehydration.death")
                narr = (f"{self.agent_id} died of {cause} — their belongings "
                        f"were left where they fell")
            emit_code_event(world, et, narr,
                            prerequisite_tags=["tick:>=0"], source="vitals")
            self._last_observation += f"\nYou collapse — {cause} claims you."
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ eat/drink/rest
    def _resolve_eat(self, ctx, params, world, tick) -> dict:
        """EAT: consume an edible inventory item (hunger + nutrient variety)."""
        try:
            uid = params.get("item_uid") or ""
            item = None
            if uid:
                item = next((i for i in self.runtime.inventory
                             if i.uid == uid), None)
            if item is None:
                kind = str(params.get("item_kind") or "")
                item = next((i for i in self.runtime.inventory
                             if i.kind == kind), None) if kind else None
            if item is None:
                item = next((i for i in self.runtime.inventory
                             if i.kind in EDIBLE_KINDS
                             or float(getattr(i, "organic_decay_rate", 0.0)
                                      or 0.0) > 0.0), None)
            if item is None:
                return {"applied": False,
                        "outcome": "invalid: nothing edible in inventory"}
            res = self.vitals.eat(self.traits.physiology, item, ctx, world, tick)
            for et, narr in res.get("events", []):
                emit_code_event(world, et, narr,
                                prerequisite_tags=["tick:>=0"],
                                source="vitals")
            if res["status"] == "approved":
                remove_item(self.runtime, item.uid)
                return {"applied": True, "outcome": res["outcome"]}
            self._vital_feedback = f"Your attempt failed: {res['outcome']}"
            return {"applied": False, "outcome": res["outcome"]}
        except Exception as e:  # noqa: BLE001
            return {"applied": False,
                    "outcome": f"invalid: eat failed: {e}"}

    def _nearby_water(self, ctx, pos: dict, world) -> bool:
        """Is there a shallow-water surface cell within drink range?"""
        try:
            terr = getattr(ctx, "terrain", None)
            if terr is None:
                return False
            x = float(pos.get("x", 0.0))
            y = float(pos.get("y", 0.0))
            for dx in (0.0, 4.0, -4.0, 8.0, -8.0):
                for dy in (0.0, 4.0, -4.0, 8.0, -8.0):
                    if terr.surface_at(x + dx, y + dy).surface_material \
                            == "shallow_water":
                        return True
            return False
        except Exception:  # noqa: BLE001
            return False

    def _resolve_drink(self, ctx, params, world, tick) -> dict:
        """DRINK: stored water item OR nearby shallow-water surface cell."""
        try:
            uid = params.get("item_uid") or ""
            item = None
            if uid:
                item = next((i for i in self.runtime.inventory
                             if i.uid == uid), None)
            if item is None:
                item = next((i for i in self.runtime.inventory
                             if i.kind == "water"), None)
            if item is None and not self._nearby_water(
                    ctx, self.runtime.position or {"x": 0, "y": 0}, world):
                return {"applied": False,
                        "outcome": "invalid: no water in inventory and no "
                                   "shallow water source nearby"}
            res = self.vitals.drink(self.traits.physiology, ctx, world, tick,
                                    item=item)
            for et, narr in res.get("events", []):
                emit_code_event(world, et, narr,
                                prerequisite_tags=["tick:>=0"],
                                source="vitals")
            if res["status"] == "approved":
                if item is not None:
                    remove_item(self.runtime, item.uid)
                return {"applied": True, "outcome": res["outcome"]}
            self._vital_feedback = f"Your attempt failed: {res['outcome']}"
            return {"applied": False, "outcome": res["outcome"]}
        except Exception as e:  # noqa: BLE001
            return {"applied": False,
                    "outcome": f"invalid: drink failed: {e}"}

    def _record_intent_failure(self, action_kind, target_uid, reason,
                               tick) -> None:
        """Append an intent-failure trace (goal-sanity history, capped)."""
        self.intent_history.append({
            "action_kind": str(action_kind),
            "target_uid": str(target_uid or ""),
            "tick": int(tick),
            "failure_reason": str(reason)[:80],
        })
        cutoff = int(tick) - 40
        self.intent_history = [
            h for h in self.intent_history if h["tick"] >= cutoff][-8:]

    def _goal_sanity_notes(self, tick) -> list[str]:
        """Engine-side failure-loop detector + vital-critical context hints.

        Runs BEFORE the LLM prompt is built (zero LLM cost). Identical
        (kind+target) failures: ≥3 → perception notice; ≥5 → short cooldown
        on that exact intent (the agent cannot spam it for a few ticks).
        Severe vital penalties → [CRITICAL CONDITION] warning. All of this
        is CONTEXT for the LLM — nothing is hard-forced; the agent may still
        choose to persist.
        """
        notes: list[str] = []
        counts: dict[tuple, int] = {}
        for h in self.intent_history:
            key = (h["action_kind"], h["target_uid"])
            counts[key] = counts.get(key, 0) + 1
        for (kind, target), n in counts.items():
            label = f"{kind}" + (f" on {target}" if target else "")
            # the CONCRETE last failure reason (the LLM cannot debug a loop
            # it cannot see — 'repeated attempts failed' alone is useless)
            last_reason = "unknown"
            for h in reversed(self.intent_history):
                if (h["action_kind"], h["target_uid"]) == (kind, target):
                    last_reason = h.get("failure_reason") or last_reason
                    break
            if n >= 5:
                notes.append(
                    f"[NOTICE] Your repeated attempts to {label} have failed "
                    f"multiple times ({n}). Last failure reason: {last_reason}. "
                    f"This intent is on a short cooldown — you cannot repeat "
                    f"it for the next few ticks. Consider changing location, "
                    f"choosing a different target, or switching to another "
                    f"action entirely.")
                self._intent_cooldowns[(kind, target)] = 3
            elif n >= 3:
                notes.append(
                    f"[NOTICE] Your repeated attempts to {label} have failed "
                    f"multiple times ({n}). Last failure reason: {last_reason}. "
                    f"You should consider changing location, choosing a "
                    f"different target, or switching to another action "
                    f"entirely.")
        ph = self.traits.physiology
        crit = []
        if float(getattr(ph, "body_temp_index", 50.0) or 50.0) <= 15.0:
            crit.append("severe cold exposure")
        if float(getattr(ph, "hunger", 50.0) or 50.0) >= 90.0:
            crit.append("starvation danger")
        if float(getattr(ph, "thirst", 50.0) or 50.0) >= 90.0:
            crit.append("severe dehydration")
        if crit:
            notes.append(
                "[CRITICAL CONDITION] You are suffering "
                + " and ".join(crit)
                + ". Continuing to attempt this action may lead to injury "
                  "or death. Evaluate whether your current plan will address "
                  "this danger.")
        return notes

    def _cognition_throttled(self, tick) -> bool:
        """Adaptive cognition throttling (per-agent, not global).

        Stable agents (idle / not stressed) cognize at a reduced rate (one
        LLM call every ~3 sim ticks — sim ticks keep advancing). Agents
        under active threat (severe vitals) or in a detected failure-loop
        keep full-rate cognition with the goal-sanity warnings above.
        Mock brains are never throttled (they cost nothing and tests need
        per-tick determinism).
        """
        try:
            if getattr(self, "brain_cfg", None) is None or \
                    self.brain_cfg.brain_type == "mock":
                return False   # mock/fake brains: no throttle (tests need
                # per-tick determinism; fakes cost nothing)
        except Exception:  # noqa: BLE001
            pass
        ph = self.traits.physiology
        stressed = (float(getattr(ph, "body_temp_index", 50.0) or 50.0) <= 15.0
                    or float(getattr(ph, "hunger", 50.0) or 50.0) >= 90.0
                    or float(getattr(ph, "thirst", 50.0) or 50.0) >= 90.0
                    or float(getattr(ph, "cumulative_injury", 0.0) or 0.0) >= 50.0)
        if stressed:
            self._cognition_counter = 0      # full responsiveness under threat
            return False
        recent_fail = sum(1 for h in self.intent_history
                          if int(h.get("tick", 0)) >= int(tick) - 10)
        if recent_fail >= 3:
            return False                     # failure-loop: full rate + warnings
        self._cognition_counter += 1
        return self._cognition_counter % 3 != 0

    def _tick_sleep(self, world, tick) -> str:
        """Engine-managed sleep tick (no LLM involvement).

        Applies REST (sleep debt falls), enforces the once-per-session
        physio.sleep.excess cap, and applies the HARD wake rules:
          * rested (sleep_debt ≤ sleep_wake_debt) → wake (collapse mode has a
            short grace delay for realism)
          * absolute max-sleep failsafe (max_sleep_ticks) → forced wake
        Returns a short outcome string for the tick's observation record.
        """
        self._sleep_ticks += 1
        cfg = self.vitals.cfg
        # engine-applied rest (stationary by definition while asleep)
        try:
            res = self.vitals.rest(self.traits.physiology, True,
                                   self._context, world, tick)
        except Exception:  # noqa: BLE001
            res = {"status": "invalid", "events": [], "outcome": "rest failed"}
        for et, narr in res.get("events", []):
            if et == "physio.sleep.excess" and self._excess_event_emitted:
                continue                      # max once per sleep session
            emit_code_event(world, et, narr, prerequisite_tags=["tick:>=0"],
                            source="vitals")
            if et == "physio.sleep.excess":
                self._excess_event_emitted = True
        debt = float(getattr(self.traits.physiology, "sleep_debt", 0.0))
        forced = False
        wake = self._sleep_ticks >= int(cfg.max_sleep_ticks)
        if wake:
            forced = True
        elif debt <= float(cfg.sleep_wake_debt):
            if (self.sleep_mode == "collapse"
                    and self._sleep_ticks < int(cfg.collapse_grace_ticks)):
                wake = False                  # grace delay not yet elapsed
            else:
                wake = True
        if wake:
            self.sleeping = False
            self.sleep_mode = None
            self._sleep_ticks = 0
            self._excess_event_emitted = False
            emit_code_event(
                world,
                "physio.wake:forced" if forced else "physio.wake:natural",
                ("wakes abruptly — forced by safety limits"
                 if forced else "wakes up, refreshed by their sleep"),
                prerequisite_tags=["tick:>=0"], source="vitals")
            return "forced awake" if forced else "woke up refreshed"
        return "sleeping — resting (engine-managed)"

    def _resolve_rest(self, ctx, params, world, tick) -> dict:
        """REST: valid only while stationary; reduces sleep debt (capped)."""
        try:
            pos = dict(self.runtime.position or {})
            prev = self._prev_position
            stationary = prev is None or (
                abs(float(pos.get("x", 0.0)) - float(prev.get("x", 0.0))) < 0.01
                and abs(float(pos.get("y", 0.0)) - float(prev.get("y", 0.0))) < 0.01)
            self._prev_position = pos
            res = self.vitals.rest(self.traits.physiology, stationary,
                                   ctx, world, tick)
            for et, narr in res.get("events", []):
                if et == "physio.sleep.excess" and self._excess_event_emitted:
                    continue                  # max once per sleep session
                emit_code_event(world, et, narr,
                                prerequisite_tags=["tick:>=0"],
                                source="vitals")
                if et == "physio.sleep.excess":
                    self._excess_event_emitted = True
            if res["status"] == "approved":
                # engine-managed sleep entry: once the agent chooses to rest,
                # sleep becomes a STATE — subsequent rest is applied by the
                # sleep gate (no LLM) and waking is a hard engine rule
                if not self.sleeping:
                    self.sleeping = True
                    self.sleep_mode = "voluntary"
                    self._sleep_ticks = 0
                    self._excess_event_emitted = False
                return {"applied": True, "outcome": res["outcome"]}
            self._vital_feedback = f"Your attempt failed: {res['outcome']}"
            return {"applied": False, "outcome": res["outcome"]}
        except Exception as e:  # noqa: BLE001
            return {"applied": False,
                    "outcome": f"invalid: rest failed: {e}"}

    def _resolve_launch(self, ctx, params, world, tick) -> dict:
        """Launch a ballistic projectile or a fueled craft (rocket)."""
        try:
            physics = ctx.ensure_physics()
            kind = str(params.get("kind") or params.get("target") or "thrown_rock")
            base = dict(self.runtime.position or {"x": 0.0, "y": 0.0})
            p = dict(params)
            p["x"] = float(p.get("x", base.get("x", 0.0)))
            p["y"] = float(p.get("y", base.get("y", 0.0)))
            if "z" not in p:
                p["z"] = ctx.world_map.ground_z(p["x"], p["y"])
            if "rocket" in kind or "craft" in kind or "vessel" in kind \
                    or params.get("propelled"):
                craft = physics.launch_craft(self.agent_id, world, p)
                return {"applied": True,
                        "outcome": f"launched {craft.kind} (fuel {craft.fuel:.0f}) — "
                                   "watch the sky"}
            proj = physics.launch_projectile(self.agent_id, world, p)
            return {"applied": True,
                    "outcome": f"threw a {proj.kind} into a high arc"}
        except Exception as e:  # noqa: BLE001 — launches must never crash the sim
            return {"applied": False,
                    "outcome": f"invalid: launch failed: {e}"}

    def _brain_call_with_retry(self) -> tuple[str, dict]:
        """Per-agent per-tick BOUNDED retry for truncated responses.

        - Retries ONLY on response_truncated / context_window_exceeded
          (the model was cut off — re-sending the SAME chat_history with no
          simulation-state advance may yield a complete reply).
        - Never retries parse_failure / safety_refusal / timeout / transport.
        - At most self.max_brain_retries retries per logical tick — the world
          can never hang.
        - Tracks llm_calls + token usage + truncation/retry metrics.
        - On exhaustion, marks diag["retries_exhausted"]=True; the caller
          falls back to a simulated idle action.
        """
        attempts = 0
        while True:
            raw, diag = self._safe_brain_call_messages(self.chat_history)
            self.stats.llm_calls += 1
            self.stats.input_tokens += int(diag.get("prompt_tokens", 0) or 0)
            self.stats.output_tokens += int(diag.get("completion_tokens", 0) or 0)
            self.stats.last_finish_reason = str(diag.get("finish_reason", "") or "")
            kind = (BrainErrorKind.OK if not diag.get("error_kind")
                    else _classify_error(diag["error_kind"]))
            if kind in RETRYABLE_KINDS:
                self.stats.brain_truncated_count += 1
                if attempts < self.max_brain_retries:
                    self.stats.brain_retry_count += 1
                    attempts += 1
                    continue  # re-send existing chat_history (no sim advance)
                diag["retries_exhausted"] = True
            return raw, diag

    def _truncate_chat_history(self):
        """Bound the chat session AFTER a completed turn. History is
        [system, u1, a1, u2, a2, ...] — an even number of pairs after the
        system message — so dropping the oldest pairs never splits a turn.

        Two-level pruning trigger (either one fires a prune):
          a) HARD turn limit: config.agent_max_chat_turns (if set) else the
             per-agent ChatSessionConfig.max_turns — keep the newest N pairs.
          b) SOFT token cap: config.agent_max_chat_tokens (rough token
             estimate of the whole retained session; 0 disables).
        The system message is ALWAYS preserved — it is never pruned.
        Every prune increments stats.chat_history_pruned_total.
        """
        body = self.chat_history[1:]  # exclude system
        max_turns = config.agent_max_chat_turns or self.session_cfg.max_turns
        max_msgs = max(2, max_turns * 2)
        if len(body) > max_msgs:
            self.chat_history = [self.chat_history[0]] + body[-max_msgs:]
            self.stats.history_truncations += 1
            self.stats.chat_history_pruned_total += 1
        # soft token-cap pass (config-driven; session token budget retired)
        cap = config.agent_max_chat_tokens
        if cap and cap > 0:
            tokens = estimate_tokens(json.dumps(self.chat_history, default=str))
            while tokens > cap and len(self.chat_history) > 3:
                # drop the oldest (user, assistant) pair — system preserved
                self.chat_history = [self.chat_history[0]] + self.chat_history[3:]
                self.stats.history_truncations += 1
                self.stats.chat_history_pruned_total += 1
                tokens = estimate_tokens(json.dumps(self.chat_history, default=str))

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
            # enum serialization fix: JSON-mode dump → ActionKind renders as 'move'
            "action": (response.parsed_action.model_dump(mode="json")
                       if response.parsed_action else None),
            "reflection": response.parsed_reflection[:200],
            "outcome": action_outcome,
            "error": response.error,
            "error_kind": kind.value,
            "brain_diagnostics": brain_diag,
            # truncation/retry metrics (exposed in smoke output via audit trail;
            # also on AgentLifecycleStats for any consumer)
            "last_finish_reason": self.stats.last_finish_reason,
            "brain_truncated_count": self.stats.brain_truncated_count,
            "brain_retry_count": self.stats.brain_retry_count,
            # ── spatial / inventory / culture audit snapshot (additive) ──
            "position": dict(self.runtime.position),
            "inventory_summary": inventory_summary(self.runtime),
            "visible_equipment": visible_equipment_summary(self.runtime),
            "world_objects_snapshot": {
                "count": len(self._context.world_objects),
                "kinds": [o.item.kind for o in
                          self._context.world_objects.values()][:20],
            },
            "perception_snippet": (self._last_observation or "")[:200],
        }
        # opt-in full-LLM-transcript fields (present ONLY when
        # config.dump_llm_transcripts=True; heavy output)
        if self._llm_transcript:
            record.update(self._llm_transcript)
            # debug-only: FULL private inventory dump under transcript flag
            record["inventory_full"] = inventory_full(self.runtime)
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
                 session_config: ChatSessionConfig | None = None,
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
        session_config=session_config,
    )
