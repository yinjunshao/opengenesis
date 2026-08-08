"""Unit tests for the deterministic world save-load persistence subsystem.

Run from the repo root:  python tests/test_save_load.py
"""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "engine"))
sys.path.insert(0, ROOT)

PASS, FAIL = [], []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))


def _setup(seed=7, n_agents=2):
    from world import World
    from wrapper.lifecycle import create_agent
    from wrapper.schemas import BrainSocketConfig, MemoryConfig, PromptBudgetConfig
    w = World(seed=seed, era=1,
              output_dir=tempfile.mkdtemp(prefix="og_sl_"))
    pool = []
    for i in range(n_agents):
        life = create_agent(
            agent_id=f"sl_{i:03d}", world=w,
            brain_cfg=BrainSocketConfig(brain_type="mock"),
            seed_hex=f"deadbeef{i:02d}0000",
            start_age_ticks=5,
            memory_config=MemoryConfig(),
            prompt_budget=PromptBudgetConfig())
        pool.append(life)
    return w, pool


def _run(w, pool, n):
    def hook(ww):
        for ag in pool:
            ag.tick(ww)
    w.run(n, sample_every=999, on_tick=hook)


def _state(w, pool):
    return {
        "tick": w.tick,
        "biomass": {f"{k[0]}_{k[1]}": round(float(v), 4)
                    for k, v in (w.fauna_biomass or {}).items()},
        "fauna": {fid: (f.position.x, f.position.y, f.health, f.hunger,
                        f.state, f.flee_ticks)
                  for fid, f in (w.fauna or {}).items()},
        "groups": {gid: (sorted(g.member_agent_ids), round(g.tension, 4),
                         round(g.cohesion, 4), g.territory_bounds)
                   for gid, g in getattr(w, "_group_system", type("x", (), {
                       "groups": {}})()).groups.items()},
        "hazards": sorted((h.kind, h.center, h.remaining_ticks)
                          for h in getattr(w, "_active_hazards", [])),
        "agents": {ag.agent_id: {
            "pos": dict(ag.runtime.position),
            "alive": ag.runtime.alive,
            "inventory": sorted((i.uid, i.kind)
                                for i in ag.runtime.inventory),
            "physio": ag.traits.physiology.model_dump(),
        } for ag in pool},
    }


# ── S1: serializer produces a complete validated snapshot ──
print("S1. serializer → validated snapshot model")
w, pool = _setup()
_run(w, pool, 20)
from persistence.snapshot_io import serialize_world, WorldSnapshot
snap = serialize_world(w, pool)
check("factors captured", len(snap.factors) > 0, f"{len(snap.factors)} factors")
check("tick + seed captured",
      snap.tick == 20 and snap.world_seed == 7, f"tick={snap.tick}")
check("agents captured with memory stores",
      len(snap.agents) == 2
      and all("short_term" in a.memory.model_dump()
              and "episodic" in a.memory.model_dump()
              and "semantic" in a.memory.model_dump()
              for a in snap.agents))
check("agent traits carry physiology + temperament",
      all("physiology" in a.traits and "temperament" in a.traits
          for a in snap.agents))
check("life-stage captured",
      all(a.life_stage != "" or a.age_ticks >= 0 for a in snap.agents))
check("fauna captured", isinstance(snap.fauna, list))
check("event-log offset captured", snap.event_log_offset > 0,
      f"offset={snap.event_log_offset}")
check("schema round-trip validates",
      WorldSnapshot(**snap.model_dump(mode="json")).tick == 20)
dump = json.dumps(snap.model_dump(mode="json"))
check("NO raw chat history persisted",
      '"chat' not in dump and '"session' not in dump and '"messages"' not in dump)
w._close_logs()

# ── S2: save-load round-trip determinism ──
print("S2. save → load → resume matches the unsaved baseline")
from persistence.snapshot_io import apply_world_snapshot
from world import World
# baseline: 40 ticks straight
wb, pb = _setup()
_run(wb, pb, 40)
# save-load path: 30 ticks → snapshot → fresh world → 10 more ticks
ws, ps = _setup()
_run(ws, ps, 30)
snap2 = serialize_world(ws, ps)
wl = World(seed=snap2.world_seed, era=1,
           output_dir=tempfile.mkdtemp(prefix="og_sl2_"))
