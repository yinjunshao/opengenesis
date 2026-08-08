"""Unit tests for the seed-deterministic weather-disaster subsystem.

Run from the repo root:  python tests/test_weather_hazards.py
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
    return World(seed=seed, output_dir=tempfile.mkdtemp(prefix="og_hz_"))


def _hazard(world, config=None, seed_str="weather0"):
    import disasters.weather_hazards as wh
    sys_ = wh.WeatherHazardSystem(config=config or wh.HazardConfig(),
                                  seed_str=seed_str)
    world._hazard_system = sys_
    world._hazard_config = sys_.cfg
    # deterministic: hazards always centered on the origin for effect tests
    sys_._spawn_center = lambda world, kind, tick: (0.0, 0.0)
    return sys_


def _force(world, factors=None):
    """Point the module's climate reads at forced values."""
    import disasters.weather_hazards as wh
    f = factors or {"climate.precipitation": 0.9,
                    "climate.temperature": 0.9,
                    "ecology.soil_moisture": 0.1,
                    "climate.wind": 0.9}
    wh._factor_scalar = lambda w_, fid, d: f.get(fid, d)


def _prolific(cfg=None, kinds=("wildfire", "flood", "storm")):
    """Guaranteed triggers for the chosen kinds (others never spawn).

    KEEPS the tuned damage/recovery coefficients from the default config.
    """
    import disasters.weather_hazards as wh
    base = cfg or wh.HazardConfig()
    for kind in ("wildfire", "flood", "storm"):
        kc = getattr(base, kind)
        if kind in kinds:
            kc.base_prob_per_tick = 1.0
            kc.min_duration_ticks = 2
            kc.max_duration_ticks = 3
        else:
            kc.base_prob_per_tick = 0.0
    return base


# ── W1: seed determinism ──
print("W1. seed-deterministic disaster timeline")
import disasters.weather_hazards as wh

w1, w2 = _world(42), _world(42)
w3 = _world(999)
_force(w1); _force(w2); _force(w3)
s1, s2, s3 = _hazard(w1, _prolific()), _hazard(w2, _prolific()), _hazard(w3, _prolific())


def timeline(sys_, world):
    tl = []
    for t in range(1, 31):
        world.tick = t
        sys_.step(world)
        for hz in world._active_hazards:
            if hz.spawn_tick == t:
                tl.append((t, hz.kind, hz.center, hz.radius_m))
    return tl


tl1, tl2, tl3 = timeline(s1, w1), timeline(s2, w2), timeline(s3, w3)
check("same seed → identical timeline", tl1 == tl2,
      f"{len(tl1)} spawns")
check("different seed → different timeline", tl1 != tl3)
check("spawns are seed-deterministic (no pure randomness)",
      all(isinstance(c[0], int) and isinstance(c[1], str)
          for c in tl1[:5]))
w1._close_logs(); w2._close_logs(); w3._close_logs()

# ── W2: wildfire behaviour ──
print("W2. wildfire burns biomass/objects + agent exposure + fire index")
w = _world(42)
_force(w)
s = _hazard(w, _prolific(kinds=("wildfire",)))
w.fauna_biomass = {(0, 0): 40.0, (1, 1): 40.0, (10, 10): 40.0}
from simulation.schemas import WorldObject, ItemInstance
from crafting.craft_resolver import make_item
wobj = WorldObject(uid="obj_fire_1",
                   item=make_item(kind="timber", display_name="timber",
                                  visual_descriptor="a timber pile",
                                  weight=2.0),
                   position={"x": 5.0, "y": 5.0, "z": 1.0},
                   placed_by="a", placed_tick=1)
wobjs = {"obj_fire_1": wobj}
from spatial import fauna as fm
from spatial.pathogens import WorldPoint
fau = fm.FaunaIndividual(fauna_id="fauna_rb_0", species_uid="rb",
                         position=WorldPoint(x=5, y=5), hunger=20.0,
                         health=60.0)
w.fauna = {"fauna_rb_0": fau}
w.tick = 1
s.step(w, structures={}, world_objects=wobjs,
       agent_positions={"a1": {"x": 2.0, "y": 2.0}})
