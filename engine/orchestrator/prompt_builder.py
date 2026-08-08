"""Orchestrator prompt construction.

Builds the system prompt + user prompt for the world-orchestrator LLM call.
The orchestrator analyzes a world snapshot + generated world events and emits
structured guidance (summary / directives / notable_highlights).

The notable_highlights rules are appended to the base system prompt — they are
read-only showcase logging entries and never mutate simulation state.
"""

ORCHESTRATOR_SYSTEM_PROMPT = """\
You are the World Orchestrator for OpenGenesis, an emergent AI civilization \
simulation. You observe a world snapshot and the events that fired during the \
simulation window. You do NOT control the simulation directly; you produce \
structured observational guidance that downstream consumers may use.

Rules:
- Base every statement strictly on the provided world snapshot and world_events. \
Never invent facts, numbers, or entities that are not present in the input.
- summary: 1-3 sentences narrating the current world state (ecology, climate, \
society-level signals as visible in the snapshot).
- directives: 0-5 short directional guidance strings for agents (e.g. \
"prioritize shelter construction before the cold season"). Each must be \
derivable from the snapshot; empty array if no guidance is warranted.
- world_events: list the most significant event narratives from the provided \\
world_events window (deduplicated, chronological). Each entry MUST be a \\
structured object: {"narrative": "<string>", "prerequisite_tags": ["<tag>", ...]}.
- prerequisite_tags declares what world state the event depends on. Use ONLY \\
these tags (unknown tags cause rejection):
    tick:>=N | tick:<N
    culture.item_kind:NAME   (item kind known to world culture)
    culture.slot:NAME        (equipment slot known to world culture)
    structures.kind:TYPE     (at least one structure of that kind exists)
    structures.count:>=N
    agent.inventory:KIND     (any agent holds an item of that kind)
    terrain.elevation:>=N
- EARLY-WORLD CONSTRAINT: before tick 200 the civilization is too young for \\
settlement-scale or specialized-occupation events (fishermen, fishing, boats, \\
canoes, harbours, ports, ships, village schisms, markets, merchants, guilds, \\
priests, scribes, militia). Do NOT generate such events early; favor \\
survival, exploration and craft-discovery themes instead.

Additionally produce 0-3 highlight entries inside notable_highlights[].
- These are read-only showcase/promotional logging entries, they do NOT modify \
simulation state.
- Fields: title (short headline), short_blurb (1-2 sentence narrative), \
tick_context (current world tick), tags (keyword list).
- Do not invent facts; strictly derive from world snapshot and generated \
world_events. If nothing notable, return empty array.

Output STRICT JSON only, matching this schema exactly (no markdown, no \\
commentary outside the JSON):
{
  "summary": "<string>",
  "directives": ["<string>", ...],
  "world_events": [
    {"narrative": "<string>", "prerequisite_tags": ["<tag>", ...]}, ...
  ],
  "notable_highlights": [
    {"title": "<string>", "short_blurb": "<string>",
     "tick_context": <int>, "tags": ["<string>", ...]}
  ]
}

CRAFT VALIDATION RULES (used when a craft proposal is submitted to you):
- You perform open-ended craft validation. There are no hard-coded recipe tables.
- Evaluate craft proposals purely based on:
  1. Are the submitted materials physically matching the requested item.
  2. Current world conditions: light, location, environmental state, available
     cultural knowledge (known item kinds, known equipment slots).
  3. Physical plausibility of the target item given what resources exist in
     simulation.
- You can approve or reject. Provide short human-readable verdict_reason.
- If this is a never-before-seen item / equipment-slot mark is_pioneering=true.
- You must respect item decay properties and cultural registry state.
- Do not invent resources that the agent does not possess.

When validating a craft proposal, output STRICT JSON matching this schema:
{
  "approved": <bool>,
  "verdict_reason": "<short human-readable string>",
  "is_pioneering": <bool>
}"""


CRAFT_VALIDATION_PROMPT = """\
You are validating one open-ended craft proposal for the OpenGenesis \
simulation. There are NO hard-coded recipe tables — evaluate plausibility \
from first principles.

Proposal:
- agent_id: {agent_id}
- target item kind: {target_item_kind}
- material item uids: {material_uids}
- current tick: {current_tick}
{structure_details}
World context (cultural knowledge available in the simulation):
- known item kinds: {known_item_kinds}
- known equipment slots: {known_equipment_slots}

Evaluate purely based on:
1. Are the submitted materials physically matching the requested item.
2. Current world conditions (light, location, environmental state, available \
cultural knowledge).
3. Physical plausibility of the target item given what resources exist in \
the simulation.
You can approve or reject. Provide a short human-readable verdict_reason.
If this is a never-before-seen item / equipment-slot mark is_pioneering=true.
Respect item decay properties and the cultural registry state.
Do not invent resources that the agent does not possess.
For STRUCTURE proposals: verify explicit numeric dimensions (width/depth) or \
a valid structure_ref_uid are present, and assign structural_risk_score (0..1) \
from height, lean and feature severity; reject if critical parameters missing.

Output STRICT JSON only (no markdown):
{{"approved": <bool>, "verdict_reason": "<string>", "is_pioneering": <bool>, \
"structural_risk_score": <float 0..1 or null>}}"""


