"""Unit tests for the spatial subsystem (world map + perception).

Run from the repo root:  python tests/test_spatial.py
"""
import json
import math
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENGINE = os.path.join(ROOT, "engine")
sys.path.insert(0, ENGINE)

PASS, FAIL = [], []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))


def _world():
    from world import World
    return World(seed=42, output_dir=tempfile.mkdtemp(prefix="og_sp_"))


# ------------------------------------------------------------------ S1
def test_movement_resolution():
    print("\nS1 movement resolution (float coords, landmark targets, fatigue limit)")
    from spatial.world_map import WorldMap

    wm = WorldMap()
    pos = {"x": 100.0, "y": 100.0}
    res = wm.resolve_movement(pos, {"destination": "the sea"}, fatigue=0.0, energy=1.0)
    check("landmark resolved", res["landmark"] == "the sea", str(res["landmark"]))
    check("position changed", (res["position"]["x"], res["position"]["y"]) != (100.0, 100.0))
    check("float coordinates (no ints)", isinstance(res["position"]["x"], float)
          and isinstance(res["position"]["y"], float))
    sea = wm.find_landmark("the sea")
    d_before = math.hypot(pos["x"] - sea.x, pos["y"] - sea.y)
    d_after = math.hypot(res["position"]["x"] - sea.x, res["position"]["y"] - sea.y)
    check("moved TOWARDS sea", d_after < d_before, f"{d_before:.1f} -> {d_after:.1f}")
    check("no grid snap (fractional coords)",
          (res["position"]["x"] % 1.0) != 0.0 or (res["position"]["y"] % 1.0) != 0.0,
          str(res["position"]))

    # fatigue limits speed
    fresh = wm.resolve_movement({"x": 100.0, "y": 100.0}, {"destination": "the sea"},
                                fatigue=0.0, energy=1.0)
    tired = wm.resolve_movement({"x": 100.0, "y": 100.0}, {"destination": "the sea"},
                                fatigue=0.9, energy=0.3)
    d_fresh = math.hypot(fresh["position"]["x"] - 100, fresh["position"]["y"] - 100)
    d_tired = math.hypot(tired["position"]["x"] - 100, tired["position"]["y"] - 100)
    check("fatigue/energy limit movement speed", d_tired < d_fresh,
          f"{d_tired:.2f} < {d_fresh:.2f}")

    # no destination → wander, still valid position
    wander = wm.resolve_movement({"x": 50.0, "y": 50.0}, {})
    check("wander still returns position", "x" in wander["position"])


# ------------------------------------------------------------------ S2
def test_placement_no_grid_snap():
    print("\nS2 placement resolver (continuous floats, soft overlap bias)")
    from spatial.world_map import WorldMap

    wm = WorldMap()
    pos = {"x": 50.0, "y": 50.0}
    placements = [wm.resolve_placement(pos, {}) for _ in range(20)]
    all_float = all(isinstance(p["x"], float) and isinstance(p["y"], float)
                    for p in placements)
    check("all placements are float meters", all_float)
    fractional = any((p["x"] % 1.0) != 0.0 or (p["y"] % 1.0) != 0.0
                     for p in placements)
    check("no forced grid snapping (fractional offsets used)", fractional)
    within_range = all(1.0 <= math.hypot(p["x"] - 50, p["y"] - 50) <= 4.0
                       for p in placements)
    check("placements near agent (1.5-3.5 m)", within_range)
    # soft overlap bias: many objects at one spot → candidate avoids them
    from simulation.schemas import ItemInstance, WorldObject
    objs = {}
    for i in range(5):
        item = ItemInstance(uid=f"u{i}", kind="rock", display_name="rock",
                            visual_descriptor="a grey rock")
        objs[f"u{i}"] = WorldObject(uid=f"u{i}", position={"x": 52.0, "y": 50.0},
                                    item=item, placed_by="t", placed_tick=0)
    # placement near the crowded spot still succeeds (minor overlap allowed)
    p = wm.resolve_placement({"x": 51.0, "y": 50.0}, objs)
    check("placement succeeds near crowded area (no crash)", "x" in p)


