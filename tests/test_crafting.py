"""Unit tests for the open-ended crafting subsystem (recipe-free).

Run from the repo root:  python tests/test_crafting.py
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
    """Stub orchestrator brain returning a fixed craft verdict JSON."""

    def __init__(self, verdict: dict):
        self.verdict = verdict
        self.calls = 0
        self.seen_messages = None

    def think_messages(self, messages):
        self.calls += 1
        self.seen_messages = messages
        return json.dumps(self.verdict), {"finish_reason": "stop"}

    def think(self, prompt):
        return self.think_messages([{"role": "user", "content": prompt}])


def _setup(verdict: dict):
    from world import World
    from orchestrator.orchestrator import WorldOrchestrator
    from simulation.context import build_context
    from simulation.schemas import AgentRuntimeState
    from culture.inventory_equipment import add_item, make_item

    out = tempfile.mkdtemp(prefix="og_cr_")
    world = World(seed=42, output_dir=out)
    brain = VerdictBrain(verdict)
    orch = WorldOrchestrator(brain=brain)
    ctx = build_context(orchestrator=orch)

    rt = AgentRuntimeState()
    stick = make_item("stick", "Stick", "a stick", weight=0.4)
    vine = make_item("vine", "Vine", "a vine", weight=0.2)
    add_item(rt, stick)
    add_item(rt, vine)
    return world, ctx, rt, brain, stick, vine


# ------------------------------------------------------------------ K1
def test_early_material_check():
    print("\nK1 craft resolver: early material check (missing → reject, no LLM call)")
    world, ctx, rt, brain, stick, vine = _setup(
        {"approved": True, "verdict_reason": "ok", "is_pioneering": False})

    result = ctx.ensure_craft_resolver().resolve_craft(
        rt, "agent_x", world,
        {"target_item_kind": "spear",
         "material_item_uids": [stick.uid, "missing-uid"]},
        culture_state=ctx.culture.state)
    check("missing material rejected early", result["status"] == "invalid",
          result["outcome"])
    check("reject mentions missing materials", "missing" in result["outcome"])
    check("NO orchestrator call for early reject", brain.calls == 0,
          str(brain.calls))
    check("nothing consumed", len(rt.inventory) == 2)

    # empty target kind also rejected early
    result2 = ctx.ensure_craft_resolver().resolve_craft(
        rt, "agent_x", world, {"material_item_uids": [stick.uid]},
        culture_state=ctx.culture.state)
    check("missing target kind rejected", result2["status"] == "invalid")
    world._close_logs()


# ------------------------------------------------------------------ K2
def test_orchestrator_approve_pioneering():
    print("\nK2 orchestrator APPROVED craft → materials consumed, pioneering item")
    world, ctx, rt, brain, stick, vine = _setup(
        {"approved": True, "verdict_reason": "plausible: stick + vine bind well",
         "is_pioneering": True})

    result = ctx.ensure_craft_resolver().resolve_craft(
        rt, "agent_x", world,
        {"target_item_kind": "spear",
         "material_item_uids": [stick.uid, vine.uid]},
        culture_state=ctx.culture.state)
    check("craft approved", result["status"] == "approved", result["outcome"])
    check("orchestrator was called once", brain.calls == 1, str(brain.calls))
    check("materials consumed", len(rt.inventory) == 1
          and rt.inventory[0].kind == "spear", str([i.kind for i in rt.inventory]))
    item = result["item"]
    check("new item exists", item is not None and item.kind == "spear")
    check("pioneering: invented_by_agent set", item.invented_by_agent == "agent_x",
          str(item.invented_by_agent))
    check("pioneering: invented_tick set", item.invented_tick == world.tick,
          str(item.invented_tick))

    # world audit record contains the full proposal + verdict
    audit_path = os.path.join(world.output_dir, "orchestrator_audit.jsonl")
    with open(audit_path, encoding="utf-8") as fh:
        rec = json.loads(fh.readlines()[-1])
    check("audit kind=craft_validation", rec["kind"] == "craft_validation")
    check("audit has full proposal", rec["craft_proposal"]["target_item_kind"] == "spear"
          and rec["craft_proposal"]["material_item_uids"] == [stick.uid, vine.uid])
    check("audit has verdict", rec["craft_verdict"]["approved"] is True
          and rec["craft_verdict"]["is_pioneering"] is True)
    check("verdict reason preserved", "plausible" in rec["craft_verdict"]["verdict_reason"])
    world._close_logs()


# ------------------------------------------------------------------ K3
def test_orchestrator_reject():
    print("\nK3 orchestrator REJECTED craft → nothing consumed, reason preserved")
    world, ctx, rt, brain, stick, vine = _setup(
        {"approved": False, "verdict_reason": "wood too green to bind",
         "is_pioneering": False})

    result = ctx.ensure_craft_resolver().resolve_craft(
        rt, "agent_x", world,
        {"target_item_kind": "spear",
         "material_item_uids": [stick.uid, vine.uid]},
        culture_state=ctx.culture.state)
    check("craft rejected", result["status"] == "rejected", result["outcome"])
    check("orchestrator called", brain.calls == 1)
    check("NO materials consumed", len(rt.inventory) == 2,
          str([i.kind for i in rt.inventory]))
    check("verdict reason in outcome", "wood too green" in result["outcome"])
    check("no invented fields on reject", result["item"] is None)
    world._close_logs()


# ------------------------------------------------------------------ K4
def test_lifecycle_craft_routing():
    print("\nK4 lifecycle routes craft intents into the resolver (approve/reject)")
    from world import World
    from wrapper.lifecycle import create_agent
    from wrapper.schemas import BrainSocketConfig
    from simulation.context import build_context
    from culture.inventory_equipment import add_item, make_item

    out = tempfile.mkdtemp(prefix="og_crl_")
    world = World(seed=42, output_dir=out)
    brain = VerdictBrain({"approved": True, "verdict_reason": "ok",
                          "is_pioneering": True})
    from orchestrator.orchestrator import WorldOrchestrator
    ctx = build_context(orchestrator=WorldOrchestrator(brain=brain))
    # bind the context to this world so the lifecycle picks it up
    from simulation import context as ctx_mod
    ctx_mod._CONTEXTS[world] = ctx

    life = create_agent(agent_id="crafter", world=world,
                        brain_cfg=BrainSocketConfig(brain_type="mock"),
                        start_age_ticks=40 * 1440 + 1)
    bone = make_item("bone", "Bone", "a bone", weight=0.6)
    hide = make_item("hide", "Hide", "a hide", weight=0.7)
    add_item(life.runtime, bone)
    add_item(life.runtime, hide)

    res = life._resolve_craft(life._context,
                              {"target_item_kind": "bone_knife",
                               "material_item_uids": [bone.uid, hide.uid]},
                              world, 5)
    check("lifecycle craft approved", res["applied"], res["outcome"])
    check("materials consumed via lifecycle",
          len(life.runtime.inventory) == 1
          and life.runtime.inventory[0].kind == "bone_knife",
          str([i.kind for i in life.runtime.inventory]))
    check("pioneering invented_by filled",
          life.runtime.inventory[0].invented_by_agent == "crafter")

    # reject path through lifecycle: reason feeds next-tick perception
    brain2 = VerdictBrain({"approved": False,
                           "verdict_reason": "too brittle", "is_pioneering": False})
    ctx2 = build_context(orchestrator=WorldOrchestrator(brain=brain2))
    ctx_mod._CONTEXTS[world] = ctx2
    life._context = ctx2
    stone = make_item("stone2", "Stone", "a stone", weight=1.0)
    add_item(life.runtime, stone)
    res2 = life._resolve_craft(life._context,
                               {"target_item_kind": "hammer",
                                "material_item_uids": [stone.uid]},
                               world, 6)
    check("lifecycle craft rejected", not res2["applied"])
    check("reject reason fed into craft feedback",
          "too brittle" in life._craft_feedback, life._craft_feedback)
    check("nothing consumed on reject", any(i.uid == stone.uid
                                            for i in life.runtime.inventory))
    world._close_logs()
    ctx_mod.reset_contexts()


def main():
    test_early_material_check()
    test_orchestrator_approve_pioneering()
    test_orchestrator_reject()
    test_lifecycle_craft_routing()
    print(f"\n=== {len(PASS)} passed, {len(FAIL)} failed ===")
    if FAIL:
        print("FAILED:", FAIL)
        sys.exit(1)
    print("ALL GREEN")


if __name__ == "__main__":
    main()