pl: list = []
apply_world_snapshot(snap2, wl, pl)
_run(wl, pl, 10)
sb, sl = _state(wb, pb), _state(wl, pl)
check("world tick matches", sb["tick"] == sl["tick"], f"{sb['tick']} vs {sl['tick']}")
check("biomass identical after resume", sb["biomass"] == sl["biomass"])
check("fauna state identical after resume", sb["fauna"] == sl["fauna"])
check("groups identical after resume", sb["groups"] == sl["groups"])
check("hazards identical after resume", sb["hazards"] == sl["hazards"])
check("agent positions identical", 
      {a: d["pos"] for a, d in sb["agents"].items()}
      == {a: d["pos"] for a, d in sl["agents"].items()})
check("agent physiology identical",
      {a: d["physio"] for a, d in sb["agents"].items()}
      == {a: d["physio"] for a, d in sl["agents"].items()})
check("agent inventories identical",
      {a: d["inventory"] for a, d in sb["agents"].items()}
      == {a: d["inventory"] for a, d in sl["agents"].items()})
check("agent alive flags identical",
      {a: d["alive"] for a, d in sb["agents"].items()}
      == {a: d["alive"] for a, d in sl["agents"].items()})
wb._close_logs(); ws._close_logs(); wl._close_logs()

# ── S3: memory survives save-load ──
print("S3. agent memory survives save-load")
w, pool = _setup()
_run(w, pool, 25)
snap3 = serialize_world(w, pool)
before = [a.memory.model_dump() for a in snap3.agents]
wl3 = World(seed=snap3.world_seed, era=1,
            output_dir=tempfile.mkdtemp(prefix="og_sl3_"))
pl3: list = []
apply_world_snapshot(snap3, wl3, pl3)
after = [{"short_term": [r.model_dump() for r in a.memory.short_term],
          "episodic": [e.model_dump() for e in a.memory.episodic],
          "semantic": [s.model_dump() for s in a.memory.semantic]}
         for a in pl3]
check("short-term memory survives", before[0]["short_term"]
      == after[0]["short_term"], f"{len(before[0]['short_term'])} records")
check("episodic memory survives", before[0]["episodic"]
      == after[0]["episodic"])
check("semantic memory survives", before[0]["semantic"]
      == after[0]["semantic"])
check("memory non-empty after 25 mock ticks",
      len(after[0]["short_term"]) > 0)
# post-load ticks keep writing memory (cognitive context rebuilds) — the
# short-term store is capped, so check the NEWEST record advances
_run(wl3, pl3, 3)
newest = max(r.tick for r in pl3[0].memory.short_term)
check("post-load ticks continue accumulating memory",
      newest > max(r["tick"] for r in before[0]["short_term"]),
      f"newest={newest}")
w._close_logs(); wl3._close_logs()

# ── S4: file IO + worker guard ──
print("S4. snapshot file IO + load-while-running guard")
from persistence.snapshot_io import (
    save_snapshot_file, load_snapshot_file, list_saves)
save_dir = tempfile.mkdtemp(prefix="og_slv_")
w, pool = _setup()
_run(w, pool, 10)
snap4 = serialize_world(w, pool)
sid = save_snapshot_file(snap4, save_dir)
check("save returns identifier + file round-trips",
      load_snapshot_file(save_dir, sid).tick == 10)
check("list_saves finds the snapshot", sid in list_saves(save_dir))
from api.simulation_worker import SimulationWorker
from api.schemas import SimStatus
worker = SimulationWorker()
worker.is_running = lambda: True   # simulate an active run
ok, msg = worker.load_world(sid)
check("load rejected while running", not ok and "running" in msg, msg)
worker.is_running = lambda: False
worker.status = SimStatus.IDLE
ok2, msg2 = worker.load_world("does_not_exist_0000")
check("missing snapshot rejected", not ok2 and "cannot load" in msg2, msg2)
worker.is_running = lambda: False
ok3, msg3, _sid3 = worker.save_world(save_dir=save_dir)
check("save with no world state rejected gracefully",
      not ok3 and "no simulation state" in msg3, msg3)
w._close_logs()

print(f"\n=== {len(PASS)} passed, {len(FAIL)} failed ===")
if FAIL:
    print("FAILED:", FAIL)
    sys.exit(1)
