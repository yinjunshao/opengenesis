"""Top-level wrapper configuration (process-wide, module singleton).

Usage:
    from wrapper.config import config
    config.dump_llm_transcripts = True   # opt-in: heavy output volume

The flag is OFF by default. When enabled, the agent lifecycle and the world
orchestrator attach full LLM conversation transcripts to their audit records
(chat history, raw completions) — very large output files.
"""
from dataclasses import dataclass, field


@dataclass
class WrapperConfig:
    """Process-wide runtime configuration for the brain/wrapper layer."""

    # When True: enable full LLM conversation logging (agent chat histories +
    # raw completions in audit records, orchestrator prompt+completion in
    # world audit). OFF by default — transcript output volume is heavy.
    dump_llm_transcripts: bool = False

    # Orchestrator snapshot context guard: rough token cap for the built
    # orchestrator user prompt. When exceeded, OLDEST historical events are
    # pruned (recent events + FULL current world state are always kept).
    # Simulation never aborts on over-size context — it degrades gracefully.
    orc_max_context_tokens: int = 2800

    # Agent chat-history soft token cap: when the retained chat session
    # exceeds this estimate, oldest non-system (user, assistant) pairs are
    # dropped (hard turn limit still applies via ChatSessionConfig.max_turns /
    # agent_max_chat_turns). 0 disables the token cap.
    agent_max_chat_tokens: int = 2200

    # Agent chat-history hard turn cap override. 0 = use the per-agent
    # ChatSessionConfig.max_turns (default 20).
    agent_max_chat_turns: int = 0

    # Bounded per-tick LLM retries for truncated responses (per agent).
    max_brain_retries: int = 2

    # When True: run the WorldOrchestrator every tick (adds an extra LLM call
    # per tick — watch billing).
    use_llm_orchestrator: bool = False

    # ── spatial / culture / crafting subsystem knobs ──
    # Base vision radius (meters) for the perception pipeline; modulated per
    # tick by climate.lux, physio.fatigue and psych alertness.
    agent_base_vision_radius: float = 25.0

    # When True: organic items decay each simulation tick (decay_progress +=
    # organic_decay_rate; destroyed at >= 1.0). Durable items (rate=0) never rot.
    item_decay_tick_enable: bool = True

    # ── dual-sided homeostatic vital-stat system ──
    # ON by default; drift_scale tunes global drift speed. All per-stat tuning
    # lives in wrapper.vitals.VitalConfig (no magic values in the code path).
    vital_enabled: bool = True
    vital_drift_scale: float = 1.0

    # reserved for future top-level flags (kept for schema stability)
    _reserved: dict = field(default_factory=dict, repr=False)


# module-level singleton — imported as `from wrapper.config import config`
config = WrapperConfig()
