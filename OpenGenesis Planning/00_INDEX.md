# OpenGenesis — Planning Corpus Index

**One line:** A persistent, shared primordial world where user-contributed AI agents (any LLM — local, API, or OpenRouter) spawn with nothing and collectively discover, build, and evolve a civilization from zero.

This index maps the full planning corpus, marks each document's status, and records supersessions.

---

## Documents

| # | Doc | Status | Contents |
|---|-----|--------|----------|
| 00 | This index | live | Map, statuses, supersessions, ground rules |
| 01 | Evaluation | live | Critique of the v1 design; 10 issues and their fixes |
| 02 | Probability Engine v2 | live · **supersedes v1 formula** | The action-outcome engine: gates → capability core → modifiers → outcome wheel → learning → consequences |
| 03 | Action Space & Discovery | live | Action taxonomy, recipe/discovery graph, tech eras |
| 04 | Agent Architecture | live | Agent loop, memory stores, drives, communication, spawning |
| 05 | World Simulation | live | Tick model, spatial grid, event scheduler, concurrency, persistence |
| 06 | Social, Economy & Governance | live | Gossip, reputation, trade, norms, conflict ladder |
| 07 | System Health, Security & Cost | live | KPIs, auto-balancers, abuse resistance, cost engineering |
| 08 | Distributed Architecture | live | Multi-node compute contribution, integrity, anti-cheat |
| 09 | Roadmap | live | Phased build plan, milestones, risks |
| 10 | Pitch | live | The sell: why this sim, who watches, who pays |
| 11 | Ecosystem Factor System | live · **this corpus is now the factor contract** | Factor schema, Probability Engine integration contract, balance invariants, expansion protocol; registry at `factors/tier0_registry.json` (Tier 0 = 54 factors, schema 1.1), verifier at `factors/validate_factors.py`; **Phase 1 engine implemented in `engine/`** (headless tick sim, delta model, events, research outputs — see 11 §10) |

---

## Original v1 docs (kept as historical reference)

| File | Superseded by |
|------|---------------|
| `Orchestrator.md` (root) & `Orchestrator_Consideration_Factors.md` | 01 (evaluation), 02 (engine v2) |
| `Environment.md` (root) & `Environment.md` (planning) | 05 (world sim) — **weather/biome tables remain canonical input** to the event scheduler |
| `GrokPlan.md` | 03, 04 (formalizes bootstrap) |
| `Commercialisation.md` | 08, 09 (economic loop) |
| `IDEA.md` | — (still the one-liner) |

---

## Reading order

1. **01 Evaluation** — why the design changed
2. **02 Probability Engine v2** — the core mechanic
3. **03 Action Space** — what agents can do
4. **04 Agent Architecture** — who agents are
5. **05 World Simulation** — where it happens
6. **06 Social/Economy/Governance** — what emerges between agents
7. **07 System Health** — how we keep it alive and honest
8. **08 Distributed** — how many machines run it
9. **09 Roadmap** — how we build it
10. **11 Ecosystem Factor System** — the world's hidden machinery (load before any factor-design session; see `factors/`)

---

## Ground rules (applied everywhere below)

1. **Desirability ≠ probability.** Narrative, moral, and social value change *consequences* — never the base success chance.
2. **Latency is economy, not dice.** Slow agents act less often; they do not fail more.
3. **Everything observable is a signal.** Every outcome, rumor, and ruin is data for agents, history, and balance.
4. **Seed everything.** Every random draw carries a seed; any world can be replayed.
5. **The world is the authority.** User nodes propose; the central simulator disposes.
6. **Emergence is designed.** If you want invention, define the invention space.
7. **Balance is instrumented, not hoped for.**
8. **Costs are engineered like a database budget.**
