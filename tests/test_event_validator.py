"""Unit tests for the orchestrator event pre-validator + frontend terrain wire.

Run from the repo root:  python tests/test_event_validator.py
"""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENGINE = os.path.join(ROOT, "engine")
sys.path.insert(0, ENGINE)
sys.path.insert(0, ROOT)  # api/ package (worker terrain wire test)

PASS, FAIL = [], []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))


def _state(tick=100, kinds=None, slots=None, structures=None, inv=None, terrain=None):
    from orchestrator.event_validator import WorldStateView
    return WorldStateView(tick=tick, known_item_kinds=set(kinds or []),
                          known_equipment_slots=set(slots or []),
                          structures=structures or {},
                          agent_inventory_kinds=inv or {}, terrain=terrain)


def test_early_world_guard():
    print("\nE1 hard early-world guard (t<200 suppresses settlement/occupation)")
    from orchestrator.event_validator import validate_event
    st = _state(tick=100)
    ok, reason, _ = validate_event(
        {"narrative": "Fishermen hauled nets ashore at the new village",
         "prerequisite_tags": ["tick:>=100"]}, st)
    check("fishermen event rejected at t=100", not ok and "early-world guard" in reason,
          reason[:90])
    ok2, _, _ = validate_event(
        {"narrative": "Fishermen hauled nets ashore",
         "prerequisite_tags": ["tick:>=100"]}, _state(tick=300))
    check("same event passes at t=300", ok2)
    # boat/schism/port terms all suppressed early
    for text in ("A boat was built", "Village schism splits the people",
                 "A trading post opened"):
        okx, reasonx, _ = validate_event({"narrative": text,
                                          "prerequisite_tags": []}, st)
        check(f"suppressed early: {text[:24]}", not okx and "early-world guard" in reasonx)
    # survival-themed events are NOT suppressed by the guard
    ok3, _, _ = validate_event(
        {"narrative": "A wolf pack circles the camp at dusk",
         "prerequisite_tags": []}, st)
    check("survival event not guard-suppressed", ok3)


def test_prerequisite_tags():
    print("\nE2 prerequisite tags checked against live world state")
    from orchestrator.event_validator import validate_event
    st = _state(tick=500, kinds={"spear", "bone_club"},
                slots={"belt"}, inv={"a1": {"stone"}},
                structures={"s1": type("S", (), {"kind": "tower"})()})
    ok, _, checks = validate_event(
        {"narrative": "Spear craft spreads", "prerequisite_tags":
         ["culture.item_kind:spear"]}, st)
    check("known item kind passes", ok)
    ok2, reason2, _ = validate_event(
        {"narrative": "Bronze smithing spreads", "prerequisite_tags":
         ["culture.item_kind:bronze"]}, st)
    check("unknown item kind rejected", not ok2 and "culture.item_kind:bronze" in reason2)
    ok3, _, _ = validate_event(
        {"narrative": "Belt adoption", "prerequisite_tags":
         ["culture.slot:belt"]}, st)
    check("known slot passes", ok3)
    ok4, _, _ = validate_event(
        {"narrative": "Tower watch", "prerequisite_tags":
         ["structures.kind:tower", "structures.count:>=1"]}, st)
    check("structure tags pass", ok4)
    ok5, reason5, _ = validate_event(
        {"narrative": "Stone hoard", "prerequisite_tags":
         ["agent.inventory:stone"]}, st)
    check("agent inventory tag passes", ok5)
    ok6, reason6, _ = validate_event(
        {"narrative": "Gold hoard", "prerequisite_tags":
         ["agent.inventory:gold"]}, st)
    check("missing inventory kind rejected", not ok6)
    ok7, reason7, _ = validate_event(
        {"narrative": "Tick gate", "prerequisite_tags": ["tick:>=600"]}, st)
    check("tick tag rejected when unmet", not ok7 and "tick" in reason7)
    ok8, _, _ = validate_event(
        {"narrative": "Tick gate", "prerequisite_tags": ["tick:>=400"]}, st)
    check("tick tag passes when met", ok8)
    ok9, reason9, _ = validate_event(
        {"narrative": "Strange tag", "prerequisite_tags": ["magic:yes"]}, st)
    check("unknown tag fails closed", not ok9 and "unknown tag" in reason9)
    ok10, reason10, _ = validate_event({"narrative": "No tags at all"}, st)
    check("missing prerequisite_tags fails closed", not ok10
          and "prerequisite_tags" in reason10)


def test_terrain_tag():
    print("\nE3 terrain elevation tag (live terrain lookup)")
    from orchestrator.event_validator import validate_event
    from spatial.terrain import TerrainChunkSystem
    st = _state(tick=500, terrain=TerrainChunkSystem(seed=7))
    z = st.ground_z({"x": 0.0, "y": 0.0})
    ok, _, _ = validate_event(
        {"narrative": "Highland camp", "prerequisite_tags":
         [f"terrain.elevation:>={max(0.0, z - 0.5)}"],
         "position": {"x": 0.0, "y": 0.0}}, st)
    check("terrain elevation tag passes at camp elevation", ok)
    ok2, reason2, _ = validate_event(
        {"narrative": "Peak shrine", "prerequisite_tags":
         ["terrain.elevation:>=9999"]}, st)
    check("unreachable elevation rejected", not ok2)


