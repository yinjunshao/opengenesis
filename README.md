# OpenGenesis

Seed-deterministic, replayable, physics & ecology driven multi-agent civilization simulation engine.

## 1. Project Overview

### 1.1 Introduction

OpenGenesis is a seed-deterministic, replayable, physics & ecology driven multi-agent civilization simulation engine. Unlike traditional scripted AI simulations, this engine only enforces low-level physical, ecological, physiological, and social dynamical rules. All high-level civilization content — culture, laws, religion, customs, governance, and narrative — is entirely invented, evolved, and inherited by LLM-based autonomous agents.

The engine implements a complete closed-loop simulation pipeline: raw natural ecology → individual agent survival → group formation → trade economy → inter-group conflict → long-term civilization evolution. It supports deterministic seed replay, state snapshot persistence, full-stack visualization, and research-grade data export, serving as an open sandbox for social simulation, artificial life, and multi-agent system research.

### 1.2 Core Features

- **Fully deterministic simulation**: No global true randomness. All stochastic behaviors are derived via MD5 hashing of world seed + tick timestamp + module salt, enabling 100% identical replayability.
- **Layered simulation architecture**: Low-level engine hard rules constrain physical and social dynamics; high-level cultural semantics are fully LLM-autonomous.
- **Complete ecological simulation stack**: Seasonal climate cycles, terrain biomass dynamics, wildlife populations, stochastic natural disasters, and zoonotic disease transmission with full cross-system linkage.
- **Full social evolution system**: Proximity-based group band formation, cohesion/tension/stratification dynamics, territory overlap logic, resource-driven inter-group conflict, and voluntary agent trade economies.
- **Human avatar integration**: Users can spawn playable human agents with custom API keys and models; avatars follow identical simulation rules as native AI agents with no god-mode privileges.
- **Research-grade persistence**: GZIP compressed world snapshot save/load, tick-perfect state rollback, and structured event/snapshot data export for academic reproducibility.
- **Full-stack visualization**: Lightweight 2D Canvas frontend with toggleable overlays for biomass, hazards, group territories, conflict zones, and active trade links.
- **Anti-lock fault tolerance**: Infinite action-loop circuit breakers, explicit failure feedback for all invalid actions, and robust parsing for malformed LLM outputs to prevent simulation freezes.

### 1.3 Tech Stack

- **Backend**: Python 3.10+, FastAPI, Pydantic, WebSocket streaming
- **Simulation Core**: Custom tick-driven loop architecture, SCC feedback factor system, seed-deterministic pseudo-random engine
- **AI Layer**: Generic BrainSocket abstraction, compatible with OpenRouter, DeepSeek, and most open/closed LLM APIs
- **Frontend**: Vanilla Canvas JavaScript, framework-free lightweight visualization
- **Testing Suite**: Full unit test coverage + mock-brain E2E full-stack integration tests (zero token consumption)

### 1.4 Quick Start

**Environment Setup (PowerShell)**

```powershell
$env:PYTHONPATH="D:\OpenGenesis\engine"
$env:OPENROUTER_API_KEY="your-api-key-here"
```

**Launch Backend Server**

```bash
python -m api.main
```

Or use the Windows launcher (sets PYTHONPATH, starts the backend, opens the
browser):

```bat
start_opengenesis.bat
```

**Open Visualization Canvas**

- Production landing page: http://127.0.0.1:8000/ (spectate, register/login, portals)
- Debug canvas view: http://127.0.0.1:8000/static/canvas.html
- Researcher portal: http://127.0.0.1:8000/static/researcher.html
- E2E self-test mode: http://127.0.0.1:8000/static/canvas.html?e2e=1

**Run Full-Stack Integration Test**

```bash
python tests/e2e_sim_harness.py
```

### 1.5 Project Directory Structure

```
OpenGenesis/
├── engine/                # Core simulation engine
│   ├── avatar/            # Human avatar subsystem
│   ├── climate/           # Seasonal & climate factor system
│   ├── ecology/           # Terrain biomass & ecological cycles
│   ├── disasters/         # Stochastic weather hazard subsystem
│   ├── fauna/             # Wildlife state machine & population logic
│   ├── pathogens/         # Disease & infection transmission system
│   ├── social/            # Groups, conflict resolution, trade mechanics
│   ├── persistence/       # Deterministic snapshot save/load system
│   ├── simulation/        # Lifecycle tick logic & action resolvers
│   ├── spatial/           # Spatial coordinates, perception, terrain logic
│   └── wrapper/           # BrainSocket, model adaptation & memory management
├── api/                   # FastAPI routes, WebSocket workers & schemas
│   └── static/            # Frontend Canvas visualization assets
├── tests/                 # Full unit test suite + E2E integration harness
└── .gitignore
```

