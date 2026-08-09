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

# ── A5: admin secret guard (403 fail-closed) ──
print("A5. admin secret guard")
import os as _os
from fastapi import HTTPException as _HE
from api.admin import require_admin
_os.environ["ADMIN_SECRET"] = "test-secret-abc"
class _R:
    def __init__(self, hdr): self.headers = hdr
try:
    require_admin(_R({}))
    check("missing secret → 403", False)
except _HE as e:
    check("missing secret → 403", e.status_code == 403)
try:
    require_admin(_R({"X-Admin-Secret": "wrong"}))
    check("wrong secret → 403", False)
except _HE as e:
    check("wrong secret → 403", e.status_code == 403)
try:
    require_admin(_R({"X-Admin-Secret": "test-secret-abc"}))
    check("correct secret accepted", True)
except _HE:
    check("correct secret accepted", False)
try:
    require_admin(_R({}))
    check("fail-closed when secret unset", False)
except _HE as e:
    pass
_os.environ.pop("ADMIN_SECRET", None)
_os.environ["OPENGENESIS_ADMIN_SECRET"] = "test-secret-abc"
try:
    require_admin(_R({"X-Admin-Secret": "test-secret-abc"}))
    check("fallback OPENGENESIS_ADMIN_SECRET accepted", True)
except _HE:
    check("fallback OPENGENESIS_ADMIN_SECRET accepted", False)
_os.environ.pop("OPENGENESIS_ADMIN_SECRET", None)

# ── A6: soft influence — injected as observation, consumed in one tick ──
print("A6. soft influence (one tick, agent may resist)")
w, pool, worker = _worker_with_sim()
ok6, msg6 = worker.inject_agent_influence(
    "smoke_000", "soft", "A strange purple light flickers to the north.")
check("soft influence accepted", ok6, msg6)
check("influence queued on agent", pool[0]._admin_influence is not None)
_run(w, pool, 1)
chat = pool[0].chat_history
check("soft text appears in the next prompt",
      any("purple light flickers" in m.get("content", "")
          for m in chat), str(chat[-1].get("content", "")[:80]))
check("soft influence consumed after one tick",
      pool[0]._admin_influence is None)
_run(w, pool, 1)
newest = [m for m in pool[0].chat_history if m.get("role") == "user"][-1]
check("soft text NOT re-injected in later prompts",
      "purple light flickers" not in newest.get("content", ""))
w._close_logs()

# ── A7: compel — top-level one-tick directive + immutable audit ──
print("A7. compel influence (debug only, one tick, audited)")
w, pool, worker = _worker_with_sim()
ok7, msg7 = worker.inject_agent_influence(
    "smoke_000", "compel", "Walk north exactly 20 metres.")
check("compel accepted", ok7, msg7)
audit = [e for e in w.events if e.get("event_type") == "admin.audit"]
check("compel audited in world event log", len(audit) == 1, str(len(audit)))
check("audit carries action/mode/hash",
      "action=agent_influence" in audit[0].get("narrative", "")
      and "mode=compel" in audit[0].get("narrative", "")
      and "prompt_hash=" in audit[0].get("narrative", ""),
      audit[0].get("narrative", ""))
check("audit does NOT leak raw prompt by default",
      "Walk north" not in audit[0].get("narrative", ""))
_run(w, pool, 1)
chat = pool[0].chat_history
last_user = [m for m in chat if m.get("role") == "user"][-1]
check("compel directive at TOP of next prompt",
      last_user.get("content", "").startswith(
          "[ADMIN COMPEL DIRECTIVE — SIMULATION DEBUG ONLY]"),
      last_user.get("content", "")[:60])
check("compel consumed after one tick",
      pool[0]._admin_influence is None)
_run(w, pool, 1)
newest = [m for m in pool[0].chat_history if m.get("role") == "user"][-1]
check("compel directive NOT re-injected in later prompts",
      "[ADMIN COMPEL DIRECTIVE" not in newest.get("content", ""))
check("invalid influence mode rejected",
      not worker.inject_agent_influence("smoke_000", "brainwash", "x")[0])
check("unknown agent rejected",
      not worker.inject_agent_influence("nope_999", "soft", "x")[0])
w._close_logs()

# ── A8: admin kill + inspect ──
print("A8. kill + inspect")
w, pool, worker = _worker_with_sim()
ok8, msg8 = worker.kill_agent("smoke_000")
check("admin kill accepted", ok8, msg8)
check("agent dead after kill",
      getattr(pool[0].runtime, "alive", True) is False)
dump = worker.inspect_agent("smoke_001")
check("inspect returns full dump",
      dump is not None and "vitals" in dump and "inventory" in dump
      and "memory" in dump and "sleeping" in dump)
