"""Unit tests for the culture subsystem (inventory, equipment, registry, decay).

Run from the repo root:  python tests/test_culture.py
"""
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


# ------------------------------------------------------------------ C1
def test_inventory_weight_limits():
    print("\nC1 inventory weight limits (over-weight additions rejected)")
    from simulation.schemas import AgentRuntimeState
    from culture.inventory_equipment import add_item, make_item, remove_item

    rt = AgentRuntimeState(inventory_max_weight=2.0)
    a = make_item("stone", "Stone", "a stone", weight=1.5)
    b = make_item("stick", "Stick", "a stick", weight=1.0)
    ok1, _ = add_item(rt, a)
    ok2, msg = add_item(rt, b)
    check("1.5 kg accepted", ok1)
    check("1.0 kg on top of 1.5 (over 2.0 cap) rejected", not ok2, msg)
    check("weight tracked correctly", rt.inventory_current_weight == 1.5,
          str(rt.inventory_current_weight))
    ok3, removed = remove_item(rt, a.uid)
    check("remove works", ok3 and removed is not None)
    check("weight recalculated after remove", rt.inventory_current_weight == 0.0)


# ------------------------------------------------------------------ C2
def test_pioneering_equipment_slot():
    print("\nC2 pioneering a new equipment slot updates the world culture registry")
    from simulation.context import build_context
    from culture.inventory_equipment import add_item, make_item

    ctx = build_context()
    rt = ctx.__class__  # placeholder — replaced below with a lifecycle runtime

    from simulation.schemas import AgentRuntimeState
    rt = AgentRuntimeState()
    item = make_item("bone_club", "Bone Club", "a bone club", weight=1.8,
                     is_wearable=True)
    add_item(rt, item)

    check("slot unknown before pioneering", not ctx.culture.knows_slot("belt"))
    pioneered = ctx.culture.pioneer_equipment("agent_1", 100, "belt", item)
    check("first use pioneers the slot", pioneered)
    check("slot registered", ctx.culture.knows_slot("belt"))
    check("item kind registered", ctx.culture.knows_kind("bone_club"))
    rec = ctx.culture.state.item_adoption["bone_club"]
    check("adoption record first_pioneer", rec.first_pioneer == "agent_1", rec.first_pioneer)
    check("adoption record first_tick", rec.first_tick == 100, str(rec.first_tick))
    check("adopter ids seeded", rec.adopt_agent_ids == {"agent_1"})

    # second pioneer attempt on known slot → NOT pioneering; adoption updated
    pioneered2 = ctx.culture.pioneer_equipment("agent_2", 200, "belt", item)
    check("known slot is not re-pioneered", not pioneered2)
    ctx.culture.record_adoption("agent_2", 200, "bone_club")
    check("adoption record gains second agent",
          ctx.culture.state.item_adoption["bone_club"].adopt_agent_ids
          == {"agent_1", "agent_2"})
    stats = ctx.culture.adoption_stats()
    check("adoption stats helper", stats and stats[0]["adopter_count"] == 2,
          str(stats))

    # lifecycle-level equip pioneering (integration through the resolver)
    from world import World
    from wrapper.lifecycle import create_agent
    from wrapper.schemas import BrainSocketConfig
    out = tempfile.mkdtemp(prefix="og_cu_")
    world = World(seed=42, output_dir=out)
    life = create_agent(agent_id="lc_pioneer", world=world,
                        brain_cfg=BrainSocketConfig(brain_type="mock"),
                        start_age_ticks=40 * 1440 + 1)
    hat = make_item("grass_hat", "Grass Hat", "a grass hat", weight=0.2,
                    is_wearable=True)
    add_item(life.runtime, hat)
    res = life._resolve_equip(life._context,
                              {"item_uid": hat.uid, "slot": "head"},
                              world, 300)
    check("lifecycle equip applied", res["applied"], res["outcome"])
    check("head slot pioneered via lifecycle",
          life._context.culture.knows_slot("head"))
    check("grass_hat kind known", life._context.culture.knows_kind("grass_hat"))
    check("visible equipment updated",
          (life.runtime.visible_equipment.get("head") or {}).uid == hat.uid)
    check("item removed from private inventory",
          not any(i.uid == hat.uid for i in life.runtime.inventory))
    # invalid equip (unknown uid) → graceful rejection, no crash
    res2 = life._resolve_equip(life._context, {"item_uid": "nope", "slot": "head"},
                               world, 301)
    check("invalid equip rejected gracefully", not res2["applied"]
          and "invalid" in res2["outcome"], res2["outcome"])
    world._close_logs()


# ------------------------------------------------------------------ C3
def test_item_decay():
    print("\nC3 item decay tick processing (organic rots, durable persists)")
    from simulation.schemas import AgentRuntimeState, WorldObject
    from culture.inventory_equipment import (
        decay_items, make_item, place_on_ground)

    rt = AgentRuntimeState()
    organic = make_item("berry", "Berry", "a berry", weight=0.1,
                        organic_decay_rate=0.05)
    durable = make_item("flint", "Flint", "a flint", weight=0.5,
                        organic_decay_rate=0.0)
    from culture.inventory_equipment import add_item
    add_item(rt, organic)
    add_item(rt, durable)

    # 5 ticks → organic at 0.25, durable untouched
    events = decay_items(rt, {})
    events = decay_items(rt, {})
    events = decay_items(rt, {})
    events = decay_items(rt, {})
    events = decay_items(rt, {})
    check("organic decay_progress advances", organic.decay_progress == 0.25,
          str(organic.decay_progress))
    check("durable item does not rot", durable.decay_progress == 0.0,
          str(durable.decay_progress))

    # 20 more ticks → organic destroyed (0.25 + 20*0.05 = 1.25 >= 1.0)
    events = []
    for _ in range(20):
        events += decay_items(rt, {})
    check("organic item destroyed at decay_progress>=1",
          not any(i.uid == organic.uid for i in rt.inventory))
    check("durable item survives", any(i.uid == durable.uid for i in rt.inventory))
    check("decay events recorded", any(e["uid"] == organic.uid for e in events))

    # ground objects decay too
    objs = {}
    grog = make_item("meat", "Meat", "a hunk of meat", weight=0.8,
                     organic_decay_rate=0.1)
    gdur = make_item("stone_tool", "Stone Tool", "a stone tool",
                     organic_decay_rate=0.0)
    place_on_ground(objs, grog, {"x": 1.0, "y": 1.0}, "a", 0)
    place_on_ground(objs, gdur, {"x": 2.0, "y": 1.0}, "a", 0)
    for _ in range(11):  # 11*0.1 = 1.1 >= 1.0 → rotted
        ev = decay_items(AgentRuntimeState(), objs)
    check("ground organic item rots away", grog.uid not in objs)
    check("ground durable item persists", gdur.uid in objs)

    # disabled decay → nothing happens
    rt2 = AgentRuntimeState()
    b = make_item("berry2", "Berry", "a berry", organic_decay_rate=0.5)
    add_item(rt2, b)
    ev2 = decay_items(rt2, {}, enabled=False)
    check("decay disabled → no progress", b.decay_progress == 0.0
          and ev2 == [])


def main():
    test_inventory_weight_limits()
    test_pioneering_equipment_slot()
    test_item_decay()
    print(f"\n=== {len(PASS)} passed, {len(FAIL)} failed ===")
    if FAIL:
        print("FAILED:", FAIL)
        sys.exit(1)
    print("ALL GREEN")


if __name__ == "__main__":
    main()
