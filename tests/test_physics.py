"""Unit tests for ballistic & propulsion physics (3D trajectories).

Run from the repo root:  python tests/test_physics.py
"""
import json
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
    out = tempfile.mkdtemp(prefix="og_phy_")
    return World(seed=42, output_dir=out)


def _step_until(world, physics, states, structures=None, max_ticks=4000):
    """Step physics until any object reaches a terminal state."""
    events = []
    for _ in range(max_ticks):
        world.tick += 1
        events.extend(physics.step(world, structures or {}, {}))
        done = [o for o in list(physics.projectiles.values())
                if o.state in states]
        done += [c for c in list(physics.crafts.values()) if c.state in states]
        if done:
            return done[0], events
    return None, events


def test_projectile_arc():
    print("\nP1 projectile: gravity arc → impact at ground, research record")
    from spatial.physics import PhysicsResolver
    from spatial.terrain import TerrainChunkSystem

    world = _world()
    phys = PhysicsResolver(TerrainChunkSystem(seed=7))
    proj = phys.launch_projectile("agent_1", world,
                                  {"kind": "thrown_rock", "x": 100.0, "y": 100.0,
                                   "speed": 9.0, "angle_deg": 40.0})
    check("projectile launched flying", proj.state == "flying")
    check("launch position has z", proj.position.get("z", 0.0) >= 0.0,
          str(proj.position))
    landed, events = _step_until(world, phys, {"impacted", "near_miss"})
    check("projectile impacted", landed is not None
          and landed.state in ("impacted", "near_miss"), str(landed.state if landed else None))
    check("trajectory sampled (>= 5 points)", len(proj.trajectory) >= 5,
          str(len(proj.trajectory)))
    check("arc rose above launch", proj.max_altitude > proj.position.get("z", 0.0),
          f"peak {proj.max_altitude:.1f}")
    check("impact at terrain ground", landed.impact_position is not None
          and landed.impact_position["z"] <= proj.max_altitude,
          str(landed.impact_position))
    recs = phys.research.by_category("ballistic")
    check("ballistic research record auto-generated", len(recs) >= 1,
          recs[0].title if recs else "")
    obs_path = os.path.join(world.output_dir, "observations.jsonl")
    check("observations dataset written", os.path.exists(obs_path))
    with open(obs_path, encoding="utf-8") as fh:
        lines = [json.loads(l) for l in fh if l.strip()]
    check("trajectory dataset in audit", any(
        l.get("kind") == "trajectory_dataset" for l in lines))
    check("research record in audit", any(
        l.get("kind") == "research_record" for l in lines))
    world._close_logs()


def test_rocket_orbit():
    print("\nP2 rocket: fuel/thrust/drag → sustained orbital flight")
    from spatial.physics import PhysicsResolver
    from spatial.terrain import TerrainChunkSystem

    world = _world()
    phys = PhysicsResolver(TerrainChunkSystem(seed=7))
    craft = phys.launch_craft("agent_1", world,
                              {"kind": "rocket", "x": 100.0, "y": 100.0,
                               "fuel": 500.0, "thrust_accel": 1.6,
                               "orbital_threshold_speed": 28.0})
    check("craft launched ascending", craft.state == "ascending")
    orbiting, events = _step_until(world, phys, {"orbiting", "crashed"})
    check("rocket reached orbit", orbiting is not None
          and orbiting.state == "orbiting",
          f"{orbiting.state if orbiting else None} alt {craft.altitude_max:.0f}")
    check("fuel consumed", craft.fuel < 500.0, str(craft.fuel))
    check("trajectory climbs 3D", craft.trajectory[-1]["z"] > 300.0,
          str(craft.trajectory[-1]))
    recs = phys.research.by_category("orbital")
    check("orbital research record", len(recs) >= 1, recs[0].title if recs else "")
    world._close_logs()


def test_rocket_crash():
    print("\nP3 rocket with scarce fuel → crash + propulsion research")
    from spatial.physics import PhysicsResolver
    from spatial.terrain import TerrainChunkSystem

    world = _world()
    phys = PhysicsResolver(TerrainChunkSystem(seed=7))
    craft = phys.launch_craft("agent_1", world,
                              {"kind": "rocket", "x": 100.0, "y": 100.0,
                               "fuel": 4.0, "thrust_accel": 1.0})
    crashed, events = _step_until(world, phys, {"orbiting", "crashed"})
    check("rocket crashed (insufficient fuel)", crashed is not None
          and crashed.state == "crashed",
          f"{crashed.state if crashed else None} alt {craft.altitude_max:.0f}")
    check("crash position recorded", craft.crash_position is not None)
    recs = phys.research.by_category("propulsion")
    check("propulsion research record", len(recs) >= 1, recs[0].title if recs else "")
    check("no orbital record on crash", not phys.research.by_category("orbital"))
    world._close_logs()


def test_structure_collision():
    print("\nP4 projectile strikes a structure instead of the ground")
    from spatial.physics import PhysicsResolver
    from spatial.terrain import TerrainChunkSystem
    from simulation.schemas import StructureFloor, StructureInstance, pos3

    world = _world()
    terrain = TerrainChunkSystem(seed=7)
    phys = PhysicsResolver(terrain)
    # find a low, flat launch site (avoid hillside pre-impacts)
    site = None
    for sx in range(0, 700, 100):
        for sy in range(0, 700, 100):
            if (terrain.ground_z(sx, sy) < 6.0
                    and terrain.ground_z(sx + 20, sy) < 8.0):
                site = (float(sx), float(sy))
                break
        if site:
            break
    site = site or (0.0, 0.0)
    base_z = terrain.ground_z(site[0] + 20.0, site[1])
    struct = StructureInstance(
        uid="s1", kind="tower", display_name="Watch Tower",
        position=pos3(site[0] + 20.0, site[1], base_z),
        floors=[StructureFloor(index=0, z_elevation=3.0)],
        height_m=base_z + 9.0, built_by="a", built_tick=0)
    proj = phys.launch_projectile("agent_1", world,
                                  {"kind": "spear", "x": site[0],
                                   "y": site[1], "speed": 10.0, "angle_deg": 20.0,
                                   "heading_deg": 0.0})
    landed, events = _step_until(world, phys, {"impacted", "near_miss"},
                                 structures={"s1": struct}, max_ticks=2000)
    check("projectile terminated", landed is not None)
    hits = [e for e in events if e.get("type") == "structure_hit"]
    check("structure collision detected", len(hits) >= 1,
          str([e.get("structure") for e in hits]))
    world._close_logs()


def main():
    test_projectile_arc()
    test_rocket_orbit()
    test_rocket_crash()
    test_structure_collision()
    print(f"\n=== {len(PASS)} passed, {len(FAIL)} failed ===")
    if FAIL:
        print("FAILED:", FAIL)
        sys.exit(1)
    print("ALL GREEN")


if __name__ == "__main__":
    main()
