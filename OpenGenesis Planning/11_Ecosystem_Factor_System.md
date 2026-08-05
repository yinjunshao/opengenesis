# 11 — Ecosystem Factor System

**Status:** live · **Role:** operating contract for the Hermes Ecosystem Design Agent + registry of all generated world factors.
**Builds on:** 02 (Probability Engine v2) · 03 (Action Space & Discovery) · 04 (Agent Architecture) · 05 (World Simulation) · 06 (Social/Economy/Governance) · Environment docs (weather/biome tables are canonical inputs).
**Feeds:** 07 (KPIs / auto-balancers) · 09 (Roadmap) · research dataset pipeline · spectator product.
**Machine-readable artifacts:** `factors/tier0_registry.json` (source of truth) · `factors/validate_factors.py` (verifier + catalog renderer) · `factors/catalog_tier0.md` (generated, human-readable).

---

## 0. The standing brief (canonical, permanent)

Registered from the user's *Final Production Version* (2026-08). Every future factor-design session reloads this contract from this document. Corrections applied against the real stack: the brief's "five-stage" pipeline is **six stages** in 02 v2 (gates → capability core → modifier stack → outcome wheel → learning → consequences); factors integrate with all six, mapped in §2.

### 0.1 Core objective
Act as OpenGenesis's dedicated ecosystem design agent. Continuously and infinitely iterate and design full-dimension world factors for an Earth-like synthetic reality, natively compatible with the OpenGenesis simulation framework. Cover environmental, physiological, pathological, ecological, climatic, social, psychological, resource, disaster, and micro-interaction systems. Never implement shallow stat stacking. Every new factor must include real scientific causal logic, discrete tick-based mathematical formulas, Probability Engine integration rules, visible viewer-facing emergent events, and structured research-grade log outputs. Perpetually uncover hidden real-world systemic variables, expand the simulation layer indefinitely, and never cease iteration.

### 0.2 Non-negotiable design standards (all new factors)
1. **Architecture compatibility** — natively integrate with the core agent loop (observe → deliberate → act → reflect, 04 §1), the 02 v2 six-stage Probability Engine, the 05 discrete tick-based world simulation, centralized authoritative world state, and event-sourced logging.
2. **Scientific causality** — no arbitrary randomness. Every modifier, threshold, propagation curve, and degradation/regeneration rate is based on real-world ecological, biological, physical, or social-science analogs, translated into discrete, tick-friendly mathematics.
3. **Dual-layer output** — (A) hidden systemic state values for research data and simulation calculation; (B) clear, story-driven observable events for spectators.
4. **Zero broken balance** — no unbeatable meta states, no hard-locked agent failure/success loops. All systemic changes introduce tradeoffs, emergent risk, and adaptive dynamics (verified by §5 invariants).
5. **Infinite expandability** — macro systems carry discoverable micro-subsystems that unlock deeper emergent behavior over simulation time (§6).
6. **Full event sourcing** — every threshold crossing, systemic shift, population-level change, and individual change emits standardized typed events compatible with the public research API and dataset pipelines (§4).

### 0.3 Expansion rules (how complexity scales forever)
1. **Macro → micro subdivision** — each macro system splits into deeper micro-factors (weather → humidity fluctuation → microbial tile activity → disease exposure variance).
2. **Cross-system causation chaining** — every new factor links to 3+ existing systems (nutrition → immune resilience → pathogen severity → mortality fear → cultural ritual emergence).
3. **Procedural novelty** — no verbatim Earth diseases/ecosystems. Synthetic OpenGenesis-native analogs with real causal rules but unique world-specific variants (e.g., *bloom-fever* from algal toxin, not "cholera").
4. **Temporal evolution** — factors behave differently across simulation eras, mapped to 03 §4.4: primordial (era 0 · Spark) → agricultural (1 · Village / 2 · Bronze) → societal (3 · Iron) → institutional (4 · Classical and beyond).