## 2. Architecture Design Manual

### 2.1 Layered Architecture

OpenGenesis adopts a strictly decoupled layered architecture, completely separating LLM narrative logic from deterministic physical simulation:

1. **Presentation Layer**: 2D Canvas rendering, real-time WebSocket state streaming, frontend E2E self-validation
2. **Service Layer**: FastAPI endpoints, simulation worker orchestration, snapshot management, avatar scheduling
3. **Simulation Core Layer**: Tick-driven iterative computation of all physical, ecological, and social hard rules
4. **AI Cognition Layer**: BrainSocket interface, long/short-term memory, perception generation, action output & failure feedback

### 2.2 Fixed Tick Execution Order (Lifecycle Contract)

Every simulation tick follows a fixed, verified execution sequence to guarantee valid cross-system dependencies:

```
Climate update → Biomass iteration → Wildlife update → Hazard evaluation →
Social group iteration → Conflict resolution → Trade processing →
Pathogen update → Agent physiology tick → Global state broadcast
```

All cross-system couplings (disaster-induced social tension, resource scarcity driving conflict, grazing depleting biomass) rely on this stable tick-order contract.

### 2.3 Determinism Mechanism

The engine contains zero global random functions. All probabilistic outcomes, spatial offsets, and behavioral variations are generated via MD5(world_seed + current_tick + module_salt), ensuring identical world state and timeline replay for matching seeds and tick sequences.

### 2.4 Memory & Anti-Stall Feedback System

- All failed agent actions (invalid gathering, out-of-range targets, missing resources, malformed parameters) produce explicit non-silent failure states
- Structured failure reasons are injected into agent short-term memory to guide LLM policy adjustment
- Built-in loop breaker: 3 consecutive identical invalid actions trigger automatic strategy correction prompts to eliminate infinite token-wasting loops

### 2.5 Public / Private State Isolation

- **Public State**: Position, visual traits, group affiliation, observable status — visible to other agents and the frontend
- **Private State**: Agent memory, detailed physiology, temperament, LLM session context — strictly private, never exposed over wire or snapshots

## 3. API Reference Manual

### 3.1 Simulation Control Endpoints

| Endpoint | Method | Description |
| --- | --- | --- |
| `/api/start` | POST | Start simulation with configurable tick limits and brain parameters |
| `/api/stop` | POST | Halt active simulation |
| `/api/status` | GET | Current simulation status |
| `/api/snapshot` | GET | Full structured world snapshot for research export |
| `/api/report` | GET | Aggregate audit report (smoke report schema) |

### 3.2 Persistence Endpoints

| Endpoint | Method | Description |
| --- | --- | --- |
| `/api/world/save` | POST | Export full GZIP-compressed world snapshot |
| `/api/world/load` | POST | Restore world from snapshot (rejected if simulation is running) |
| `/api/world/saves` | GET | List all available local save snapshots |

### 3.3 Human Avatar Endpoints

| Endpoint | Method | Description |
| --- | --- | --- |
| `/api/avatar/spawn` | POST | Spawn human-controlled agent with custom API key, model ID, and trait seed override |
| `/api/avatar/despawn` | POST | Remove existing human avatar from the world |

### 3.5 Accounts, Tiers & Credits (prototype — no real billing)

| Endpoint | Method | Description |
| --- | --- | --- |
| `/api/auth/register` | POST | Create an account (SQLite prototype store) |
| `/api/auth/login` | POST | Login → session token |
| `/api/auth/me` | GET | Session validation + tier/plan/credit summary |
| `/api/auth/logout` | POST | Invalidate session |
| `/api/user/agent/spawn` | POST | Spawn a user-owned agent; spends character-building credits when tuning spawn-time traits |
| `/api/user/profile` | GET | Character credit balance + ledger |
| `/api/researcher/plans` | GET | Research plan definitions (Free/Standard/Pro) |
| `/api/researcher/worlds` | GET | Available world instances + snapshots |
| `/api/researcher/monitor` | POST/DELETE | Select/clear chunks for live observation (per-chunk-per-sim-minute credit cost) |
| `/api/researcher/balance` | GET | Observation credits, costs, active monitor chunks |
| `/api/researcher/ledger` | GET | Observation credit consumption history |
| `/api/researcher/chunks` | GET | Per-chunk entity counts for the monitoring grid |
| `/api/researcher/export` | POST | Download a completed-run snapshot — always free |

