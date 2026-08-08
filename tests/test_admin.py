"""Unit tests for the persistent always-on world subsystem.

Covers the worker-level mechanics (the HTTP admin-guard surface is covered
by the updated e2e harness): auto-boot config, admin reset, boot-from-
snapshot loading, and owner-session suspension (dormant agents).

Run from the repo root:  python tests/test_admin.py
"""
import gzip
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


def _world(seed=7):
    from world import World
    return World(seed=seed, era=1,
                 output_dir=tempfile.mkdtemp(prefix="og_adm_"))


def _pool(world, n=2):
    from wrapper.lifecycle import create_agent
    from wrapper.schemas import BrainSocketConfig, MemoryConfig, \
        PromptBudgetConfig
    pool = []
    for i in range(n):
        pool.append(create_agent(
            agent_id=f"smoke_{i:03d}", world=world,
            brain_cfg=BrainSocketConfig(brain_type="mock"),
            seed_hex=f"c0ffee{i:02d}0000", start_age_ticks=5,
            memory_config=MemoryConfig(),
            prompt_budget=PromptBudgetConfig()))
    return pool


def _run(world, pool, n):
    def hook(ww):
        for ag in pool:
            ag.tick(ww)
    world.run(n, sample_every=999, on_tick=hook)


def _worker_with_sim(seed=7):
    """A worker with a manually constructed world + pool (like _execute)."""
    from api.simulation_worker import SimulationWorker
    w = _world(seed)
    pool = _pool(w)
    worker = SimulationWorker()
    worker._world = w
    worker._pool = pool
    worker._ctx = pool[0]._context
    worker._avatar_ids = set()
    worker._avatar_owners = {}
    worker._connected_users = set()
    worker._loaded = None
    worker._unit_running = True
    worker.is_running = lambda: worker._unit_running  # unit harness flag
    return w, pool, worker


# ── A1: owner-session suspension (dormant agents) ──
print("A1. suspend on disconnect / resume on reconnect")
w, pool, worker = _worker_with_sim()
ok, msg, aid = worker.spawn_avatar({}, owner_id=42)
check("user-owned avatar spawns active",
      ok and worker._avatar_owners[aid] == 42)
av = next(a for a in pool if a.agent_id == aid)
check("avatar active at spawn", not av.suspended)
_run(w, pool, 3)
actions_before = av.stats.actions_submitted
worker.set_user_connected(42, False)          # owner session gone
check("avatar suspended on disconnect", av.suspended is True)
_run(w, pool, 4)
check("dormant avatar makes NO new actions",
      av.stats.actions_submitted == actions_before,
      f"{av.stats.actions_submitted} vs {actions_before}")
dormant = [r for r in av.memory.short_term
           if "dormant" in (r.outcome or "")]
check("dormant ticks recorded in memory", len(dormant) >= 3,
      f"{len(dormant)} dormant records")
check("dormant agent still perceives (observations present)",
      all(r.observation for r in dormant))
worker.set_user_connected(42, True)           # owner reconnects
check("avatar resumes on reconnect", not av.suspended)
_run(w, pool, 3)
check("resumed avatar acts again",
      av.stats.actions_submitted > actions_before)
check("native agents never suspended",
      all(not getattr(a, "suspended", False)
          for a in pool if a.agent_id != aid))
w._close_logs()

# ── A2: admin reset → fresh primordial world ──
print("A2. admin reset")
w, pool, worker = _worker_with_sim(seed=99)
worker._loaded = ("staged", "snapshot")       # simulate a staged snapshot
worker._unit_running = False                  # stopped before reset
cfg_capture = {}
worker.start_simulation = lambda cfg: cfg_capture.update(cfg) or \
    (True, f"started seed {cfg.get('world_seed')}")
started = worker.admin_reset({"ticks_limit": 500, "world_seed": 123})
check("admin reset clears staged snapshot + starts",
      started[0] and worker._loaded is None, started[1])
check("reset passes the configured seed",
      cfg_capture.get("world_seed") == 123, str(cfg_capture))
w._close_logs()

# ── A3: boot-from-snapshot (BOOT_FROM_SNAPSHOT path) ──
print("A3. boot from snapshot path")
from api.auth.user_store import UserStore as _US
w, pool, worker = _worker_with_sim()
# build a real snapshot file via the save path
_run(w, pool, 12)
from persistence.snapshot_io import serialize_world, save_snapshot_file
save_dir = tempfile.mkdtemp(prefix="og_adms_")
sid = save_snapshot_file(serialize_world(w, pool), save_dir)
snap_path = os.path.join(save_dir, f"{sid}.json.gz")
w2, pool2, worker2 = _worker_with_sim()
worker2._unit_running = False   # boot path runs BEFORE start_simulation
ok2, msg2 = worker2.load_world_path(snap_path)
check("boot-from-snapshot loads", ok2 and worker2._world is not None, msg2)
check("snapshot tick restored", worker2._world.tick == 12,
      str(worker2._world.tick))
ok3, msg3 = worker2.load_world_path(os.path.join(save_dir, "missing.gz"))
check("missing snapshot path rejected", not ok3 and "cannot load" in msg3)
w._close_logs(); w2._close_logs()

# ── A4: load rejected while running (admin guard at worker level) ──
print("A4. load guard while running")
w, pool, worker = _worker_with_sim()
worker.is_running = lambda: True
ok4, msg4 = worker.load_world_path(snap_path)
check("load rejected while running", not ok4 and "running" in msg4, msg4)
w._close_logs()

print(f"\n=== {len(PASS)} passed, {len(FAIL)} failed ===")
if FAIL:
    print("FAILED:", FAIL)
    sys.exit(1)