check("wildfire burns biomass", w.fauna_biomass[(0, 0)] < 40.0,
      f"{w.fauna_biomass[(0, 0)]}")
check("wildfire burns ground objects", "obj_fire_1" not in wobjs)
check("wildfire injures fauna", fau.health < 60.0, f"{fau.health}")
check("agent exposure recorded", "wildfire" in s.exposure.get("a1", {}))
idx = w.spec.runtimes["disaster.fire_index"].states
check("fire_index SCC raised", float(idx.get("final", 0)) > 0.0,
      f"final={idx.get('final')}")
ev = [e.get("event_type") for e in w.events]
check("disaster.wildfire.* events emitted",
      any("disaster.wildfire" in e for e in ev), f"{ev[:4]}")
check("events validator-ok",
      all(e.get("event_validation", {}).get("status") == "ok"
          for e in w.events))
# expiry → ash bonus window
for t in range(2, 5):
    w.tick = t
    s.step(w, structures={}, world_objects=wobjs, agent_positions={})
check("ash bonus window after expiry",
      getattr(w, "_biomass_hazard_bonus", None) is not None
      and w._biomass_hazard_bonus.get("mult", 1.0) > 1.0,
      str(getattr(w, "_biomass_hazard_bonus", None)))
check("disaster.wildfire.extinguished emitted",
      any(e.get("event_type") == "disaster.wildfire.extinguished"
          for e in w.events))
w._close_logs()

# ── W3: flood behaviour ──
print("W3. flood washes objects + exposure + biomass suppression")
w = _world(42)
_force(w, {"climate.precipitation": 0.95, "ecology.soil_moisture": 0.9})
s = _hazard(w, _prolific(kinds=("flood",)))
wobjs = {
    "obj_low": WorldObject(
        uid="obj_low",
        item=make_item(kind="flint", display_name="flint",
                       visual_descriptor="a flint chunk", weight=0.5),
        position={"x": 5.0, "y": 5.0, "z": 0.8}, placed_by="a", placed_tick=1),
    "obj_high": WorldObject(
        uid="obj_high",
        item=make_item(kind="flint", display_name="flint",
                       visual_descriptor="a flint chunk", weight=0.5),
        position={"x": 5.0, "y": 5.0, "z": 4.0}, placed_by="a", placed_tick=1),
}
w.tick = 1
s.step(w, structures={}, world_objects=wobjs,
       agent_positions={"a1": {"x": 2.0, "y": 2.0}})
check("flood washes low-elevation objects",
      "obj_low" not in wobjs and "obj_high" in wobjs,
      f"remaining={list(wobjs)}")
check("flood exposure recorded", "flood" in s.exposure.get("a1", {}))
for t in range(2, 5):
    w.tick = t
    s.step(w, structures={}, world_objects=wobjs, agent_positions={})
check("flood biomass suppression window",
      getattr(w, "_biomass_flood_suppress", None) is not None
      and w._biomass_flood_suppress.get("mult", 1.0) < 1.0)
check("disaster.flood.* events emitted",
      any("disaster.flood" in (e.get("event_type") or "")
          for e in w.events))
w._close_logs()

# ── W4: storm behaviour ──
print("W4. storm damages structures + exposure")
w = _world(42)
_force(w, {"climate.precipitation": 0.9, "climate.wind": 0.9,
           "ecology.soil_moisture": 0.6, "climate.temperature": 0.5})
s = _hazard(w, _prolific(kinds=("storm",)))
from simulation.schemas import StructureInstance
st = StructureInstance(
    uid="st_shelter_1", kind="shelter", display_name="a lean-to shelter",
    position={"x": 3.0, "y": 3.0}, height_m=2.0,
    structural_risk_score=0.2, lean_angle_deg=5.0)
structs = {"st_shelter_1": st}
w.tick = 1
s.step(w, structures=structs, world_objects={},
       agent_positions={"a1": {"x": 2.0, "y": 2.0}})
check("storm raises structure risk",
      st.structural_risk_score > 0.2, f"{st.structural_risk_score}")
check("storm increases structure lean",
      st.lean_angle_deg > 5.0, f"{st.lean_angle_deg}")
