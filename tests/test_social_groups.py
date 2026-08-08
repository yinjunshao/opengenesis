"""Unit tests for the lightweight social-group subsystem.

Run from the repo root:  python tests/test_social_groups.py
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


def _world(seed=42):
    from world import World
    return World(seed=seed, output_dir=tempfile.mkdtemp(prefix="og_gr_"))


def _groups(world, config=None, seed_str="groups0"):
    from social.groups import SocialGroupSystem, SocialGroupConfig
    sys_ = SocialGroupSystem(config=config or SocialGroupConfig(),
                             seed_str=seed_str)
    world._group_system = sys_
    world._group_config = sys_.cfg
    return sys_


def _pos(agents):
    return {aid: {"x": float(x), "y": float(y)}
            for aid, (x, y) in agents.items()}


def _run(sys_, world, agents, ticks, start=1):
    """Run `ticks` group steps with a FIXED agent layout (positions static)."""
    for t in range(start, start + ticks):
        world.tick = t
        sys_.step(world, _pos(agents))


# ── G1: deterministic formation ──
print("G1. deterministic formation from repeated proximity")
w1, w2 = _world(42), _world(42)
s1, s2 = _groups(w1), _groups(w2)
agents = {"a": (10.0, 10.0), "b": (12.0, 10.0), "c": (200.0, 200.0)}
_run(s1, w1, agents, 7)
_run(s2, w2, agents, 7)
check("group spawned after 6 proximity ticks",
      "band_0" in s1.groups, f"{list(s1.groups)}")
check("both near agents are members",
      s1.groups["band_0"].member_agent_ids == {"a", "b"},
      str(s1.groups["band_0"].member_agent_ids))
check("distant agent NOT a member", "c" not in s1.groups["band_0"].member_agent_ids)
check("deterministic across same seed",
      [g.member_agent_ids for g in s1.groups.values()]
      == [g.member_agent_ids for g in s2.groups.values()])
ev = [e.get("event_type") for e in w1.events]
check("social.group.spawned emitted",
      "social.group.spawned" in ev, f"{ev[:4]}")
check("spawned event validator-ok",
      all(e.get("event_validation", {}).get("status") == "ok"
          for e in w1.events))
check("territory bounds cover members",
      s1.groups["band_0"].territory_bounds["xmin"] <= 10.0
      and s1.groups["band_0"].territory_bounds["xmax"] >= 12.0)
w1._close_logs(); w2._close_logs()

# ── G2: no interaction → no group ──
print("G2. no group without proximity interaction")
w = _world(42)
s = _groups(w)
_run(s, w, {"a": (0.0, 0.0), "b": (100.0, 100.0)}, 25)
check("no group for distant agents", len(s.groups) == 0,
      f"{list(s.groups)}")
w._close_logs()

# ── G3: join via interaction with a member ──
print("G3. join by interaction inside territory")
w = _world(42)
s = _groups(w)
agents = {"a": (10.0, 10.0), "b": (12.0, 10.0), "c": (200.0, 200.0)}
_run(s, w, agents, 7)  # band_0 = {a, b}
# c moves next to a and lingers → joins after 4 interaction ticks
agents["c"] = (13.0, 10.0)
_run(s, w, agents, 5, start=8)
check("third agent joins the group",
      "c" in s.groups["band_0"].member_agent_ids,
      str(s.groups["band_0"].member_agent_ids))
check("member_join event emitted",
      any(e.get("event_type") == "social.group.member_join"
          for e in w.events))
w._close_logs()

# ── G4: leave after prolonged absence ──
print("G4. leave after prolonged absence")
w = _world(42)
s = _groups(w)
agents = {"a": (10.0, 10.0), "b": (12.0, 10.0)}
_run(s, w, agents, 7)
agents["b"] = (300.0, 300.0)  # far away
_run(s, w, agents, 13, start=8)  # leave_outside_ticks = 12
check("wandering member leaves",
      "b" not in s.groups["band_0"].member_agent_ids,
      str(s.groups["band_0"].member_agent_ids))
check("member_leave event emitted",
      any(e.get("event_type") == "social.group.member_leave"
          for e in w.events))
w._close_logs()

# ── G5: dynamics (hardship / scarcity / interaction) ──
print("G5. cohesion/tension/stratification drift + clamping")
from social.groups import SocialGroupConfig
w = _world(42)
s = _groups(w)
agents = {"a": (30.0, 30.0), "b": (32.0, 30.0)}
_run(s, w, agents, 7)  # formed with default cohesion 0.5 / tension 0.2
g = s.groups["band_0"]
t0, c0 = g.tension, g.cohesion
# hardship: an active weather hazard present
w._active_hazards = ["active"]  # truthy → hardship
_run(s, w, agents, 3, start=8)
check("hardship raises tension", g.tension > t0, f"{t0} → {g.tension}")
# resource scarcity: low biomass inside territory (chunk (0,0) center (32,32))
w.fauna_biomass = {(0, 0): 3.0}
t1 = g.tension
_run(s, w, agents, 2, start=11)
check("scarcity raises tension", g.tension > t1, f"{t1} → {g.tension}")
# positive interaction lifts cohesion (members still within range)
c1 = g.cohesion
w._active_hazards = []
_run(s, w, agents, 3, start=13)
check("interaction lifts cohesion", g.cohesion > c1, f"{c1} → {g.cohesion}")
# clamping: force extreme values
g.tension = 0.999
g.cohesion = 0.001
w._active_hazards = ["active"]
w.fauna_biomass = {(0, 0): 0.0}
_run(s, w, agents, 5, start=16)
check("values clamped to [0,1]",
      0.0 <= g.tension <= 1.0 and 0.0 <= g.cohesion <= 1.0
      and 0.0 <= g.stratification <= 1.0,
      f"t={g.tension} c={g.cohesion} s={g.stratification}")
w._close_logs()

# ── G6: death-removal + dissolve ──
print("G6. death-removal + dissolve")
w = _world(42)
s = _groups(w)
agents = {"a": (10.0, 10.0), "b": (12.0, 10.0)}
_run(s, w, agents, 7)
all_deltas = []


def _run_capture(sys_, world, agents_, ticks, start):
    for t in range(start, start + ticks):
        world.tick = t
        sys_.step(world, _pos(agents_))
        all_deltas.extend(sys_.pending_deltas)


_run_capture(s, w, {"a": (10.0, 10.0)}, 2, 8)   # b dies
check("dead member removed", "b" not in s.groups["band_0"].member_agent_ids)
_run_capture(s, w, {}, 2, 10)                    # a dies → empty → dissolve
check("group dissolves at zero members", "band_0" not in s.groups,
      f"{list(s.groups)}")
check("dissolved event emitted",
      any(e.get("event_type") == "social.group.dissolved" for e in w.events))
removed = [d for d in all_deltas if d.action == "removed"]
check("removed deltas recorded", len(removed) >= 1, f"{len(removed)}")
dissolved = [d for d in all_deltas if d.action == "dissolved"]
check("dissolved delta recorded", len(dissolved) >= 1, f"{len(dissolved)}")
w._close_logs()

# ── G7: perception membership line ──
print("G7. perception reflects membership")
from simulation.context import get_context
from simulation.schemas import AgentRuntimeState
from spatial.terrain import TerrainChunkSystem
w = _world(42)
s = _groups(w)
agents = {"a": (10.0, 10.0), "b": (12.0, 10.0)}
_run(s, w, agents, 7)
ctx = get_context(w)
ctx.terrain = TerrainChunkSystem(seed=77)
rt = AgentRuntimeState(position={"x": 10.0, "y": 10.0})
obs = ctx.ensure_perception().perceive(
    "a", w, rt, ctx.world_objects, ctx.agents_public,
    structures=ctx.structures, research=ctx.ensure_research(),
    terrain=ctx.terrain, native=ctx.collect_native({"x": 10, "y": 10},
                                                   radius=45))
check("member sees membership line",
      "You are a member of band_0 social-group" in obs, obs[:160])
rt2 = AgentRuntimeState(position={"x": 200.0, "y": 200.0})
obs2 = ctx.ensure_perception().perceive(
    "c", w, rt2, ctx.world_objects, ctx.agents_public,
    structures=ctx.structures, research=ctx.ensure_research(),
    terrain=ctx.terrain, native=ctx.collect_native({"x": 200, "y": 200},
                                                   radius=45))
check("non-member sees no membership line",
      "social-group" not in obs2)
w._close_logs()

# ── G8: wire + shared_knowledge (backend never interprets) ──
print("G8. wire summary + shared_knowledge passthrough")
w = _world(42)
s = _groups(w)
_run(s, w, {"a": (10.0, 10.0), "b": (12.0, 10.0)}, 7)
ok = s.add_shared_knowledge(
    "band_0", "Our band honours the river spirits at every full moon.")
check("shared_knowledge stored verbatim (no interpretation)",
      ok and s.groups["band_0"].shared_knowledge
      == ["Our band honours the river spirits at every full moon."])
summary = s.summary(w)
from api.schemas import SnapshotMessage, TickMessage
snap = SnapshotMessage(status="idle", groups=summary)
tickm = TickMessage(tick=1, groups=summary)
check("wire carries bounded group summary",
      len(snap.groups) == 1 and len(tickm.groups) == 1
      and snap.groups[0]["group_id"] == "band_0"
      and snap.groups[0]["member_count"] == 2
      and "shared_knowledge" in snap.groups[0])
w._close_logs()

# ── G9: orchestrator snapshot includes groups ──
print("G9. orchestrator context receives group metadata")
from orchestrator.orchestrator import WorldOrchestrator
w = _world(42)
s = _groups(w)
_run(s, w, {"a": (10.0, 10.0), "b": (12.0, 10.0)}, 7)
orch = WorldOrchestrator(max_context_tokens=64)
snap = orch.snapshot(w)
check("orchestrator snapshot has social_groups",
      "social_groups" in snap and snap["social_groups"]
      and snap["social_groups"][0]["group_id"] == "band_0")
w._close_logs()

print(f"\n=== {len(PASS)} passed, {len(FAIL)} failed ===")
if FAIL:
    print("FAILED:", FAIL)
    sys.exit(1)
