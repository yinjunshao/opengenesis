"""OpenGenesis wrapper — TieredMemorySystem.

Three memory tiers per agent, persisted to per-agent JSON state files.
Anti-StateDriftConsolidator runs on reflection cycles, comparing LLM-generated
self-beliefs against ground-truth stored records.

Persistence path: output/agents/<agent_id>/memory.json
"""
from __future__ import annotations

import json
import os
import time
from typing import TYPE_CHECKING

from wrapper.schemas import EpisodicEntry, MemoryConfig, SemanticFact, ShortTermRecord

if TYPE_CHECKING:
    pass

MEMORY_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))), "output", "agents")


class TieredMemorySystem:
    """Three-tier persistent agent memory.

    Short-term buffer:  last ~N raw ticks (verbatim records).
    Episodic long-term: salient past events with salience scores; low-salience
                        entries decay over time (forgetting).
    Semantic:           consolidated high-level facts/beliefs about self/world,
                        periodically built from old episodic entries.

    All tuning knobs come from MemoryConfig (per-agent instance config) —
    see schemas.MemoryConfig for the defaults.
    """

    def __init__(self, agent_id: str, config: MemoryConfig | None = None):
        self.agent_id = agent_id
        self.cfg = config or MemoryConfig()
        self.short_term: list[ShortTermRecord] = []
        self.episodic: list[EpisodicEntry] = []
        self.semantic: list[SemanticFact] = []
        self._last_consolidation = 0
        self._dirty = True

    # ------------------------------------------------------------------ write paths
    def add_short_term(self, record: ShortTermRecord):
        self.short_term.append(record)
        if len(self.short_term) > self.cfg.max_short_term:
            self.short_term[:] = self.short_term[-self.cfg.max_short_term:]
        self._dirty = True

    def add_episodic(self, entry: EpisodicEntry):
        """Add a salient event to long-term memory.

        Deduplication: an entry with the same narrative (case-insensitive) is
        NOT duplicated — instead its salience is bumped (repeated experience
        strengthens the memory, the rehearsal effect) and its tick updated.
        This prevents identical memories flooding the retrieval context.
        """
        for existing in self.episodic:
            if existing.narrative.strip().lower() == entry.narrative.strip().lower():
                existing.salience = min(10.0, existing.salience + 1.0)
                existing.tick = entry.tick
                self._dirty = True
                return
        self.episodic.append(entry)
        if len(self.episodic) > self.cfg.max_episodic:
            self.episodic[:] = self.episodic[-self.cfg.max_episodic:]
        self._dirty = True

    def add_semantic(self, fact: SemanticFact):
        # deduplicate similar facts (simple: overwrite if same fact string)
        for i, sf in enumerate(self.semantic):
            if sf.fact == fact.fact:
                self.semantic[i] = fact
                return
        self.semantic.append(fact)

    # ------------------------------------------------------------------ tick
    def tick(self, current_tick: int):
        """Apply decay, purge, and trigger consolidation if interval elapsed."""
        # episodic decay
        new_ep = []
        for e in self.episodic:
            e.salience = max(0.0, e.salience - self.cfg.episodic_decay_rate)
            if e.salience >= self.cfg.episodic_purge_threshold:
                new_ep.append(e)
        self.episodic = new_ep

        # consolidation trigger
        if current_tick - self._last_consolidation >= self.cfg.consolidation_interval:
            self._consolidate(current_tick)
            self._last_consolidation = current_tick

        self._dirty = True

    def _consolidate(self, current_tick: int):
        """Convert oldest low-salience episodic entries into semantic facts.

        Simple heuristic: if multiple episodic entries share a tag or event_type,
        compress into a semantic fact like 'I have experienced several storms here'.
        """
        if not self.episodic:
            return
        old = [e for e in self.episodic if e.salience < 1.0 and not e.tags]
        if len(old) < 3:
            return
        by_type: dict[str, int] = {}
        for e in old:
            by_type[e.event_type] = by_type.get(e.event_type, 0) + 1
        for ev_type, count in by_type.items():
            if count >= 3:
                fact = f"I have experienced {ev_type} several times ({count} occurrences)."
                self.add_semantic(SemanticFact(
                    fact=fact, confidence=min(0.8, 0.3 + count * 0.1),
                    source_tick=current_tick, consolidation_tick=current_tick))
        # remove consolidated entries
        consumed_tags = {t for t, c in by_type.items() if c >= 3}
        self.episodic = [e for e in self.episodic if e.event_type not in consumed_tags or e.salience >= 1.0]

    # ------------------------------------------------------------------ retrieval
    def retrieve_for_prompt(self, query_tags: list[str] | None = None, max_items: int = 8) -> dict:
        """Return memory subsets for prompt injection."""
        return {
            "short_term": [s.model_dump() for s in self.short_term[-8:]],
            "episodic": [e.model_dump() for e in sorted(
                self.episodic, key=lambda x: x.salience, reverse=True)[:max_items]],
            "semantic": [s.model_dump() for s in self.semantic[-6:]],
        }

    def retrieve_semantic_facts(self) -> list[SemanticFact]:
        return list(self.semantic)

    # ------------------------------------------------------------------ persistence
    @property
    def state_path(self):
        return os.path.join(MEMORY_DIR, self.agent_id, "memory.json")

    def save(self):
        os.makedirs(os.path.dirname(self.state_path), exist_ok=True)
        with open(self.state_path, "w", encoding="utf-8") as fh:
            json.dump({
                "short_term": [s.model_dump() for s in self.short_term],
                "episodic": [e.model_dump() for e in self.episodic],
                "semantic": [f.model_dump() for f in self.semantic],
                "last_consolidation": self._last_consolidation,
            }, fh, indent=2, default=str)
        self._dirty = False

    def load(self):
        if not os.path.exists(self.state_path):
            return
        with open(self.state_path, encoding="utf-8") as fh:
            data = json.load(fh)
        self.short_term = [ShortTermRecord(**s) for s in data.get("short_term", [])]
        self.episodic = [EpisodicEntry(**e) for e in data.get("episodic", [])]
        self.semantic = [SemanticFact(**s) for s in data.get("semantic", [])]
        self._last_consolidation = data.get("last_consolidation", 0)


