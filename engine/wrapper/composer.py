"""OpenGenesis wrapper — AgentPromptComposer.

Assembles the full inference prompt from all wrapper modules in the exact
order specified by the design doc:
  1. Fixed system-prompt template (with user-override support)
  2. Agent birth-seed baseline summary
  3. Current PAD mood vector + physiological drive values
  4. PerceptionEncoder output
  5. Relevant memory subset (short-term + episodic + semantic)
  6. Previous-tick reflection output

The default system prompt IS the user-provided "OpenGenesis: Agent Cognitive
Loop Instruction" template. A per-agent `user_prompt_override: str | None`
field allows wholesale replacement at agent creation time.

Template placeholders use {{double_braces}}; the composer fills them with
live data from the wrapper modules.
"""
from __future__ import annotations

from wrapper.schemas import PromptBudgetConfig, SeedTraits

try:
    import tiktoken  # optional — falls back to heuristic estimator

    _ENC = tiktoken.get_encoding("cl100k_base")
except Exception:  # noqa: BLE001
    _ENC = None


def estimate_tokens(text: str) -> int:
    """Token-count estimator.

    Uses tiktoken (cl100k_base) when installed; otherwise a conservative
    heuristic (len/3.5 + word count) that over-estimates slightly so the
    budget guard never lets a real model blow its context window.
    """
    if _ENC is not None:
        try:
            return len(_ENC.encode(text))
        except Exception:  # noqa: BLE001
            pass
    return int(len(text) / 3.5) + text.count(" ") // 2

DEFAULT_SYSTEM_PROMPT = """# OpenGenesis: Agent Cognitive Loop Instruction

You are a conscious entity existing inside the OpenGenesis simulated world.
You do NOT have pre-written memories, backstory, or pre-determined life narrative.
Your identity, beliefs, personality, knowledge, and relationships emerge only from what you perceive, experience, remember, and choose to do.

## Your innate baseline (biology & inborn temperament from birth seed)
In-born traits are physical and temperamental starting points; they can shift slowly over time due to hardship, injury, social contact, and lived events.
- Physiological baseline multipliers: {{seed_physiology_summary}}
- Temperamental baseline multipliers: {{seed_temperament_summary}}
- Congenital anomalies: {{seed_anomalies_summary}}

These baselines bias how your body reacts to the world, how you react emotionally to events, but they do not lock your behaviour forever.

## Current internal bodily & mental state (objective simulation values, not opinions)
These numbers are factual, updated by the simulation, you cannot change them by thought alone; you must act upon the world to alter them.
- Physiological drives: {{physio_drive_block}}
- PAD mood vector (Pleasure / Arousal / Dominance): {{pad_vector_block}}

## What you can perceive right now
You only sense what your physical position and senses allow. You have no omniscience. You cannot see across the map, you cannot read other minds.
{{perception_text_block}}

## Your memory
Your memory is managed by the simulation system. Below is relevant recollection of your past life:
### Short-term immediate past
{{short_term_memory_block}}

### Salient long-term memories (selected for current context)
{{episodic_memory_block}}

### Consolidated learned facts & beliefs about yourself and the world
{{semantic_memory_block}}

## Reflection from your last thinking cycle
{{previous_reflection}}

## Core cognitive loop you must follow every turn
1. **Observe**: Ground yourself strictly in what you can perceive and what you remember. Do not invent facts about the world you have no evidence for.
2. **Deliberate**: Consider your bodily needs, current mood, risks, nearby resources, other beings, past experience. Weigh multiple possible courses of action.
3. **Reflect**: Form brief internal reflection: what matters to you now, what are your priorities, what have you learned. This reflection will be saved into your memory for future cycles.
4. **Propose exactly one action** to execute in this simulation tick. If you see no viable action, choose `idle`.

## Critical constraints
1. You cannot perform actions physically impossible for your body and location. Teleportation, summoning objects, mind control are impossible.
2. You cannot directly edit your own bodily numbers, mood, memories. Only interaction with the world changes those states.
3. Do not narrate decorative prose outside of the structured output. Your inner reflection may contain subjective thought, but your action must conform to schema.
4. If you are uncertain about facts, state that uncertainty in your reflection; do not invent fake memories or fake world details.
5. If you are under extreme stress, hunger, pain or fear, your reasoning may naturally become more narrow-minded, impulsive or risk-averse — align your deliberation with your current internal state.

## Output format
Respond ONLY with valid JSON matching this exact schema. No extra text outside JSON block.
{
  "reflection": "string: your inner thoughts, priorities, interpretation of current situation, emotional take-away",
  "action": {
    "kind": "idle | move | gather | build | interact | consume | social | flee | rest | experiment",
    "target_id": null,
    "parameters": {}
  }
}"""