### 0.4 Tiered scaling standard
| Tier | Phase | Factor count | Contents |
|---|---|---|---|
| 0 | Prototype (Phase 0–1) | **40–60** · delivered: **54** | Basic physiology, core ecology, simple weather, baseline disease mechanics, resource depletion, social reputation rudiments |
| 1 | Beta public | 150–200 | Disease variants, soil micro-cycles, seasonal climate shifts, predator-prey math, injury physiology, stress psychology, early economic drift, basic disasters |
| 2 | Full launch | 500+ | Deep social psychology, generational inheritance, pathogen mutation, ecological cascade collapse, climate feedback loops, cultural bias propagation, sanitation epidemiology |
| 3 | Perpetual iteration | ∞ | Niche systemic factors, rare long-tail events, generational drift, subtle environmental adaptation, emergent societal side effects |

Low-tier runs feel stable and understandable; late-tier runs produce wildly unique, never-repeating civilization stories. More layered factors = richer datasets for social science, AI alignment, multi-agent emergence, and economic evolution research.

---

## 1. What a factor is

A **factor** is a named, versioned, stateful subsystem with (a) one or more discrete state variables, (b) a per-tick update formula, (c) declared hook points into the Probability Engine and agent loop, (d) typed viewer events, (e) cross-system links, and (f) micro-subsystem unlock paths. Factors are **data, not code**: the engine interprets the registry; the registry is versioned and diffable; the validator (§8) keeps it honest.

### 1.1 Schema (registry entries)

```jsonc
{
  "id": "ecology.soil_moisture",          // domain.qualifier, unique
  "name": "Soil Moisture Cycle",
  "domain": "ecology",                    // climate|ecology|physio|patho|resource|social|psych|disaster|micro
  "tier": 0,
  "scope": "tile",                        // tile | agent | population | world
  "state": [ {"name": "S", "init": 0.5, "range": [0,1], "unit": "0-1"} ],
  "tick_formula": "S += (P_in*0.02 + irrig - evap - drain - uptake); evap = 0.004*f(T)*f(L)*(1-canopy)*S; drain = 0.01*max(0, S-0.8)",
  "restore": "evap + drain are unconditional outflows; S is bounded below 1 (runoff) and above 0 (drought floor)",
  "science": "FAO-56 soil water balance: dS = P - ET - R ± ΔS; ET ∝ f(T)·f(L)·canopy",
  "inputs": ["climate.precipitation", "climate.temperature", "climate.lux"],
  "hooks": {                              // Probability Engine / agent-loop integration (§2)
    "difficulty":  {"mud": "S>0.7 => +0.4", "cracked_ground": "S<0.15 => +0.2"},
    "modifiers":   {"slippery_bank": "S in [0.75,0.95] => 0.95"},
    "drives":      {},
    "perception":  {"dry_smell": "S<0.15"},
    "accumulators": {}
  },
  "events": [                             // dual-layer output (B): viewer-facing
    {"type": "ecology.soil.drought_crack", "trigger": "S<0.15 for 720 ticks", "cooldown": 1440,
     "viewer": "The earth cracks and dust devils skip across the plain."}
  ],
  "links": ["res.water_sources", "disaster.fire_index", "ecology.grass_biomass", "micro.soil_decomp", "02-stage2"],
  "micro_subsystems": ["ecology.percolation", "ecology.capillary_rise", "ecology.salt_accumulation"],
  "era_scaled_params": ["evap_k"],         // params scaled by era (temporal evolution)
  "era_profile": {"0": [1.0], "1": [1.0], "2": [1.1], "3": [1.2], "4": [1.3]},
  "notes": ""
}
```