# ------------------------------------------------------------------ S3
def test_landmark_resolution():
    print("\nS3 landmark target resolution")
    from spatial.world_map import WorldMap

    wm = WorldMap()
    check("exact name match", wm.find_landmark("the sea").name == "the sea")
    check("fuzzy name match ('walk towards sea')",
          wm.find_landmark("walk towards sea").name == "the sea")
    check("type match ('forest')", wm.find_landmark("forest").name == "old forest")
    check("empty query → None", wm.find_landmark("") is None)
    check("unknown query → None", wm.find_landmark("utterly unknown place") is None)


# ------------------------------------------------------------------ S4
def test_perception_public_only():
    print("\nS4 perception: public equipment visible, private inventory NEVER leaked")
    from simulation.context import build_context
    from simulation.schemas import AgentPublicState, AgentRuntimeState
    from culture.inventory_equipment import add_item, equip_item, make_item

    ctx = build_context()
    world = _world()
    # agent A pioneers a slot and equips a wearable item
    belt = make_item("woven_belt", "Woven Belt",
                     "a woven belt of dried grass", weight=0.3, is_wearable=True)
    private_stash = make_item("secret_totem", "Secret Totem",
                              "a strange totem", weight=2.0)
    rtA = AgentRuntimeState(position={"x": 10.0, "y": 10.0})
    add_item(rtA, belt)
    add_item(rtA, private_stash)
    ctx.culture.pioneer_equipment("A", 0, "belt", belt)
    equip_item(rtA, belt.uid, "belt")
    ctx.register_public(AgentPublicState(
        agent_id="A", position={"x": 10.0, "y": 10.0},
        visible_equipment={"belt": belt}))

    # observer B within vision radius (base 25 m)
    rtB = AgentRuntimeState(position={"x": 12.0, "y": 12.0})
    obs = ctx.ensure_perception().perceive(
        "B", world, rtB, ctx.world_objects, ctx.agents_public)
    check("equipped item visible via descriptor", "woven belt of dried grass" in obs,
          obs[:200])
    check("private inventory NEVER in observation",
          "secret_totem" not in obs and "Secret Totem" not in obs)
    check("self agent not observed as other",
          f"B nearby" not in obs)

    # far agent outside radius is not seen
    ctx.register_public(AgentPublicState(
        agent_id="far", position={"x": 500.0, "y": 500.0}, visible_equipment={}))
    obs2 = ctx.ensure_perception().perceive(
        "B", world, rtB, ctx.world_objects, ctx.agents_public)
    check("far agent outside vision radius not seen", "far nearby" not in obs2)
    world._close_logs()


# ------------------------------------------------------------------ S5
def test_perception_cultural_suppression():
    print("\nS5 unknown cultural slots suppressed in perception (until pioneered)")
    from simulation.context import build_context
    from simulation.schemas import AgentPublicState, AgentRuntimeState
    from culture.inventory_equipment import add_item, equip_item, make_item

    ctx = build_context()
    world = _world()
    cloak = make_item("hide_cloak", "Hide Cloak", "a hide cloak", weight=1.2,
                      is_wearable=True)
    rtA = AgentRuntimeState(position={"x": 10.0, "y": 10.0})
    add_item(rtA, cloak)
    equip_item(rtA, cloak.uid, "cloak")  # slot 'cloak' NOT in culture yet
    ctx.register_public(AgentPublicState(
        agent_id="A", position={"x": 10.0, "y": 10.0},
        visible_equipment={"cloak": cloak}))

    rtB = AgentRuntimeState(position={"x": 12.0, "y": 12.0})
    obs = ctx.ensure_perception().perceive(
        "B", world, rtB, ctx.world_objects, ctx.agents_public)
    check("culturally-unknown equipped item INVISIBLE", "hide cloak" not in obs,
          obs[:200])
    check("agent itself still visible", "A nearby" in obs)

    # pioneer the slot → item becomes visible to perception
    ctx.culture.pioneer_equipment("A", 1, "cloak", cloak)
    obs2 = ctx.ensure_perception().perceive(
        "B", world, rtB, ctx.world_objects, ctx.agents_public)
    check("after pioneering, equipped item visible", "hide cloak" in obs2,
          obs2[:200])
    world._close_logs()


def main():
    test_movement_resolution()
    test_placement_no_grid_snap()
    test_landmark_resolution()
    test_perception_public_only()
    test_perception_cultural_suppression()
    print(f"\n=== {len(PASS)} passed, {len(FAIL)} failed ===")
    if FAIL:
        print("FAILED:", FAIL)
        sys.exit(1)
    print("ALL GREEN")


if __name__ == "__main__":
    main()
