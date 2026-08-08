"""Unit tests for the world-persistent transmissible pathogen system.

Run from the repo root:  python tests/test_pathogens.py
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
    out = tempfile.mkdtemp(prefix="og_pa_")
    return World(seed=42, output_dir=out), out


def _sys(catalog=None, config=None, seed_str="ptest"):
    from spatial.pathogens import PathogenSystem
    return PathogenSystem(config=config, seed_str=seed_str,
                          catalog=catalog)


def _catalog(overrides=None):
    from spatial.pathogens import PathogenType
    base = {
        "test_pox": PathogenType(
            uid="test_pox", infectiousness=0.9, incubation_ticks=3,
            symptom_severity=1.0, mortality_chance=0.0,
            contact_spread=True, env_reservoir_spread=False,
            env_persistence_ticks=0,
            vital_modifiers={"thirst": 0.5, "immune_resilience_vital": -0.4}),
        "test_bog": PathogenType(
            uid="test_bog", infectiousness=0.9, incubation_ticks=2,
            symptom_severity=0.5, mortality_chance=0.0,
            contact_spread=False, env_reservoir_spread=True,
            env_persistence_ticks=10,
            vital_modifiers={"immune_resilience_vital": -0.6}),
        "test_rot": PathogenType(
            uid="test_rot", infectiousness=0.9, incubation_ticks=1,
            symptom_severity=1.0, mortality_chance=0.5,
            contact_spread=True, env_reservoir_spread=True,
            env_persistence_ticks=50,
            vital_modifiers={"cumulative_injury": 0.5}),
    }
    if overrides:
        base.update(overrides)
    return base


def test_catalog():
    print("\nP1 pathogen catalog: all parameters explicit, no magic values")
    from spatial.pathogens import PATHOGEN_CATALOG
    check("3 catalog pathogens", set(PATHOGEN_CATALOG) ==
          {"fever_blight", "marsh_fever", "wound_rot"})
    for uid, pt in PATHOGEN_CATALOG.items():
        check(f"{uid} params in range",
              0.0 <= pt.infectiousness <= 1.0
              and 0.0 <= pt.symptom_severity <= 3.0
              and 0.0 <= pt.mortality_chance <= 1.0
              and pt.incubation_ticks > 0)
    check("fever_blight is contact-spread",
          PATHOGEN_CATALOG["fever_blight"].contact_spread
          and not PATHOGEN_CATALOG["fever_blight"].env_reservoir_spread)
    check("marsh_fever is environmental-reservoir only",
          PATHOGEN_CATALOG["marsh_fever"].env_reservoir_spread
          and not PATHOGEN_CATALOG["marsh_fever"].contact_spread)
    check("wound_rot has persistence + high mortality",
          PATHOGEN_CATALOG["wound_rot"].env_persistence_ticks > 0
          and PATHOGEN_CATALOG["wound_rot"].mortality_chance >= 0.2)


def test_seed_reservoirs():
    print("\nP2 seed-deterministic initial environmental pathogen spawns")
    from spatial.terrain import TerrainChunkSystem
    world, out = _world()
    terr = TerrainChunkSystem(seed=77)  # bog cells present
    s1 = _sys(seed_str="wseed77")
    s1.seed_initial_reservoirs(world, terr)
    r1 = list(world.pathogen_reservoirs.get("marsh_fever", []))
    s2 = _sys(seed_str="wseed77")
    world.pathogen_reservoirs = {}
    s2.seed_initial_reservoirs(world, terr)
    r2 = list(world.pathogen_reservoirs.get("marsh_fever", []))
    check("marsh_fever reservoirs seeded at bog/water cells",
          len(r1) > 0, f"{len(r1)} points")
    check("seeding deterministic per world seed",
          sorted((p.x, p.y) for p in r1) ==
          sorted((p.x, p.y) for p in r2))
    for p in r1:
        mat = terr.surface_at(p.x, p.y).surface_material
        check(f"reservoir at {p.x},{p.y} on bog/water", mat in
              ("bog", "shallow_water"), mat)
    world._close_logs()


def test_reservoir_infection():
    print("\nP3 stepping into a contaminated cell → infection roll")
    import spatial.pathogens as pm
    from wrapper.schemas import PhysiologyBaseline
    world, out = _world()
    world.tick = 100
    sys_ = _sys(catalog=_catalog(), seed_str="pt")
    # place a test_bog reservoir at (0, 0)
    world.pathogen_reservoirs = {
        "test_bog": [pm.WorldPoint(x=0.0, y=0.0, source="bog")]}
    b = PhysiologyBaseline()
    pos = {"x": 1.0, "y": 0.0}
    sys_.register("a", lambda: b, lambda: pos)
    orig = pm._roll
    pm._roll = lambda seed, salt, tick: 0.01  # force success
    try:
        out = sys_.step(world, 100)
        check("agent infected from reservoir",
              "test_bog" in b.active_infections,
              str(b.active_infections))
        check("infection event emitted",
              any(et == "physio.disease.infected" for et, _ in
                  out["a"].events))
    finally:
        pm._roll = orig
    # immune resilience + residual immunity reduce the roll
    pm._roll = orig
    b2 = PhysiologyBaseline(immune_resilience_vital=90.0)
    b2.recovered_pathogens = {"test_bog": 0.9}
    sys2 = _sys(catalog=_catalog(), seed_str="pt")
    world.pathogen_reservoirs = {
        "test_bog": [pm.WorldPoint(x=0.0, y=0.0, source="bog")]}
    sys2.register("b", lambda: b2, lambda: {"x": 0.0, "y": 0.0})
    # effective chance = 0.9 × vuln(≤1.0 at high immune) × (1-0.9) = ~0.09;
    # with a real roll the agent must NOT always get infected — just verify
    # the mechanism: high immunity + residual → much lower chance than raw
    eff = 0.9 * sys2._vulnerability(90.0, 0.0) * (1.0 - 0.9)
    check("immunity + residual shrink effective chance",
          eff < 0.15, f"{eff:.3f}")
    world._close_logs()


def test_incubation_symptoms():
    print("\nP4 incubation then symptom-phase vital shifts")
    import spatial.pathogens as pm
    from wrapper.schemas import PhysiologyBaseline
    world, out = _world()
    b = PhysiologyBaseline(thirst=50.0, immune_resilience_vital=60.0)
    pos = {"x": 5.0, "y": 5.0}
    sys_ = _sys(catalog=_catalog(), seed_str="pt")
    sys_.register("a", lambda: b, lambda: pos)
    # pre-infect: start incubation
    b.active_infections = ["test_pox"]
    b.infection_ticks = {"test_pox": 0}
    orig = pm._roll
    pm._roll = lambda seed, salt, tick: 0.5  # no recovery (rec_chance ~0.03)
    try:
        for t in range(100, 109):
            sys_.step(world, t)
        check("symptoms active after incubation",
              b.infection_ticks["test_pox"] >= 3
              and "test_pox" in b.active_infections)
        check("symptom vital shift applied (thirst rises)",
              b.thirst > 50.0, str(b.thirst))
        check("immune drained by disease",
              b.immune_resilience_vital < 60.0,
              str(b.immune_resilience_vital))
        check("symptom_onset event fired",
              any(et == "physio.disease.symptom_onset" for out in
                  sys_.outcomes.values() for et, _ in out.events))
    finally:
        pm._roll = orig
    world._close_logs()


def test_recovery():
    print("\nP5 recovery → recovered_pathogens + partial immunity")
    import spatial.pathogens as pm
    from wrapper.schemas import PhysiologyBaseline
    world, out = _world()
    b = PhysiologyBaseline(immune_resilience_vital=80.0)
    pos = {"x": 5.0, "y": 5.0}
    sys_ = _sys(catalog=_catalog(), seed_str="pt")
    sys_.register("a", lambda: b, lambda: pos)
    b.active_infections = ["test_pox"]
    b.infection_ticks = {"test_pox": 10}  # past incubation
    orig = pm._roll
    pm._roll = lambda seed, salt, tick: 0.01  # recovery roll wins
    try:
        out = sys_.step(world, 200)
        check("recovered from disease",
              "test_pox" not in b.active_infections)
        check("residual immunity recorded", "test_pox" in
              b.recovered_pathogens
              and 0.0 < b.recovered_pathogens["test_pox"] <= 1.0,
              str(b.recovered_pathogens))
        check("recovery event emitted",
              any(et == "physio.disease.recovered" for et, _ in
                  out["a"].events))
    finally:
        pm._roll = orig
    world._close_logs()


def test_death_corpse_reservoir():
    print("\nP6 mortality → death + corpse becomes environmental reservoir")
    import spatial.pathogens as pm
    from wrapper.schemas import PhysiologyBaseline
    world, out = _world()
    b = PhysiologyBaseline(immune_resilience_vital=30.0)
    pos = {"x": 12.0, "y": 34.0}
    sys_ = _sys(catalog=_catalog(), seed_str="pt")
    sys_.register("a", lambda: b, lambda: pos)
    b.active_infections = ["test_rot"]
    b.infection_ticks = {"test_rot": 1440}  # past incubation, mortality due
    orig = pm._roll
    # 0.05 > rec_chance(~0.018) so recovery does NOT win; < death_chance
    pm._roll = lambda seed, salt, tick: 0.05  # death roll wins
    try:
        out = sys_.step(world, 300)
        check("agent died of disease", out["a"].died == "test_rot")
        check("death event emitted",
              any(et == "physio.disease.death" for et, _ in out["a"].events))
        res = world.pathogen_reservoirs.get("test_rot", [])
        check("corpse spawns reservoir at death site",
              any(p.source == "corpse" and abs(p.x - 12.0) < 0.1
                  and abs(p.y - 34.0) < 0.1 for p in res))
    finally:
        pm._roll = orig
    world._close_logs()


def test_contact_spread():
    print("\nP7 agent-to-agent contact transmission (< 8 m)")
    import spatial.pathogens as pm
    from wrapper.schemas import PhysiologyBaseline
    world, out = _world()
    world.tick = 400
    ba = PhysiologyBaseline()   # carrier (already infected, symptomatic)
    bb = PhysiologyBaseline()   # susceptible, standing 3 m away
    pa, pb = {"x": 0.0, "y": 0.0}, {"x": 3.0, "y": 0.0}
    sys_ = _sys(catalog=_catalog(), seed_str="pt")
    sys_.register("a", lambda: ba, lambda: pa)
    sys_.register("b", lambda: bb, lambda: pb)
    ba.active_infections = ["test_pox"]
    ba.infection_ticks = {"test_pox": 50}  # symptomatic carrier
    orig = pm._roll
    pm._roll = lambda seed, salt, tick: 0.01  # infection roll wins
    try:
        sys_.step(world, 400)
        check("contact spread infects neighbour",
              "test_pox" in bb.active_infections,
              str(bb.active_infections))
    finally:
        pm._roll = orig
    # outside 8 m → no spread
    bb2 = PhysiologyBaseline()
    sys2 = _sys(catalog=_catalog(), seed_str="pt")
    sys2.register("a", lambda: ba, lambda: {"x": 0.0, "y": 0.0})
    sys2.register("b", lambda: bb2, lambda: {"x": 50.0, "y": 0.0})
    sys2.step(world, 401)
    check("no spread beyond contact range",
          "test_pox" not in bb2.active_infections)
    world._close_logs()


def test_rot_meat_risk():
    print("\nP8 rotting food in inventory = personal pathogen risk")
    import spatial.pathogens as pm
    from wrapper.schemas import PhysiologyBaseline
    world, out = _world()
    world.tick = 500
    b = PhysiologyBaseline(rot_meat_count=2)  # two rotting items
    sys_ = _sys(catalog=_catalog(), seed_str="pt")
    sys_.register("a", lambda: b, lambda: {"x": 100.0, "y": 100.0})
    orig = pm._roll
    pm._roll = lambda seed, salt, tick: 0.01
    try:
        sys_.step(world, 500)
        check("rot meat exposes agent to env pathogens",
              "test_bog" in b.active_infections
              or "test_rot" in b.active_infections,
              str(b.active_infections))
    finally:
        pm._roll = orig
    world._close_logs()


def test_reservoir_decay():
    print("\nP9 environmental reservoirs age and expire")
    from spatial.pathogens import WorldPoint
    world, out = _world()
    sys_ = _sys(catalog=_catalog(), seed_str="pt")
    world.pathogen_reservoirs = {
        "test_bog": [WorldPoint(x=1.0, y=1.0)]}  # persistence = 10
    for t in range(11):
        sys_._decay_reservoirs(world.pathogen_reservoirs)
    check("reservoir expired after env_persistence_ticks",
          len(world.pathogen_reservoirs.get("test_bog", [])) == 0)
    world._close_logs()


def test_lifecycle_wire():
    print("\nP10 lifecycle integration: perception text, events, wire")
    from wrapper.lifecycle import create_agent
    from wrapper.schemas import BrainSocketConfig, PhysiologyBaseline
    from simulation.context import get_context
    from api.simulation_worker import SimulationWorker

    world, out = _world()
    world.tick = 100
    life = create_agent(agent_id="p10", world=world,
                        brain_cfg=BrainSocketConfig(brain_type="mock"))
    life.vitals_active = True
    ctx = get_context(world)
    life._context = ctx
    # infect directly, exactly at symptom onset (fever_blight incubation 240)
    life.traits.physiology.active_infections = ["fever_blight"]
    life.traits.physiology.infection_ticks = {"fever_blight": 240}
    import spatial.pathogens as pm
    orig = pm._roll
    pm._roll = lambda seed, salt, tick: 0.5  # no recovery/mortality
    try:
        life.tick(world)
        check("symptom perception text injected",
              "feverish" in life._last_observation
              or "sickness" in life._last_observation,
              life._last_observation[:160])
        check("disease event routed through validator",
              any(e.get("event_type") == "physio.disease.symptom_onset"
                  for e in world.events))
    finally:
        pm._roll = orig
    # wire: vitals carry infections
    ctx.register_public(type("P", (), {
        "agent_id": "p10",
        "position": {"x": 0.0, "y": 0.0, "z": 1.0},
        "visible_equipment": {}})())
    w = SimulationWorker()
    w._ctx = ctx
    w._pool = [life]
    w._last_public = {}
    agents, *_ = w._collect_deltas()
    check("wire carries infections list", agents and
          agents[0]["vitals"] is not None
          and "fever_blight" in agents[0]["vitals"]["infections"],
          str(agents[0].get("vitals") or {})[:120])
    world._close_logs()


def main():
    test_catalog()
    test_seed_reservoirs()
    test_reservoir_infection()
    test_incubation_symptoms()
    test_recovery()
    test_death_corpse_reservoir()
    test_contact_spread()
    test_rot_meat_risk()
    test_reservoir_decay()
    test_lifecycle_wire()
    print(f"\n=== {len(PASS)} passed, {len(FAIL)} failed ===")
    if FAIL:
        print("FAILED:", FAIL)
        sys.exit(1)
    print("ALL GREEN")


if __name__ == "__main__":
    main()
