"""Unit tests for the harvest & hunt intent pipeline.

Run from the repo root:  python tests/test_harvest.py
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


def _make_world(ctx=None):
    from world import World
    out = tempfile.mkdtemp(prefix="og_hv_")
    world = World(seed=42, output_dir=out)
    return world, out


def _agent(x=0.0, y=0.0):
    from simulation.schemas import AgentRuntimeState
    return AgentRuntimeState(position={"x": x, "y": y})


def test_harvest_vegetation():
    print("\nH1 vegetation harvest → timber in inventory, stems reduced")
    from simulation.context import build_context
    from simulation.schemas import VegetationInstance, pos3
    from crafting.craft_resolver import CraftResolver

    world, _ = _make_world()
    ctx = build_context()
    veg = VegetationInstance(uid="veg_00000007_0_0_1_1", kind="grove",
                             species="birch", position=pos3(30, 30, 4),
                             size=10, max_size=10)
    ctx.terrain.biome_contents(0, 0).vegetation.append(veg)
    rt = _agent(31.0, 31.0)
    res = CraftResolver().resolve_harvest(rt, "a1", world,
                                          {"target_uid": veg.uid}, context=ctx)
    check("approved", res["status"] == "approved", res["outcome"])
    check("timber granted", any(i.kind == "timber" for i in rt.inventory)
          and len(rt.inventory) == 3, str(len(rt.inventory)))
    check("stems reduced", veg.size == 7, str(veg.size))
    check("not exhausted", veg.exhausted is False)
    check("event emitted", any(e["event_type"] == "resource.forest.harvested"
                               for e in world.events))
    world._close_logs()


def test_harvest_deposit_exhaustion():
    print("\nH2 deposit harvest → minerals, exhaustion blocks further harvest")
    from simulation.context import build_context
    from simulation.schemas import ResourceDepositInstance, pos3
    from crafting.craft_resolver import CraftResolver

    world, _ = _make_world()
    ctx = build_context()
    dep = ResourceDepositInstance(uid="dep_00000007_0_0_2_2", kind="flint_outcrop",
                                  position=pos3(30, 30, 5), quantity=3,
                                  max_quantity=3)
    ctx.terrain.biome_contents(0, 0).deposits.append(dep)
    rt = _agent(31.0, 31.0)
    r = CraftResolver()
    res1 = r.resolve_harvest(rt, "a1", world, {"target_uid": dep.uid}, context=ctx)
    check("first harvest approved", res1["status"] == "approved"
          and dep.quantity == 1, f"qty={dep.quantity}")
    check("flint granted", any(i.kind == "flint" for i in rt.inventory))
    res2 = r.resolve_harvest(rt, "a1", world, {"target_uid": dep.uid}, context=ctx)
    check("second harvest depletes", res2["status"] == "approved"
          and dep.exhausted and dep.quantity == 0, res2["outcome"])
    check("depleted event", any(e["event_type"] == "resource.mineral.deposit_depleted"
                                for e in world.events))
    n_before = len(rt.inventory)
    res3 = r.resolve_harvest(rt, "a1", world, {"target_uid": dep.uid}, context=ctx)
    check("exhausted target rejected", res3["status"] == "rejected"
          and "exhausted" in res3["outcome"], res3["outcome"])
    check("no inventory change on reject", len(rt.inventory) == n_before)
    check("entity still in world (depleted, not removed)", dep in
          ctx.terrain.biome_contents(0, 0).deposits)
    world._close_logs()


def test_hunt_herd_flee():
    print("\nH3 hunt → meat/hide, herd flees away on next wildlife step")
    from simulation.context import build_context
    from simulation.schemas import WildlifeHerdInstance, pos3
    from crafting.craft_resolver import CraftResolver

    world, _ = _make_world()
    world.tick = 100
    ctx = build_context()
    herd = WildlifeHerdInstance(uid="herd_00000007_0_0_3_3", kind="deer_herd",
                                species="deer", position=pos3(30, 30, 4),
                                size=8)
    ctx.terrain.biome_contents(0, 0).herds.append(herd)
    hunter = _agent(31.0, 31.0)
    r = CraftResolver()
    res = r.resolve_harvest(hunter, "hunter", world, {"target_uid": herd.uid},
                            context=ctx)
    check("hunt approved", res["status"] == "approved", res["outcome"])
    check("meat + hide granted", any(i.kind == "meat" for i in hunter.inventory)
          and any(i.kind == "hide" for i in hunter.inventory))
    check("headcount reduced", herd.size == 6, str(herd.size))
    check("herd fleeing", herd.state == "fleeing" and herd.flee_from ==
          {"x": 31.0, "y": 31.0}, str(herd.state))
    check("hunt event", any(e["event_type"] == "wildlife.hunt_success"
                            for e in world.events))
    # next wildlife step relocates the herd AWAY from the hunter
    d0 = abs(herd.position["x"] - 31.0) + abs(herd.position["y"] - 31.0)
    world.tick = 101
    ctx.step_wildlife(world)
    d1 = abs(herd.position["x"] - 31.0) + abs(herd.position["y"] - 31.0)
    check("herd relocated away from hunter", d1 > d0 + 5.0,
          f"d0={d0:.1f} d1={d1:.1f} pos={herd.position}")
    check("fleeing state persists on first step", herd.state == "fleeing")
    for _ in range(8):
        world.tick += 1
        ctx.step_wildlife(world)
    check("herd settles back after fleeing", herd.state != "fleeing"
          and herd.flee_from is None, str(herd.state))
    world._close_logs()


def test_hunt_wipeout():
    print("\nH4 hunt to zero removes the herd entity")
    from simulation.context import build_context
    from simulation.schemas import WildlifeHerdInstance, pos3
    from crafting.craft_resolver import CraftResolver

    world, _ = _make_world()
    ctx = build_context()
    herd = WildlifeHerdInstance(uid="herd_00000007_0_0_4_4", kind="boar_sounder",
                                species="boar", position=pos3(30, 30, 4),
                                size=2)
    ctx.terrain.biome_contents(0, 0).herds.append(herd)
    r = CraftResolver()
    res1 = r.resolve_harvest(_agent(31, 31), "a", world, {"target_uid": herd.uid},
                             context=ctx)
    check("first hunt takes both head", res1["status"] == "approved"
          and herd.size == 0, res1["outcome"])
    check("herd removed from world", herd not in
          ctx.terrain.biome_contents(0, 0).herds)
    res2 = r.resolve_harvest(_agent(31, 31), "a", world, {"target_uid": herd.uid},
                             context=ctx)
    check("hunting removed herd → rejected", res2["status"] in ("rejected", "invalid")
          and "herd" in res2["outcome"], res2["outcome"])
    world._close_logs()


def test_hunt_injury():
    print("\nH5 dangerous prey can injure the agent (deterministic roll)")
    from simulation.context import build_context
    from simulation.schemas import WildlifeHerdInstance, pos3
    from crafting.craft_resolver import CraftResolver

    world, _ = _make_world()
    world.tick = 100
    ctx = build_context()
    ctx.world_seed = "abc"
    herd = WildlifeHerdInstance(uid="herd_test_5_5", kind="wolf_pack",
                                species="wolf", position=pos3(30, 30, 4),
                                size=5)
    ctx.terrain.biome_contents(0, 0).herds.append(herd)
    rt = _agent(31.0, 31.0)
    r = CraftResolver()
    # force the injury roll low (0.1 < wolf risk 0.25)
    orig = r._roll
    r._roll = lambda context, uid, tick, salt: 0.1
    res = r.resolve_harvest(rt, "a1", world, {"target_uid": herd.uid}, context=ctx)
    r._roll = orig
    check("injury recorded", rt.injuries == 1, f"injuries={rt.injuries}")
    check("injury event", any(e["event_type"] == "wildlife.hunt_injury"
                              for e in world.events))
    check("injury noted in outcome", "injured" in res["outcome"])
    # low-risk prey never injures
    world2, _ = _make_world()
    ctx2 = build_context()
    ctx2.world_seed = "abc"
    deer = WildlifeHerdInstance(uid="herd_test_6_6", kind="deer_herd",
                                species="deer", position=pos3(30, 30, 4),
                                size=5)
    ctx2.terrain.biome_contents(0, 0).herds.append(deer)
    rt2 = _agent(31.0, 31.0)
    r2 = CraftResolver()
    r2._roll = lambda context, uid, tick, salt: 0.01
    r2.resolve_harvest(rt2, "a2", world2, {"target_uid": deer.uid}, context=ctx2)
    check("deer never injures", rt2.injuries == 0)
    world._close_logs()
    world2._close_logs()


def test_rejections():
    print("\nH6 out-of-range / unknown-target / capacity rejections")
    from simulation.context import build_context
    from simulation.schemas import ResourceDepositInstance, pos3
    from crafting.craft_resolver import CraftResolver

    world, _ = _make_world()
    ctx = build_context()
    dep = ResourceDepositInstance(uid="dep_00000007_0_0_7_7", kind="clay_bed",
                                  position=pos3(30, 30, 4), quantity=5)
    ctx.terrain.biome_contents(0, 0).deposits.append(dep)
    rt = _agent(100.0, 100.0)  # way out of range
    r = CraftResolver()
    res = r.resolve_harvest(rt, "a", world, {"target_uid": dep.uid}, context=ctx)
    check("out-of-range rejected with distance", res["status"] == "rejected"
          and "out of range" in res["outcome"], res["outcome"])
    check("no inventory change", rt.inventory == [])
    check("no event on reject", world.events == [])
    res2 = r.resolve_harvest(rt, "a", world, {"target_uid": "veg_nope_0_0"}, context=ctx)
    check("unknown target rejected", res2["status"] == "invalid"
          and "no native entity" in res2["outcome"])
    res3 = r.resolve_harvest(rt, "a", world, {}, context=ctx)
    check("missing target_uid rejected", res3["status"] == "invalid"
          and "target_uid" in res3["outcome"])
    # capacity: tiny inventory cap blocks granting but keeps source cut
    rt2 = _agent(31.0, 31.0)
    rt2.inventory_max_weight = 0.1
    dep2 = ResourceDepositInstance(uid="dep_00000007_0_0_8_8", kind="stone",
                                   position=pos3(30, 30, 4), quantity=5)
    ctx.terrain.biome_contents(0, 0).deposits.append(dep2)
    res4 = r.resolve_harvest(rt2, "a", world, {"target_uid": dep2.uid}, context=ctx)
    check("capacity: approved but 0 items granted", res4["status"] == "approved"
          and rt2.inventory == [], res4["outcome"])
    world._close_logs()


def test_regrowth():
    print("\nH7 vegetation regrows (non-exhausted only); deposits never regrow")
    from simulation.context import build_context
    from simulation.schemas import VegetationInstance, pos3
    from simulation.context import _hash_scalar

    world, _ = _make_world()
    world.tick = 10
    import simulation.context as sc
    ctx = build_context()
    ctx.world_seed = "reg"
    # force every wildlife roll low → regrowth fires every tick
    sc._hash_scalar = lambda seed, salt, tick: 0.001
    try:
        veg = VegetationInstance(uid="veg_test_1_1", kind="grove", species="birch",
                                 position=pos3(30, 30, 4), size=2, max_size=10)
        exhausted = VegetationInstance(uid="veg_test_2_2", kind="grove",
                                       species="birch", position=pos3(40, 40, 4),
                                       size=0, max_size=10, exhausted=True)
        dep = ctx.terrain.biome_contents(0, 0)
        dep.vegetation.extend([veg, exhausted])
        grew = 0
        for _ in range(50):
            world.tick += 1
            ctx.step_wildlife(world)
            if veg.size > 2:
                grew += 1
                break
        check("non-exhausted grove regrows", grew == 1, f"size={veg.size}")
        check("exhausted grove never regrows", exhausted.size == 0
              and exhausted.exhausted, str(exhausted.size))
        # deposits never regrow: quantity stays 0 after depletion
        from simulation.schemas import ResourceDepositInstance
        d = ResourceDepositInstance(uid="dep_test_3_3", kind="iron_ore",
                                    position=pos3(50, 50, 5), quantity=0,
                                    exhausted=True)
        ctx.terrain.biome_contents(0, 0).deposits.append(d)
        for _ in range(50):
            world.tick += 1
            ctx.step_wildlife(world)
        check("deposits never regrow", d.quantity == 0 and d.exhausted)
    finally:
        sc._hash_scalar = _hash_scalar  # restore
    world._close_logs()


def test_perception_cues():
    print("\nH8 perception shows cut-over groves, empty deposits, fleeing herds")
    from simulation.context import build_context
    from simulation.schemas import (
        AgentRuntimeState, ResourceDepositInstance, VegetationInstance,
        WildlifeHerdInstance, pos3)
    from world import World

    world, _ = _make_world()
    ctx = build_context()
    native = {
        "vegetation": [VegetationInstance(
            uid="veg_t", kind="grove", species="birch",
            position=pos3(30, 30, 4), size=2, max_size=10)],
        "deposits": [ResourceDepositInstance(
            uid="dep_t", kind="flint_outcrop", position=pos3(33, 33, 5),
            quantity=0, exhausted=True)],
        "herds": [WildlifeHerdInstance(
            uid="herd_t", kind="deer_herd", species="deer",
            position=pos3(30, 30, 4), size=7, state="fleeing",
            flee_from={"x": 31.0, "y": 31.0})],
    }
    rt = AgentRuntimeState(position={"x": 35.0, "y": 35.0}, vision_radius_base=50.0)
    obs = ctx.ensure_perception().perceive(
        "a", world, rt, ctx.world_objects, ctx.agents_public,
        structures=ctx.structures, research=ctx.research, terrain=ctx.terrain,
        native=native)
    check("mostly cut-over grove", "mostly cut-over, few stems left" in obs, obs[:150])
    check("empty deposit", "empty flint_outcrop, exhausted" in obs)
    check("fleeing herd", "fleeing in panic" in obs)
    world._close_logs()


def test_worker_deltas():
    print("\nH9 native_entities deltas stream size/exhaustion updates")
    from api.simulation_worker import SimulationWorker
    from simulation.context import build_context
    from simulation.schemas import (
        AgentRuntimeState, VegetationInstance, pos3)

    w = SimulationWorker()
    ctx = build_context()
    veg = VegetationInstance(uid="veg_00000007_0_0_9_9", kind="grove",
                             species="birch", position=pos3(30, 30, 4),
                             size=10, max_size=10)
    ctx.terrain.biome_contents(0, 0).vegetation.append(veg)
    w._ctx = ctx
    w._pool = [type("A", (), {"runtime": AgentRuntimeState(position={"x": 0, "y": 0})})()]
    w._last_terrain = set()
    w._last_native = {}
    first = w._collect_native(w._wanted_chunk_keys(), new_only=False)
    check("initial add", any(n["uid"] == veg.uid and n["action"] == "add"
                             and n["size"] == 10 for n in first))
    # mutate the grove (harvest) — same uid now tracked → UPDATE delta
    veg.size = 7
    second = w._collect_native(w._wanted_chunk_keys(), new_only=False)
    upd = [n for n in second if n["uid"] == veg.uid]
    check("update action after harvest", upd and upd[0]["action"] == "update"
          and upd[0]["size"] == 7, str(upd[:1]))
    # exhausted → label reflects it
    veg.size = 0
    veg.exhausted = True
    w._last_native = {}
    third = w._collect_native(w._wanted_chunk_keys(), new_only=False)
    upd3 = [n for n in third if n["uid"] == veg.uid]
    check("exhausted label on wire", upd3 and "(cut over)" in upd3[0]["label"],
          str(upd3[:1]))


def main():
    test_harvest_vegetation()
    test_harvest_deposit_exhaustion()
    test_hunt_herd_flee()
    test_hunt_wipeout()
    test_hunt_injury()
    test_rejections()
    test_regrowth()
    test_perception_cues()
    test_worker_deltas()
    print(f"\n=== {len(PASS)} passed, {len(FAIL)} failed ===")
    if FAIL:
        print("FAILED:", FAIL)
        sys.exit(1)
    print("ALL GREEN")


if __name__ == "__main__":
    main()
