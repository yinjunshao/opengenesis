"""Unit tests for the revised spatial subsystem (seed isolation, semantic
structures, storm damage, parameter completeness).

Run from the repo root:  python tests/test_structures3d.py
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


class VerdictBrain:
    def __init__(self, verdict):
        self.verdict = verdict
        self.calls = 0

    def think_messages(self, messages):
        self.calls += 1
        return json.dumps(self.verdict), {"finish_reason": "stop"}

    def think(self, prompt):
        return self.think_messages([{"role": "user", "content": prompt}])


def _setup(verdict=None):
    from world import World
    from orchestrator.orchestrator import WorldOrchestrator
    from simulation.context import build_context
    from simulation.schemas import AgentRuntimeState
    from culture.inventory_equipment import add_item, make_item

    out = tempfile.mkdtemp(prefix="og_3d_")
    world = World(seed=42, output_dir=out)
    brain = VerdictBrain(verdict or {"approved": True,
                                     "verdict_reason": "plausible",
                                     "is_pioneering": True,
                                     "structural_risk_score": 0.3})
    ctx = build_context(orchestrator=WorldOrchestrator(brain=brain))
    rt = AgentRuntimeState(position={"x": 100.0, "y": 100.0})
    materials = []
    for kind in ("stone", "timber") * 4:
        m = make_item(kind, kind.title(), f"a {kind}", weight=2.0)
        add_item(rt, m)
        materials.append(m)
    return world, ctx, rt, brain, materials


def test_world_seed_isolation():
    print("\nW1 multi-instance seed-driven terrain (concurrent isolation)")
    from world import World
    from simulation.context import get_context, reset_contexts
    try:
        w1 = World(seed=11, output_dir=tempfile.mkdtemp(prefix="og_w1_"))
        w2 = World(seed=22, output_dir=tempfile.mkdtemp(prefix="og_w2_"))
        w3 = World(seed=11, output_dir=tempfile.mkdtemp(prefix="og_w3_"))
        c1, c2, c3 = get_context(w1), get_context(w2), get_context(w3)
        check("distinct world_seed hex strings", c1.world_seed != c2.world_seed,
              f"{c1.world_seed} vs {c2.world_seed}")
        check("same seed → same world_seed", c1.world_seed == c3.world_seed)
        z1 = c1.terrain.ground_z(150.0, 150.0)
        z2 = c2.terrain.ground_z(150.0, 150.0)
        z3 = c3.terrain.ground_z(150.0, 150.0)
        check("different seeds → different heightmaps", z1 != z2,
              f"{z1} vs {z2}")
        check("same seed → identical heightmap", z1 == z3)
        # public-state isolation: registering in world 1 must not leak to 2
        from simulation.schemas import AgentPublicState
        c1.register_public(AgentPublicState(agent_id="a1", position={"x": 1.0, "y": 1.0}))
        check("agents_public isolated per world", "a1" not in c2.agents_public
              and "a1" in c1.agents_public)
        check("structures isolated per world",
              c1.structures is not c2.structures)
        for w in (w1, w2, w3):
            w._close_logs()
    finally:
        reset_contexts()


def test_slanted_tower_with_hole():
    print("\nW2 slanted tower with pierced hole — semantic params persist")
    world, ctx, rt, brain, materials = _setup()
    uids = [m.uid for m in materials]
    result = ctx.ensure_craft_resolver().resolve_craft(
        rt, "builder_1", world,
        {"target_item_kind": "tower",
         "material_item_uids": uids,
         "dimensions": {"width": 4.0, "depth": 3.5},
         "floors": 3,
         "lean_angle_deg": 12.0,
         "lean_direction_deg": 90.0,
         "features": [
             {"kind": "hole", "width": 1.0, "height": 2.0, "depth": 0.5,
              "description": "a pierced arrow-slit hole"},
             {"kind": "window", "width": 0.8, "height": 1.0,
              "description": "a small window"}],
         },
        culture_state=ctx.culture.state, context=ctx)
    check("slanted tower approved", result["status"] == "approved", result["outcome"])
    st = result["structure"]
    check("dimensions persisted", st.width_m == 4.0 and st.depth_m == 3.5,
          f"{st.width_m}x{st.depth_m}")
    check("lean persisted", st.lean_angle_deg == 12.0
          and st.lean_direction_deg == 90.0,
          f"lean {st.lean_angle_deg} dir {st.lean_direction_deg}")
    check("features persisted (hole + window)", len(st.custom_features) == 2
          and st.custom_features[0].kind == "hole",
          str([f.kind for f in st.custom_features]))
    check("feature dimensions persisted", st.custom_features[0].width == 1.0
          and st.custom_features[0].height == 2.0)
    check("material manifest persisted", len(st.material_manifest) == 2
          and {m.material_kind for m in st.material_manifest} == {"stone", "timber"})
    check("orchestrator risk score assigned", st.structural_risk_score == 0.3,
          str(st.structural_risk_score))
    check("exterior descriptor mentions lean+hole",
          "leaning 12 degrees" in st.exterior_nl_descriptor
          and "pierced by 1 hole" in st.exterior_nl_descriptor,
          st.exterior_nl_descriptor)
    # audit: full StructureInstance dump (external reconstruction)
    audit = os.path.join(world.output_dir, "orchestrator_audit.jsonl")
    rec = json.loads(open(audit, encoding="utf-8").readline())
    check("craft audit carries proposal + verdict",
          rec["craft_proposal"]["is_structure"] is True
          and rec["craft_verdict"]["structural_risk_score"] == 0.3)
    # perception: descriptor injected for nearby agents
    from simulation.schemas import AgentRuntimeState
    rt2 = AgentRuntimeState(position={"x": 105.0, "y": 105.0},
                            vision_radius_base=50.0)
    obs = ctx.ensure_perception().perceive(
        "agent_2", world, rt2, ctx.world_objects, ctx.agents_public,
        structures=ctx.structures, research=ctx.research, terrain=ctx.terrain)
    check("perception shows semantic descriptor", "leaning 12 degrees" in obs
          and "pierced by 1 hole" in obs, obs[:180])
    world._close_logs()


def test_missing_dimensions_rejected():
    print("\nW3 missing-dimension custom structure → orchestrator/reject feedback")
    world, ctx, rt, brain, materials = _setup(
        {"approved": True, "verdict_reason": "ok", "is_pioneering": False})
    # custom intent (lean requested) but NO width/depth/floors
    result = ctx.ensure_craft_resolver().resolve_craft(
        rt, "builder_1", world,
        {"target_item_kind": "tower",
         "material_item_uids": [materials[0].uid],
         "lean_angle_deg": 10.0},
        culture_state=ctx.culture.state, context=ctx)
    check("custom structure without dims rejected",
          result["status"] == "invalid", result["outcome"])
    check("reject names missing key dimensions",
          "missing key dimensions" in result["outcome"]
          and "width/depth" in result["outcome"], result["outcome"][:160])
    check("no materials consumed", len(rt.inventory) == 8)
    check("no structure spawned", len(ctx.structures) == 0)
    # structure_ref_uid path passes completeness (reference counts as params)
    result2 = ctx.ensure_craft_resolver().resolve_craft(
        rt, "builder_1", world,
        {"target_item_kind": "tower",
         "material_item_uids": [materials[0].uid],
         "structure_ref_uid": "struct_does_not_exist"},
        culture_state=ctx.culture.state, context=ctx)
    check("ref-based intent reaches orchestrator (no completeness reject)",
          result2["status"] in ("approved", "rejected"),
          result2["outcome"][:120])
    # small-item crafting needs NO dimensions
    result3 = ctx.ensure_craft_resolver().resolve_craft(
        rt, "builder_1", world,
        {"target_item_kind": "spear",
         "material_item_uids": [materials[1].uid]},
        culture_state=ctx.culture.state, context=ctx)
    check("small item without dims still crafts", result3["status"] == "approved",
          result3["outcome"])
    world._close_logs()


def test_storm_damage_semantic_mutation():
    print("\nW4 storm event worsens lean / enlarges holes (no mesh)")
    world, ctx, rt, brain, materials = _setup()
    uids = [m.uid for m in materials]
    result = ctx.ensure_craft_resolver().resolve_craft(
        rt, "builder_1", world,
        {"target_item_kind": "tower", "material_item_uids": uids,
         "dimensions": {"width": 3.0, "depth": 3.0}, "floors": 4,
         "lean_angle_deg": 5.0,
         "features": [{"kind": "hole", "width": 1.0}]},
        culture_state=ctx.culture.state, context=ctx)
    st = result["structure"]
    hole = st.custom_features[0]
    lean_before, hole_w_before = st.lean_angle_deg, hole.width
    # fire a storm world event (damage pass scans world.events)
    world.events.append({"tick": world.tick, "event_type": "severe_storm",
                         "factor_id": "disaster.stormgen",
                         "narrative": "A violent storm rages across the land."})
    world.tick += 1
    events = ctx.step_structures(world)
    check("storm damage event produced", len(events) >= 1,
          str([e.get("type") for e in events]))
    check("lean worsened", st.lean_angle_deg > lean_before,
          f"{lean_before} -> {st.lean_angle_deg}")
    check("hole enlarged", hole.width > hole_w_before,
          f"{hole_w_before} -> {hole.width}")
    check("risk score increased", st.structural_risk_score > 0.3,
          str(st.structural_risk_score))
    # audit event written
    obs = os.path.join(world.output_dir, "observations.jsonl")
    recs = [json.loads(l) for l in open(obs, encoding="utf-8") if l.strip()]
    dmg = [r for r in recs if r.get("kind") == "structure_damage"]
    check("structure_damage audit event", len(dmg) >= 1
          and dmg[-1]["cause"] == "storm" and dmg[-1]["structure_uid"] == st.uid)
    # perception of a nearby agent reflects the worsened state
    from simulation.schemas import AgentRuntimeState
    rt2 = AgentRuntimeState(position={"x": 103.0, "y": 103.0},
                            vision_radius_base=50.0)
    obs_txt = ctx.ensure_perception().perceive(
        "agent_2", world, rt2, ctx.world_objects, ctx.agents_public,
        structures=ctx.structures, research=ctx.research, terrain=ctx.terrain)
    check("perception reflects damage", "leaning" in obs_txt, obs_txt[:160])
    world._close_logs()


def test_terrain_export_and_partial_collapse():
    print("\nW5 heightmap export + extreme-risk partial collapse")
    world, ctx, rt, brain, materials = _setup()
    ctx.terrain.ground_z(10.0, 10.0)
    ctx.terrain.ground_z(100.0, 40.0)
    export = ctx.terrain.export_heightmaps(world_seed=ctx.world_seed)
    check("heightmap export has chunks", export["chunk_count"] >= 1
          and export["world_seed"] == ctx.world_seed,
          f"{export['chunk_count']} chunks, seed {export['world_seed'][:8]}")
    uids = [m.uid for m in materials]
    result = ctx.ensure_craft_resolver().resolve_craft(
        rt, "builder_1", world,
        {"target_item_kind": "tower", "material_item_uids": uids,
         "dimensions": {"width": 2.0, "depth": 2.0}, "floors": 3,
         "lean_angle_deg": 60.0},  # high initial lean → high risk
        culture_state=ctx.culture.state, context=ctx)
    st = result["structure"]
    floors_before = len(st.floors)
    # repeated storms push risk past the collapse threshold
    for _ in range(8):
        world.events.append({"tick": world.tick, "event_type": "earthquake",
                             "factor_id": "disaster.seismicity",
                             "narrative": "The ground shakes violently."})
        world.tick += 1
        ctx.step_structures(world)
    check("risk reached collapse territory", st.structural_risk_score > 0.7,
          str(st.structural_risk_score))
    check("partial collapse dropped top floor(s)", len(st.floors) < floors_before,
          f"{floors_before} -> {len(st.floors)}")
    world._close_logs()


def main():
    test_world_seed_isolation()
    test_slanted_tower_with_hole()
    test_missing_dimensions_rejected()
    test_storm_damage_semantic_mutation()
    test_terrain_export_and_partial_collapse()
    print(f"\n=== {len(PASS)} passed, {len(FAIL)} failed ===")
    if FAIL:
        print("FAILED:", FAIL)
        sys.exit(1)
    print("ALL GREEN")


if __name__ == "__main__":
    main()
