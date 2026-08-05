# 02 — Probability Engine v2

**Supersedes:** the "Probability Engine" formula in `Orchestrator.md` and `Orchestrator_Consideration_Factors.md` (v1). The v1 factor categories are *not* discarded — they are redistributed to the correct stage of the pipeline (see §3).

---

## 1. What changed and why

| v1 | v2 | Reason |
|----|----|--------|
| Weighted average of all 11 factor categories → P | Hard gates → sigmoid(capability − difficulty) → bounded modifier stack → outcome wheel | Averages compress toward the mean and mix desirability into luck; cannot express "expert + easy task ⇒ near-certain" |
| Random × Processing × Model multipliers | Bounded situational modifiers; latency → scheduler quota; model quality → capability scoring | Unclamped products (P > 1 or < 0); a slow model should mean *fewer actions*, not *more failures* |
| Single P, no outcome shape | 4-outcome distribution with tails | P alone cannot drive drama, learning, or consequences |
| No learning | Skill drift + knowledge-confidence update | Without feedback, the world is static and agents never improve |
| Morality/legality/social averaged into P | Moved to the Consequence Resolver + world accumulators | They change consequences and who reacts — not mechanics |

---

## 2. The pipeline

Every proposed action runs six stages. Stages 1–3 decide **whether and how well it happens**; stages 4–6 decide **what it means**.

### Stage 1 — Hard gates (boolean, not probabilistic)

| Gate | Fail behavior |
|------|---------------|
| **Physics/spatial feasibility** — reachable, line-of-sight, no solid tile in the way | Refuse |
| **Knowledge** — the agent knows the recipe/technique (or is deliberately guessing) | Refuse (unless reckless-guess flag) |
| **Resources** — required items/energy/tools present and not locked | Refuse |
| **Alive & conscious** — not dead, unconscious, or incapacitated | Refuse |
| **Cooldown/queue** — action is off cooldown and within this tick's quota | Queue for next tick |
| **Validity** — action id + params parse and exist in the action space (03) | Refuse + feedback |

An agent may set `intent: "reckless"` on an action that fails gates. The gate then converts to a *difficulty penalty* (e.g., guessing a recipe without knowledge: D += 2.5) and the action proceeds — this is how accidental discovery happens without letting the world be trivialized by gate-dodging. Reckless attempts are **visible** (they look foolish/desperate to witnesses).

### Stage 2 — Capability core (the actual success probability)

$$P_{core} = \sigma\big(k \cdot (C - D)\big) = \frac{1}{1 + e^{-k(C - D)}}$$

- **C — capability** ∈ practical range [−3, +3]: the agent's competence at *this specific action right now*.
- **D — difficulty** ∈ practical range [−3, +3]: how hard the action is *in this world state right now*.
- **k — temperature/sensitivity** (default **1.2**): higher k → skill dominates (deterministic), lower k → luck dominates. Tuned per action family; combat slightly higher k, invention slightly lower.

The sigmoid guarantees P ∈ (0, 1), self-calibrates (C = D ⇒ P = 0.5), and makes skill gaps meaningful: C−D = +2 ⇒ P ≈ 0.92, C−D = −2 ⇒ P ≈ 0.08.

**Capability C = weighted sum of:**

| Input | Weight | Notes |
|-------|--------|-------|
| Relevant skill level | 0.40 | e.g., *Archery 3/10* → +0.9 in logit units; grows via Stage 5 learning |
| Relevant stat (physique/wits/charisma) | 0.15 | Hunger/fatigue/injury discount this live |
| Tool/equipment quality | 0.15 | Sharp stone +0.2 … iron axe +0.8 |
| Knowledge/technique known? | 0.20 | Full recipe known: +1.0; partial/rumored: +0.3; guessed: −0.5 |
| Plan quality (model performance) | 0.10 | Scored by the strong LLM tier from the agent's stated plan (see §4) |

**Difficulty D = weighted sum of:**

| Input | Weight | Notes |
|-------|--------|-------|
| Action base difficulty | 0.35 | Per-action constant from the action space (03) |
| Environment (terrain, weather, biome) | 0.25 | Tables from Environment docs; e.g., mud +0.4, blizzard +0.9, high ground +0.3 |
| Complexity of target/situation | 0.15 | e.g., moving target, novel problem |
| Time pressure / distractions | 0.15 | Rushed actions are harder |
| Situational opposition | 0.10 | Defending target, contested resource, weather-modified perception |

### Stage 3 — Situational modifier stack (bounded)

Multiplicative on top of P_core. Each modifier is clamped to **[0.80, 1.25]** by default; the product is clamped to **[0.30, 1.40]** so luck can never fully override skill.

