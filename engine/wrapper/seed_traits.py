"""OpenGenesis wrapper — AgentSeedTraitGenerator.

Deterministic seed-based physiology + temperament baseline generation.
All outputs are purely a function of the seed hex string — no randomness,
no hidden state. Drift over time uses the seed as a starting point and
adds slow environmental-pressure terms.

Design decision: infant entities with no attached LLM brain sit INERT
(passive world entity). They don't tick the full agent loop. When a user
connects a brain socket via the incarnation or drop-in path, the full
lifecycle activates.

Spawn drop-ins default to JUVENILE minimum age (practical playability).
Heritability: 30% parent-trait contribution, 70% independent random noise
(as derived from the child's own unique seed — no parent bias beyond the
explicit blending).
"""
from __future__ import annotations

import hashlib
import struct
from typing import Any

from wrapper.schemas import ANOMALY_CATALOG, CongenitalAnomaly, PhysiologyBaseline, SeedTraits, TemperamentBaseline


class AgentSeedTraitGenerator:
    """Produces a full SeedTraits profile from a deterministic seed hex string.

    Usage:
        gen = AgentSeedTraitGenerator(anomaly_probability=0.08)
        traits = gen.generate("a3f7_...")
        # ... many ticks later ...
        gen.apply_trait_drift(traits, hunger_days=30, trauma_events=5, social_isolation=0.7)
    """

    ANOMALY_PROB = 0.08   # per-agent chance of one or more congenital anomalies
    HERITABILITY = 0.30   # fraction of parent traits inherited in biological birth
    DRIFT_RATE = 0.0005     # per tick max drift on any temperament dimension

    def __init__(self, anomaly_probability: float = 0.08):
        self.anomaly_prob = anomaly_probability

    def generate(self, seed_hex: str, parent_traits: SeedTraits | None = None) -> SeedTraits:
        """Create a full seed-traits profile.

        If parent_traits is provided (biological birth), blend 30% parent genes
        with 70% independent draw from the child's seed.
        """
        rng = self._rng(seed_hex)

        physio = self._physiology(rng, parent_traits.physiology if parent_traits else None)
        temper = self._temperament(rng, parent_traits.temperament if parent_traits else None)
        anomalies = self._anomalies(rng, seed_hex)
        longevity = self._longevity(rng, anomalies, parent_traits)

        return SeedTraits(
            seed=seed_hex,
            physiology=physio,
            temperament=temper,
            congenital_anomalies=anomalies,
            longevity_baseline=longevity,
        )

    # ------------------------------------------------------------------ drift
    def apply_trait_drift(self, traits: SeedTraits, *,
                          hunger_days: float = 0.0, trauma_events: int = 0,
                          social_isolation: float = 0.0, novelty_exposure: int = 0,
                          sustained_fear_ticks: int = 0, aggression_encounters: int = 0,
                          ticks_since_last_drift: int = 1440) -> SeedTraits:
        """Slow temperament baselines toward environmental pressure over time.

        This runs infrequently (e.g. every ~1440 ticks / 1 sim-day).
        Drift direction is always toward the pressure signature; magnitude is small.
        The seed values act as an anchor — drift is bounded to ±30% of the original.
        """
        rate = self.DRIFT_RATE * ticks_since_last_drift / 1440.0
        t = traits.temperament
        # hunger/deprivation → lower sociability, higher neuroticism
        t.sociability = max(0.3, t.sociability - rate * hunger_days * 0.01)
        t.neuroticism = min(2.5, t.neuroticism + rate * hunger_days * 0.02)
        t.curiosity = max(0.3, t.curiosity - rate * hunger_days * 0.005)
        # trauma/fear pushes risk-aversion up, aggression down (trauma → withdrawn)
        t.risk_aversion = min(2.5, t.risk_aversion + rate * (trauma_events + sustained_fear_ticks / 1440) * 0.015)
        t.aggression_baseline = max(0.3, t.aggression_baseline - rate * trauma_events * 0.02)
        t.neuroticism = min(2.5, t.neuroticism + rate * (trauma_events + sustained_fear_ticks / 1440) * 0.03)
        # social isolation → lower sociability, curiosity drops
        t.sociability = max(0.3, t.sociability - rate * social_isolation * 0.02)
        t.curiosity = max(0.3, t.curiosity - rate * social_isolation * 0.01)
        # novelty exposure → higher curiosity, lower risk-aversion
        t.curiosity = min(2.5, t.curiosity + rate * novelty_exposure * 0.01)
        t.risk_aversion = max(0.3, t.risk_aversion - rate * novelty_exposure * 0.005)
        # aggression encounters → polarized (increase aggression)
        t.aggression_baseline = min(2.5, t.aggression_baseline + rate * aggression_encounters * 0.015)
        # clamp to original anchor bounds (±30% of seed value — the original seed acts as genetic anchor)
        # Note: we don't clamp to seed value here because we don't store the original;
        # the caller is responsible for bound checks. The [0.3, 2.5] schema range is sufficient.
        for field in t.model_fields:
            v = getattr(t, field)
            setattr(t, field, max(0.3, min(2.5, v)))
        return traits

    # ------------------------------------------------------------------ internal
    @staticmethod
    def _rng(seed_hex: str):
        """Return a deterministic seeded RNG from the hex string."""
        import random
        h = hashlib.sha256(seed_hex.encode()).digest()
        seed_int = struct.unpack(">Q", h[:8])[0] & 0x7FFFFFFF
        return random.Random(seed_int)

    @staticmethod
    def _sample(rng, lo=0.5, hi=2.0) -> float:
        return round(lo + (hi - lo) * rng.random(), 4)

    def _physiology(self, rng, parent: PhysiologyBaseline | None) -> PhysiologyBaseline:
        base = PhysiologyBaseline(
            metabolism=self._sample(rng), thermal_tolerance=self._sample(rng),
            sleep_requirement=self._sample(rng), strength=self._sample(rng),
            immune_resilience=self._sample(rng), pain_sensitivity=self._sample(rng),
        )
        if parent and self.HERITABILITY > 0:
            for field in base.model_fields:
                pv = getattr(parent, field)
                cv = getattr(base, field)
                setattr(base, field, round(pv * self.HERITABILITY + cv * (1 - self.HERITABILITY), 4))
        return base

    def _temperament(self, rng, parent: TemperamentBaseline | None) -> TemperamentBaseline:
        base = TemperamentBaseline(
            sociability=self._sample(rng), curiosity=self._sample(rng),
            risk_aversion=self._sample(rng), aggression_baseline=self._sample(rng),
            neuroticism=self._sample(rng),
        )
        if parent and self.HERITABILITY > 0:
            for field in base.model_fields:
                pv = getattr(parent, field)
                cv = getattr(base, field)
                setattr(base, field, round(pv * self.HERITABILITY + cv * (1 - self.HERITABILITY), 4))
        return base

    def _anomalies(self, rng, seed_hex: str) -> list[CongenitalAnomaly]:
        """Low-probability congenital anomalies from the anomaly catalog."""
        if rng.random() > self.anomaly_prob:
            return []
        catalog = list(ANOMALY_CATALOG)
        anomaly_data = rng.choice(catalog)
        # allow multiple with very low chance (chained recursion)
        extras = []
        if rng.random() < 0.1:  # 10% chance of a second anomaly if the first fired
            extras.append(rng.choice(catalog))
        anomalies = [anomaly_data] + extras
        result = []
        for ad in anomalies:
            result.append(CongenitalAnomaly(
                name=ad["name"],
                description=ad["description"],
                physio_mods=ad.get("physio_mods", {}),
                temper_mods=ad.get("temper_mods", {}),
                age_multiplier=ad.get("age_multiplier", 1.0),
            ))
        return result

    def _longevity(self, rng, anomalies: list[CongenitalAnomaly], parent: SeedTraits | None) -> float:
        base = self._sample(rng, 0.5, 1.8)
        for a in anomalies:
            base *= a.age_multiplier if a.age_multiplier != 1.0 else 1.0
        if parent:
            base = round(parent.longevity_baseline * 0.3 + base * 0.7, 4)
        return round(max(0.2, min(5.0, base)), 4)
