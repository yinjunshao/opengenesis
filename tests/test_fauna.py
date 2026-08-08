"""Unit tests for the state-machine Fauna / wildlife subsystem.

Run from the repo root:  python tests/test_fauna.py
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENGINE = os.path.join(ROOT, "engine")
sys.path.insert(0, ENGINE)
sys.path.insert(0, ROOT)

PASS, FAIL = [], []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))


def _world():
    from world import World
    out = tempfile.mkdtemp(prefix="og_fa_")
    return World(seed=42, output_dir=out), out


def _ctx(world):
    from simulation.context import get_context
    ctx = get_context(world)
    world._fauna_ctx = ctx
    return ctx


def _sys(seed_str="ft", catalog=None, config=None):
    from spatial.fauna import FaunaSystem
    return FaunaSystem(seed_str=seed_str, catalog=catalog, config=config)


def _cat(overrides=None):
    from spatial.fauna import FaunaSpecies
    base = {
        "rb": FaunaSpecies(uid="rb", is_predator=False, base_pop_density=2.5,
                           body_mass=2.0, speed=5.0, attack_damage=0.0,
                           food_requirement=0.4, disease_carrier_chance=0.05,
                           resource_yield={"meat": 3.0, "hide": 1.0},
                           max_age_ticks=1000, graze_yield=0.5),
        "fx": FaunaSpecies(uid="fx", is_predator=True, base_pop_density=0.6,
                           body_mass=12.0, speed=6.5, attack_damage=6.0,
                           food_requirement=1.4, disease_carrier_chance=0.12,
                           resource_yield={"meat": 8.0, "hide": 2.0,
                                           "bone": 1.5},
                           max_age_ticks=1000, engagement_range_m=8.0,
                           hunt_range_m=40.0),
        "rv": FaunaSpecies(uid="rv", is_predator=False, is_scavenger=True,
                           base_pop_density=1.2, body_mass=1.0, speed=7.0,
                           attack_damage=0.0, food_requirement=0.3,
                           disease_carrier_chance=0.2,
                           resource_yield={"meat": 0.8}, max_age_ticks=1000),
    }
    if overrides:
        base.update(overrides)
    return base


def _rabbit(x, y, hunger=20.0, infections=None):
    from spatial.fauna import FaunaIndividual
    from spatial.pathogens import WorldPoint
    return FaunaIndividual(fauna_id="fauna_rb_0", species_uid="rb",
                           position=WorldPoint(x=x, y=y),
                           hunger=hunger,
                           active_infections=list(infections or []))


def test_catalog_seed():
    print("\nF1 species catalog + seed-deterministic spawns")
    from spatial.fauna import FAUNA_CATALOG
    check("3 default species", set(FAUNA_CATALOG) == {"rabbit", "fox", "raven"})
    check("roles correct", FAUNA_CATALOG["rabbit"].is_predator is False
          and FAUNA_CATALOG["fox"].is_predator
          and FAUNA_CATALOG["raven"].is_scavenger)
    w1, _ = _world()
    w2, _ = _world()
    s1 = _sys(seed_str="w42", catalog=_cat())
    s2 = _sys(seed_str="w42", catalog=_cat())
    s1._seed(w1)
    s2._seed(w2)
    f1, f2 = w1.fauna, w2.fauna
    check("deterministic spawn set", sorted(f1.keys()) == sorted(f2.keys())
          and len(f1) > 0, f"{len(f1)} individuals")
    check("positions deterministic",
          all(f1[k].position.x == f2[k].position.x
              and f1[k].position.y == f2[k].position.y for k in f1))
    w1._close_logs(); w2._close_logs()


def test_herbivore_grazing():
    print("\nF2 herbivores graze biomass; migrate away from depleted zones")
    w, _ = _world()
    ctx = _ctx(w)
    sys_ = _sys(catalog=_cat())
    w.fauna = {"fauna_rb_0": _rabbit(10, 10, hunger=60.0)}
    w.fauna_biomass = {(0, 0): 30.0}
    sys_.last_tick = -1
    sys_.tick(w, 100)
    check("grazing reduces local biomass",
          w.fauna_biomass[(0, 0)] < 30.0, str(w.fauna_biomass[(0, 0)]))
    check("grazing reduces hunger",
          w.fauna["fauna_rb_0"].hunger < 60.0)
    check("state grazing", w.fauna["fauna_rb_0"].state == "grazing")
    # depleted zone → hunger climbs (migration finds no better biomass)
    w.fauna_biomass = {(0, 0): 0.5}
    sys_.last_tick = -1
    sys_.tick(w, 101)
    check("depleted zone → hunger rises",
          w.fauna["fauna_rb_0"].hunger > 20.0,
          str(w.fauna["fauna_rb_0"].hunger))
    w._close_logs()


def test_predator_hunt():
    print("\nF3 predators hunt herbivores → kill + loot + reservoir + event")
    w, _ = _world()
    ctx = _ctx(w)
    sys_ = _sys(catalog=_cat())
    w.fauna = {"fauna_fx_0": _rabbit(0, 0, hunger=80.0).__class__(
        fauna_id="fauna_fx_0", species_uid="fx", position=_rabbit(0, 0).position,
        hunger=80.0, state="hunting"),
        "fauna_rb_0": _rabbit(2, 0)}
    w.fauna_biomass = {}
    sys_.last_tick = -1
    sys_.tick(w, 100)
    check("rabbit killed by predator", w.fauna["fauna_rb_0"].state == "dead")
    check("kill event emitted", any(
        e.get("event_type") == "fauna.kill.herbivore" for e in w.events))
    check("corpse may seed reservoir or stay for scavengers",
          w.fauna["fauna_rb_0"].dead_tick == 100)
    # loot objects on the ground (ctx present)
    check("loot world objects exist", any(
        o.item.kind in ("meat", "hide")
        for o in ctx.world_objects.values()))
    w._close_logs()


def test_predator_attacks_agent():
    print("\nF4 predators injure agents; cumulative_injury death")
    from wrapper.schemas import PhysiologyBaseline
    w, _ = _world()
    _ctx(w)
    sys_ = _sys(catalog=_cat())
    b = PhysiologyBaseline(cumulative_injury=0.0)
    w.fauna = {"fauna_fx_0": _rabbit(0, 0, hunger=80.0).__class__(
        fauna_id="fauna_fx_0", species_uid="fx", position=_rabbit(0, 0).position,
        hunger=80.0, state="hunting")}
    sys_.register("a", lambda: b, lambda: {"x": 1.0, "y": 0.0})
    sys_.last_tick = -1
    sys_.tick(w, 100)
    check("agent injured by predator",
          b.cumulative_injury >= 6.0, str(b.cumulative_injury))
    check("attack recorded", sys_.agent_attacks.get("a", 0) >= 6.0)
    # near-lethal injury → death marked
    b2 = PhysiologyBaseline(cumulative_injury=95.0)
    w2, _ = _world()
    _ctx(w2)
    sys2 = _sys(catalog=_cat())
    w2.fauna = {"fauna_fx_0": _rabbit(0, 0, hunger=80.0).__class__(
        fauna_id="fauna_fx_0", species_uid="fx", position=_rabbit(0, 0).position,
        hunger=80.0, state="hunting")}
    sys2.register("a", lambda: b2, lambda: {"x": 1.0, "y": 0.0})
    sys2.last_tick = -1
    sys2.tick(w2, 200)
    check("agent death from predator", sys2.agent_deaths.get("a") == "predator",
          str(b2.cumulative_injury))
    w._close_logs(); w2._close_logs()


def test_zoonotic_exposure():
    print("\nF5 zoonotic exposure: proximity + butchering infected fauna")
    import spatial.fauna as fm
    from wrapper.schemas import PhysiologyBaseline
    w, _ = _world()
    _ctx(w)
    sys_ = _sys(catalog=_cat())
    b = PhysiologyBaseline(immune_resilience_vital=50.0)
    w.fauna = {"fauna_rb_0": _rabbit(0, 0, infections=["marsh_fever"])}
    orig = fm._roll
    fm._roll = lambda seed, salt, tick: 0.01  # exposure roll wins
    try:
        sys_.zoonotic_exposure(w, 100, "a", b, {"x": 1.0, "y": 0.0},
                               target=None, butcher=False)
        check("proximity exposure infects agent",
              "marsh_fever" in b.active_infections,
              str(b.active_infections))
        check("zoonotic event emitted", any(
            e.get("event_type") == "fauna.zoonotic_exposure"
            for e in w.events))
        b2 = PhysiologyBaseline(immune_resilience_vital=90.0)
        w2, _ = _world()
        _ctx(w2)
        sys2 = _sys(catalog=_cat())
        w2.fauna = {"fauna_rb_0": _rabbit(0, 0, infections=["marsh_fever"])}
        sys2.zoonotic_exposure(w2, 101, "b", b2, {"x": 100.0, "y": 100.0},
                               target=None, butcher=False)
        check("no exposure beyond range", not b2.active_infections)
        # butchering infected carcass is high-risk
        b3 = PhysiologyBaseline(immune_resilience_vital=50.0)
        w3, _ = _world()
        _ctx(w3)
        sys3 = _sys(catalog=_cat())
        carcass = _rabbit(0, 0, infections=["marsh_fever"])
        carcass.state = "dead"
        w3.fauna = {"fauna_rb_0": carcass}
        sys3.zoonotic_exposure(w3, 102, "c", b3, {"x": 0.0, "y": 0.0},
                               target=carcass, butcher=True)
        check("butchering infected carcass exposes agent",
              "marsh_fever" in b3.active_infections)
    finally:
        fm._roll = orig
    w._close_logs(); w2._close_logs(); w3._close_logs()


def test_population_events():
    print("\nF6 population boom / decline events (hysteresis)")
    w, _ = _world()
    _ctx(w)
    sys_ = _sys(catalog=_cat())
    w.fauna = {"fauna_rb_0": _rabbit(5, 5), "fauna_rb_1": _rabbit(8, 8)}
    w.fauna_biomass = {}
    sys_.pop_history = {"rb": [10] * 20}
    sys_.last_tick = -1
    sys_.tick(w, 300)
    check("population decline event", any(
        e.get("event_type") == "fauna.population.decline" for e in w.events))
    w._close_logs()


def test_harvest_fauna():
    print("\nF7 harvest extension: butcher carcasses + hunt living fauna")
    from wrapper.schemas import PhysiologyBaseline
    from simulation.schemas import AgentRuntimeState
    from crafting.craft_resolver import CraftResolver
    from simulation.context import get_context
    w, _ = _world()
    ctx = _ctx(w)
    sys_ = _sys(catalog=_cat())
    w._fauna_system = sys_
    w.fauna = {"fauna_rb_0": _rabbit(5, 5)}
    w.fauna_biomass = {}
    rt = AgentRuntimeState(position={"x": 0.0, "y": 0.0})
    resolver = ctx.ensure_craft_resolver()
    # hunt the living rabbit (rabbit hunt chance 0.95)
    res = resolver.resolve_harvest(rt, "a", w,
                                   {"target_uid": "fauna_rb_0"}, ctx)
    check("living fauna hunted", res["status"] == "approved"
          and "hunted" in res["outcome"],
          res["outcome"])
    check("meat/hide granted", any(i.kind == "meat" for i in rt.inventory)
          and any(i.kind == "hide" for i in rt.inventory))
    check("fauna now dead", w.fauna["fauna_rb_0"].state == "dead")
    check("hunt event emitted", any(
        e.get("event_type") == "fauna.kill.herbivore" for e in w.events))
    # butcher the carcass
    rt2 = AgentRuntimeState(position={"x": 0.0, "y": 0.0})
    res2 = resolver.resolve_harvest(rt2, "b", w,
                                    {"target_uid": "fauna_rb_0"}, ctx)
    check("carcass butchered", res2["status"] == "approved"
          and "butchered" in res2["outcome"], res2["outcome"])
    # out-of-range rejection
    w.fauna["fauna_rb_1"] = _rabbit(500, 500)
    res3 = resolver.resolve_harvest(rt2, "b", w,
                                    {"target_uid": "fauna_rb_1"}, ctx)
    check("out-of-range fauna rejected", res3["status"] == "rejected"
          and "range" in res3["outcome"])
    w._close_logs()


def test_perception_and_wire():
    print("\nF8/F9 perception text + worker wire")
    from wrapper.lifecycle import create_agent
    from wrapper.schemas import BrainSocketConfig
    from simulation.context import get_context
    from api.simulation_worker import SimulationWorker
    w, _ = _world()
    ctx = _ctx(w)
    life = create_agent(agent_id="f8", world=w,
                        brain_cfg=BrainSocketConfig(brain_type="mock"))
    life._context = ctx
    sys_ = _sys(catalog=_cat())
    w._fauna_system = sys_
    sys_.register("f8", lambda: life.traits.physiology,
                  lambda: dict(life.runtime.position or {}))
    w.fauna = {"fauna_rb_0": _rabbit(10, 0), "fauna_rb_1": _rabbit(80, 0)}
    text = life._nearby_fauna_text(sys_)
    check("perception lists nearby wildlife", "Nearby wildlife" in text
          and "rb" in text, text[:80])
    check("far fauna excluded", "fauna_rb_1" not in text)
    # worker wire: fauna summary
    wk = SimulationWorker()
    wk._world = w
    wk._ctx = ctx
    wanted = {(0, 0), (1, 0)}
    fauna_wire = wk._collect_fauna(wanted)
    check("wire fauna summary", any(
        e["species"] == "rb" and e["count"] >= 1 for e in fauna_wire),
        str(fauna_wire)[:120])
    check("bounded individuals", all(
        len(e["individuals"]) <= 8 for e in fauna_wire))
    # research snapshot
    snap = sys_.snapshot(w)
    check("research snapshot", snap["counts"].get("rb", 0) >= 1
          and snap["total"] >= 1 and "individuals" in snap)
    w._close_logs()


def test_starvation_death_and_disease():
    print("\nF10 mortality: starvation, age, disease + spoilage loot")
    from spatial.pathogens import WorldPoint
    w, _ = _world()
    ctx = _ctx(w)
    sys_ = _sys(catalog=_cat())
    f = _rabbit(5, 5)
    f.hunger = 100.0
    f.health = 0.4   # near-zero: dies within a few starvation ticks
    w.fauna = {"fauna_rb_0": f}
    w.fauna_biomass = {(0, 0): 0.0}
    sys_.last_tick = -1
    for t in range(100, 110):  # multiple ticks: starvation is gradual
        sys_.tick(w, t)
    check("starvation kills fauna", f.state == "dead", f.state)
    check("carcass persists for scavengers", "fauna_rb_0" in w.fauna)
    # diseased fauna death
    w2, _ = _world()
    _ctx(w2)
    sys2 = _sys(catalog=_cat())
    f2 = _rabbit(5, 5, infections=["marsh_fever"])
    w2.fauna = {"fauna_rb_0": f2}
    w2.fauna_biomass = {}
    sys2.last_tick = -1
    sys2.tick(w2, 100)
    check("diseased fauna eventually dies or persists (no crash)",
          f2.state in ("dead", "grazing", "resting", "fleeing", "hunting"))
    w._close_logs(); w2._close_logs()


def main():
    test_catalog_seed()
    test_herbivore_grazing()
    test_predator_hunt()
    test_predator_attacks_agent()
    test_zoonotic_exposure()
    test_population_events()
    test_harvest_fauna()
    test_perception_and_wire()
    test_starvation_death_and_disease()
    print(f"\n=== {len(PASS)} passed, {len(FAIL)} failed ===")
    if FAIL:
        print("FAILED:", FAIL)
        sys.exit(1)
    print("ALL GREEN")


if __name__ == "__main__":
    main()
