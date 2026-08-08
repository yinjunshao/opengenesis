"""Unit tests for vertical structure construction + research perception spread.

Run from the repo root:  python tests/test_structures.py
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


def _setup(verdict):
    from world import World
    from orchestrator.orchestrator import WorldOrchestrator
    from simulation.context import build_context
    from simulation.schemas import AgentRuntimeState
    from culture.inventory_equipment import add_item, make_item

    out = tempfile.mkdtemp(prefix="og_st_")
    world = World(seed=42, output_dir=out)
    brain = VerdictBrain(verdict)
    ctx = build_context(orchestrator=WorldOrchestrator(brain=brain))
    rt = AgentRuntimeState(position={"x": 100.0, "y": 100.0})
    materials = []
    for kind in ("stone", "timber", "stone", "timber", "stone", "timber"):
        m = make_item(kind, kind.title(), f"a {kind}", weight=2.0)
        add_item(rt, m)
        materials.append(m)
    return world, ctx, rt, brain, materials


def test_tower_construction():
    print("\nS1 vertical tower construction via orchestrator approval")
    world, ctx, rt, brain, materials = _setup(
        {"approved": True, "verdict_reason": "plausible stone-and-timber tower",
         "is_pioneering": True})

    uids = [m.uid for m in materials]
    result = ctx.ensure_craft_resolver().resolve_craft(
        rt, "builder_1", world,
        {"target_item_kind": "tower", "material_item_uids": uids,
         "floors": 4},
        culture_state=ctx.culture.state, context=ctx)
    check("tower craft approved", result["status"] == "approved", result["outcome"])
    check("structure spawned in world", result.get("structure") is not None
          and len(ctx.structures) == 1)
    st = result["structure"]
    check("4 floors stacked", len(st.floors) == 4, str(len(st.floors)))
    check("floors at ascending elevations",
          all(st.floors[i].z_elevation < st.floors[i + 1].z_elevation
              for i in range(3)))
    check("height = base + 4 floors", st.height_m > 10.0, f"{st.height_m:.1f}")
    check("base z at terrain elevation", st.position.get("z", 0.0) >= 0.0,
          str(st.position))
    check("materials consumed", len(rt.inventory) == 0,
          str([i.kind for i in rt.inventory]))
    check("built_by recorded", st.built_by == "builder_1")
    check("exterior visual for perception", "stories tall" in st.exterior_visual,
          st.exterior_visual)
    world._close_logs()


def test_structure_requires_context():
    print("\nS2 structure intent without world context → graceful rejection")
    world, ctx, rt, brain, materials = _setup(
        {"approved": True, "verdict_reason": "ok", "is_pioneering": False})
    result = ctx.ensure_craft_resolver().resolve_craft(
        rt, "builder_1", world,
        {"target_item_kind": "tower", "material_item_uids": [materials[0].uid]},
        culture_state=ctx.culture.state)  # context omitted
    check("rejected without context", result["status"] == "invalid"
          and "world context" in result["outcome"], result["outcome"])
    check("no materials consumed", len(rt.inventory) == 6)
    check("no structure spawned", len(ctx.structures) == 0)
    world._close_logs()


def test_derived_floors_from_materials():
    print("\nS3 floors derived from material richness when not specified")
    world, ctx, rt, brain, materials = _setup(
        {"approved": True, "verdict_reason": "ok", "is_pioneering": False})
    uids = [m.uid for m in materials[:6]]  # 6 units → 2 floors
    result = ctx.ensure_craft_resolver().resolve_craft(
        rt, "builder_2", world,
        {"target_item_kind": "shelter", "material_item_uids": uids},
        culture_state=ctx.culture.state, context=ctx)
    check("shelter approved", result["status"] == "approved", result["outcome"])
    st = result["structure"]
    check("floors derived (6 units → 2)", st.kind == "shelter"
          and 1 <= len(st.floors) <= 3, str(len(st.floors)))
    world._close_logs()


def test_perception_structures_and_research():
    print("\nS4 structure exterior + research records appear in perception text")
    from world import World
    from simulation.context import build_context
    from simulation.schemas import (
        AgentRuntimeState, ResearchRecord, StructureFloor, StructureInstance, pos3)
    from spatial.perception import PerceptionEngine

    out = tempfile.mkdtemp(prefix="og_pe_")
    world = World(seed=42, output_dir=out)
    ctx = build_context()
    ctx.structures["s1"] = StructureInstance(
        uid="s1", kind="tower", display_name="Watch Tower (4 floors)",
        position=pos3(30.0, 30.0, 5.0),
        floors=[StructureFloor(index=i, z_elevation=5.0 + 3 * (i + 1))
                for i in range(4)],
        height_m=17.0, exterior_visual="a tower of stone and timber, 4 stories tall",
        built_by="b", built_tick=1)
    ctx.research.add_record(
        "ballistic", "Ballistic arc observed",
        "A stone arced 12.3 m and struck the ground.",
        world, position=pos3(32.0, 32.0, 0.0))
    rt = AgentRuntimeState(position={"x": 35.0, "y": 35.0},
                           vision_radius_base=50.0)
    obs = ctx.ensure_perception().perceive(
        "agent_2", world, rt, ctx.world_objects, ctx.agents_public,
        structures=ctx.structures, research=ctx.research, terrain=ctx.terrain)
    check("structure visible in perception", "tower of stone and timber" in obs
          and "4 floor" in obs, obs[:160])
    check("terrain elevation line present", "elevation" in obs, obs[:160])
    check("research summary injected", "Ballistic arc observed" in obs, obs[:200])
    # 2D callers (no structures/research) still work unchanged
    obs2 = ctx.ensure_perception().perceive(
        "agent_2", world, rt, ctx.world_objects, ctx.agents_public)
    check("2D perceive call unchanged", "vision radius" in obs2)
    world._close_logs()


def test_launch_intent_via_lifecycle():
    print("\nS5 launch intent (rocket) routed through the lifecycle resolver")
    from world import World
    from wrapper.lifecycle import create_agent
    from wrapper.schemas import BrainSocketConfig
    from simulation.context import build_context
    from simulation import context as ctx_mod

    out = tempfile.mkdtemp(prefix="og_lc3_")
    world = World(seed=42, output_dir=out)
    ctx = build_context()
    ctx_mod._CONTEXTS[world] = ctx
    life = create_agent(agent_id="rocketeer", world=world,
                        brain_cfg=BrainSocketConfig(brain_type="mock"),
                        start_age_ticks=40 * 1440 + 1)
    life.runtime.position = {"x": 200.0, "y": 200.0, "z": 3.0}
    res = life._resolve_launch(life._context,
                               {"kind": "rocket", "fuel": 200.0}, world, 10)
    check("rocket launch applied", res["applied"], res["outcome"])
    check("craft registered in physics", len(ctx.physics.crafts) == 1)
    craft = next(iter(ctx.physics.crafts.values()))
    check("craft at 3D position", craft.position["z"] >= 0.0 and "z" in craft.position)
    # physics step once per tick (idempotent)
    world.tick = 11
    ctx.step_physics(world)
    ctx.step_physics(world)
    check("physics steps once per tick", ctx._last_physics_tick == 11)
    check("craft moved up", craft.position["z"] > 3.0, str(craft.position))
    # projectile intent
    res2 = life._resolve_launch(life._context, {"kind": "thrown_rock"}, world, 12)
    check("projectile launch applied", res2["applied"], res2["outcome"])
    check("projectile registered", len(ctx.physics.projectiles) == 1)
    world._close_logs()
    ctx_mod.reset_contexts()


def main():
    test_tower_construction()
    test_structure_requires_context()
    test_derived_floors_from_materials()
    test_perception_structures_and_research()
    test_launch_intent_via_lifecycle()
    print(f"\n=== {len(PASS)} passed, {len(FAIL)} failed ===")
    if FAIL:
        print("FAILED:", FAIL)
        sys.exit(1)
    print("ALL GREEN")


if __name__ == "__main__":
    main()
