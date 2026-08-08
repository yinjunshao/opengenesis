"""Unit tests for the inter-group conflict resolver subsystem.

Run from the repo root:  python tests/test_conflicts.py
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
    return World(seed=seed, output_dir=tempfile.mkdtemp(prefix="og_cf_"))


def _groups(w, tension=0.8, scarcity_biomass=5.0):
    """Two overlapping, high-tension groups with scarce local biomass."""
    from social.groups import SocialGroupSystem, SocialGroup
    gsys = SocialGroupSystem()
    w._group_system = gsys
    gsys.groups = {
        "band_0": SocialGroup(
            group_id="band_0", created_tick=1,
            member_agent_ids={"a", "b"}, tension=tension,
            territory_bounds={"xmin": 0.0, "ymin": 0.0,
                              "xmax": 64.0, "ymax": 64.0}),
        "band_1": SocialGroup(
            group_id="band_1", created_tick=1,
            member_agent_ids={"c", "d"}, tension=tension,
            territory_bounds={"xmin": 15.0, "ymin": 0.0,
                              "xmax": 80.0, "ymax": 64.0}),
    }
    w.fauna_biomass = {(0, 0): scarcity_biomass}  # inside both territories
    return gsys


def _conflicts(w, config=None, seed_str="conflict0"):
    from social.conflict import ConflictSystem, ConflictConfig
    sys_ = ConflictSystem(config=config or ConflictConfig(), seed_str=seed_str)
    w._conflict_system = sys_
    w._conflict_config = sys_.cfg
    return sys_


def _cfg(**over):
    from social.conflict import ConflictConfig
    base = dict(base_spawn_prob_per_tick=1.0,
                resolution_prob_per_tick=1.0, min_duration_ticks=0)
    base.update(over)
    return ConflictConfig(**base)


# ── C1: spawn conditions + determinism ──
print("C1. spawn only under state conditions; deterministic timeline")
w1, w2 = _world(42), _world(42)
_groups(w1); _groups(w2)
s1, s2 = _conflicts(w1, _cfg()), _conflicts(w2, _cfg())
w1.tick = 1; s1.step(w1); s2.step(w2)
check("conflict spawned under high tension + overlap + scarcity",
      "conflict_001" in s1.conflicts, f"{list(s1.conflicts)}")
c = s1.conflicts["conflict_001"]
check("trigger factors recorded",
      {"scarcity_score", "territory_overlap", "group_tension"}
      <= set(c.trigger_factors)
      and c.trigger_factors["territory_overlap"] >= 0.25,
      str(c.trigger_factors))
check("involved agents = both groups' members",
      c.involved_agent_ids == {"a", "b", "c", "d"})
check("same seed → identical conflict (attacker/defender/factors)",
      (s1.conflicts["conflict_001"].attacker_group_id,
       s1.conflicts["conflict_001"].trigger_factors)
      == (s2.conflicts["conflict_001"].attacker_group_id,
          s2.conflicts["conflict_001"].trigger_factors))
ev = [e.get("event_type") for e in w1.events]
check("social.conflict.spawned emitted + validator-ok",
      "social.conflict.spawned" in ev
      and all(e.get("event_validation", {}).get("status") == "ok"
              for e in w1.events))
# no-spawn gate: low tension + no scarcity + no overlap
w3 = _world(42)
from social.groups import SocialGroup, SocialGroupSystem
gsys = SocialGroupSystem()
w3._group_system = gsys
gsys.groups = {
    "band_0": SocialGroup(group_id="band_0", created_tick=1,
                          member_agent_ids={"a", "b"}, tension=0.2,
                          territory_bounds={"xmin": 0.0, "ymin": 0.0,
                                            "xmax": 30.0, "ymax": 30.0}),
    "band_1": SocialGroup(group_id="band_1", created_tick=1,
                          member_agent_ids={"c", "d"}, tension=0.2,
                          territory_bounds={"xmin": 200.0, "ymin": 0.0,
                                            "xmax": 240.0, "ymax": 30.0}),
}
w3.fauna_biomass = {(0, 0): 40.0}
s3 = _conflicts(w3, _cfg(base_spawn_prob_per_tick=0.0))
for t in range(1, 6):
    w3.tick = t
    s3.step(w3)
check("no conflict without tension/scarcity/overlap",
      len(s3.conflicts) == 0)
w1._close_logs(); w2._close_logs(); w3._close_logs()

# ── C2: violent resolution ──
print("C2. violent resolution: casualties, territory shift, seizure")
w = _world(42)
_groups(w)
s = _conflicts(w, _cfg(truce_prob=0.0))
from simulation.schemas import WorldObject
from crafting.craft_resolver import make_item
wobjs = {
    "o1": WorldObject(uid="o1",
                      item=make_item(kind="flint", display_name="flint",
                                     visual_descriptor="flint", weight=0.5),
                      position={"x": 30.0, "y": 30.0, "z": 1.0},
                      placed_by="a", placed_tick=1),
    "o2": WorldObject(uid="o2",
                      item=make_item(kind="timber", display_name="timber",
                                     visual_descriptor="timber", weight=2.0),
                      position={"x": 90.0, "y": 90.0, "z": 1.0},
                      placed_by="a", placed_tick=1),
}
w.tick = 1
s.step(w, world_objects=wobjs)
c = s.conflicts["conflict_001"]
gb = w._group_system.groups["band_1"]
def_bounds_before = dict(gb.territory_bounds)
w.tick = 2
s.step(w, world_objects=wobjs)
check("conflict resolved violently",
      c.status.value == "resolved_violence" and c.resolve_tick == 2,
      c.status.value)
check("casualties bookkeeping non-empty",
      len(s.casualties) >= 1, f"{len(s.casualties)} casualties")
check("injury values positive",
      all(rec["injury"] > 0 for rec in s.casualties.values()),
      str(s.casualties))
check("defender territory shrank",
      gb.territory_bounds["xmin"] > def_bounds_before["xmin"],
      f"{def_bounds_before['xmin']} → {gb.territory_bounds['xmin']}")
check("resource seized into attacker territory",
      wobjs["o1"].position["x"] <= 40.0,
      f"o1 moved to {wobjs['o1'].position}")
check("object outside conflict untouched", "o2" in wobjs
      and wobjs["o2"].position["x"] == 90.0)
d = s.pending_deltas[-1]
check("resolution delta recorded",
      d.resolution == "resolved_violence" and d.casualties
      and d.territory_shift is not None and d.resources_seized)
check("violent_resolution event emitted",
      any(e.get("event_type") == "social.conflict.violent_resolution"
          for e in w.events))
w._close_logs()

# ── C3: negotiated truce ──
print("C3. negotiated truce: zero casualties")
w = _world(42)
_groups(w)
s = _conflicts(w, _cfg(truce_prob=1.0))
w.tick = 1
s.step(w)
c = s.conflicts["conflict_001"]
w.tick = 2
s.step(w)
check("conflict resolved via truce",
      c.status.value == "negotiated_truce", c.status.value)
check("truce has zero forced casualties", len(s.casualties) == 0,
      str(s.casualties))
d = s.pending_deltas[-1]
check("truce delta: no casualties, no territory shift",
      d.resolution == "negotiated_truce" and not d.casualties
      and d.territory_shift is None)
check("truce event emitted",
      any(e.get("event_type") == "social.conflict.truce" for e in w.events))
w._close_logs()

# ── C4: disbanded when a group dissolves ──
print("C4. disbanded on group dissolution")
w = _world(42)
_groups(w)
s = _conflicts(w, _cfg(resolution_prob_per_tick=0.0))  # never auto-resolves
w.tick = 1
s.step(w)
c = s.conflicts["conflict_001"]
del w._group_system.groups["band_1"]  # group dissolves
w.tick = 2
s.step(w)
check("conflict disbanded",
      c.status.value == "disbanded" and c.resolve_tick == 2,
      c.status.value)
check("disbanded event emitted",
      any(e.get("event_type") == "social.conflict.disbanded"
          for e in w.events))
w._close_logs()

# ── C5: perception conflict text ──
print("C5. perception reflects active conflict")
from simulation.context import get_context
from simulation.schemas import AgentRuntimeState
from spatial.terrain import TerrainChunkSystem
w = _world(42)
_groups(w)
s = _conflicts(w, _cfg(resolution_prob_per_tick=0.0))
w.tick = 1
s.step(w)
ctx = get_context(w)
ctx.terrain = TerrainChunkSystem(seed=77)
rt = AgentRuntimeState(position={"x": 10.0, "y": 10.0})
obs = ctx.ensure_perception().perceive(
    "a", w, rt, ctx.world_objects, ctx.agents_public,
    structures=ctx.structures, research=ctx.ensure_research(),
    terrain=ctx.terrain, native=ctx.collect_native({"x": 10, "y": 10},
                                                   radius=45))
check("member sees active-conflict text",
      "is in active conflict with" in obs, obs[:160])
w._close_logs()

# ── C6: orchestrator + wire ──
print("C6. orchestrator context + wire")
w = _world(42)
_groups(w)
s = _conflicts(w, _cfg(resolution_prob_per_tick=0.0))
w.tick = 1
s.step(w)
from orchestrator.orchestrator import WorldOrchestrator
orch = WorldOrchestrator(max_context_tokens=64)
snap = orch.snapshot(w)
check("orchestrator snapshot has conflicts",
      "conflicts" in snap and snap["conflicts"]
      and snap["conflicts"][0]["conflict_id"] == "conflict_001")
from api.schemas import SnapshotMessage, TickMessage
summary = s.summary(w)
snap_m = SnapshotMessage(status="idle", conflicts=summary)
tick_m = TickMessage(tick=1, conflicts=summary)
check("SnapshotMessage + TickMessage carry conflicts",
      len(snap_m.conflicts) == 1 and len(tick_m.conflicts) == 1
      and snap_m.conflicts[0]["status"] == "active")
w._close_logs()

print(f"\n=== {len(PASS)} passed, {len(FAIL)} failed ===")
if FAIL:
    print("FAILED:", FAIL)
    sys.exit(1)