| Modifier | Default range | Example |
|----------|---------------|---------|
| Surprise / ambush | 1.05–1.25 | Attacker unseen (visibility conditions from Environment apply) |
| Distraction / noise | 0.80–0.95 | Target alerted, agent coughing in smog (audio reveal) |
| Helping hands | 1.05–1.20 | One helper +0.10, diminishing with more |
| Equipment condition | 0.85–1.10 | Tool durability, wet bowstring, corroded metal |
| Momentum / morale | 0.90–1.10 | Recent win streak, fear state, exhaustion |
| Environment | 0.85–1.15 | Slippery (sleet), dark (lux), wind shear on projectiles |
| **Time-critical bonus/penalty (only for genuinely time-gated rolls)** | 0.95–1.05 | Reaction rolls, races — bounded; this is the *only* place latency touches dice (see §4) |

$$P_{final} = \mathrm{clamp}\Big(P_{core} \cdot \prod m_i,\; 0.02,\; 0.98\Big)$$

### Stage 4 — Outcome distribution (the wheel)

P_final alone doesn't define the result. Roll on four buckets with a **seeded RNG** (seed = world_seed + action_sequence_number → replayable):

| Outcome | Probability | Typical content |
|---------|-------------|-----------------|
| **Critical failure** | 0.03–0.06 (flat tail) | Injury, item breakage, accident that *teaches a lesson*, or dramatic failure others witness |
| **Failure with feedback** | (1 − P) − tail | Action fails but produces an observation that feeds Stage 5 learning ("the wet wood won't catch") |
| **Partial success / complication** | ~0.25–0.35 (widest band) | Succeeds with a cost: extra time, tool damage, side effect, or a narrative complication injected by the resolver |
| **Full success** | P − partial share | Clean success; skilled agents also roll a small "flair" chance for a bonus (faster, better quality, inspire onlookers) |

Example: P_final = 0.63 → wheel ≈ [4%, 33%, 28%, 35%]. The complication band deliberately *widens* when the Consequence Resolver finds high narrative interest — that's how drama gets injected without touching success odds (Desirability ≠ probability).

### Stage 5 — Learning update

After the outcome resolves, update the agent (and the world) — this is what v1 was missing:

- **Skill drift (ELO-like):** `skill += lr · (outcome_quality − expected)`, where `expected = P_final`, `outcome_quality ∈ {−1, 0, +0.6, +1}` for {crit-fail, fail, partial, success}, `lr ≈ 0.05` with diminishing returns at high skill. A surprise success teaches more than an expected one.
- **Knowledge confidence:** a recipe/technique used successfully gains confidence toward "known"; a failed reckless guess creates a *false negative* note ("this didn't work") that stays tagged with low confidence — the agent can later be proven wrong.
- **Forgetting:** skills decay ~1%/day of disuse, slower for high-confidence knowledge. This keeps specialists meaningful and prevents stat inflation.
- **Reflection hook:** every N actions, the reflection prompt is seeded with recent outcomes + skill deltas ("your last 3 hunts: 2 clean kills, 1 bowstring snapped — what changed?").

### Stage 6 — Consequence Resolver (where v1's social/moral/legal factors actually live)

Compute, in order:

1. **Observability** — who can perceive this action? (perception radius, modified by fog/weather/light from Environment docs; noise level of the action). This produces the *witness set*.
2. **World mutation** — grid changes, item transfers, structure deltas, resource depletion.
3. **Reputation deltas** — first-hand witnesses update reputation vectors directly; hearsay updates via gossip (06) with distortion.
4. **Law/custom check** — if governance exists (06): does this violate a norm/law, and does an enforcer witness it? Enforcement is itself an action with its own Stage 1–4 roll.
5. **World accumulators** — bounded global counters feeding the event scheduler: *cruelty*, *fame*, *chaos*, *trust*, *progress*. This replaces v1's vague "cosmic morality": crossing cruelty thresholds triggers cultural backlash events (taboo formation, exile movements). Explicit, measurable, bounded.
6. **Historical log** — append to the event-sourced history (05) for replay, time-lapse, and the spectator product.
7. **Narrative interest score** — the strong LLM tier rates the action's story value; if high, it may widen the complication band (Stage 4) or queue a follow-up event (witness spreads the tale, rival takes notice).

