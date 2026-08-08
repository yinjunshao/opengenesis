"""World orchestrator: LLM-driven observational layer over the simulation.

The orchestrator reads a world snapshot + generated world events, calls the
swappable brain socket with the orchestrator prompt, and writes a world audit
record. Its notable_highlights are READ-ONLY — they never mutate simulation
state (highlights are showcase/promotional logging entries only).

When the process-wide flag `wrapper.config.config.dump_llm_transcripts` is
True, the world audit record additionally carries the full prompt payload and
the raw LLM completion.
"""
import json
import os
from typing import Any

from orchestrator.prompt_builder import (
    CRAFT_VALIDATION_PROMPT,
    build_orchestrator_system_prompt,
    build_orchestrator_user_prompt,
)
from orchestrator.schemas import CraftProposal, CraftVerdict, OrchestratorResult
from wrapper.brain_socket import BrainSocketInterface, create_brain
from wrapper.config import config
from wrapper.schemas import BrainSocketConfig


def _extract_json(text: str) -> dict:
    """Find the first balanced {...} block in the raw LLM output."""
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object found in completion")
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return json.loads(text[start:i + 1])
    raise ValueError("unbalanced JSON object in completion")


class WorldOrchestrator:
    """One orchestrator instance (owns a brain socket)."""

    def __init__(self, brain: BrainSocketInterface | None = None,
                 brain_cfg: BrainSocketConfig | None = None,
                 max_context_tokens: int | None = None,
                 max_retries: int | None = None):
        self.brain = brain or create_brain(brain_cfg or BrainSocketConfig(brain_type="mock"))
        self.max_context_tokens = (max_context_tokens
                                   if max_context_tokens is not None
                                   else config.orc_max_context_tokens)
        self.max_retries = (max_retries if max_retries is not None
                            else config.max_brain_retries)
        self.last_raw_completion: str = ""
        self.last_diagnostics: dict[str, Any] = {}
        self.truncated_count = 0   # orchestrator responses cut off
        self.retry_count = 0       # bounded retries performed

    # ------------------------------------------------------------------ snapshot
    def snapshot(self, world) -> dict[str, dict[str, float]]:
        """Compact world state: factor_id -> {var: rounded final value}."""
        snap: dict[str, dict[str, float]] = {}
        for fid, rt in world.spec.runtimes.items():
            snap[fid] = {var: round(float(val), 3) for var, val in rt.states.items()}
        # social-group metadata for observation highlights (read-only feed)
        try:
            gsys = getattr(world, "_group_system", None)
            if gsys is not None:
                snap["social_groups"] = gsys.summary(world)  # type: ignore[assignment]
        except Exception:  # noqa: BLE001
            pass
        # inter-group conflict metadata for highlight generation
        try:
            csys = getattr(world, "_conflict_system", None)
            if csys is not None:
                snap["conflicts"] = csys.summary(world)  # type: ignore[assignment]
        except Exception:  # noqa: BLE001
            pass
        # trade proposal metadata for observation highlights
        try:
            tsys = getattr(world, "_trade_system", None)
            if tsys is not None:
                snap["trades"] = tsys.summary(world)  # type: ignore[assignment]
        except Exception:  # noqa: BLE001
            pass
        return snap

    # ------------------------------------------------------------------ orchestrate
    def orchestrate(self, world, tick: int | None = None,
                    events: list[dict] | None = None) -> OrchestratorResult:
        """Run one orchestration pass: snapshot → LLM → parse → world audit.

        Never raises: any brain/parse failure yields an empty result with the
        diagnostics attached to the world audit record, and the simulation
        continues.
        """
        tick = world.tick if tick is None else tick
        events = world.events if events is None else events
        snapshot = self.snapshot(world)

        system_prompt = build_orchestrator_system_prompt()
        user_prompt, context_pruned, context_tokens = build_orchestrator_user_prompt(
            snapshot, events, tick, max_context_tokens=self.max_context_tokens)
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        # bounded retry for truncated orchestrator responses (mirror of the
        # agent loop): re-send the SAME messages; never hang the world
        raw, diag = "", {}
        attempts = 0
        while True:
            try:
                raw, diag = self.brain.think_messages(messages)
            except Exception as e:  # noqa: BLE001 — orchestrator must never crash the world
                raw, diag = "", {"error": f"orchestrator failure: {e}",
                                 "error_kind": "transport_error"}
            kind = (diag.get("error_kind") or "").strip()
            if kind in ("response_truncated", "context_window_exceeded"):
                self.truncated_count += 1
                if attempts < self.max_retries:
                    self.retry_count += 1
                    attempts += 1
                    continue
                break
            break

        try:
            data = _extract_json(raw) if raw else {}
            # ── event pre-validation layer: runs BEFORE events are committed
            # to the audit/log; anachronistic or unmet-prerequisite events are
            # rejected into the debug trace and never surface downstream ──
            from orchestrator.event_validator import build_state_view, validate_events
            raw_events = data.get("world_events") or []
            state = build_state_view(world)
            kept, records, rejected = validate_events(raw_events, state)
            data["world_events"] = kept
            data["event_validation"] = records
            data["rejected_events"] = rejected
            result = OrchestratorResult.model_validate(data)
        except Exception as e:  # noqa: BLE001
            result = OrchestratorResult(summary=f"(orchestrator unavailable: {e})")

        self.last_raw_completion = raw
        self.last_diagnostics = diag
        self._write_world_audit(world, tick, messages, raw, diag, result,
                                context_pruned, context_tokens)
        return result

    # ------------------------------------------------------------------ craft
    def validate_craft(self, proposal: CraftProposal, world,
                       culture_state: Any = None) -> CraftVerdict:
        """Open-ended craft plausibility validation (no hard-coded recipes).

        Sends the proposal to the LLM brain; parses a CraftVerdict. Writes the
        FULL proposal + verdict into the world audit record. Never raises —
        on any failure returns a REJECTED verdict with a diagnostic reason
        (materials are never consumed on a rejected craft).
        """
        culture = {}
        if culture_state is not None:
            try:
                culture = {
                    "known_item_kinds": sorted(culture_state.known_item_kinds),
                    "known_equipment_slots": sorted(culture_state.known_equipment_slots),
                }
            except Exception:  # noqa: BLE001
                culture = {}
        structure_blob = ""
        if proposal.is_structure:
            structure_blob = (
                f"STRUCTURE PROPOSAL DETAILS:\n"
                f"  dimensions: {proposal.dimensions or '(not given)'}\n"
                f"  floors: {proposal.floors or '(not given)'}\n"
                f"  lean_angle_deg: {proposal.lean_angle_deg or 0.0}\n"
                f"  lean_direction_deg: {proposal.lean_direction_deg or 0.0}\n"
                f"  features: {proposal.features or '(none)'}\n"
                f"  structure_ref_uid: {proposal.structure_ref_uid or '(none)'}\n"
                f"Rule: for STRUCTURES verify explicit numeric dimensions "
                f"(width/depth) or a valid structure_ref_uid are present; "
                f"reject proposals missing critical parameters. Also assign "
                f"structural_risk_score (0..1) based on height, lean and "
                f"feature severity.\n")
        user_prompt = CRAFT_VALIDATION_PROMPT.format(
            agent_id=proposal.agent_id,
            target_item_kind=proposal.target_item_kind,
            material_uids=", ".join(proposal.material_item_uids) or "(none)",
            current_tick=proposal.current_tick,
            known_item_kinds=", ".join(culture.get("known_item_kinds", [])) or "(none)",
            known_equipment_slots=", ".join(culture.get("known_equipment_slots", [])) or "(none)",
            structure_details=structure_blob,
        )
        messages = [
            {"role": "system", "content": build_orchestrator_system_prompt()},
            {"role": "user", "content": user_prompt},
        ]
        raw, diag = "", {}
        verdict = CraftVerdict(approved=False,
                               verdict_reason="craft validation failed")
        try:
            raw, diag = self.brain.think_messages(messages)
            data = _extract_json(raw)
            risk = data.get("structural_risk_score")
            risk_f = None
            if risk is not None:
                try:
                    risk_f = float(risk)
                except (TypeError, ValueError):
                    risk_f = None
            verdict = CraftVerdict(
                approved=bool(data.get("approved", False)),
                verdict_reason=str(data.get("verdict_reason", "")),
                is_pioneering=bool(data.get("is_pioneering", False)),
                structural_risk_score=risk_f,
            )
        except Exception as e:  # noqa: BLE001 — never crash the simulation
            diag = {"error": f"craft validation failure: {e}",
                    "error_kind": "transport_error"}

        self.last_raw_completion = raw
        self.last_diagnostics = diag
        # world audit: full proposal + verdict (+ transcript when flag on)
        record: dict[str, Any] = {
            "kind": "craft_validation",
            "tick": proposal.current_tick,
            "craft_proposal": proposal.model_dump(),
            "craft_verdict": verdict.model_dump(),
            "brain_diagnostics": diag,
        }
        if config.dump_llm_transcripts:
            record["llm_prompt_payload"] = messages
            record["llm_raw_completion"] = raw
        out_dir = world.output_dir
        os.makedirs(out_dir, exist_ok=True)
        with open(os.path.join(out_dir, "orchestrator_audit.jsonl"), "a",
                  encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        return verdict

    # ------------------------------------------------------------------ risk
    def sample_structure_risk(self, structure, world) -> float:
        """Deterministic structural-risk sampling (orchestrator's fallback).

        No LLM call: derives a 0..1 risk from semantic parameters (lean, story
        count, feature severity, existing risk score). Used by the storm/quake
        damage pass; a real-LLM variant can replace it later.
        """
        try:
            risk = structure.structural_risk_score or 0.0
            lean = (structure.lean_angle_deg or 0.0) / 90.0 * 0.4
            tall = (len(structure.floors) / 12.0) * 0.3
            features = 0.0
            for f in structure.custom_features:
                features += min(0.2, (f.intensity - 1.0) * 0.1)
            return max(0.0, min(1.0, round(risk * 0.5 + lean + tall + features, 3)))
        except Exception:  # noqa: BLE001
            return structure.structural_risk_score or 0.0

    # ------------------------------------------------------------------ world audit
    def _write_world_audit(self, world, tick, messages, raw, diag, result,
                           context_pruned=False, context_tokens=0):
        """Write one world audit record (notable_highlights merged in)."""
        record: dict[str, Any] = {
            "tick": tick,
            "orchestrator_result": result.model_dump(),
            "brain_diagnostics": diag,
            "context_tokens": context_tokens,
        }
        if context_pruned:
            # graceful degradation: historical events were trimmed to fit the
            # context budget; current world state was NEVER dropped
            record["context_warning"] = (
                "orchestrator context pruned, historical events truncated")
        # transcript attachment (opt-in, heavy)
        if config.dump_llm_transcripts:
            record["llm_prompt_payload"] = messages
            record["llm_raw_completion"] = raw
        out_dir = world.output_dir
        os.makedirs(out_dir, exist_ok=True)
        with open(os.path.join(out_dir, "orchestrator_audit.jsonl"), "a",
                  encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def run_orchestrator_on_world(world, brain: BrainSocketInterface | None = None,
                              brain_cfg: BrainSocketConfig | None = None,
                              tick: int | None = None) -> OrchestratorResult:
    """Convenience: build an orchestrator, run one pass on the world."""
    return WorldOrchestrator(brain=brain, brain_cfg=brain_cfg).orchestrate(
        world, tick=tick)