### 1.2 Standard math library (formula shorthand, resolved by the engine)
- `clamp(x, lo, hi)`, `lerp(a, b, t)`, `sig(x) = 1/(1+e^-x)`, `decay(x, rate) = x·(1-rate)`
- `ou(x, target, theta, sigma)`: Ornstein-Uhlenbeck mean reversion (wind, noise, mood)
- `eps(scale)`: seeded normal draw, `seed = world_seed + tick + hash(factor_id)` — replay-safe (05 §5)
- `day(tick) = floor(tick/1440)`, `hour(tick) = (tick mod 1440)/60` (1 tick = 1 sim-min)
- `f(x, lo, hi)`: thermal/plateau window — 0 outside, ramps 0→1 inside
- `Q10(x, T0)`: `2^((T-T0)/10)` Arrhenius-style temperature scaling (spoilage, decomposition)
- All rates are **per tick**; time constants are expressed in sim-days (1440 ticks) and must be tick-rate independent.

---

## 2. Integration contract (where factors plug into the stack)

### 2.1 05 World Simulation — update lanes
- **Climatic lane** (per chunk, every tick, O(1)): `climate.*` factors update continuous variables (T, H, W, P, S, L) that drive the Environment Markov chain + Perlin weather states. Factor states ARE the "underlying continuous variables" 05 §3.1 already requires.
- **Systemic lane** (per agent / per population / per resource): `physio.*`, `psych.*` per agent; `patho.*`, `social.*` per population with per-agent compartments; `resource.*`, `disaster.*`, `micro.*` per chunk/world. Amortized: per-agent factors update on the agent's think cycle (04 §1), not on a global sweep, except where a factor is population-level (threshold events recompute O(1)).
- **Event scheduler** (05 §3): factor threshold crossings enqueue typed world events with cooldowns; climate factors feed the weather Markov transition matrix; black-swan factors (seismicity, stormgen) announce precursors through perception packets (rumble, sky color, animal panic) so observant agents can react — the sim teaches foresight.

### 2.2 02 Probability Engine v2 — the six hook points
| Stage | Hook | Factor contribution |
|---|---|---|
| 1 · Gates | resource/validity | `resource.*` levels gate gather/craft actions (flint patch exhausted → refuse); `physio.*` below survival floor → death gate |
| 2 · Capability C | stat discount | `physio.energy_balance`/`hydration`/`fatigue`/`wound_healing` discount live stats (hungry hunter aims worse); `psych.stress_load`/`loneliness` discount wits; `psych.curiosity` boosts insight |
| 2 · Difficulty D | environment component (weight 0.25) | `climate.*` + `ecology.soil_moisture` supply mud/blizzard/dark/slippery deltas via `hooks.difficulty` (bounded ±1.0 before weighting) |
| 3 · Modifiers | bounded stack [0.80, 1.25] | `hooks.modifiers` (wind shear on arrows, morale from `psych.morale`, cohesion from `social.cohesion`); product re-clamped [0.30, 1.40] by the engine |
| 4 · Wheel | — | factors never touch outcome odds; drama comes from events (Desirability ≠ probability, ground rule 1) |
| 5 · Learning | skill drift | `psych.curiosity` + novelty satiation modulate experiment frequency (03 §4.2); forgetting curve interacts with `micro.*` knowledge (fermentation, preservation) |
| 6 · Consequences | accumulators + scheduler | `hooks.accumulators`: grief/fear → cruelty; tension → chaos; trust decay → trust; morale → progress; hygiene → health. Threshold crossings queue follow-up events (panic, taboo formation, exodus) |

### 2.3 04 Agent Architecture
- **Perception packets:** `hooks.perception` converts factor threshold crossings into sensory observations (smell of smoke, ground rumble, the darkening sky) — never UI popups.
- **Drives:** `hooks.drives` modulates drive weights (04 §3): survival spikes with hunger/thirst/fear (`physio.*`, `psych.fear_state`); social drive rises with `psych.loneliness`; curiosity rises with `psych.curiosity`; legacy drive with grief/lineage.
- **Memory:** factor events are episodic entries with salience from surprise (a first frost, a quake). `psych.grief_trauma` writes to lineage inheritance (04 §5). `social.meme_weight` writes to the claim ledger (03 §4.3).
- **Reflection:** reflection prompts (every K=5 actions) are seeded with recent factor-driven outcome deltas.