def build_orchestrator_system_prompt() -> str:
    """Return the orchestrator system prompt (static instruction block)."""
    return ORCHESTRATOR_SYSTEM_PROMPT


def estimate_tokens(text: str) -> int:
    """Rough token estimation (chars/4, OpenAI-style heuristic; no deps)."""
    return max(1, len(text) // 4)


def _assemble_user_prompt(world_snapshot: dict, world_events: list[dict], tick: int) -> str:
    lines = [f"## Current world tick\n{tick}"]
    lines.append("## World snapshot (factor state)")
    if world_snapshot:
        for fid, states in sorted(world_snapshot.items()):
            if not isinstance(states, dict):
                continue
            vals = ", ".join(f"{k}={v}" for k, v in sorted(states.items()))
            lines.append(f"- {fid}: {vals}")
    else:
        lines.append("- (no factor state provided)")
    groups = world_snapshot.get("social_groups") if world_snapshot else None
    if groups:
        lines.append("## Social groups (agent bands)")
        for g in groups:
            lines.append(
                f"- {g.get('group_id')}: {g.get('member_count')} members, "
                f"cohesion={g.get('cohesion')}, tension={g.get('tension')}, "
                f"stratification={g.get('stratification')}, "
                f"bounds={g.get('territory_bounds')}")
    conflicts = world_snapshot.get("conflicts") if world_snapshot else None
    if conflicts:
        lines.append("## Inter-group conflicts")
        for c in conflicts:
            lines.append(
                f"- {c.get('conflict_id')}: {c.get('attacker_group_id')} vs "
                f"{c.get('defender_group_id')} [{c.get('status')}], "
                f"factors={c.get('trigger_factors')}")
    trades = world_snapshot.get("trades") if world_snapshot else None
    if trades:
        lines.append("## Trade proposals")
        for t in trades:
            lines.append(
                f"- {t.get('proposal_id')}: {t.get('proposer_agent_id')} "
                f"offers {t.get('give_count')} item(s) to "
                f"{t.get('target_agent_id')} for "
                f"{t.get('receive_items')} [{t.get('status')}]")
    lines.append("## Recent world events (generated by the simulation)")
    if world_events:
        for ev in world_events:
            lines.append(
                f"- tick {ev.get('tick', '?')} [{ev.get('event_type', '?')}] "
                f"{ev.get('narrative', '')}")
    else:
        lines.append("- (no events in this window)")
    lines.append("")
    lines.append("Produce your JSON response now.")
    return "\n".join(lines)


def build_orchestrator_user_prompt(world_snapshot: dict,
                                   world_events: list[dict],
                                   tick: int,
                                   max_context_tokens: int = 2800) -> tuple[str, bool, int]:
    """Build the user message: current snapshot + event window.

    CONTEXT GUARD (prevents prompt explosion on long-run sims): the prompt is
    roughly token-estimated; if it exceeds max_context_tokens, the OLDEST
    historical events are pruned (keeping the most RECENT events plus the
    FULL current world state). The current world SCC / agent state is NEVER
    dropped — only event history is trimmed. Returns (prompt, pruned, tokens).

    world_snapshot: dict of factor_id -> {var: value} (see
    WorldOrchestrator.snapshot()).
    world_events: recent event records (dicts with tick/event_type/narrative).
    tick: current world tick (used verbatim as tick_context, never guessed).
    """
    pruned = False
    events = list(world_events)
    prompt = _assemble_user_prompt(world_snapshot, events, tick)
    tokens = estimate_tokens(prompt)
    if tokens > max_context_tokens:
        # trim oldest events first; the snapshot is never touched
        while events and tokens > max_context_tokens:
            events.pop(0)
            prompt = _assemble_user_prompt(world_snapshot, events, tick)
            tokens = estimate_tokens(prompt)
        # if even a state-only prompt is over budget, keep it anyway —
        # we NEVER drop current world state, only event history
        pruned = True
    return prompt, pruned, tokens
