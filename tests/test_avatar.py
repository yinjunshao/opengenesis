"""Unit tests for the human-controlled avatar injection subsystem.

Run from the repo root:  python tests/test_avatar.py
"""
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
                 output_dir=tempfile.mkdtemp(prefix="og_av_"))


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


def _spawn(world, **cfg_over):
    from engine.avatar.human_avatar import HumanAvatarConfig, spawn_human_avatar
    cfg = HumanAvatarConfig(**cfg_over)
    aid = spawn_human_avatar(world, cfg)
    return aid, world._avatar_lives[aid]


# ── A1: custom brain config + world-default fallback ──
print("A1. custom credentials / default fallback / trait seed")
w = _world()
w._avatar_default_brain = None  # explicit: no world default
aid, life = _spawn(w, custom_api_endpoint="https://custom.example/v1",
                   custom_api_key="sk-test-1234",
                   model_identifier="human-gpt-9")
check("custom endpoint/key/model applied",
      life.brain.config.brain_type == "remote_api"
      and life.brain.config.endpoint_url == "https://custom.example/v1"
      and life.brain.config.model_identifier == "human-gpt-9"
      and life.brain.config.api_key_encrypted  # obscured, not plaintext
      and "sk-test-1234" not in life.brain.config.api_key_encrypted)
check("custom key never plaintext in config",
      life.brain.config.api_key_encrypted != "sk-test-1234")
check("returns avatar agent_id",
      isinstance(aid, str) and aid.startswith("avatar_"))

from wrapper.schemas import BrainSocketConfig
w2 = _world()
w2._avatar_default_brain = BrainSocketConfig(brain_type="mock")
aid2, life2 = _spawn(w2)   # no custom credentials
check("falls back to world default brain",
      life2.brain.__class__.__name__ == "MockBrain")

w3 = _world()
w3._avatar_default_brain = BrainSocketConfig(brain_type="mock")
aid3, life3 = _spawn(w3, seed_traits_override="abcd1234")
check("seed_traits_override drives traits",
      life3.traits.seed.startswith("abcd1234"))
aid4, life4 = _spawn(w3)   # no override
check("default trait seed derived (not the override)",
      life4.traits.seed != life3.traits.seed and len(life4.traits.seed) >= 8)
check("invalid override ignored (falls back to derived)",
      len(_spawn(w3, seed_traits_override="not-hex!")[1].traits.seed) >= 8
      and _spawn(w3, seed_traits_override="not-hex!")[1].traits.seed
      != "not-hex!")
w._close_logs(); w2._close_logs(); w3._close_logs()

# ── A2: avatar ticks like a native agent ──
print("A2. avatar behaves identically to natives")
w = _world()
w._avatar_default_brain = BrainSocketConfig(brain_type="mock")
pool = _pool(w)
aid, av_life = _spawn(w)
pool.append(av_life)               # worker appends avatar to the pool
_run(w, pool, 15)
check("avatar processed ticks",
      av_life.stats.ticks_processed == 15,
      str(av_life.stats.ticks_processed))
check("avatar memory accretes like natives",
      len(av_life.memory.short_term) == len(pool[0].memory.short_term) > 0)
check("avatar public state registered",
      aid in av_life._context.agents_public)
check("avatar position advanced (same rules)",
      av_life.runtime.position != {"x": 0.0, "y": 0.0})
check("avatar alive after 15 ticks", av_life.runtime.alive)
# same failure feedback as natives: gather at a nonexistent target
from wrapper.schemas import ActionKind, AgentAction
out = None
for ag in pool:
    if ag.agent_id == aid:
        out = ag._resolve_subsystem_action(
            AgentAction(kind=ActionKind.HARVEST, target_id=None,
                        parameters={"action": "gather",
                                    "target": "nonexistent_rock_9",
                                    "resource": "flint"}),
            w, 15)
check("avatar gets resolver failure feedback (no god-mode)",
      out is not None
      and ("rejected" in str(out) or "error" in str(out).lower()
           or "not found" in str(out).lower()),
      str(out)[:90])
w._close_logs()

# ── A3: manual despawn ──
print("A3. manual despawn")
from engine.avatar.human_avatar import despawn_human_avatar
w = _world()
w._avatar_default_brain = BrainSocketConfig(brain_type="mock")
pool = _pool(w)
aid, av_life = _spawn(w)
pool.append(av_life)
_run(w, pool, 3)
check("despawn removes from registry + context",
      despawn_human_avatar(w, aid)
      and aid not in w._avatar_lives
      and aid not in av_life._context.agents_public)
check("despawn of unknown id returns False",
      not despawn_human_avatar(w, "avatar_nope"))
run_before = len(pool)
pool.remove(av_life)               # worker removes the lifecycle from pool
_run(w, pool, 3)
check("sim continues without the despawned avatar",
      len(pool) == run_before - 1
      and all(ag.runtime.alive for ag in pool))
w._close_logs()

# ── A4: auto-despawn on death ──
print("A4. auto-despawn on death (no god-mode revival)")
from api.simulation_worker import SimulationWorker
w = _world()
w._avatar_default_brain = BrainSocketConfig(brain_type="mock")
pool = _pool(w)
worker = SimulationWorker()
worker._world = w
worker._pool = pool
worker._avatar_ids = set()
aid, av_life = _spawn(w)
pool.append(av_life)
worker._avatar_ids.add(aid)
_run(w, pool, 2)
check("avatar alive pre-kill", av_life.runtime.alive)
# simulate in-sim death via the REAL death path (event + unregister + pop)
av_life._die(w, w.tick, "conflict")
check("avatar dead after _die", not av_life.runtime.alive)
_run(w, pool, 2)
worker._despawn_dead_avatars(w)
check("dead avatar auto-despawned from pool + registry",
      av_life not in pool
      and aid not in w._avatar_lives
      and aid not in worker._avatar_ids)
check("native agents untouched by despawn",
      all(ag.agent_id.startswith("smoke_") for ag in pool))
w._close_logs()

# ── A5: API guard + wire ──
print("A5. API guard + wire metadata")
worker2 = SimulationWorker()
worker2.is_running = lambda: False
ok, msg, _aid = worker2.spawn_avatar({})
check("spawn rejected when not running",
      not ok and "not running" in msg, msg)
from api.schemas import TickMessage, SnapshotMessage
tm = TickMessage(tick=1, avatars=["avatar_abc"])
sm = SnapshotMessage(status="idle", avatars=["avatar_abc"])
check("TickMessage + SnapshotMessage carry avatar metadata",
      tm.avatars == ["avatar_abc"] and sm.avatars == ["avatar_abc"])

print(f"\n=== {len(PASS)} passed, {len(FAIL)} failed ===")
if FAIL:
    print("FAILED:", FAIL)
    sys.exit(1)
