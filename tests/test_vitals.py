"""Unit tests for the dual-sided homeostatic vital-stat system.

Run from the repo root:  python tests/test_vitals.py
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
    out = tempfile.mkdtemp(prefix="og_vi_")
    return World(seed=42, output_dir=out), out


def _agent(life=None):
    return life


def test_schema():
    print("\nV1 PhysiologyBaseline carries the 7 vital fields (0-100 clamped)")
    from wrapper.schemas import PhysiologyBaseline
    b = PhysiologyBaseline()
    for f in ("hunger", "thirst", "sleep_debt", "body_temp_index",
              "nutrient_balance", "immune_resilience_vital",
              "cumulative_injury"):
        check(f"field {f}", hasattr(b, f))
    check("defaults in optimal range", 35 <= b.hunger <= 65
          and 35 <= b.thirst <= 65 and b.cumulative_injury == 0)
    # clamping: out-of-range values rejected by pydantic
    try:
        PhysiologyBaseline(hunger=150)
        clamped = False
    except Exception:  # noqa: BLE001
        clamped = True
    check("0-100 clamp enforced", clamped)
    # existing multiplier fields still work (backward compat)
    b2 = PhysiologyBaseline(metabolism=1.3, immune_resilience=1.1,
                            hunger=45.0)
    check("multipliers + vital coexist", b2.metabolism == 1.3
          and b2.immune_resilience == 1.1 and b2.hunger == 45.0)


def test_drift():
    print("\nV2 all vitals drift each tick; activity/temp modify")
    from wrapper.schemas import PhysiologyBaseline
    from wrapper.vitals import VitalHomeostat, VitalConfig
    world, out = _world()
    world.tick = 100
    b = PhysiologyBaseline()
    h = VitalHomeostat(config=VitalConfig(), seed_str="t")
    h.tick(b, world, None, {}, activity="idle", tick=100)
    h.tick(b, world, None, {}, activity="idle", tick=101)
    check("hunger rises idle", b.hunger > 40.0, str(b.hunger))
    check("thirst rises faster than hunger",
          b.thirst - 40.0 > b.hunger - 40.0)
    check("sleep debt rises", b.sleep_debt > 30.0)
    # heavy activity accelerates hunger/thirst
    b2 = PhysiologyBaseline()
    h2 = VitalHomeostat(config=VitalConfig(), seed_str="t2")
    for t in range(30):
        h2.tick(b2, world, None, {}, activity="heavy", tick=100 + t)
    b3 = PhysiologyBaseline()
    h3 = VitalHomeostat(config=VitalConfig(), seed_str="t3")
    for t in range(30):
        h3.tick(b3, world, None, {}, activity="idle", tick=100 + t)
    check("heavy activity → faster hunger", b2.hunger > b3.hunger,
          f"{b2.hunger:.1f} vs {b3.hunger:.1f}")
    # all values stay clamped 0-100
    check("clamped after drift", all(0.0 <= getattr(b2, f) <= 100.0
          for f in ("hunger", "thirst", "sleep_debt", "body_temp_index",
                    "nutrient_balance", "immune_resilience_vital",
                    "cumulative_injury")))
    world._close_logs()


def test_dual_side_penalties():
    print("\nV3 BOTH extremes produce penalties")
    from wrapper.schemas import PhysiologyBaseline
    from wrapper.vitals import VitalHomeostat
    world, out = _world()
    world.tick = 100
    # deficiency side
    b = PhysiologyBaseline(hunger=5.0, thirst=5.0)
    h = VitalHomeostat(seed_str="p")
    res = h.tick(b, world, None, {}, activity="idle", tick=100)
    check("starvation edge → fatigue + action-fail penalties",
          res.penalties.get("fatigue", 0) > 0.1
          and res.penalties.get("action_fail", 0) > 0.1,
          str(res.penalties))
    # excess side
    b2 = PhysiologyBaseline(hunger=95.0, thirst=95.0, sleep_debt=90.0)
    res2 = h.tick(b2, world, None, {}, activity="idle", tick=101)
    check("over-satiated edge → fatigue penalty",
          res2.penalties.get("fatigue", 0) > 0.05, str(res2.penalties))
    check("sleep-deprived → perception radius shrink",
          res2.penalties.get("radius", 0) > 0.1, str(res2.penalties))
    world._close_logs()


def test_eat_drink_rest():
    print("\nV4 EAT/DRINK/REST modify stats; pre-checks reject invalid usage")
    from wrapper.schemas import PhysiologyBaseline
    from wrapper.vitals import VitalHomeostat
    from culture.inventory_equipment import make_item  # noqa: F401
    from crafting.craft_resolver import make_item as mk
    world, out = _world()
    world.tick = 200
    b = PhysiologyBaseline(hunger=80.0, thirst=80.0, sleep_debt=70.0)
    h = VitalHomeostat(seed_str="e")
    meat = mk(kind="meat", display_name="meat",
              visual_descriptor="fresh meat", weight=0.5,
              organic_decay_rate=0.15)
    h.eat(b, meat, None, world, 200)
    check("eat reduces hunger", b.hunger < 80.0, str(b.hunger))
    check("nutrient history records variety", b.food_history == ["meat"])
    # single-food diet drifts nutrient_balance away from optimum
    for _ in range(8):
        h.eat(b, meat, None, world, 200)
    check("single-food diet drifts nutrients",
          b.nutrient_balance != 50.0, str(b.nutrient_balance))
    # variety pulls back toward 50
    b.food_history = ["meat", "berry", "grain", "fish", "plant", "egg"]
    before = b.nutrient_balance
    h.eat(b, meat, None, world, 200)
    check("variety nudges nutrients toward optimum",
          abs(b.nutrient_balance - 50.0) < abs(before - 50.0),
          f"{before} → {b.nutrient_balance}")
    # spoiled food rejected
    b2 = PhysiologyBaseline()
    spo = mk(kind="meat", display_name="rotten meat",
             visual_descriptor="rotting meat", weight=0.5,
             organic_decay_rate=0.9)
    spo.decay_progress = 0.95
    res = h.eat(b2, spo, None, world, 200)
    check("spoiled food rejected", res["status"] == "rejected"
          and "spoiled" in res["outcome"])
    # drink
    b3 = PhysiologyBaseline(thirst=80.0)
    res_d = h.drink(b3, None, world, 200, item=None)
    check("drink reduces thirst", b3.thirst < 80.0 and res_d["status"] == "approved")
    b4 = PhysiologyBaseline(thirst=10.0)
    res_o = h.drink(b4, None, world, 200, item=None)
    check("drink while hydrated → overhydration event", any(
        et == "physio.thirst.overhydrated" for et, _ in res_o["events"]))
    # rest: stationary only
    b5 = PhysiologyBaseline(sleep_debt=70.0)
    res_r = h.rest(b5, stationary=True, ctx=None, world=world, tick=200)
    check("stationary rest reduces debt", b5.sleep_debt < 70.0
          and res_r["rested"], str(b5.sleep_debt))
    res_nr = h.rest(b5, stationary=False, ctx=None, world=world, tick=201)
    check("rest while moving rejected", res_nr["status"] == "rejected")
    # oversleep: resting when already rested → no benefit + event
    b6 = PhysiologyBaseline(sleep_debt=10.0)
    res_os = h.rest(b6, stationary=True, ctx=None, world=world, tick=202)
    check("oversleep → excess event, no debt gain", any(
        et == "physio.sleep.excess" for et, _ in res_os["events"]))
    world._close_logs()


def test_death():
    print("\nV5 starvation / dehydration death triggers")
    from wrapper.schemas import PhysiologyBaseline
    from wrapper.vitals import VitalHomeostat, VitalConfig
    world, out = _world()
    world.tick = 100
    cfg = VitalConfig(death_sustain_ticks=5)  # short window for the test
    h = VitalHomeostat(config=cfg, seed_str="d")
    b = PhysiologyBaseline(hunger=99.0, thirst=40.0)
    died = None
    for t in range(10):
        res = h.tick(b, world, None, {}, activity="idle", tick=100 + t)
        if res.died:
            died = res.died
            break
    check("sustained hunger ≥98 → starvation death", died == "starvation",
          str(died))
    b2 = PhysiologyBaseline(hunger=40.0, thirst=99.0)
    died2 = None
    for t in range(10):
        res = h.tick(b2, world, None, {}, activity="idle", tick=200 + t)
        if res.died:
            died2 = res.died
            break
    check("sustained thirst ≥98 → dehydration death", died2 == "dehydration",
          str(died2))
    # NOT at threshold → no death
    b3 = PhysiologyBaseline(hunger=90.0, thirst=90.0)
    died3 = None
    for t in range(30):
        res = h.tick(b3, world, None, {}, activity="idle", tick=300 + t)
        if res.died:
            died3 = res.died
            break
    check("below threshold → no death", died3 is None, str(died3))
    world._close_logs()


def test_lifecycle_integration():
    print("\nV6 lifecycle: intents resolve, events routed, perception shows vitals")
    from wrapper.lifecycle import create_agent
    from wrapper.schemas import BrainSocketConfig, AgentAction, ActionKind
    from crafting.craft_resolver import make_item
    from simulation.context import get_context

    world, out = _world()
    world.tick = 50
    life = create_agent(agent_id="v6", world=world,
                        brain_cfg=BrainSocketConfig(brain_type="mock"))
    life.vitals_active = True  # force vitals for the test
    ctx = get_context(world)
    life._context = ctx
    # give the agent food + water
    life.runtime.inventory.append(
        make_item(kind="meat", display_name="meat",
                  visual_descriptor="fresh meat", weight=0.5,
                  organic_decay_rate=0.15))
    life.runtime.inventory.append(
        make_item(kind="water", display_name="water",
                  visual_descriptor="water in a skin", weight=1.0,
                  organic_decay_rate=0.0))
    # EAT intent
    res = life._resolve_subsystem_action(
        AgentAction(kind=ActionKind.EAT, parameters={"item_kind": "meat"}),
        world, 50)
    check("EAT applied", res["applied"] and "ate" in res["outcome"],
          res["outcome"])
    check("food consumed", all(i.kind != "meat" for i in life.runtime.inventory))
    # DRINK intent
    res = life._resolve_subsystem_action(
        AgentAction(kind=ActionKind.DRINK, parameters={}), world, 51)
    check("DRINK applied", res["applied"] and "drank" in res["outcome"],
          res["outcome"])
    # REST intent (stationary first time)
    res = life._resolve_subsystem_action(
        AgentAction(kind=ActionKind.REST, parameters={}), world, 52)
    check("REST applied", res["applied"], res["outcome"])
    # a full tick runs the homeostat + perception body summary
    life.tick(world)
    check("perception contains bodily state", "Your bodily state" in
          life._last_observation, life._last_observation[:140])
    # vitals events routed through the validator → world.events carries them
    check("no death event at healthy baseline", not any(
        e.get("event_type", "").startswith("physio.starvation")
        or e.get("event_type", "").startswith("physio.dehydration")
        for e in world.events))
    world._close_logs()


def test_worker_wire():
    print("\nV7 vitals stream in agent deltas (research-visible)")
    from api.simulation_worker import SimulationWorker
    from simulation.context import get_context
    from wrapper.lifecycle import create_agent
    from wrapper.schemas import BrainSocketConfig

    world, out = _world()
    life = create_agent(agent_id="v7", world=world,
                        brain_cfg=BrainSocketConfig(brain_type="mock"))
    life.vitals_active = True
    ctx = get_context(world)
    life._context = ctx
    ctx.register_public(type("P", (), {
        "agent_id": "v7",
        "position": {"x": 0.0, "y": 0.0, "z": 1.0},
        "visible_equipment": {}})())
    w = SimulationWorker()
    w._ctx = ctx
    w._pool = [life]
    w._last_public = {}
    # drift a bit so vitals differ from defaults
    from wrapper.vitals import VitalHomeostat
    VitalHomeostat(seed_str="v7").tick(life.traits.physiology, world, ctx,
                                       {}, activity="heavy", tick=10)
    agents, *_ = w._collect_deltas()
    a = agents[0]
    check("delta carries vitals", a.get("vitals") is not None
          and "hunger" in a["vitals"] and "cumulative_injury" in a["vitals"],
          str(a.get("vitals")))
    check("delta carries alive flag", a.get("alive") is True)
    world._close_logs()


def test_engine_managed_sleep():
    print("\nV8 engine-managed sleep: hard wake rules, no LLM while asleep,\n"
          "    excess event capped per session, max-sleep failsafe")
    from wrapper.lifecycle import create_agent
    from wrapper.schemas import BrainSocketConfig
    from simulation.context import get_context

    world, out = _world()
    world.tick = 300
    life = create_agent(agent_id="v8", world=world,
                        brain_cfg=BrainSocketConfig(brain_type="mock"))
    life.vitals_active = True
    ctx = get_context(world)
    life._context = ctx
    ctx.register_public(type("P", (), {
        "agent_id": "v8", "position": {"x": 0.0, "y": 0.0, "z": 1.0},
        "visible_equipment": {}})())
    life.traits.physiology.sleep_debt = 80.0

    # voluntary sleep entry via a REST action
    res = life._resolve_rest(ctx, {}, world, 300)
    check("voluntary sleep entry", res["applied"] and life.sleeping
          and life.sleep_mode == "voluntary", res["outcome"])

    # while asleep: NO LLM calls (check within the first ticks, before wake)
    before = life.stats.llm_calls
    for t in range(301, 304):
        world.tick = t
        life.tick(world)
    check("no LLM calls while asleep", life.stats.llm_calls == before,
          f"{life.stats.llm_calls} vs {before}")
    check("still asleep after 3 ticks", life.sleeping)
    # keep ticking until the engine wakes the agent (hard rule)
    t = 304
    while life.sleeping and t < 340:
        world.tick = t
        life.tick(world)
        t += 1
    check("woke automatically (hard rule)", not life.sleeping)
    check("sleep debt recovered while asleep",
          life.traits.physiology.sleep_debt <= 25,
          f"debt={life.traits.physiology.sleep_debt}")
    wake = [e for e in world.events
            if e.get("event_type") == "physio.wake:natural"]
    check("single natural wake event", len(wake) == 1, str(len(wake)))

    # excess event cap: resting while already rested → ≤1 excess per session
    life.traits.physiology.sleep_debt = 10.0   # already rested
    res = life._resolve_rest(ctx, {}, world, 340)
    check("rest while rested still enters sleep",
          res["applied"] and life.sleeping, res["outcome"])
    before_ex = sum(1 for e in world.events
                    if e.get("event_type") == "physio.sleep.excess")
    world.tick = 341
    life.tick(world)          # asleep + rested → excess path in engine rest
    world.tick = 342
    life.tick(world)          # excess capped (flag); wakes at debt ≤ 25
    after_ex = sum(1 for e in world.events
                   if e.get("event_type") == "physio.sleep.excess")
    check("sleep.excess capped at one per session", after_ex - before_ex == 1,
          f"{after_ex - before_ex} excess events")

    # absolute max-sleep failsafe
    life.traits.physiology.sleep_debt = 60.0
    life.sleeping = True
    life.sleep_mode = "voluntary"
    life._sleep_ticks = 118
    life._excess_event_emitted = False
    world.tick = 360
    life.tick(world)              # tick 119 — under the 120 cap
    check("still asleep under the cap", life.sleeping)
    world.tick = 361
    life.tick(world)              # tick 120 → forced wake
    check("forced wake at max-sleep cap", not life.sleeping)
    forced = [e for e in world.events
              if e.get("event_type") == "physio.wake:forced"]
    check("forced wake event emitted", len(forced) == 1)
    world._close_logs()


def test_collapse_sleep():
    print("\nV9 collapse-sleep: extreme fatigue → engine-forced sleep,\n"
         "    grace delay, eventual wake, no permanent coma")
    from wrapper.lifecycle import create_agent
    from wrapper.schemas import BrainSocketConfig
    from simulation.context import get_context

    world, out = _world()
    world.tick = 300
    life = create_agent(agent_id="v9", world=world,
                        brain_cfg=BrainSocketConfig(brain_type="mock"))
    life.vitals_active = True
    ctx = get_context(world)
    life._context = ctx
    ctx.register_public(type("P", (), {
        "agent_id": "v9", "position": {"x": 0.0, "y": 0.0, "z": 1.0},
        "visible_equipment": {}})())
    life.traits.physiology.sleep_debt = 96.0   # beyond the collapse threshold

    world.tick = 301
    life.tick(world)              # vitals tick → collapse entry
    check("collapse-sleep entered (engine rule)",
          life.sleeping and life.sleep_mode == "collapse")
    check("collapse event emitted",
          any(e.get("event_type") == "physio.fatigue.collapse"
              for e in world.events))
    # grace delay: debt recovers quickly but wake needs grace ticks to elapse
    for t in range(302, 306):
        world.tick = t
        life.tick(world)
    check("still asleep during grace delay",
          life.sleeping, f"mode={life.sleep_mode} t={life._sleep_ticks}")
    # keep ticking until the FIRST wake — then stop (a brain-issued REST
    # afterwards starts a NEW voluntary session, which is correct behaviour)
    t = 306
    while life.sleeping and t < 340:
        world.tick = t
        life.tick(world)
        t += 1
    check("collapse-sleep wakes automatically", not life.sleeping)
    wake = [e for e in world.events
            if e.get("event_type") == "physio.wake:natural"]
    check("wake event after collapse", len(wake) == 1, str(len(wake)))
    excess = [e for e in world.events
              if e.get("event_type") == "physio.sleep.excess"]
    check("no excess spam from collapse sleep", len(excess) <= 1,
          str(len(excess)))
    world._close_logs()


def main():
    test_schema()
    test_drift()
    test_dual_side_penalties()
    test_eat_drink_rest()
    test_death()
    test_lifecycle_integration()
    test_worker_wire()
    test_engine_managed_sleep()
    test_collapse_sleep()
    print(f"\n=== {len(PASS)} passed, {len(FAIL)} failed ===")
    if FAIL:
        print("FAILED:", FAIL)
        sys.exit(1)
    print("ALL GREEN")


if __name__ == "__main__":
    main()
