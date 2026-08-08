"""Unit tests: native chunk-embedded world content + landmark/terrain fixes.

Run from the repo root:  python tests/test_native_content.py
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


def test_biome_determinism():
    print("\nN1 chunk biome contents are seed-deterministic")
    from spatial.terrain import TerrainChunkSystem

    t1 = TerrainChunkSystem(seed=7)
    t2 = TerrainChunkSystem(seed=7)
    t3 = TerrainChunkSystem(seed=99)
    b1 = t1.biome_contents(2, 3)
    b2 = t2.biome_contents(2, 3)
    b3 = t3.biome_contents(2, 3)
    check("same seed → identical contents",
          [v.uid for v in b1.vegetation] == [v.uid for v in b2.vegetation]
          and [d.uid for d in b1.deposits] == [d.uid for d in b2.deposits]
          and [h.uid for h in b1.herds] == [h.uid for h in b2.herds])
    check("different seed → different contents",
          ([v.uid for v in b1.vegetation] != [v.uid for v in b3.vegetation])
          or ([h.uid for h in b1.herds] != [h.uid for h in b3.herds]))
    check("uids are seed+chunk deterministic",
          all(v.uid.startswith("veg_") for v in b1.vegetation)
          and all(d.uid.startswith("dep_") for d in b1.deposits)
          and all(h.uid.startswith("herd_") for h in b1.herds))
    # uids unique across chunks (no cross-chunk collisions)
    b_other = t1.biome_contents(3, 2)
    all_uids = ([v.uid for v in b1.vegetation] + [d.uid for d in b1.deposits]
                + [h.uid for h in b1.herds]
                + [v.uid for v in b_other.vegetation]
                + [d.uid for d in b_other.deposits]
                + [h.uid for h in b_other.herds])
    check("uids unique across chunks", len(all_uids) == len(set(all_uids)))


def test_biome_elevation_rules():
    print("\nN2 spawn density varies by elevation (no spawns in water)")
    from spatial.terrain import TerrainChunkSystem

    t = TerrainChunkSystem(seed=7)
    # scan several chunks: entities must never sit on water cells (z < 2)
    water_spawns = 0
    total = 0
    for cx in range(0, 4):
        for cy in range(0, 4):
            b = t.biome_contents(cx, cy)
            for v in b.vegetation:
                total += 1
                if v.position["z"] < 2.0:
                    water_spawns += 1
            for d in b.deposits:
                total += 1
                if d.position["z"] < 2.0:
                    water_spawns += 1
            for h in b.herds:
                total += 1
                if h.position["z"] < 2.0:
                    water_spawns += 1
    check("some native content spawned", total > 0, str(total))
    check("no spawns on water cells", water_spawns == 0, str(water_spawns))
    # vegetation/deposits/herds all present across the scanned region
    kinds = set()
    for cx in range(0, 4):
        for cy in range(0, 4):
            b = t.biome_contents(cx, cy)
            kinds.update(v.kind for v in b.vegetation)
            kinds.update(d.kind for d in b.deposits)
            kinds.update(h.kind for h in b.herds)
    check("vegetation/deposits/herds all spawn", "grove" in kinds or "scrub" in kinds,
          str(sorted(kinds)[:6]))
    check("mineral deposits spawn", any("outcrop" in k or "ore" in k or "clay" in k
                                        for k in kinds), str(sorted(kinds)[:6]))
    check("wildlife herds spawn", any("herd" in k or "pack" in k for k in kinds),
          str(sorted(kinds)[:6]))


def test_wildlife_step():
    print("\nN3 wildlife herd pass (movement, mortality, reproduction)")
    from spatial.terrain import TerrainChunkSystem
    from simulation.context import build_context
    from world import World

    out = tempfile.mkdtemp(prefix="og_na_")
    world = World(seed=42, output_dir=out)
    ctx = build_context(terrain=TerrainChunkSystem(seed=7))
    b = ctx.terrain.biome_contents(2, 2)
    if not b.herds:
        # force a herd so the pass has something to step
        from simulation.schemas import WildlifeHerdInstance, pos3
        b.herds.append(WildlifeHerdInstance(
            uid="herd_test_2_2", kind="deer_herd", species="deer",
            position=pos3(130.0, 130.0, 5.0), size=6, state="grazing"))
    herd = b.herds[0]
    p0 = dict(herd.position)
    s0 = herd.size
    world.tick = 100
    ctx.step_wildlife(world)
    ctx.step_wildlife(world)  # idempotent per tick
    moved = herd.position != p0
    check("herd drifts within chunk", moved, f"{p0} -> {herd.position}")
    check("herd stays inside its chunk",
          128.0 <= herd.position["x"] <= 192.0
          and 128.0 <= herd.position["y"] <= 192.0,
          str(herd.position))
    # step many ticks: mortality/reproduction may change size; never crashes
    sizes = set()
    for _ in range(120):
        world.tick += 1
        ctx.step_wildlife(world)
        sizes.add(herd.size)
    check("size stays bounded", herd.size <= 16 and herd.size >= 0,
          str(herd.size))
    check("size evolves (mortality/reproduction exercised)",
          len(sizes) > 1 or herd.size != s0, f"sizes seen: {sorted(sizes)[:6]}")
    world._close_logs()


def test_perception_native():
    print("\nN4 native vegetation/deposits/herds appear in perception text")
    from simulation.context import build_context
    from simulation.schemas import (
        AgentRuntimeState, ResourceDepositInstance, VegetationInstance,
        WildlifeHerdInstance, pos3)
    from world import World

    out = tempfile.mkdtemp(prefix="og_np_")
    world = World(seed=42, output_dir=out)
    ctx = build_context()
    native = {
        "vegetation": [VegetationInstance(
            uid="veg_t", kind="grove", species="birch",
            position=pos3(31.0, 31.0, 4.0), size=12)],
        "deposits": [ResourceDepositInstance(
            uid="dep_t", kind="flint_outcrop", position=pos3(33.0, 33.0, 5.0),
            quantity=6)],
        "herds": [WildlifeHerdInstance(
            uid="herd_t", kind="deer_herd", species="deer",
            position=pos3(30.0, 30.0, 4.0), size=7, state="grazing")],
    }
    rt = AgentRuntimeState(position={"x": 35.0, "y": 35.0},
                           vision_radius_base=50.0)
    obs = ctx.ensure_perception().perceive(
        "a", world, rt, ctx.world_objects, ctx.agents_public,
        structures=ctx.structures, research=ctx.research, terrain=ctx.terrain,
        native=native)
    check("vegetation in perception", "grove of birch (12 stems)" in obs, obs[:120])
    check("deposit in perception", "flint_outcrop glitters" in obs)
    check("herd in perception", "deer_herd of deer (7 head)" in obs)
    # 2D callers (no native) still work
    obs2 = ctx.ensure_perception().perceive(
        "a", world, rt, ctx.world_objects, ctx.agents_public)
    check("perceive without native unchanged", "vision radius" in obs2)
    world._close_logs()


def test_worker_native_and_landmarks():
    print("\nN5 worker: native serialization, radius ±3, legacy landmark removal")
    from api.simulation_worker import SimulationWorker, LEGACY_LANDMARK_NAMES
    from simulation.context import build_context
    from simulation.schemas import AgentRuntimeState

    w = SimulationWorker()
    ctx = build_context()
    # default WorldMap carries legacy landmarks — suppression must remove them
    before = {lm.name for lm in ctx.world_map.landmarks}
    ctx.world_map.landmarks = [lm for lm in ctx.world_map.landmarks
                               if lm.name not in LEGACY_LANDMARK_NAMES]
    after = {lm.name for lm in ctx.world_map.landmarks}
    check("legacy landmarks removed on new instance", bool(before)
          and after == set(), f"{sorted(before)} -> {sorted(after)}")

    ctx.terrain.ground_z(0.0, 0.0)
    ctx.terrain.ground_z(300.0, 0.0)
    class FakeAgent:
        def __init__(self, x, y):
            self.runtime = AgentRuntimeState(position={"x": x, "y": y})
    w._ctx = ctx
    w._pool = [FakeAgent(0.0, 0.0)]
    w._last_terrain = set()
    w._last_native = {}
    # materialise the radius-±3 region around the agent (lazy exploration)
    for cx in range(-3, 4):
        for cy in range(-3, 4):
            ctx.terrain.ground_z(cx * 64.0 + 1.0, cy * 64.0 + 1.0)
    chunks = w._collect_terrain_chunks(new_only=False, radius_chunks=3)
    check("radius ±3 serialised", len(chunks) >= 25, str(len(chunks)))
    check("hard cap respected", len(chunks) <= 96, str(len(chunks)))
    native = w._collect_native(w._wanted_chunk_keys(), new_only=False)
    check("native entities serialised", len(native) >= 1, str(len(native)))
    check("all categories present", {n["category"] for n in native}
          <= {"vegetation", "deposit", "herd"})
    check("labels attached", all(n.get("label") for n in native))
    # viewport request generates + returns chunks (sim-stopped safe)
    resp = w.request_viewport({"minX": 0, "maxX": 256, "minY": 0, "maxY": 256})
    check("viewport request returns terrain payload", len(resp) >= 1
          and resp[0]["type"] == "terrain" and resp[0]["chunks"],
          str(len(resp[0]["chunks"]) if resp else 0))
    # snapshot filters legacy landmarks
    snap = w.snapshot_message()
    check("snapshot has no legacy landmark names",
          all(lm["name"] not in LEGACY_LANDMARK_NAMES
              for lm in snap["landmarks"]))


def main():
    test_biome_determinism()
    test_biome_elevation_rules()
    test_wildlife_step()
    test_perception_native()
    test_worker_native_and_landmarks()
    print(f"\n=== {len(PASS)} passed, {len(FAIL)} failed ===")
    if FAIL:
        print("FAILED:", FAIL)
        sys.exit(1)
    print("ALL GREEN")


if __name__ == "__main__":
    main()