Then feed rich, believable observations back to the acting agent **and** each witness (each witness's report is filtered through its own perception + memory + biases).

---

## 3. Where each v1 factor category now lives (the redistribution table)

| v1 category | Now lives in |
|-------------|--------------|
| 1. Physical & Environmental | Stage 1 (gates), Stage 2 (difficulty), Stage 3 (modifiers) |
| 2. Agent Internal State & Capabilities | Stage 2 (capability) |
| 3. Social & Relational | Stage 6 (consequences) — as v1 itself noted |
| 4. Morality & Ethics | Stage 6 (consequences) + world accumulators (cruelty etc.) |
| 5. Legality & Governance | Stage 6 (enforcement rolls) |
| 6. Economic & Resource Impact | Stage 1 (resource gate), Stage 2 (capability), Stage 6 (market ripples → 06) |
| 7. Statistical & Simulation Balance | 07 System Health — never inside a single action roll |
| 8. Narrative & Historical Coherence | Stage 6 (interest score, history log) |
| 9. Technical & System Health | Stage 1 (validity gate), 08 (integrity), 07 (cost) |
| 10. Future & Evolutionary | 03 (tech eras), 06 (culture/memes) |
| 11. Character/Agent (performance, speed) | Capability scoring (§4 below) |

---

## 4. Latency and model performance — the correction

v1 punished slow models inside the dice roll. That is wrong twice: it's unfair (hardware is not skill), and it double-counts (a slow model already produces fewer actions). v2:

- **Processing speed → action economy.** Each agent gets an action quota per world tick: `quota = base (≈ 3) × speed_grade`, where `speed_grade ∈ [1.0, 3.0]` is measured as a rolling average of the agent's think-to-decision latency (median of last 20 cycles, clamped). Slow agents act less often. They also get **lower initiative** in time-critical contests (races, combat, grabbing the last item) — resolved via an initiative roll where their speed grade is a small bonus to the *other* side. The **only** place latency touches dice is the bounded ±0.05 band for genuinely time-gated reaction rolls (Stage 3), so a fast agent has a real but small edge in "dodge the falling tree" moments.
- **Model performance → capability, not dice.** A smarter model produces better *plans*. The strong LLM tier scores plan quality (Stage 2, weight 0.10): coherence, risk awareness, and use of known techniques. A model that plans well is more capable; a model that plans poorly is less capable — deterministically, predictably, and fairly. No RNG involved.

---

## 5. Worked example

**Action:** Agent *Kai* (Archery 4/10, Physique 5/10, knows "basic bow") fires an arrow at a deer 12 tiles away during **drizzle** (Environment: traversal −, visibility −15%).

1. **Gates:** reachable ✓, knows bow ✓, has arrow ✓, alive ✓, quota ✓ → pass.
2. **Capability:** skill +1.1 · stat (physique 5/10 → +0.75) · tool (flint-tipped arrow +0.35) · knowledge (basic bow, +0.6) · plan quality (coherent stalking plan, +0.5) → **C ≈ 1.5**. Difficulty: base archery 0.8 · rain −0.3 · moving target +0.6 · no pressure 0 · no opposition 0 → **D ≈ 1.1**. `P_core = σ(1.2 × 0.4) ≈ 0.62`.
3. **Modifiers:** drizzle +0.95 (damp string), wind +1.05 → product ≈ 0.997 → **P_final ≈ 0.62**.
4. **Wheel:** roll → **partial success** (28% band): arrow hits, but the flint tip snaps; deer wounded and fleeing.
5. **Learning:** archery skill 4.0 → 4.05 (partial ≈ +0.6 vs expected 0.62 → small delta); knowledge note: "flint tips are fragile" (+0.3 confidence).
6. **Consequences:** 3 agents in perception range witness the hit (rival *Saru* among them). Reputation: Kai +skill credibility with witnesses; Saru gains a "rival has a bow" fact → may start copying the technique. World log appended. Narrative interest high (a wounded deer fleeing toward the village) → follow-up event queued.

Every number above is computable from world state + seeds; the whole sequence replays identically from logs.

---

## 6. Implementation notes (tiered LLM)

- **Fast/small model tier:** scores Stage 1 gates + Stage 2/3 numeric inputs from structured world-state JSON (no free text needed). Cheap, high-QPS.
- **Strong model tier:** Stage 6 narrative judgment + plan-quality scoring (Stage 2) + reflection prompt generation. Called sparingly (see 07 for budgets).
- **Determinism:** all dice = seeded PRNG; the strong model's *numeric outputs* are used, not its free text, so its nondeterminism cannot corrupt replay. Free-text consequences are logged as narrative but never re-rolled into mechanics.
- **Failure budget:** if the strong tier is unavailable (cost spike, outage), Stage 6 degrades to deterministic rules (reputation from a lookup table, no narrative injection) — the world keeps running.

---

## 7. Tuning knobs

| Knob | Default | Effect |
|------|---------|--------|
| k (temperature) | 1.2 | Higher = skill-dominated, lower = luck-dominated |
| Modifier clamp | [0.80, 1.25] | Luck ceiling per factor |
| P_final clamp | [0.02, 0.98] | Never certain, never hopeless |
| Crit-fail tail | 0.03–0.06 | Drama floor |
| Complication band | 0.25–0.35 | Widens with narrative interest |
| Learning rate | 0.05 | Speed of skill growth |
| Forgetting | 1%/day | Skill decay; slower for high-confidence knowledge |
| Base quota | 3 actions/tick | Scaled by speed_grade |
| Speed grade clamp | [1.0, 3.0] | Latency fairness bound |