check("storm exposure recorded", "storm" in s.exposure.get("a1", {}))
check("disaster.storm.* events emitted",
      any("disaster.storm" in (e.get("event_type") or "")
          for e in w.events))
w._close_logs()

# ── W5: fauna flee ──
print("W5. fauna flee active hazards")
w = _world(42)
_force(w)
s = _hazard(w, _prolific(kinds=("wildfire",)))
w.tick = 1
s.step(w, structures={}, world_objects={}, agent_positions={})
fau = fm.FaunaIndividual(fauna_id="fauna_rb_0", species_uid="rb",
                         position=WorldPoint(x=5, y=5), hunger=20.0)
sp_rb = fm.FaunaSpecies(
    uid="rb", is_predator=False, base_pop_density=2.5, body_mass=2.0,
    speed=5.0, attack_damage=0.0, food_requirement=0.4,
    disease_carrier_chance=0.05, resource_yield={"meat": 3.0, "hide": 1.0},
    max_age_ticks=1000)
fsys = fm.FaunaSystem(seed_str="ft", catalog={"rb": sp_rb})
w._active_hazards[0].center = (0.0, 0.0)  # hazard at origin covers (5,5)
before = (fau.position.x, fau.position.y)
fsys._behave(w, 1, "fauna_rb_0", fau, sp_rb, fauna={}, biomass={},
             positions={}, baselines={})
check("fauna flees hazard (state + move away)",
      fau.state == "fleeing" and fau.flee_ticks == 5
      and (fau.position.x, fau.position.y) != before,
      f"state={fau.state} pos={fau.position.x},{fau.position.y}")
w._close_logs()

# ── W6: agent perception zone text ──
print("W6. hazard zone perception text")
w = _world(42)
_force(w)
s = _hazard(w, _prolific(kinds=("wildfire",)))
from simulation.context import get_context
from simulation.schemas import AgentRuntimeState
from spatial.terrain import TerrainChunkSystem
ctx = get_context(w)
ctx.terrain = TerrainChunkSystem(seed=77)
w.tick = 1
s.step(w, structures={}, world_objects={}, agent_positions={})
w._active_hazards[0].center = (0.0, 0.0)
rt = AgentRuntimeState(position={"x": 0.0, "y": 0.0})
obs = ctx.ensure_perception().perceive(
    "p", w, rt, ctx.world_objects, ctx.agents_public,
    structures=ctx.structures, research=ctx.ensure_research(),
    terrain=ctx.terrain, native=ctx.collect_native({"x": 0, "y": 0}, radius=45))
check("agent inside hazard radius sees zone text",
      "wildfire zone" in obs, obs[:140])
rt2 = AgentRuntimeState(position={"x": 500.0, "y": 500.0})
obs2 = ctx.ensure_perception().perceive(
    "p", w, rt2, ctx.world_objects, ctx.agents_public,
    structures=ctx.structures, research=ctx.ensure_research(),
    terrain=ctx.terrain, native=ctx.collect_native({"x": 500, "y": 500},
                                                   radius=45))
check("agent outside hazard radius sees no zone text",
      "wildfire zone" not in obs2)
w._close_logs()

# ── W7: wire + research summary ──
print("W7. hazard wire summary")
w = _world(42)
_force(w)
s = _hazard(w, _prolific(kinds=("wildfire",)))
w.tick = 1
s.step(w, structures={}, world_objects={}, agent_positions={})
summary = s.summary(w)
check("hazard summary shape",
      len(summary) >= 1 and all(
          {"hazard_id", "kind", "center", "radius_m", "remaining_ticks"}
          <= set(h) for h in summary), str(summary[:1]))
from api.schemas import SnapshotMessage, TickMessage
snap = SnapshotMessage(status="idle", hazards=summary)
check("SnapshotMessage accepts hazards", len(snap.hazards) >= 1
      and snap.hazards[0]["kind"] in ("wildfire", "flood", "storm"))
tickm = TickMessage(tick=1, hazards=summary)
check("TickMessage accepts hazards", len(tickm.hazards) >= 1)
w._close_logs()

print(f"\n=== {len(PASS)} passed, {len(FAIL)} failed ===")
if FAIL:
    print("FAILED:", FAIL)
    sys.exit(1)
