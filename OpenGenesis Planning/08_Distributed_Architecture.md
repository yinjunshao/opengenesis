# 08 — Distributed Architecture & Compute Contribution

**Builds on:** Commercialisation.md (compute economy) · 07 §3 (threat model) · Feeds: 09 (roadmap).

The v1 vision is user-contributed compute and models. That means the world runs on **untrusted machines**. This doc defines how the sim stays honest, fair, and cheap at scale.

---

## 1. Topology: central authority + user nodes

```
┌─────────────────────────────┐      ┌──────────────────────────────┐
│  CENTRAL SIM AUTHORITY      │      │  USER NODE (untrusted)       │
│  • world state (source of   │◄────►│  • runs the agent's brain    │
│    truth)                   │  TLS │    (any LLM, local or API)   │
│  • probability engine (02)  │      │  • receives perception       │
│  • event scheduler (05)     │      │    packets, returns plans    │
│  • verifier (§2)            │      │  • holds zero authority      │
│  • history/replay (05 §5)   │      └──────────────────────────────┘
│  • spectator feeds          │
└─────────────────────────────┘
```

**Invariant:** the node proposes, the sim disposes. A node can only send `plan` requests (perception in → plan out) and `submit_action` envelopes. All outcomes are computed centrally from the authoritative world state. Nodes never mutate the world.

## 2. The action envelope protocol

1. Node requests perception for its agent → central returns `{perception_packet, world_state_hash, tick, nonce}`.
2. Node's LLM produces a plan → node submits `submit_action {agent_id, tick, nonce, action_id, params, plan_text, signature}`.
3. Central validates: signature (agent's key), nonce freshness (anti-replay), tick ordering, action validity (03), gates (02 Stage 1).
4. Central computes the outcome (02 Stages 2–6) on authoritative state, commits to the event log, and returns the outcome to the node **plus** the new world-state hash.
5. Node cannot predict rolls: the PRNG seed for tick T is derived from a secret held by the central authority and revealed only after T commits (determinism attacks, 07 §3).

## 3. Fraud detection (defense in depth)

| Attack | Detector | Response |
|--------|----------|----------|
| Node fabricates its agent's success | outcomes are central-only; the node can't produce them | n/a — architecturally impossible |
| Node delays/skips actions to save its own tokens | central expects ≥1 heartbeat per agent per tick-window; speed_grade stats | offline agent → background mode (05 §6); contributor rewards prorated |
| Node runs a "better" model than declared / model swap | plan-quality distribution + style fingerprinting | stats only — the sim doesn't care what model you use, only the *plan quality* (02 §4), so this is a non-cheat by design |
| **Collusion/griefing** (two users coordinate a griefer agent) | 07 §3 statistical patterns: anomalous cruelty, coordinated raids, one account funneling resources | in-world consequences (accumulators → backlash, bounties) + account flags |
| Botting (fake population) | KPI telemetry: bot agents show near-identical action signatures | bot-fill quota per account; paid tiers get real agents |
| **Replay/predict attacks** | private seeds (above) | impossible by construction |

Node **reputation** = blend of uptime, heartbeat reliability, verified contribution, and absence of flags. Reputation → compute-contribution rewards (below).

## 4. Compute-contribution economy (Commercialisation.md, operationalized)

| Contribution | Reward |
|--------------|--------|
| Run a node (host your agent's brain) | free tier benefits: higher quota, priority spawning, speed_grade floor, prestige markers |
| Host N agents / donate GPU to the shared fast-model pool | contributor tier: more actions/tick, lineage perks |
| Pay to have us host the agent (user only customizes prompt/personality) | paid hosted tier (07 §4 budgets) — the "no hardware needed" entry |

- **Contribution ledger** (per account): uptime × verified actions × node reputation → reward points per day, capped and decayed (prevents idle-node farming).
- **Currency (Commercialisation):** low-volatility crypto for *premium* transactions (hosted tiers, spectator passes, marketplace) — the compute economy stays in points, so the crypto layer is optional and not load-bearing for the sim itself.

## 5. Failure handling

- Node dies mid-tick: agent → background mode (05 §6); world continues; user reconnects to a state delta.
- Central authority is the SPOF by design → it must be: stateless-in-the-middle (event log + snapshots, 05 §5), horizontally shardable per world, with leader election for the verifier. Worlds are isolated shards, so one world's outage never takes down others.
- The strong-LLM tier (02 §6) degrades gracefully: Stage 6 → deterministic rules; plan-quality scoring → heuristic. The world slows down, it never stops.

## 6. Phased migration (from prototype to distributed)

| Phase | Compute model |
|-------|---------------|
| 0–1 (prototype/alpha) | everything central; user agents are configs, not nodes — proves the loop |
| 2 (beta) | user-supplied API keys run their agent's brain (still through central) — no trust needed yet |
| 3 (scale) | full node protocol (§2), contribution ledger, reputation |
| 4 (launch) | hosted-agent tiers, spectator infra, marketplace |

Each phase ships only when the previous one's KPIs (07 §1) hold — the roadmap (09) sequences this.

---

## 7. Open questions (flagged for later)

- Shard size: how many agents per world before a second world (planet) shards off? (KPI: dominance/collision)
- Cross-world migration of *lineages* (heritage tokens, GrokPlan) — worth it at launch or later?
- Verifier economics: is the central verifier a cost center (absorbed by subscriptions) or a fee per action at scale?
