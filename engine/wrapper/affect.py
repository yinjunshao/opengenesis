"""OpenGenesis wrapper — PersistentAffectSystem.

Continuous Pleasure / Arousal / Dominance (PAD) mood vector updated per tick
from simulation events. Natural decay toward the agent's seed-baseline
temperamental set-point. Injected as factual context into LLM prompts.
LLM verbal emotional output is stored separately for research (may diverge
from internal PAD state — common in weak models).
"""
from __future__ import annotations

from wrapper.schemas import PADVector, SeedTraits


class PersistentAffectSystem:
    """Per-agent PAD mood engine.

    Event → delta logic (positive = pleasure/dominance up, negative = down):
      - hunger relief   → pleasure +, arousal -
      - injury          → pleasure -, arousal +
      - social positive  → pleasure +, dominance +
      - social negative  → pleasure -, dominance -
      - threat encounter → arousal +, dominance -
      - cold/hot extreme → pleasure -, arousal +
      - fatigue / rest   → arousal -, pleasure +
      - discovery/novelty → arousal +, pleasure varies

    Decay toward set-point:  set-point is derived from seed temperament.
      - high sociability → pleasure set-point biased upward
      - high neuroticism → pleasure set-point biased downward
      - high risk_aversion → arousal set-point biased upward
      - high aggression  → dominance set-point biased upward
    """

    DECAY_RATE = 0.002   # per tick toward set-point (slow)
    EVENT_SCALE_PLEASURE = 0.05
    EVENT_SCALE_AROUSAL = 0.06
    EVENT_SCALE_DOMINANCE = 0.04

    def __init__(self, traits: SeedTraits):
        self.traits = traits
        self.vector = PADVector()
        self._set_point = self._compute_set_point()

    def _compute_set_point(self) -> PADVector:
        t = self.traits.temperament
        return PADVector(
            pleasure=round(0.15 * (t.sociability - 1.0) - 0.10 * (t.neuroticism - 1.0), 3),
            arousal=round(0.10 * (t.risk_aversion - 1.0) + 0.05 * (t.neuroticism - 1.0), 3),
            dominance=round(0.15 * (t.aggression_baseline - 1.0) + 0.05 * (t.sociability - 1.0), 3),
        )

    # ------------------------------------------------------------------ tick
    def tick(self, events: list[str] | None = None):
        """Decay toward set-point + apply event deltas. Call once per agent tick."""
        sp = self._set_point
        v = self.vector
        # decay
        v.pleasure += self.DECAY_RATE * (sp.pleasure - v.pleasure)
        v.arousal += self.DECAY_RATE * (sp.arousal - v.arousal)
        v.dominance += self.DECAY_RATE * (sp.dominance - v.dominance)
        # events
        if events:
            for ev in events:
                self._apply_event(ev)
        # clamp
        v.pleasure = max(-1.0, min(1.0, v.pleasure))
        v.arousal = max(-1.0, min(1.0, v.arousal))
        v.dominance = max(-1.0, min(1.0, v.dominance))

    def _apply_event(self, event_name: str):
        v = self.vector
        s_pl, s_ar, s_do = self.EVENT_SCALE_PLEASURE, self.EVENT_SCALE_AROUSAL, self.EVENT_SCALE_DOMINANCE
        # use the seed traits to modulate the magnitude of emotional response
        nt = self.traits.temperament.neuroticism  # amplifier on negative events
        # ─── pleasure-positive events ───
        if event_name in ("hunger_relief", "feast"):
            v.pleasure += s_pl * 1.2
            v.arousal -= s_ar * 0.5
        elif event_name in ("social_positive", "helped", "cooperation"):
            v.pleasure += s_pl * 1.0
            v.dominance += s_do * 0.5
            v.arousal -= s_ar * 0.3
        elif event_name in ("rested_well", "safe_shelter"):
            v.pleasure += s_pl * 0.8
            v.arousal -= s_ar * 0.8
        elif event_name in ("discovery", "novelty"):
            v.arousal += s_ar * 1.0
            v.pleasure += s_pl * 0.6 * (2.0 - nt)  # neurotic dampens joy from novelty
        # ─── pleasure-negative events ───
        elif event_name in ("injury", "pain"):
            v.pleasure -= s_pl * 1.5 * nt
            v.arousal += s_ar * 1.0 * nt
        elif event_name in ("social_negative", "insult", "betrayal"):
            v.pleasure -= s_pl * 1.2 * nt
            v.dominance -= s_do * 1.0 * nt
            v.arousal += s_ar * 0.6
        elif event_name in ("threat", "predator", "fire_nearby"):
            v.arousal += s_ar * 1.5 * nt
            v.dominance -= s_do * 0.7
        elif event_name in ("cold_extreme", "heat_extreme", "storm"):
            v.pleasure -= s_pl * 0.8 * nt
            v.arousal += s_ar * 0.5
        elif event_name in ("hunger_pain", "dehydration"):
            v.pleasure -= s_pl * 1.0 * nt
            v.arousal += s_ar * 0.4
        elif event_name in ("loss", "grief", "death_witness"):
            v.pleasure -= s_pl * 2.0 * nt
            v.dominance -= s_do * 0.8
        elif event_name in ("fear_event"):
            v.arousal += s_ar * 1.5 * nt
            v.dominance -= s_do * 1.0 * nt
        # ─── arousal events ───
        elif event_name in ("fatigue_heavy", "exhaustion"):
            v.arousal -= s_ar * 1.2
            v.pleasure -= s_pl * 0.3
        elif event_name in ("boredom", "monotony"):
            v.arousal -= s_ar * 0.5
            v.pleasure -= s_pl * 0.2

    def to_context(self):
        return self.vector.to_context()

    def to_dict(self):
        return self.vector.model_dump()