class AntiStateDriftConsolidator:
    """Triggered on reflection cycles.

    Compares LLM-generated self-beliefs against ground-truth stored memory
    records. Detects contradictions; injects corrective hints into future
    prompt context. Does NOT erase genuine emergent belief change caused
    by new world-events — only flags when the LLM 'hallucinates' an
    impossible factual claim about the agent's own history.

    All detected drift events are logged to the research audit log.
    A callback `on_drift_detected(drift_event: dict)` is called so the
    lifecycle module can write structured audit logs.
    """

    MAX_DRIFT_LOG = 100

    def __init__(self, agent_id: str, memory: TieredMemorySystem,
                 on_drift_detected=None):
        self.agent_id = agent_id
        self.memory = memory
        self._drift_log: list[dict] = []
        self._on_drift = on_drift_detected

    def check_and_correct(self, llm_reflection: str, current_tick: int) -> dict:
        """Compare reflection statements against ground truth.

        Returns {"hints": [...], "drift_count": N} — hints are
        factual corrections to inject into the next prompt.
        """
        hints = []
        drift = []
        # check against semantic facts
        for sf in self.memory.semantic:
            if sf.confidence < 0.4:
                continue
            for keyword in sf.fact.lower().split():
                if keyword in llm_reflection.lower() and len(keyword) >= 3:
                    # if the fact is refuted and the reflection believes it → drift
                    if sf.refuted and keyword in llm_reflection.lower():
                        drift.append({
                            "tick": current_tick,
                            "type": "refuted_fact_still_believed",
                            "fact": sf.fact,
                        })
        # simple contradiction check: the LLM claimed a value that contradicts
        # short-term records (e.g. "I found food" when no gather action succeeded)
        for rec in self.memory.short_term[-5:]:
            if "succeeded" in llm_reflection.lower() and "failed" in rec.outcome.lower():
                hints.append(f"Correction: your last {rec.action} actually had outcome "
                             f"'{rec.outcome}', not a success.")
        if drift:
            self._drift_log.extend(drift)
            if len(self._drift_log) > self.MAX_DRIFT_LOG:
                self._drift_log[:] = self._drift_log[-self.MAX_DRIFT_LOG:]
            if self._on_drift:
                for d in drift:
                    self._on_drift(d)
        return {"hints": hints[:3], "drift_count": len(drift)}