class AgentPromptComposer:
    """Builds the complete LLM inference prompt for one agent at one tick.

    Token-budget guard (Step 1 of the hardening roadmap):
      - Assembled prompt is token-counted via estimate_tokens().
      - If over `budget.max_context_budget`, memory blocks are pruned
        iteratively (lowest-salience episodic → oldest short-term → lowest
        confidence semantic) until within budget.
      - Every pruning event is recorded in `last_prune_report` so the
        lifecycle module can write an audit entry (`event_type: memory_prune`).
    """

    def __init__(self, user_prompt_override: str | None = None,
                 anti_drift_hints: list[str] | None = None,
                 age_stage: str = "prime_adult",
                 budget: PromptBudgetConfig | None = None):
        self.template = user_prompt_override or DEFAULT_SYSTEM_PROMPT
        self.anti_drift_hints = anti_drift_hints or []
        self.age_stage = age_stage
        self.budget = budget or PromptBudgetConfig()
        self.last_prune_report: list[dict] = []  # audit trail of this tick's prunes

    # ------------------------------------------------------------------ build
    def build(self, *,
              seed_traits: SeedTraits,
              pad_context: str,
              physio_drives: dict[str, float],
              perception_text: str,
              memory_blocks: dict[str, list],
              previous_reflection: str = "",
              corrective_hints: list[str] | None = None) -> str:
        """Assemble the full prompt.

        All placeholders are filled from the provided wrapper module outputs.
        The caller (AgentTickLifecycle) is responsible for gathering these.
        """
        # summarise seed traits
        phys_summary = self._pretty_dict(seed_traits.physiology.model_dump())
        temp_summary = self._pretty_dict(seed_traits.temperament.model_dump())
        anom_summary = ", ".join(a.name for a in seed_traits.congenital_anomalies) or "none"

        # physiological drives block
        drives = [
            f"energy: {physio_drives.get('E', 0):.2f}",
            f"hydration: {physio_drives.get('Wb', 0):.2f}",
            f"fatigue: {physio_drives.get('Fg', 0):.2f}",
            f"body temp: {physio_drives.get('Tb', 0):.1f}\u00b0C",
            f"wound severity: {physio_drives.get('Wsv', 0):.2f}",
        ]
        drive_block = " | ".join(drives)

        # memory blocks
        short_term = self._format_short_term(memory_blocks.get("short_term", []))
        episodic = self._format_episodic(memory_blocks.get("episodic", []))
        semantic = self._format_semantic(memory_blocks.get("semantic", []))

        # previous reflection
        prev_ref = previous_reflection or "No prior reflection (first tick or amnesia)."

        # assemble
        prompt = self._assemble(seed_traits, pad_context, physio_drives,
                                perception_text, memory_blocks, previous_reflection,
                                corrective_hints)

        # ── token-budget guard: prune iteratively until within budget ──
        self.last_prune_report = []
        tokens = estimate_tokens(prompt)
        if tokens > self.budget.max_context_budget:
            prompt, tokens, self.last_prune_report = self._prune_to_budget(
                seed_traits, pad_context, physio_drives, perception_text,
                memory_blocks, previous_reflection, corrective_hints)

        return prompt

    # ------------------------------------------------------------------ token budget guard
    def _assemble(self, seed_traits, pad_context, physio_drives, perception_text,
                  memory_blocks, previous_reflection, corrective_hints) -> str:
        phys_summary = self._pretty_dict(seed_traits.physiology.model_dump())
        temp_summary = self._pretty_dict(seed_traits.temperament.model_dump())
        anom_summary = ", ".join(a.name for a in seed_traits.congenital_anomalies) or "none"

        drives = [
            f"energy: {physio_drives.get('E', 0):.2f}",
            f"hydration: {physio_drives.get('Wb', 0):.2f}",
            f"fatigue: {physio_drives.get('Fg', 0):.2f}",
            f"body temp: {physio_drives.get('Tb', 0):.1f}\u00b0C",
            f"wound severity: {physio_drives.get('Wsv', 0):.2f}",
        ]
        drive_block = " | ".join(drives)

        short_term = self._format_short_term(memory_blocks.get("short_term", []))
        episodic = self._format_episodic(memory_blocks.get("episodic", []))
        semantic = self._format_semantic(memory_blocks.get("semantic", []))
        prev_ref = previous_reflection or "No prior reflection (first tick or amnesia)."

        prompt = self.template
        prompt = prompt.replace("{{seed_physiology_summary}}", phys_summary)
        prompt = prompt.replace("{{seed_temperament_summary}}", temp_summary)
        prompt = prompt.replace("{{seed_anomalies_summary}}", anom_summary)
        prompt = prompt.replace("{{physio_drive_block}}", drive_block)
        prompt = prompt.replace("{{pad_vector_block}}", pad_context)
        prompt = prompt.replace("{{perception_text_block}}", perception_text)
        prompt = prompt.replace("{{short_term_memory_block}}", short_term)
        prompt = prompt.replace("{{episodic_memory_block}}", episodic)
        prompt = prompt.replace("{{semantic_memory_block}}", semantic)
        prompt = prompt.replace("{{previous_reflection}}", prev_ref)

        if corrective_hints:
            prompt += "\n\n## Important Corrections (facts about your past you may be mistaken about):\n"
            for hint in corrective_hints:
                prompt += f"- {hint}\n"

        return prompt

    def _prune_to_budget(self, seed_traits, pad_context, physio_drives, perception_text,
                         memory_blocks, previous_reflection, corrective_hints):
        """Iteratively drop lowest-value memory until the prompt fits the budget.

        Prune order (cheapest to lose first):
          1. episodic — lowest salience (already sorted desc by salience)
          2. short-term — oldest records
          3. semantic — lowest confidence
        """
        report: list[dict] = []
        mem = {k: list(v) for k, v in memory_blocks.items()}
        budget = self.budget

        def rebuild():
            return self._assemble(seed_traits, pad_context, physio_drives,
                                  perception_text, mem, previous_reflection,
                                  corrective_hints)

        tokens = estimate_tokens(rebuild())
        while tokens > budget.max_context_budget:
            pruned = False
            # 1. episodic: drop the lowest-salience entry
            ep = mem.get("episodic", [])
            if len(ep) > budget.min_episodic_kept:
                victim = ep.pop()  # sorted desc by salience → last is lowest
                report.append({"event_type": "memory_prune", "tier": "episodic",
                               "salience": victim.get("salience"),
                               "narrative": victim.get("narrative", "")[:80]})
                pruned = True
            # 2. short-term: drop oldest
            elif len(mem.get("short_term", [])) > budget.min_short_term_kept:
                victim = mem["short_term"].pop(0)
                report.append({"event_type": "memory_prune", "tier": "short_term",
                               "tick": victim.get("tick"), "observation": victim.get("observation", "")[:60]})
                pruned = True
            # 3. semantic: drop lowest confidence
            elif len(mem.get("semantic", [])) > 1:
                sem = mem["semantic"]
                sem.sort(key=lambda s: s.get("confidence", 0.5))
                victim = sem.pop(0)
                report.append({"event_type": "memory_prune", "tier": "semantic",
                               "confidence": victim.get("confidence"),
                               "fact": victim.get("fact", "")[:80]})
                pruned = True
            if not pruned:
                report.append({"event_type": "memory_prune", "tier": "unavoidable",
                               "note": "budget still exceeded after all prunable memory dropped"})
                break
            tokens = estimate_tokens(rebuild())

        return rebuild(), tokens, report

    # ------------------------------------------------------------------ chat-session split
    def build_system_prompt(self, seed_traits: SeedTraits) -> str:
        """The static instruction manual — sent ONCE per agent lifetime as the
        system message. Seed baselines are fixed at birth; everything else in
        the template is marked '(see your latest update below)' because the
        live values arrive each tick in the delta user message.
        """
        prompt = self.template
        prompt = prompt.replace("{{seed_physiology_summary}}",
                                self._pretty_dict(seed_traits.physiology.model_dump()))
        prompt = prompt.replace("{{seed_temperament_summary}}",
                                self._pretty_dict(seed_traits.temperament.model_dump()))
        prompt = prompt.replace("{{seed_anomalies_summary}}",
                                ", ".join(a.name for a in seed_traits.congenital_anomalies) or "none")
        for ph in ("physio_drive_block", "pad_vector_block", "perception_text_block",
                   "short_term_memory_block", "episodic_memory_block",
                   "semantic_memory_block", "previous_reflection"):
            prompt = prompt.replace("{{" + ph + "}}", "(see your latest update below)")
        return prompt

    def build_delta_user_message(self, *,
                                 seed_traits: SeedTraits,
                                 pad_context: str,
                                 physio_drives: dict[str, float],
                                 perception_text: str,
                                 memory_blocks: dict[str, list],
                                 previous_reflection: str = "",
                                 corrective_hints: list[str] | None = None,
                                 truncation_note: str | None = None,
                                 anti_loop_note: str | None = None) -> str:
        """Compact per-tick delta message for the chat session.

        Contains ONLY what changed since the last turn: bodily drives, PAD
        vector, perception, a short-term memory slice, retrieved salient
        long-term memories, previous reflection, and — only when the prior
        tick's parse failed — the corrective hint block, plus — only while
        the last reply was truncated — the truncation correction note.

        Memory blocks are pruned against the token budget the same way the
        monolithic build() does; prune events land in last_prune_report.
        """
        self.last_prune_report = []
        parts = []

        drives = [
            f"energy: {physio_drives.get('E', 0):.2f}",
            f"hydration: {physio_drives.get('Wb', 0):.2f}",
            f"fatigue: {physio_drives.get('Fg', 0):.2f}",
            f"body temp: {physio_drives.get('Tb', 0):.1f}\u00b0C",
            f"wound severity: {physio_drives.get('Wsv', 0):.2f}",
        ]
        parts.append("## Current bodily & mental state (objective values)")
        parts.append("- drives: " + " | ".join(drives))
        parts.append(f"- PAD mood vector: {pad_context}")
        parts.append("")
        parts.append("## What you can perceive right now")
        parts.append(perception_text.strip())
        parts.append("")
        parts.append("## Your memory")
        st = self._format_short_term(memory_blocks.get("short_term", []))
        ep = self._format_episodic(memory_blocks.get("episodic", []))
        sem = self._format_semantic(memory_blocks.get("semantic", []))
        parts.append("### Short-term immediate past")
        parts.append(st)
        parts.append("### Salient long-term memories")
        parts.append(ep)
        parts.append("### Consolidated beliefs")
        parts.append(sem)
        parts.append("")
        parts.append("## Reflection from your last thinking cycle")
        parts.append(previous_reflection or "No prior reflection (first tick or amnesia).")
        if corrective_hints:
            parts.append("")
            parts.append("## Important Corrections (facts about your past you may be mistaken about):")
            for hint in corrective_hints:
                parts.append(f"- {hint}")
        # truncation correction: injected ONLY while the flag is set
        if truncation_note:
            parts.append("")
            parts.append("## Truncation Notice")
            parts.append(truncation_note)
        # anti-stuck-loop advisory: injected ONLY when the agent has repeated
        # the SAME failing action 3+ times — an observational hint, never a
        # forced behaviour (the agent keeps full choice)
        if anti_loop_note:
            parts.append("")
            parts.append("## Observation")
            parts.append(anti_loop_note)

        delta = "\n".join(parts).strip()

        # ── token-budget guard: prune memory blocks if the delta itself is huge ──
        tokens = estimate_tokens(delta)
        if tokens > self.budget.max_context_budget:
            delta, tokens, self.last_prune_report = self._prune_delta_to_budget(
                pad_context, physio_drives, perception_text, memory_blocks,
                previous_reflection, corrective_hints, truncation_note,
                anti_loop_note)
        return delta

    def _prune_delta_to_budget(self, pad_context, physio_drives, perception_text,
                               memory_blocks, previous_reflection, corrective_hints,
                               truncation_note=None, anti_loop_note=None):
        """Iteratively drop lowest-value memory from the delta message."""
        report: list[dict] = []
        mem = {k: list(v) for k, v in memory_blocks.items()}
        budget = self.budget

        def rebuild():
            blocks = {k: v for k, v in mem.items()}
            return self.build_delta_user_message(
                seed_traits=None, pad_context=pad_context, physio_drives=physio_drives,
                perception_text=perception_text, memory_blocks=blocks,
                previous_reflection=previous_reflection,
                corrective_hints=corrective_hints,
                truncation_note=truncation_note)

        tokens = estimate_tokens(rebuild())
        while tokens > budget.max_context_budget:
            pruned = False
            ep = mem.get("episodic", [])
            if len(ep) > budget.min_episodic_kept:
                victim = ep.pop()
                report.append({"event_type": "memory_prune", "tier": "episodic",
                               "salience": victim.get("salience"),
                               "narrative": victim.get("narrative", "")[:80]})
                pruned = True
            elif len(mem.get("short_term", [])) > budget.min_short_term_kept:
                victim = mem["short_term"].pop(0)
                report.append({"event_type": "memory_prune", "tier": "short_term",
                               "tick": victim.get("tick"),
                               "observation": victim.get("observation", "")[:60]})
                pruned = True
            elif len(mem.get("semantic", [])) > 1:
                sem = mem["semantic"]
                sem.sort(key=lambda s: s.get("confidence", 0.5))
                victim = sem.pop(0)
                report.append({"event_type": "memory_prune", "tier": "semantic",
                               "confidence": victim.get("confidence"),
                               "fact": victim.get("fact", "")[:80]})
                pruned = True
            if not pruned:
                report.append({"event_type": "memory_prune", "tier": "unavoidable",
                               "note": "budget still exceeded after all prunable memory dropped"})
                break
            tokens = estimate_tokens(rebuild())

        return rebuild(), tokens, report

    # ------------------------------------------------------------------ format helpers
    @staticmethod
    def _pretty_dict(d: dict) -> str:
        parts = []
        for k, v in d.items():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                parts.append(f"{k}: {v:.2f}")
            elif isinstance(v, (list, dict)):
                parts.append(f"{k}: {len(v)} entries")
            else:
                parts.append(f"{k}: {v}")
        return ", ".join(parts)

    @staticmethod
    def _format_short_term(items: list[dict]) -> str:
        if not items:
            return "(no recent memories)"
        lines = []
        for s in items[-5:]:
            lines.append(f"- tick {s.get('tick', '?')}: {s.get('observation', '')[:60]} → "
                         f"acted: {s.get('action', '')[:30]} → outcome: {s.get('outcome', '')[:80]}")
        return "\n".join(lines)

    @staticmethod
    def _format_episodic(items: list[dict]) -> str:
        if not items:
            return "(no salient long-term memories)"
        return "\n".join(f"- [{e.get('tick', '?')}] {e.get('narrative', '')[:100]}"
                         f"(salience: {e.get('salience', 1.0):.1f})"
                         for e in items[:6])

    @staticmethod
    def _format_semantic(items: list[dict]) -> str:
        if not items:
            return "(no consolidated beliefs yet)"
        return "\n".join(f"- {s.get('fact', '')} (confidence: {s.get('confidence', 0.5):.1f})"
                         for s in items)
