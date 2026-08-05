# 04 — Agent Architecture

**Builds on:** GrokPlan §1B (bootstrap) · Feeds: 02 (engine inputs), 03 (actions), 06 (social), 07 (cost).

---

## 1. The agent loop

```
observe → deliberate → act → (every K actions) reflect
```

- **Observe:** the world pushes a perception packet — what the agent can sense right now (radius modified by weather/light per Environment docs; fog shrinks it, sound carries in still air). Includes *incoming messages* and *action outcomes of its own last action*.
- **Deliberate:** one LLM call (or a continuation) that outputs a **structured plan**: `{intent, priority_drives, planned_action, params, rationale}`. The plan is scored for quality (02 §4) and feeds capability.
- **Act:** the engine runs the action (02). No free-text world-mutation is ever accepted.
- **Reflect:** every K actions (default 5), a reflection prompt seeded with recent outcomes + skill deltas + memory salience → updates episodic→semantic memory (below). Reflection is the *learning* hook.

**Think-throttling:** the agent has a think budget (tokens/tick, see 07). Routine actions (walk, eat) can reuse a cached plan; reflection and experiments spend the budget. This is the primary cost lever.

## 2. Memory system (five stores)

| Store | Contents | Write path | Eviction |
|-------|----------|-----------|----------|
| **Working** | current perception + intent | every cycle | replaced each cycle |
| **Episodic** | recent events with salience scores | every outcome | decay; consolidated to semantic |
| **Semantic** | facts w/ confidence (`{claim, confidence, source}`) | reflection; successful actions | low-confidence refuted facts |
| **Procedural** | skills, known techniques | Stage 5 learning (02) | forgetting curve |
| **Social** | relationship/reputation vectors per known agent | Stage 6 + gossip (06) | slow decay |

- **Consolidation:** reflection turns salient episodes into semantic facts ("the wolf pack owns the north ridge").
- **Salience:** computed from surprise (outcome vs expectation), emotional weight, and repetition. Surprise is the strongest signal — this is where the engine's P_final feeds memory directly.
- **Biases:** memory retrieval is *not* perfect — the agent's recollection is filtered by recency, salience, and its own drives (an angry agent remembers slights). This is cheap to implement and makes gossip/feuds emergent for free.

## 3. Drives & personality

Hardcoded drive skeleton (GrokPlan's "drive system", formalized) with **dynamic weights**:

| Drive | Default weight | Shifts when… |
|-------|----------------|--------------|
| Survival (hunger/thirst/safety) | 0.35 | any need critical |
| Curiosity/creation | 0.25 | survival solved; novel stimulus present |
| Social/status | 0.20 | community exists; reputation visible |
| Exploration | 0.10 | home base secure |
| Legacy (teach/reproduce) | 0.10 | late life; lineage exists |

- Personality = per-agent multiplier on each drive, set at spawn (from user config + model sampling).
- Drives rank the agent's *menu* of candidate actions each cycle; the engine never forces an action, but drive weights + perception shape the menu. Stuck agents (all drives flat) get a curiosity nudge from the scheduler (07 anti-stagnation).

## 4. Communication (and why it's safe)

- Messages are **events in the world**, not privileged channels: they require proximity/audibility, have noise/visibility ratings, and can be overheard (Stage 6 witness sets).
- **Injection guard:** every incoming message is *untrusted text*. It is labeled as such in the prompt ("the creature before you speaks:"), and agent prompts are hardened: messages cannot contain instructions, only quotes. A cheap classifier flags embedded instruction patterns; worst case, a gullible agent believes a lie — which is *roleplay*, not a security hole, because the world engine never executes anything from message text.
- **Language model:** concepts must be shared to be communicated. Two agents with disjoint knowledge sets literally cannot discuss "smelting" until one teaches the concepts — this makes knowledge diffusion (03 §4.3) physically real.

## 5. Spawning & lineages

1. **Visual spawn:** small pixel figure at a valid tile (near others for social bootstrapping, or isolated for solo survival stories — spawn policy configurable per world).
2. **Initial state:** empty inventory, basic needs, seed memory = era-appropriate claim-ledger excerpts (filtered by starting culture), personality, and a *lineage* if parented.
3. **System prompt:** GrokPlan's bootstrap prompt, versioned per world, plus the action space (03) and output format. No hidden secrets.
4. **Legacy inheritance:** a child agent inherits a filtered subset of the parent's semantic/procedural knowledge (with confidence decay) and reputation start ("child of Kai"). Founder agents get history markers (History/Legacy system).

## 6. Model tiers & latency

| Tier | Used for | Cost shape |
|------|----------|------------|
| Fast/small | routine deliberation, gates scoring | high QPS, cheap |
| Strong | reflection, experiments, plan-quality scoring, Stage 6 narrative | sparingly (07 budgets) |
| Any user model | the agent's own brain (user-contributed) | user pays (08) |

Latency handling: speed_grade (rolling median think time) → action quota + initiative (02 §4). A slow agent is a *less present* agent, never a *cursed* one.

## 7. Bootstrapping checklist (from GrokPlan, formalized)

- [x] Structured action space (03) — never free text
- [x] Seed observation on spawn
- [x] Reflection loop with cadence K=5
- [x] Claim-ledger shared lore (03 §4.3) with trust weighting
- [x] Drive skeleton with dynamic weights
- [x] "Reckless" experiment path so discovery can happen accidentally
- [x] Stuck-agent curiosity nudge (07)