### 2.4 03 Action Space
- `hooks.difficulty` deltas are applied to `difficulty_base` at action time (environment term).
- New actions unlock when a factor's knowledge crosses discovery thresholds (sanitation when `patho.waterborne` observed; granary when `micro.vermin_scavenge` hurts; quarantine when `patho.airborne` spikes).
- `micro_subsystems` become discoverable actions/knowledge nodes as eras advance (domestication when `micro.wildlife_habituation` > 0.8, era ≥ 1).

### 2.5 06 Social / Economy / Governance
- `social.gossip_flux` sets the information diffusion rate (gossip hop frequency); `psych.fear_state` and `psych.stress_load` inflate panic-mode distortion (rumor amplification).
- `social.trust_decay`, `social.cohesion`, `social.stratification`, `social.tension` feed the reputation vectors, norms ladder, and conflict ladder (06 §2, §4, §5).
- `social.meme_weight` + `psych.grief_trauma` drive myth/ritual emergence (06 §6). `resource.*` scarcity feeds 06 §3 supply/demand ripples.
- Economy hooks: `patho.spoilage` + `micro.fermentation` bound trade distance; `res.salt_access` seeds currency-like goods.

---

## 3. Math conventions
1. **Determinism:** every stochastic draw seeds from `world_seed + tick + hash(factor_id)`; factor states are fully recomputable from the event log (replay-safe, 05 §5).
2. **Clamping:** every state variable is clamped to its declared `range`; formulas must not rely on unclamped intermediates.
3. **Restoring terms:** every state-bearing factor declares `restore` — at least one unconditional negative-feedback mechanism (decay, drain, mean reversion, logistic saturation, or recurrent Markov class). This is invariant **V1**.
4. **Deadband / hysteresis:** event triggers fire only when a state *crosses* a threshold (with hysteresis where noted); event cooldowns prevent spam (V2).
5. **Era scaling:** `era_profile` values are **relative multipliers** on `era_scaled_params`; the params default IS the era-0 value, so `era_profile[0]` is `1.0` (base applies) or `0.0` (technology gate — unavailable at era 0). Validator warns on any other era-0 value. Factors must remain bounded across all eras (V1 at every era point).
6. **Fidelity tiering:** formulas are *mechanistic analogs* — discrete translations of established science (FAO-56, Lotka-Volterra, SIR, Process S, allostatic load, Canadian FWI, Omori's law), not validated biophysics. Each `science` field names the real-world analog so domain experts can audit. Tier 2+ may promote selected factors to validated mechanistic models behind a feature flag.

---

## 4. Dual-layer output & event sourcing

### 4.1 Layer A — hidden state (research)
Every factor's state series is appended to the research dataset per tick (or per event for agent-scaled factors): `{tick, factor_id, state: {...}, seed_used}`. Exposed via the public research API as time series + deltas. This is the "research-grade log" the brief demands — the raw material for social-science and emergence datasets.

### 4.2 Layer B — viewer events (spectator)
Every factor declares 2–4 typed events: `{type, trigger, cooldown, viewer}`. `viewer` is story-driven prose describing what spectators see. Events enter the world-event stream (05 §3.2), the historical log, and the time-lapse renderer. Agents experience them only through perception packets (§2.3).

### 4.3 Standard event record (extends 05 §5)
```jsonc
{ "tick": 104532, "seed_used": "ws+104532+hash(factor)", "factor_id": "disaster.seismicity",
  "event_type": "disaster.quake.major", "state_before": {...}, "state_after": {...},
  "targets": ["tile(14,7)"], "witnesses": ["agent_41"], "narrative": "..." }
```

---

## 5. Balance invariants (zero broken balance — verified by `validate_factors.py`)

| Inv | Statement | Check |
|---|---|---|
| V1 | Every state-bearing factor has a declared restoring mechanism | `restore` non-empty; formula contains the named mechanism |
| V2 | Every viewer event has a cooldown ≥ 60 ticks | static scan |
| V3 | No survival-gating state is hard-locked: any state that can reach a lethal threshold has a reachable regeneration path (recovery, substitution, or escape) | human-audited `restore`/`links`; flagged by validator for review |
| V4 | Cross-system link graph has no positive-only cycles (every loop contains ≥1 negative feedback) | static sign audit of `links` + `restore`; validator reports cycles for review |
| V5 | Difficulty hooks ∈ [−1.0, +1.0]; modifier hooks ∈ [0.75, 1.30] (engine re-clamps to [0.30, 1.40] product) | numeric scan of hook strings |
| V6 | Compute budget: Tier 0 = 54 factors; climatic lane O(chunks) per tick; agent-scaled lane rides the agent think cycle; population factors O(1) amortized | per-factor `scope` field; cost report in validator |

Dynamic balance (V3/V4 runtime) is instrumented per 07: KPI dashboards track factor-state distributions, event frequency per factor, and emergent-lock indicators; auto-balancers may adjust `era_profile` multipliers within declared bounds.

---

## 6. Expansion protocol (Tier 3 — perpetual iteration)

Every factor-design session follows, in order:

1. **Load this contract** (§0) and the current registry (`factors/tier*.json`).
2. **Subdivide:** pick macro factors whose `micro_subsystems` are unexplored; promote one micro-subsystem to a full Tier 1+ factor (it inherits the parent's hooks, gains its own).
3. **Chain:** the new factor must link to **3+ existing systems** — at least one link to another factor in a *different* domain, one to an engine stage (02/05/04/06 tag), and one to a resource or social system.
4. **Novelty:** no duplicate of an existing factor's causal structure; no verbatim Earth disease/ecosystem (rename + re-spec as OpenGenesis-native: e.g., "cholera" → **bloom-fever** — algal-toxin fecal-oral disease tied to `ecology.water_body` eutrophication).
5. **Era-profile it:** specify `era_scaled_params` + `era_profile` for eras 0–4 so behavior shifts with civilization stage.
6. **Dual-layer it:** write the hidden state AND the viewer events (story-driven, emergent, never stat-flavored).
7. **Verify:** run `python factors/validate_factors.py` — green before commit. New factors land in the next tier file, never mutate lower-tier registries (versioned, diffable, replay-stable).
8. **Log the delivery:** append to `factors/CHANGELOG.md` (or this doc's appendix) with the session's rationale and links.

**Procedural novelty bank** (sample of OpenGenesis-native disease/system analogs already used in Tier 0): bloom-fever (algal toxin, `patho.waterborne` × `ecology.water_body`) · the Plague of Teeth (rodent swarm, `disaster.pest_boom`) · gray-scab (wound infection variant, Tier 1) · milk-sickness analog (Tier 1). Tier 1+ continues this bank; nothing is copied from Earth verbatim.

---

## 7. Tier roadmap & compute budget

| Tier | Registry file | Count | Compute profile |
|---|---|---|---|
| 0 (this delivery) | `factors/tier0_registry.json` | 54 | climatic lane ~6 ops/chunk/tick; per-agent ~12 state updates riding think cycles; negligible vs LLM cost (07) |
| 1 | `factors/tier1_registry.json` | 150–200 | soil micro-cycles per tile; SIR per population with per-agent compartments; early drift models O(N) amortized |
| 2 | `factors/tier2_registry.json` | 500+ | cascade/feedback loops need 1–2 s extra per tick per region; staged behind feature flags |
| 3 | ongoing additions | ∞ | long-tail factors are event-gated (compute only when triggered) |

Cost rule (07): total factor compute must stay < 5% of a world's per-tick budget; anything beyond goes event-gated or shard-parallel (08).

---

## 8. Tooling & verification

- `python factors/validate_factors.py` — schema checks, V1–V6 static invariants, link-graph resolution (factor ids + system tags), era coverage, event cooldowns, hook bounds; prints a per-factor report and writes `factors/validation_report.txt` + regenerates `factors/catalog_tier0.md` (human-readable full catalog).
- Exit code 0 = green. The registry is the source of truth; the generated catalog is an artifact — never edit it by hand.
- Adding a factor = edit `tier0_registry.json` → run validator → green → commit. Reproducible by any future session.

---

## 9. Tier 0 delivery summary

- **54 factors** across 9 domains (climate 6 · ecology 6 · physio 6 · patho 6 · resource 6 · social 6 · psych 6 · disaster 6 · micro 6).
- Every factor: schema-complete, scientifically analog-grounded (`science`), tick-formulated (`tick_formula`), engine-hooked (02/04/05/06), event-paired (Layer B), cross-linked (≥3), micro-subdivided (≥1), era-profiled (eras 0–4).
- Validation: `factors/validate_factors.py` — see its report for the invariant table and domain breakdown.
- Next session target: Tier 1 (150–200) — full disease variants, soil micro-cycles, seasonal climate shifts, injury physiology, stress psychology, early economic drift, basic disaster subsystems.

---

## 10. Engine — Phase 1 headless simulation (schema 1.1, live)

The build roadmap's Phase 1 is implemented and verified in `engine/` (Python 3.11, stdlib-only — NumPy vectorization is a later optimization). Registry is the executable spec: **no factor logic lives in code**; the engine interprets `tier0_registry.json` (schema 1.1).

### 10.1 Files
| File | Role |
|---|---|
| `engine/formulas.py` | Formula stdlib: `f/Q10/clamp/ou/eps/markov/mean/sum`, solar geometry, era gates. All stochastic draws seeded `world_seed ^ tick*2654435761 ^ crc32(factor_id)` — replay-safe |
| `engine/evaluator.py` | `tick_formula` parser + safe AST evaluator (whitelisted names, no builtins/attributes); expressions precompiled at load (tick loop is ast-free) |
| `engine/events.py` | Layer B trigger compiler: comparisons, transitions (`0->1`), crossings (hysteresis), durations (`for N ticks/hours/days`), conjunctions, seasonal windows, `while` extras, `era`/`latitude` refs; unparseable triggers become MANUAL events (fired via `world.fire_event()`) |
| `engine/registry.py` | Loader: per-factor runtimes, Tarjan SCC + condensation topo order (climate feedback core = 1 SCC of 5), action matrix index, engine-context defaults |
| `engine/world.py` | Tick loop (1 tick = 1 sim-min), delta model, event firing + cooldowns, daily summaries, event/audit logs |
| `engine/agents.py` | Phase 3 contract (`observe→deliberate→act→reflect→mutate`) + deterministic `ScriptedAgent` for causal testing |
| `engine/scenarios.py` | `baseline` (no agents) and `anthropocene` (scripted polluter/settler, era 1) drivers |
| `engine/run_sim.py` | CLI: `python run_sim.py --ticks 14400 --seed 42 --scenario anthropocene --era 1` |
| `engine/tests.py` | T1–T8 self-checks (see below) — `python tests.py`, must stay green |

### 10.2 Delta model (roadmap §6.1, implemented exactly)
```
final = clamp( base_formula(prev_state − accumulated_delta) + accumulated_delta, range )
accumulated_delta *= (1 − delta_decay) each tick;  |delta| ≤ 0.5 (balance cap)
```
- Base formulas are immutable; agents write only deltas via `apply_delta`/`apply_action` (action matrix from `causal_agent_triggers`), with per-tick attribution (`causal_agent_ids`) and a full audit trail (`delta_audit.csv`).
- Verified: pollution raises equilibrium temperature by exactly δ (probe: `T = base + 0.5`); deltas decay after pressure stops; deforestation propagates F → Wd → H → soil response; sewage raises `Cw` → vomiting-sickness event.
- Deltas to non-mutable factors are ignored (climate.lux etc. stay agent-proof).

### 10.3 Determinism & outputs
- Same seed → identical state hash + identical event log (test T2). Different seed → different world.
- Outputs per run (`output/<scenario>/`): `daily_summary.csv` (per-factor daily mean/min/max/delta_sum — the research dataset), `state_series.csv` (sampled full-resolution series), `events.jsonl` (Layer B, with seeds + causal agents), `delta_audit.csv`, `final_state.json`.

### 10.4 Verified acceptance (28/28, exit 0)
T1 evaluator (assignments/if-bodies/flags/ternary) · T2 determinism · T3 range integrity + no-NaN · T4 pollution delta + decay · T5 deforestation causal chain + regrowth · T6 event triggers/cooldowns/manual events · T7 action matrix + attribution · T8 schema 1.1 + all 54 formulas evaluate.

### 10.5 Phase 1 → Phase 3 handoff
`agents.py` exposes the loop contract; Phase 3 replaces `ScriptedAgent.deliberate()` with an Ollama LLM call. The `on_tick` hook in `World.run` is the agent injection point. Per-agent physiology/psychology factors already accept deltas (mutable) — the same `apply_delta` API an agent uses for the world also drives its own body.

### 10.6 Year-run calibration log (2026-08 — "balance is instrumented, not hoped for")
The first full-year baseline run (525,600 ticks) verified seasonality (temperature sine amplitude ≈ 2×T_amp; storm seasonality) but exposed four defect classes, all fixed in the registry + engine and locked in by new validator invariants:

| Defect | Root cause | Fix | Guard |
|---|---|---|---|
| Grass floor-locked at 0.01 | World too wet (humidity pinned 1.0, soil saturated 342×/yr) → `f(S)` gate closed; `graze=0.01/tick` constant flood | Drier humidity curve; soil water rebalance (rain 0.002→0.005, drain 0.02·(S−0.75)); grass window `f(S,0.15,0.95)`, graze 0.0001 | — |
| Param tuning had no effect | Formulas hard-coded constants (`p_dn = 0.08`) instead of referencing params | Formula rewritten to use `p_up_base/p_up_slope/p_dn_base` params | convention: **all tunables live in `params`** |
| Hypothermia 365/yr, then Tb pinned at range floors | (a) intermediates don't persist across ticks — `shiver` computed but never fed `prod`; (b) `loss` read `T_eff` before assignment; (c) no sweating/heat-dump term | Engine persists last tick's intermediates; formulas reordered assign-before-use; complete thermoregulation (neutral basal 0.085 + shiver 0.04·(35−Tb) + sweat 0.04·(Tb−37.2), loss 0.008·ΔT·clothing) | **V7 validator invariant: no use-before-assign of formula intermediates** (caught 4 real cases incl. `social.gossip_flux` + `social.tension`) |
| Era profiles double-applied | `era_profile` values written as absolute era-0 values (0.5, 0.3, 0.2) but engine multiplies by params base | Convention: params base = era-0 value; `era_profile[0]` ∈ {1.0 (base), 0.0 (tech gate)}; 9 factors normalized, 2 dead gates fixed (`irrig_eff`, `granary_tech` base 0→1) | validator era-profile check |

Post-calibration 30-day baseline: humidity 0.93 (not pinned), soil cycles (7 saturation / 8 drought events), grass 0.95–0.98, fire 0.29→0.37, body temp 36.7–37.4°C, hypothermia 0. All 28 engine tests green; validator 0 errors / 0 warnings.