def test_orchestrate_integration():
    print("\nE4 orchestrate() filters hallucinated events before audit commit")
    from orchestrator.orchestrator import WorldOrchestrator
    from world import World

    class StructuredBrain:
        def think_messages(self, messages):
            payload = {
                "summary": "s",
                "directives": [],
                "world_events": [
                    {"narrative": "A wolf pack circles the camp",
                     "prerequisite_tags": ["tick:>=100"]},
                    {"narrative": "Fishermen launch boats from the village",
                     "prerequisite_tags": ["tick:>=100"]},
                    {"narrative": "Bronze smithing spreads",
                     "prerequisite_tags": ["culture.item_kind:bronze"]},
                    "A bare string event without tags",
                ],
                "notable_highlights": [],
            }
            return json.dumps(payload), {"finish_reason": "stop"}

        def think(self, prompt):
            return self.think_messages([{"role": "user", "content": prompt}])

    out = tempfile.mkdtemp(prefix="og_ev_")
    world = World(seed=42, output_dir=out)
    world.tick = 100  # EARLY WORLD — settlement events must be suppressed
    orch = WorldOrchestrator(brain=StructuredBrain(), max_retries=0)
    result = orch.orchestrate(world, tick=100)
    check("survival event KEPT", result.world_events == [
        "A wolf pack circles the camp"], str(result.world_events))
    check("fishermen/boat event rejected (early-world)",
          any("Fishermen" in r.get("narrative", "")
              and "early-world guard" in r.get("reason", "")
              for r in result.rejected_events),
          str([r.get("reason", "")[:60] for r in result.rejected_events]))
    check("unknown-culture event rejected (prerequisite)",
          any("bronze" in r.get("narrative", "").lower()
              for r in result.rejected_events))
    check("tagless event rejected (fail-closed)",
          any("bare string" in r.get("narrative", "") for r in result.rejected_events))
    check("event_validation records for kept events", len(result.event_validation) == 1
          and result.event_validation[0]["status"] == "ok")
    # audit record carries the full validation trace
    with open(os.path.join(out, "orchestrator_audit.jsonl"), encoding="utf-8") as fh:
        rec = json.loads(fh.readlines()[-1])
    check("audit has rejected_events (debug trace)",
          len(rec["orchestrator_result"].get("rejected_events", [])) == 3)
    check("audit event_validation present",
          rec["orchestrator_result"].get("event_validation") ==
          result.event_validation)
    check("rejected events never in main world_events",
          all("Fishermen" not in ev for ev in result.world_events))
    world._close_logs()


def test_worker_terrain_wire():
    print("\nE5 simulation worker serialises agent-adjacent terrain chunks")
    from api.simulation_worker import SimulationWorker

    w = SimulationWorker()
    # synthetic context with terrain + two agents
    from simulation.context import build_context
    from simulation.schemas import AgentRuntimeState
    from wrapper.lifecycle import AgentLifecycle
    ctx = build_context()
    ctx.terrain.ground_z(0.0, 0.0)
    ctx.terrain.ground_z(300.0, 0.0)
    ctx.terrain.ground_z(0.0, 300.0)

    class FakeAgent:
        def __init__(self, x, y):
            self.agent_id = "a"
            self.runtime = AgentRuntimeState(position={"x": x, "y": y})
    w._ctx = ctx
    w._pool = [FakeAgent(0.0, 0.0)]
    w._last_terrain = set()
    chunks = w._collect_terrain_chunks(new_only=False, radius_chunks=1)
    check("terrain chunks serialised", len(chunks) >= 1, str(len(chunks)))
    check("chunk carries cx/cy/grid",
          all(set(c) >= {"cx", "cy", "grid"} for c in chunks))
    check("grid is 8x8 heights", all(len(c["grid"]) == 8
          and len(c["grid"][0]) == 8 for c in chunks))
    # incremental: second call with new_only=True sends nothing new
    w._last_terrain = set()
    w._collect_terrain_chunks(new_only=False, radius_chunks=1)
    again = w._collect_terrain_chunks(new_only=True, radius_chunks=1)
    check("incremental mode sends only NEW chunks", again == [], str(len(again)))
    # terrain never transmitted in full: only agent-adjacent radius
    check("bounded payload (no infinite terrain)", len(chunks) <= 25,
          str(len(chunks)))


def main():
    test_early_world_guard()
    test_prerequisite_tags()
    test_terrain_tag()
    test_orchestrate_integration()
    test_worker_terrain_wire()
    print(f"\n=== {len(PASS)} passed, {len(FAIL)} failed ===")
    if FAIL:
        print("FAILED:", FAIL)
        sys.exit(1)
    print("ALL GREEN")


if __name__ == "__main__":
    main()
