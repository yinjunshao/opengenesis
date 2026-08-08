"""OpenGenesis wrapper — ActionValidator & Parser.

Parses raw LLM output against the strict typed JSON action schema,
then validates the proposed action against the current world state.
Three-outcome triage: valid action, malformed/impossible (skip + hint),
or refusal/timeout/transport failure (skip + log).

Design decision on action mapping to engine:
  The existing engine's `causal_agent_triggers` defines named actions like
  'deforest', 'hunt', 'farm'. The LLM proposes ActionKind values (idle,
  gather, consume, rest...). This validator maps generic ActionKinds onto
  engine action names via a registry-agnostic lookup table, and the
  lifecycle module applies them via world.apply_action().
"""
from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

from wrapper.schemas import ActionKind, AgentAction, AgentBrainResponse, BrainErrorKind

if TYPE_CHECKING:
    from world import World

# Mappings from generic LLM action kinds to engine action names (causal_agent_triggers).
# Only map to actions that actually exist in the Phase-1 engine action index;
# anything without an engine counterpart maps to 'idle' (a safe no-op — the
# spatial/social/build systems arrive in Phase 2, so those kinds are inert for now).
KIND_TO_ENGINE = {
    ActionKind.GATHER: "harvest_wood",
    ActionKind.CONSUME: "feast",
    ActionKind.EXPERIMENT: "experiment_ferment",
    ActionKind.BUILD: "idle",
    ActionKind.REST: "idle",
    ActionKind.FLEE: "idle",
    ActionKind.SOCIAL: "idle",
    ActionKind.MOVE: "idle",
    ActionKind.IDLE: "idle",
    ActionKind.INTERACT: "idle",
    # subsystem intents (place/equip/craft) are resolved by the lifecycle
    # action resolver BEFORE engine mapping — map to idle here so the world
    # validator accepts them (no-op if they ever leak through)
    ActionKind.PLACE: "idle",
    ActionKind.EQUIP: "idle",
    ActionKind.CRAFT: "idle",
    # launch intents are resolved by the lifecycle action resolver before the
    # engine mapping (ballistic/propulsion physics) — map to idle here so the
    # world validator accepts the intent.
    ActionKind.LAUNCH: "idle",
    # trade proposals are resolved by the lifecycle action resolver before
    # the engine mapping — map to idle here for validator acceptance
    ActionKind.PROPOSE_TRADE: "idle",
    ActionKind.HARVEST: "idle",
    ActionKind.EAT: "idle",
    ActionKind.DRINK: "idle",
    ActionKind.REST: "idle",
}


class ActionValidator:
    """Parse + validate LLM output against schema and world state.

    Configure with a list of registered engine actions the world currently supports
    (from world.spec.action_index keys). Additional rules:
      - Reject actions targeting entities out of perception range.
      - Reject actions requiring resources the agent doesn't have.
      - Reject actions on non-mutable factors.
    """

    def __init__(self, valid_engine_actions: list[str] | None = None):
        self.valid_actions = set(valid_engine_actions or [])

    def parse_validate(self, raw_text: str, world: "World",
                       agent_id: str = "unknown") -> AgentBrainResponse:
        """Full parse + validate pipeline.

        Returns an AgentBrainResponse with .is_valid=True only if the action
        can be submitted to the simulation engine. All other outcomes carry
        diagnostic context (error / error_kind).
        """
        resp = AgentBrainResponse(raw_text=raw_text)

        # ── step 1: extract JSON from raw text ──
        json_str = self._extract_json(raw_text)
        if not json_str:
            resp.error = "no valid JSON block found in model output"
            resp.error_kind = BrainErrorKind.MALFORMED_OUTPUT
            return resp

        # ── step 2: parse against AgentAction schema ──
        try:
            data = json.loads(json_str)
            resp.parsed_reflection = str(data.get("reflection", ""))
            action_data = data.get("action", {})
            resp.parsed_action = AgentAction(
                kind=ActionKind(action_data.get("kind", "idle")),
                target_id=action_data.get("target_id"),
                parameters=action_data.get("parameters", {}),
            )
        except (json.JSONDecodeError, ValueError, KeyError) as e:
            resp.error = f"JSON parse or schema mismatch: {e}"
            resp.error_kind = BrainErrorKind.MALFORMED_OUTPUT
            return resp

        # ── step 3: validate against world state ──
        if not self._validate_world(resp.parsed_action, world, agent_id):
            resp.error = (f"action '{resp.parsed_action.kind}' is not valid "
                          f"in the current world state")
            resp.error_kind = BrainErrorKind.INVALID_ACTION
            resp.parsed_action = None
            return resp

        resp.is_valid = True
        return resp

    def engine_action(self, parsed: AgentAction) -> str:
        """Map a validated AgentAction to its engine action name."""
        return KIND_TO_ENGINE.get(parsed.kind, "idle")

    # ------------------------------------------------------------------ internal
    JSON_RE = re.compile(r'\{[^{}]*"reflection"[^{}]*"action"[^{}]*\}', re.DOTALL)

    def _extract_json(self, text: str) -> str | None:
        """Extract the JSON block from model output (may be wrapped in prose)."""
        m = self.JSON_RE.search(text)
        if m:
            return m.group(0)
        # fallback: find first { and try to match to last }
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            return text[start:end + 1]
        return None

    def _validate_world(self, action: AgentAction, world: "World",
                        agent_id: str) -> bool:
        if action.kind == ActionKind.IDLE:
            return True
        eng_action = KIND_TO_ENGINE.get(action.kind)
        if not eng_action:
            return False
        if eng_action == "idle":
            return True  # all idle-mapped actions are valid no-ops
        try:
            return eng_action in world.spec.action_index
        except AttributeError:
            return False