check("inspect unknown agent → None", worker.inspect_agent("x999") is None)
w._close_logs()

# ── A9: user list / delete (store-level) ──
print("A9. user list/delete")
import tempfile as _tf
from api.auth.user_store import UserStore
db = _tf.mktemp(prefix="og_adm_", suffix=".db")
st = UserStore(db_path=db)
ok9, _ = st.register("adminuser", "password123")
u = st.get_user(1) if ok9 else None
check("user registered", ok9 and u is not None)
lst = st.list_users()
check("list_users returns the user with credits + agent ids",
      len(lst) == 1 and lst[0]["username"] == "adminuser"
      and "agent_ids" in lst[0] and "tier" in lst[0], str(lst))
st.record_user_agent(1, "avatar_0001", "seed7", "abc")
check("agents_of_user", st.agents_of_user(1) == ["avatar_0001"])
check("delete_user removes account", st.delete_user(1) is True)
check("user gone after delete", st.get_user(1) is None
      and st.list_users() == [])

# ── A10: world-config schema (the 422 fix) ──
print("A10. world-config schema validation")
from api.schemas import StartRequest  # noqa: E402
from pydantic import ValidationError  # noqa: E402
try:
    StartRequest(ticks_limit=2_000_000)
    check("ticks_limit 2,000,000 accepted (admin default — was 422)",
          True)
except ValidationError:
    check("ticks_limit 2,000,000 accepted (admin default — was 422)", False)
try:
    StartRequest(ticks_limit=2_000_001)
    check("ticks_limit above cap rejected", False)
except ValidationError:
    check("ticks_limit above cap rejected", True)
try:
    StartRequest(biome="lush", resource_abundance=2.5,
                 fauna_abundance=1.4, sea_level=3.0, amplitude=1.8)
    check("full world-config payload validates", True)
except ValidationError as e:
    check("full world-config payload validates", False, str(e)[:80])
try:
    StartRequest(biome="volcano")
    check("unknown biome rejected", False)
except ValidationError:
    check("unknown biome rejected", True)

# ── A11: world-config wiring + determinism (real start path) ──
print("A11. world-config wiring + determinism")
from api.simulation_worker import SimulationWorker  # noqa: E402
import time  # noqa: E402


def _boot_worker(cfg):
    wk = SimulationWorker()
    ok, msg = wk.start_simulation(cfg)
    assert ok, msg
    dl = 0
    while (wk._world is None or wk._ctx is None
           or not wk._ctx.terrain.world_config) and dl < 600:
        time.sleep(0.05)
        dl += 1
    return wk


w1 = _boot_worker({"ticks_limit": 500, "world_seed": 99, "biome": "lush",
                   "resource_abundance": 2.0, "fauna_abundance": 1.5,
                   "sea_level": 2.5, "amplitude": 1.4})
check("start honours world_seed",
      int(getattr(w1._world, "seed", 0)) == 99)
check("start applies world_config to the terrain",
      w1._ctx is not None
      and w1._ctx.terrain.world_config.get("biome") == "lush"
      and w1._ctx.terrain.world_config.get("resource_abundance") == 2.0)
wl = w1.world_list()
check("world_list reports the active config",
      len(wl) == 1 and wl[0]["seed"] == 99
      and wl[0]["config"].get("biome") == "lush"
      and wl[0]["config"].get("amplitude") == 1.4, str(wl)[:140])
z_lush = w1._ctx.terrain.ground_z(12.5, 7.25)
w1.stop_simulation()
w2 = _boot_worker({"ticks_limit": 500, "world_seed": 99, "biome": "lush",
                   "resource_abundance": 2.0, "fauna_abundance": 1.5,
                   "sea_level": 2.5, "amplitude": 1.4})
check("same (seed, config) → identical terrain (deterministic)",
      w2._ctx.terrain.ground_z(12.5, 7.25) == z_lush,
      f"{z_lush} vs {w2._ctx.terrain.ground_z(12.5, 7.25)}")
w2.stop_simulation()
w3 = _boot_worker({"ticks_limit": 500, "world_seed": 99, "biome": "lush",
                   "resource_abundance": 2.0, "fauna_abundance": 1.5,
                   "sea_level": 2.5, "amplitude": 2.2})
check("different amplitude → different relief (tuning works)",
      w3._ctx.terrain.ground_z(12.5, 7.25) != z_lush,
      f"{z_lush} vs {w3._ctx.terrain.ground_z(12.5, 7.25)}")
w3.stop_simulation()

print(f"\n=== {len(PASS)} passed, {len(FAIL)} failed ===")
if FAIL:
    print("FAILED:", FAIL)
    sys.exit(1)
print("ALL GREEN")
