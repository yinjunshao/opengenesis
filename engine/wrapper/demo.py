"""OpenGenesis wrapper — minimal working demo.

Spawns 3 agents from deterministic seeds, attaches MockBrains, runs a limited
simulation, and dumps sample outputs (tick audit logs, memory state, agent state
JSON). No real LLM needed — the MockBrain produces schema-valid responses so
all 11 lifecycle steps are exercised.

Usage:  python -m wrapper.demo  [--ticks 2880 --seed 42 --agents 3]
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from world import World  # noqa: E402
from wrapper.schemas import BrainSocketConfig  # noqa: E402
from wrapper.lifecycle import create_agent  # noqa: E402
from wrapper.brain_socket import MockBrain  # noqa: E402

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "output", "demo")
TICKS_PER_DAY = 1440

AGENT_SEEDS = [
    "a1f7b3c900e4d5118a2b3c4d5e6f7890",
    "b2e8a4d100f5e6229b3c4d5e6f7890a1",
    "c3f9b5e200a6f7330c4d5e6f7890a1b2",
]


def main(ticks=2880, agents=3, seed=42):
    print(f"[demo] spawning {agents} agents, running {ticks} ticks (seed={seed})")
    if not os.path.exists(OUT):
        os.makedirs(OUT, exist_ok=True)

    # ── world ──
    world_out = os.path.join(OUT, "world")
    world = World(seed=seed, era=1, output_dir=world_out)

    # ── agents ──
    agent_pool: list = []
    for i in range(agents):
        ag_id = f"agent_{i:03d}"
        cfg = BrainSocketConfig(brain_type="mock")
        life = create_agent(
            agent_id=ag_id, world=world, brain_cfg=cfg,
            seed_hex=AGENT_SEEDS[i % len(AGENT_SEEDS)],
            start_age_ticks=40 * TICKS_PER_DAY + 1,  # spawn as prime adult
        )
        # load memory if exists (resume)
        life.memory.load()
        agent_pool.append(life)
        print(f"  [{ag_id}] seeded, traits: {life.traits.to_summary()}")

    # ── tick all agents ──
    def on_tick(world):
        for ag in agent_pool:
            ag.tick(world)

    world.run(ticks, sample_every=60, on_tick=on_tick)

    # ── save & report ──
    for ag in agent_pool:
        ag.memory.save()
        stats = ag.stats.to_dict()
        stats_path = os.path.join(OUT, f"{ag.agent_id}_stats.json")
        with open(stats_path, "w", encoding="utf-8") as fh:
            json.dump(stats, fh, indent=2, default=str)
        print(f"  [{ag.agent_id}] ticks={ag.stats.ticks_processed} "
              f"valid={ag.stats.actions_valid} invalid={ag.stats.actions_invalid} "
              f"timeouts={ag.stats.brain_timeouts} drift={ag.stats.drift_events} "
              f"alive={ag.is_alive}")

    # sample audit trail
    for ag in agent_pool[:1]:
        audit_path = os.path.join(LOG_DIR, ag.agent_id, "tick_audit.jsonl")
        if os.path.exists(audit_path):
            lines = [l for l in open(audit_path, encoding="utf-8").read().splitlines() if l]
            print(f"\n  [{ag.agent_id}] audit trail ({len(lines)} records):")
            for line in lines[:5]:
                rec = json.loads(line)
                action_kind = (rec.get("action") or {}).get("kind", "?")
                print(f"    tick {rec['tick']}: valid={rec['valid']} "
                      f"action={action_kind} "
                      f"outcome={rec['outcome'][:50]}")
        break

    print(f"\n[demo] outputs -> {os.path.abspath(OUT)}")
    return agent_pool


LOG_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))), "output", "agents")

if __name__ == "__main__":
    main()
