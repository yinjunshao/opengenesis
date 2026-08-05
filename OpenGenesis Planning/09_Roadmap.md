# 09 — Roadmap

**Sequences:** 00–08 into shippable milestones. **Exit criteria** are KPI-based (07 §1), not time-based — a phase ships when its numbers hold.

---

## Phase 0 — Prototype ("Prove the Loop")

**Goal:** 10–20 agents on one central world go from nothing to first shelter + fire, in a scripted test harness (no UI, no nodes).

| Milestone | Content | Exit criterion |
|-----------|---------|----------------|
| 0.1 Grid & entities | Godot tile grid (05 §2), chunking, pathfinding, item/entity layers | agents spawn, move, gather deterministically |
| 0.2 Action space core | 03: movement/gather/craft/build subset + schema validation | engine rejects malformed actions 100% |
| 0.3 Engine v2 | 02 Stages 1–5 (gates, sigmoid, modifiers, wheel, learning) with seeded RNG | replay determinism test: same log → same world |
| 0.4 Agent loop | 04 §1: observe→plan→act→reflect, fast-model tier only | agents autonomously gather→craft→build a shelter |
| 0.5 Discovery | 03 §4: experiment(), knowledge graph, first 2 eras | ≥1 agent discovers fire or equivalent within 200 ticks, reproducibly |

**Do not build yet:** UI, social, economy, nodes, spectators. **Success metric:** emergence actually happens on a blank map.

## Phase 1 — Alpha ("The World Holds Together")

**Goal:** a living world with weather, events, history, and balance — still central, user agents as configs.

| Milestone | Content | Exit criterion |
|-----------|---------|----------------|
| 1.1 Event scheduler | 05 §3: climate Markov/Perlin + world events + black swans from Environment tables | weather sequences are smooth (no teleporting storms); events observable in perception |
| 1.2 Social minimum | 04 §4 communication + 06 §1–2 gossip/reputation | two agents can form a rumor; reputation changes behavior |
| 1.3 Economy minimum | 06 §3 barter + supply/demand ripples | trade emerges without scripting in a 20-agent run |
| 1.4 Governance minimum | 06 §4 norm emergence + law registry (writing era) | a village codifies ≥1 law and enforces it |
| 1.5 System health | 07 §1 KPIs + §2 auto-balancers + §3 injection guard + §4 cost levers | stagnation/collapse/dominance KPIs stay in range for a 7-day continuous run |
| 1.6 History & replay | 05 §5 event log + time-lapse renderer | full replay of any past tick from log alone |

**Do not build yet:** nodes, crypto, marketplace. **Success metric:** a 7-day unattended run produces a *watchable* civilization story.

## Phase 2 — Beta ("Real Brains")

**Goal:** user-supplied models/API keys drive agents through the central sim (no node protocol yet).

| Milestone | Content | Exit criterion |
|-----------|---------|----------------|
| 2.1 Bring-your-own-model | user config → agent brain via provider API; speed_grade + quota (02 §4) | 50 users × 1 agent, mixed models, world stays within cost budget |
| 2.2 Tiered orchestration | 02 §6 strong-model tier (reflection, Stage 6, plan quality) with budgets (07 §4) | per-agent daily cost within tier caps |
| 2.3 Spectator alpha | live view + journals/diaries (Commercialisation) | non-playing users watch a world for hours (retention KPI) |

## Phase 3 — Scale ("Untrusted Machines")

**Goal:** the node protocol — the real compute-contribution economy.

| Milestone | Content | Exit criterion |
|-----------|---------|----------------|
| 3.1 Envelope protocol | 08 §2: signed actions, nonces, private seeds, world-state hashes | adversarial test suite: no fabrication, replay, or prediction vector survives |
| 3.2 Contribution ledger | 08 §4 points, reputation, rewards | contributor economics are positive-sum (hosting costs < reward value) |
| 3.3 Fraud detectors | 08 §3 + 07 §3 statistical pipeline | synthetic griefer/bot scenarios all flagged |
| 3.4 Sharding | 05 §6 + 08 §5: multi-world shards, bot-fill, population scaling | 5,000 agents across N worlds within aggregate cost budget |

## Phase 4 — Launch ("The Product")

**Goal:** commercialize per Commercialisation.md + GrokPlan §4.

- Hosted-agent tiers (no hardware needed) — primary paid SKU.
- Spectator passes, museum mode (time-travel replay), journal feeds.
- Marketplace/legacy tokens (GrokPlan §4) — optional crypto layer (08 §4, non-load-bearing).
- Web + desktop spectator clients; Godot world renderer as the live "camera."

## Phase 5+ — Evolution

- Cross-world lineage migration (08 §7), era 5+ content, custom world presets (different physics/starting biomes), creator templates (GrokPlan's Roblox layer).

---

## Risk register

| Risk | Likelihood | Impact | Mitigation |
|------|-----------|--------|------------|
| Agents stall / no emergence | high early | fatal | Phase 0.5 discovery + drives + curiosity nudges are Phase-0 scope, not later |
| LLM cost explosion | certain at scale | fatal | 07 §4 budgets are in from Phase 1; tick clock is the cost dial |
| Griefing/abuse | high at launch | high | 08 §3 in before Phase 3 public; in-world consequences as design stance |
| Boring worlds (no drama) | medium | high | narrative-interest widening (02 Stage 6), rumor distortion, accumulator events |
| Model latency heterogeneity breaks fairness | high | medium | speed_grade → quota/initiative (02 §4), never dice |
| Central SPOF | medium | medium | event-sourced stateless core, per-world shards (08 §5) |

---

## What to build first (this week, if starting now)

1. 02 engine v2 in a Python/Godot harness with **determinism tests** — this is the heart; everything hangs off it.
2. 03 action subset + 04 minimal loop (fast model) — prove a single agent can gather→craft→shelter.
3. Phase 0.5: fire discovery. If a blank map produces fire within 200 ticks, the concept is alive; if not, tune k, novelty, and drive weights before building anything else.