Payment fields (provider / external ref / status) are schema stubs only —
no payment gateway is integrated in this iteration. Tiers/credits gate
*extra capabilities* (character tuning, live research monitoring); basic
spectate and bring-your-own-agent stay unrestricted. Completed-run snapshot
exports never consume observation credits.

### 3.4 Real-Time Streaming Endpoint

| Endpoint | Description |
| --- | --- |
| `WS /ws` | WebSocket stream for per-tick delta updates, event logs, and entity state changes |

Clients send camera `viewport` bounds to subscribe to the intersecting
120 m chunks; the broadcaster culls entities outside the subscribed chunks
per client (server state untouched). Clients without a viewport still
receive the full payload (backward compatible). A "Full world (debug)"
toggle on the canvas disables chunk culling for local testing.

## 4. Research User Guide

### 4.1 Research Core Advantages

OpenGenesis is purpose-built for humanities and social simulation research: auditable rules, replayable processes, isolatable variables, exportable data. It eliminates the black-box, non-reproducible limitations of traditional narrative AI simulations.

### 4.2 Standard Research Workflow

1. Lock a fixed world seed and initialize simulation
2. Run simulation to target tick checkpoints and save snapshots
3. Export structured event logs, social metrics, ecological trends, and economic data
4. Shut down and reload snapshots to verify zero state drift and perfect replay
5. Run controlled variable-isolation experiments (climate variance, resource scarcity, social tension offsets)

### 4.3 Exportable Research Metrics

- **Ecological Metrics**: Biomass time series, seasonal fluctuation, hazard frequency, wildlife population boom/decline
- **Individual Agent Metrics**: Physiology trends, injury/disease/mortality logs, resource acquisition, decision-making traces
- **Social Metrics**: Group birth/dissolution rate, cohesion/tension evolution, conflict frequency, trade network topology
- **Event Metrics**: Full validated event dataset for disasters, pathogens, conflicts, trades, and ecological shifts

### 4.4 Reproducibility Guarantees

- Identical seeds produce identical terrain, climate, hazards, fauna behavior, and social evolution timelines
- Snapshot reloads preserve full world state with zero tick-level drift
- All system events carry validation status for academic data cleaning and credibility auditing

## 5. Complete System Capability Checklist (Feature-Final)

The OpenGenesis core engine is 100% feature-complete with all test suites and E2E harness fully green:

1. **AI Brain Socket layer**: multi-model compatibility, memory pruning, malformed output tolerance, infinite-loop prevention
2. **Agent lifecycle system**: seed-based congenital traits, aging, injury, immunity, hunger/thirst/fatigue physiology
3. **Resource system**: gathering, crafting, item spoilage, inventory management, parameter validation, explicit failure feedback
4. **Ecology system**: seasonal cycles, precipitation/humidity modulation, biomass growth/depletion, drought stress, agent foraging
5. **Wildlife system**: predation, grazing, migration, population hysteresis, zoonotic transmission, hazard flee behavior
6. **Disaster system**: wildfire, flood, severe storms; terrain damage, biomass modification, agent/fauna stress penalties
7. **Pathogen system**: contact transmission, zoonotic exposure, symptom progression, recovery/mortality resolution
8. **Social group system**: proximity-based band formation, cohesion/tension/stratification dynamics, full lifecycle management, LLM-owned shared knowledge
9. **Conflict system**: scarcity/territory/tension triggered skirmishes, violent resolution (casualties/territory/resource seizure) + negotiated truce pathways
10. **Trade system**: voluntary agent barter, inventory validation, proposal expiry, rejection feedback, cohesion-based success weighting
11. **Persistence system**: lossless full-state snapshot save/load, post-restart determinism, cognitive memory reconstruction
12. **Human avatar system**: custom model/key support, equal simulation rules, mortality, full civilization participation
13. **Observation & visualization system**: multi-layer overlays, real-time WebSocket streaming, research-grade snapshot exports
14. **Regression safety system**: full unit test coverage + zero-failure E2E integration harness to prevent regressions
