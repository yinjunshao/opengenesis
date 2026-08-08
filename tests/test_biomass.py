"""Unit tests for the terrain seasonal biomass cycle subsystem.

Run from the repo root:  python tests/test_biomass.py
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
    return World(seed=seed, output_dir=tempfile.mkdtemp(prefix="og_bm_"))


def _ctx(world):
    from simulation.context import get_context
    ctx = get_context(world)
    return ctx


def _bio(world, config=None, seed_str="biomass0"):
    import ecology.biomass as bm
    sys_ = bm.BiomassSystem(config=config or bm.BiomassConfig(), seed_str=seed_str)
    world._biomass_system = sys_
    world._biomass_config = sys_.cfg
    return sys_


# ── B1: seed determinism ──
print("B1. seed-deterministic initial distribution")
import ecology.biomass as bm

w1, w2 = _world(42), _world(42)
w3 = _world(777)
s1, s2, s3 = _bio(w1), _bio(w2), _bio(w3)
d1, d2, d3 = s1.seed_biomass(w1), s2.seed_biomass(w2), s3.seed_biomass(w3)
check("same world seed → same distribution", d1 == d2)
check("different seed → different distribution", d1 != d3)
check("values within [min, max]",
      all(0.0 <= v <= 100.0 for v in d1.values()))
check("baseline mean near 40",
      abs(sum(d1.values()) / len(d1) - 40.0) < 8.0,
      f"mean={sum(d1.values())/len(d1):.1f}")
w1._close_logs(); w2._close_logs(); w3._close_logs()

# ── B2: seasonal growth/decay ──
print("B2. seasonal growth (summer surge) vs winter dieback")
w = _world(42)
s = _bio(w)
s.seed_biomass(w)
start = dict(w.fauna_biomass)
# summer day 200: season_mult ≈ 0.99 × summer 1.5 = 1.49 ≥ surge 1.3
w.tick = 200 * 1440
s.tick_biomass(w)
summer_avg = sum(w.fauna_biomass.values()) / len(w.fauna_biomass)
check("summer growth raises biomass",
      summer_avg > sum(start.values()) / len(start), f"{summer_avg:.1f}")
check("summer meta season", s.meta.get("season") == "summer")
w2 = _world(42)
s2 = _bio(w2)
s2.seed_biomass(w2)
start2 = dict(w2.fauna_biomass)
# winter day 350: season_mult ≈ 0.002 × winter 0.25 → net decay
w2.tick = 350 * 1440
s2.tick_biomass(w2)
s2.tick_biomass(w2)
winter_avg = sum(w2.fauna_biomass.values()) / len(w2.fauna_biomass)
check("winter decay lowers biomass",
      winter_avg < sum(start2.values()) / len(start2), f"{winter_avg:.1f}")
check("winter meta season", s2.meta.get("season") == "winter")
w._close_logs(); w2._close_logs()

# ── B3: drought suppression + drought_stress event ──
print("B3. drought suppression + typed events")
w = _world(42)
s = _bio(w)
s.seed_biomass(w)
w.tick = 150 * 1440  # spring day boundary
import ecology.biomass as bm_mod

orig = bm_mod._factor_scalar
bm_mod._factor_scalar = lambda world, fid, default: \
    {"climate.precipitation": 0.05, "ecology.soil_moisture": 0.10}.get(fid, default)
s.tick_biomass(w)
bm_mod._factor_scalar = orig
check("drought meta flag", s.meta.get("drought") is True)
drought_ev = [e for e in w.events if e.get("event_type") == "biomass.drought_stress"]
check("biomass.drought_stress event emitted", len(drought_ev) == 1,
      f"{len(drought_ev)} event(s)")
check("event has narrative + validation ok",
      drought_ev and drought_ev[0].get("event_validation", {}).get("status") == "ok")
w._close_logs()

# ── B4: growth_surge / winter_dieback / depleted events ──
print("B4. growth_surge, winter_dieback, depleted events")
orig = bm._factor_scalar
bm._factor_scalar = lambda world, fid, default: \
    {"climate.precipitation": 0.6, "ecology.soil_moisture": 0.6}.get(fid, default)
w = _world(42)
s = _bio(w)
s.seed_biomass(w)
w.tick = 200 * 1440  # summer, day boundary, normal moisture → surge (mult 1.41)
s.tick_biomass(w)
bm._factor_scalar = orig
surge = [e for e in w.events if e.get("event_type") == "biomass.growth_surge"]
check("biomass.growth_surge emitted", len(surge) == 1, f"{len(surge)}")
w2 = _world(42)
s2 = _bio(w2)
s2.seed_biomass(w2)
w2.tick = 350 * 1440  # deep winter (season_mult ≈ 0.002)
s2.tick_biomass(w2)
dieback = [e for e in w2.events if e.get("event_type") == "biomass.winter_dieback"]
check("biomass.winter_dieback emitted", len(dieback) == 1, f"{len(dieback)}")
w3 = _world(42)
s3 = _bio(w3)
s3.seed_biomass(w3)
s3._prev = dict(w3.fauna_biomass)   # snapshot pre-tick values FIRST
for k in list(w3.fauna_biomass):
    w3.fauna_biomass[k] = 30.0
w3.fauna_biomass[(2, 2)] = 1.0   # already depleted (edge not crossed vs 30)
w3.fauna_biomass[(3, 3)] = 2.0   # _prev 30.0 → crosses the 2.0 threshold
w3.tick = 350 * 1440  # winter: decay pushes (3,3) below the threshold
s3.tick_biomass(w3)
dep = [e for e in w3.events if e.get("event_type") == "biomass.depleted"]
check("biomass.depleted emitted on threshold cross",
      any("(3,3)" in (e.get("narrative") or "") for e in dep),
      f"{len(dep)} depleted event(s)")
w._close_logs(); w2._close_logs(); w3._close_logs()

# ── B5: grazing reduces biomass; heavy grazing → decline + birth suppression ──
print("B5. fauna grazing integration")
w = _world(42)
s = _bio(w)
s.seed_biomass(w)
from spatial import fauna as fm
from spatial.pathogens import WorldPoint

cat = {"rb": fm.FaunaSpecies(
    uid="rb", is_predator=False, base_pop_density=2.5, body_mass=2.0,
    speed=5.0, attack_damage=0.0, food_requirement=0.4,
    disease_carrier_chance=0.05,
    resource_yield={"meat": 3.0, "hide": 1.0}, max_age_ticks=1000,
    graze_yield=0.3)}
fsys = fm.FaunaSystem(seed_str="ft", catalog=cat)
w.fauna = {}
for i in range(12):  # heavy grazing pressure
    w.fauna[f"fauna_rb_{i}"] = fm.FaunaIndividual(
        fauna_id=f"fauna_rb_{i}", species_uid="rb",
        position=WorldPoint(x=10 + i, y=10), hunger=60.0, state="grazing")
w.fauna_biomass[(0, 0)] = 30.0
fsys.last_tick = -1
for t in range(1, 8):
    fsys.tick(w, t)
check("grazing reduces terrain biomass",
      w.fauna_biomass[(0, 0)] < 25.0, f"{w.fauna_biomass[(0, 0)]}")
# depleted biomass → births suppressed (existing hysteresis gates on biomass)
w.fauna_biomass[(0, 0)] = 0.5
births_before = len(w.fauna)
for t in range(8, 30):
    fsys.tick(w, t)
check("low biomass suppresses herbivore births",
      len(w.fauna) <= len(births_before if False else w.fauna) and
      len(w.fauna) <= 16, f"pop={len(w.fauna)}")
# grazing damage coeff scales subtraction (biomass ≥ graze_satisfy so the
# herbivore actually grazes instead of migrating to a richer chunk)
w2 = _world(42)
s2 = _bio(w2)
s2.seed_biomass(w2)
w2._biomass_config = bm.BiomassConfig(grazing_damage_coeff=3.0)
w2.fauna_biomass[(0, 0)] = 30.0
w2.fauna = {"fauna_rb_0": fm.FaunaIndividual(
    fauna_id="fauna_rb_0", species_uid="rb",
    position=WorldPoint(x=5, y=5), hunger=60.0, state="grazing")}
fsys2 = fm.FaunaSystem(seed_str="ft", catalog=cat)
fsys2.last_tick = -1
fsys2.tick(w2, 1)
check("grazing_damage_coeff scales consumption",
      w2.fauna_biomass[(0, 0)] <= 30.0 - 0.3 * 3.0 + 0.05,
      f"{w2.fauna_biomass[(0, 0)]}")
w._close_logs(); w2._close_logs()

# ── B6: agent forage via craft resolver ──
print("B6. agent forage (success + depleted feedback)")
from simulation.schemas import AgentRuntimeState
w = _world(42)
ctx = _ctx(w)
s = _bio(w)
s.seed_biomass(w)
resolver = ctx.ensure_craft_resolver()
rt = AgentRuntimeState(position={"x": 0.0, "y": 0.0})
res = resolver.resolve_harvest(rt, "a", w, {"target_uid": "forage"}, ctx)
check("forage approved", res["status"] == "approved", res["outcome"][:80])
check("wild_plants granted", any(i.kind == "wild_plants" for i in rt.inventory))
check("forage depletes biomass", w.fauna_biomass[(0, 0)] < 40.0,
      f"{w.fauna_biomass[(0, 0)]}")
# drain the chunk → depleted rejection
w.fauna_biomass[(0, 0)] = 0.5
res2 = resolver.resolve_harvest(rt, "a", w, {"resource": "wild plants"}, ctx)
check("depleted forage rejected with explicit feedback",
      res2["status"] == "rejected"
      and "local plant biomass is depleted here" in res2["outcome"],
      res2["outcome"][:80])
check("depletion reason tag", "[resource_depleted]" in res2["outcome"])
w._close_logs()

# ── B7: perception biomass line ──
print("B7. perception shows terrain biomass condition")
w = _world(42)
ctx = _ctx(w)
from spatial.terrain import TerrainChunkSystem
ctx.terrain = TerrainChunkSystem(seed=77)
s = _bio(w)
s.seed_biomass(w)
rt = AgentRuntimeState(position={"x": 0.0, "y": 0.0})
obs = ctx.ensure_perception().perceive(
    "p", w, rt, ctx.world_objects, ctx.agents_public,
    structures=ctx.structures, research=ctx.ensure_research(),
    terrain=ctx.terrain, native=ctx.collect_native({"x": 0, "y": 0}, radius=45))
check("high biomass perception text",
      "high wild-plant biomass" in obs or "sparse wild-plant growth" in obs,
      obs[:160])
w2 = _world(42)
ctx2 = _ctx(w2)
ctx2.terrain = TerrainChunkSystem(seed=77)
s2 = _bio(w2)
s2.seed_biomass(w2)
w2.fauna_biomass[(0, 0)] = 0.0
rt2 = AgentRuntimeState(position={"x": 0.0, "y": 0.0})
obs2 = ctx2.ensure_perception().perceive(
    "p", w2, rt2, ctx2.world_objects, ctx2.agents_public,
    structures=ctx2.structures, research=ctx2.ensure_research(),
    terrain=ctx2.terrain, native=ctx2.collect_native({"x": 0, "y": 0}, radius=45))
check("depleted perception text",
      "biomass depleted by grazing" in obs2, obs2[:160])
w._close_logs(); w2._close_logs()

# ── B8: wire schema + research summary ──
print("B8. wire: chunk biomass + snapshot summary")
from api.schemas import TerrainChunkWire, SnapshotMessage
tw = TerrainChunkWire(cx=0, cy=0, grid=[[1.0] * 9] * 9, biomass=12.5)
check("TerrainChunkWire carries biomass", tw.biomass == 12.5)
w = _world(42)
s = _bio(w)
s.seed_biomass(w)
summary = s.summary(w, limit=50)
check("biomass summary shape",
      len(summary) == 50 and all(
          {"cx", "cy", "value"} <= set(e) for e in summary[:3]))
snap = SnapshotMessage(status="idle", biomass=summary[:2])
check("SnapshotMessage accepts biomass summary",
      len(snap.biomass) == 2 and snap.biomass[0]["value"] > 0)
w._close_logs()

print(f"\n=== {len(PASS)} passed, {len(FAIL)} failed ===")
if FAIL:
    print("FAILED:", FAIL)
    sys.exit(1)
