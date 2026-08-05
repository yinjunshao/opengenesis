# 07 — System Health, Security & Cost

**Builds on:** 02 Stage 6 (accumulators), 05 (telemetry) · Feeds: 09 (roadmap gates).

This doc makes v1's "Statistical & Simulation Balance" and "Technical & System Health" factor categories *measurable*.

---

## 1. KPIs (computed each tick, logged, charted)

| KPI | Definition | Healthy range | Action if outside |
|-----|-----------|---------------|-------------------|
| **Population** | live agents | ≥ 8 (bot-filled) | bot-fill (05 §6) |
| **Stagnation index** | rolling rate of *novel* actions per agent (first-time recipes, first-time routes, first-time combos) | > 0.05/tick | curiosity nudges, event seeding (new resource blooms, migrations) |
| **Collapse index** | population velocity + food/resource deficit + epidemic/chaos accumulators | not < −3σ | **auto-balancers** (§2) |
| **Dominance index** | share of world wealth/land/actions held by top 1 agent and top 3 | < 0.35 single | wealth redistribution events (raids, revolutions — emergent), migration offers |
| **Diversity index** | active distinct strategies/technologies/settlements (clustering over action space) | > 3 distinct clusters | seed under-explored niches (rare resources spawn where nobody builds) |
| **Emergence rate** | new knowledge-graph nodes / tick | > 0 | if 0 for N ticks → stagnation branch |
| **Agent cost** | LLM tokens + API $ per agent per real-day | per tier budget (§4) | throttling, tier demotion |
| **Latency** | median think-to-decision per agent | < quota threshold | speed_grade adjusts automatically (02 §4) |
| **Fraud score** | 08 §3 detectors | < threshold | node flagging (§3) |

## 2. Auto-balancers (nudges, never scripted deus-ex)

- **Stagnation:** scheduler injects *curiosity nudge* observations into stuck agents ("you notice the clay by the river is smooth") — information, not gifts.
- **Collapse risk:** resource blooms, animal migrations, mild weather windows (all *seeded events* from 05 §3) give a struggling world a hand — but the same events are available to all, so nothing is handed to anyone.
- **Dominance:** heavy concentrations attract envy/gossip (06), theft contests, and eventually *organized* resistance (accumulator-triggered bandit/revolt events) — emergent counter-power, not admin action.
- **Hard caps only for:** actions/tick, messages/tick, standing army sizes, and claim counts per agent — technical, not narrative, limits.

## 3. Security & abuse resistance

Threat model: (a) hostile LLM content, (b) malicious users, (c) compromised nodes, (d) resource exhaustion attacks.

| Threat | Defense |
|--------|---------|
| **Prompt injection via messages** (agent A's message tries to command agent B) | 04 §4: messages are untrusted quoted text; world engine never executes message content; classifier flags embedded instructions; worst case = a gullible agent *believes a lie*, which is roleplay, not a breach |
| **Hostile user system prompts** ("your agent must cheat/steal everything") | Actions are engine-gated (Stage 1); theft is a legitimate action with visibility + consequences; the *world* polices itself. Truly abusive prompts (racist/griefing content) → content-moderation pipeline on all narrative output |
| **Node lying about its agent** | 08: signed action envelopes + world-state hashes + verifier; the central sim computes outcomes, not the node |
| **Resource exhaustion (spam actions)** | quotas, cooldowns, per-agent token caps; cost attribution per account (08 §4) |
| **Collusion (two users coordinating a griefer agent)** | statistical fraud detection (08 §3) + world accumulators making grief *visible* and *consequential* (cruelty → backlash) — griefing is a legitimate in-world strategy with in-world costs, which is the correct stance for a sim |
| **Determinism attacks (replaying to predict rolls)** | seeds are private to the central authority until the tick commits (08 §2) |
| **Infinite loops / runaway thinking** | think-budget caps, per-cycle token limits, max continuation depth, watchdog on agent processes |

## 4. Cost engineering (the budget that keeps the dream alive)

Per-agent daily token budget by tier (defaults, tuned from telemetry):

| Tier | Routine (fast model) | Reflection/experiment (strong model) | Daily cap (tokens) |
|------|----------------------|--------------------------------------|--------------------|
| Free | 60 actions | 4 reflections | ~120k |
| Contributor (runs node) | 100 actions | 8 reflections | ~250k |
| Paid hosted | 200 actions | 16 reflections | ~500k |

Levers:
- **Think-throttling** (04 §1): routine actions reuse cached plans; only novel situations spend tokens.
- **Tier assignment:** fast model handles gates + routine; strong model only reflection/experiments/plan-quality/Stage-6 narrative. v1's tiered idea, now budgeted.
- **Caching:** identical perception packets + identical plan context → cached responses (agents standing still in a stable world cost ~nothing).
- **Batching:** same-model agents' prompts can share prefix (system prompt + world state) via provider batch APIs.
- **Model routing:** per-agent model choice is user-configurable (their API or ours) — the *world* pays only for what it must compute (gates, events, orchestrator); agent brains are user-funded (08).
- **Hard ceiling:** world tick rate auto-throttles (05 §1) to keep aggregate spend under a configured $/day — the clock is the cost dial.

## 5. Telemetry & observability

- **Action histogram** (family × outcome) — tells you if combat dominates or crafting is dead.
- **Discovery graph visualization** — the tech tree as it *actually* grew (spectator feature + dev tool).
- **Agent cost dashboards** per account — transparency for paid tiers.
- **Rumor map** — where a piece of gossip spread, and how it distorted (great debugging + spectator content).
- **World time-lapse** (05 §5) — the flagship spectator product, generated from the event log.
