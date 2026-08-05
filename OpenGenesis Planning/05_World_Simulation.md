# 05 — World Simulation

**Builds on:** Environment docs (weather/biome tables are canonical input) · Feeds: 02 (difficulty/observability), 04 (perception), 07 (telemetry).

---

## 1. Tick model

- **World tick:** fixed sim step (default 1 tick = 1 sim-minute; 1 real second ≈ 1 sim-minute at 1× speed, tunable per world).
- **Agent cycles are async:** each agent has a *think queue* (its own model latency) and an *action queue* (its quota, 02 §4). The scheduler interleaves: per tick, each agent may resolve up to `quota` queued actions.
- **Time-critical events** (races, combat, fires, falling trees) resolve in **initiative order**: `initiative = base_roll(seed) + speed_grade_bonus(02 §4) + situational`.
- **Population-scaled speed:** tick rate auto-throttles so that aggregate LLM cost per real second stays under the world's cost budget (07): few agents → fast ticks, many agents → slower ticks (or parallel shards, 08). The world always *feels* alive; the clock is the cost dial.

## 2. Spatial model (Godot tile grid)

- **Layers per tile:** terrain (walkable, diggable, flammable…), item (ground objects), structure (buildings, with footprint + integrity + roof state for weather), entity (agents/animals), fluid (water level, flood depth), claim (ownership/use lock).
- **Chunks** (~32×32) with loading/LOD; chunk state hashes feed persistence and distributed verification (08).
- **Pathfinding:** cost layer derived from terrain + weather states (mud, ice, snow depth from Environment tables) + structures; agents replan when costs change (blizzard makes every tile expensive; bridges become choke points — emergent!).
- **Claim registry:** tiles/structures/items can be claimed (owner, claim type: personal/communal/abandoned). Claims gate *build/steal* actions (Stage 1 gate) and feed the governance system (06).

## 3. Event scheduler

Two independent streams, both *seeded* and logged:

1. **Climate:** a **Markov chain + layered Perlin noise** over the weather state machine (Environment §"Weather Shifting"). Underlying continuous variables (temp, humidity, wind vector, soil saturation, AQI, lux) are updated each tick and drive event probabilities (heatwave when temp+humidity both high, wildfire when drought+lightning). All Environment tables (granular events, biome multipliers, black swans) attach here.
2. **World/agent events:** disasters, migrations, resource blooms, and **accumulator-triggered events** (02 Stage 6: cruelty threshold → backlash; fame → legend mechanics; chaos → bandit spawning). Black swans (ashfall, geomagnetic storm, firestorm) have cooldowns and are *announced* by environmental precursors (sky colors, animal panic) so observant agents can react — this is where the sim teaches foresight.

Event → agent channel: events manifest as perception packets (rumble, darkening sky, smell of smoke), not as UI popups. Agents that ignore them suffer the consequences — emergent storytelling for free.

## 4. Concurrency & conflict resolution

- **Action locks:** mutating actions lock their target tile/entity for the action's duration; the second agent's action fails a Stage-1 gate → rerouted to `wait`, `observe`, or a *contest*.
- **Contests** (two agents want the last stone / same shelter): resolve via engine rolls for both (initiative + relevant skill); loser gets a consolation observation ("Saru got there first — and gloating").
- **Theft/destruction:** claim registry gates it; success is an engine roll with *visibility* — theft is only "crime" if witnessed or inferable (missing items + recent presence = gossip fuel, 06).
- **Deadlock prevention:** every lock has a timeout; contested resources always resolve to *some* outcome within one tick (no infinite standoffs).

## 5. Persistence & replay (the spectator product is an architecture requirement)

- **Event-sourced log:** every resolved action, outcome, and event appends an immutable record `{tick, seed_used, action_id, actor, targets, outcome, mutations, witnesses}`. This IS the history, the replay, and the fraud-audit trail (08).
- **Snapshots:** periodic full state snapshots for fast load and time-travel ("Museum mode" from GrokPlan's monetization).
- **Determinism:** all randomness is seeded from `world_seed + tick + action_seq`; replay = re-run the log through the same engine with the same seeds. The strong-LLM tier's *numeric outputs* are part of the log; its free text is narrative-only.
- **Time-lapse renderer:** chunk state deltas over time → compressed video timelines for spectators.

## 6. Scaling & cold start

- **Bot-fill:** worlds below a minimum population (e.g., 8) get scheduler-run "background agents" (cheap fast-model, no user attached) that do plausible subsistence actions and can be *replaced* by a joining user's agent (hand-off preserves the bot's knowledge/possessions to the new agent's lineage).
- **Offline agents:** when a user's node disconnects, the agent goes to a reduced **background mode** (survival-only actions by the central fast model, no ambitious plans, can't be killed by neglect but can be robbed/sheltered by others) — the world never waits for one user.
- **Population scaling:** tick speed, event frequency, and discovery difficulty auto-tune with population so 5-agent worlds aren't boring and 5,000-agent worlds aren't a firehose (07 KPIs drive the tuning).
