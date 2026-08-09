"""Unit tests for the goal-sanity layer (engine-side intent coordination).

Covers the failure-loop detector (notices ≥3, cooldown ≥5), vital-critical
context hints, movement failure recording + partial-progress feedback, and
adaptive cognition throttling. No hard-coded behaviours: everything is
CONTEXT feedback for the LLM — agents keep full volition.

Run from the repo root:  python tests/test_goal_sanity.py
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
    return World(seed=42, output_dir=tempfile.mkdtemp(prefix="og_gs_"))


def _agent(agent_id="gs", brain_cfg=None, world=None):
    from wrapper.lifecycle import create_agent
    from wrapper.schemas import BrainSocketConfig
    world = world or _world()
    life = create_agent(agent_id=agent_id, world=world,
                        brain_cfg=brain_cfg or BrainSocketConfig(
                            brain_type="mock"))
    life.vitals_active = True
    from simulation.context import get_context
    ctx = get_context(world)
    life._context = ctx
    ctx.register_public(type("P", (), {
        "agent_id": agent_id, "position": {"x": 0.0, "y": 0.0, "z": 1.0},
        "visible_equipment": {}})())
    return world, life, ctx


def _run(world, life, n):
    for _ in range(n):
        world.tick += 1
        life.tick(world)


# ── G1: failure-loop detector notices + vital-critical hints ──
print("G1. goal-sanity notes (detector + critical hints)")
w, life, ctx = _agent()
t = w.tick
life.intent_history = [
    {"action_kind": "harvest", "target_uid": "wood_1",
     "tick": t, "failure_reason": "no wood there"},
    {"action_kind": "harvest", "target_uid": "wood_1",
     "tick": t, "failure_reason": "no wood there"},
    {"action_kind": "harvest", "target_uid": "wood_1",
     "tick": t, "failure_reason": "no wood there"},
]
notes = life._goal_sanity_notes(t)
check("3 identical failures → [NOTICE] injected",
      any("[NOTICE]" in n and "harvest on wood_1" in n for n in notes),
      str(notes))
check("notice carries the CONCRETE last failure reason",
      any("Last failure reason: no wood there" in n for n in notes),
      str(notes))
check("3 failures does NOT yet trigger cooldown",
      ("harvest", "wood_1") not in life._intent_cooldowns)
life.intent_history.append(
    {"action_kind": "harvest", "target_uid": "wood_1",
     "tick": t, "failure_reason": "no wood there"})
life.intent_history.append(
    {"action_kind": "harvest", "target_uid": "wood_1",
     "tick": t, "failure_reason": "no wood there"})
notes = life._goal_sanity_notes(t)
check("5 identical failures → cooldown set (3 ticks)",
      life._intent_cooldowns.get(("harvest", "wood_1")) == 3, str(notes))
check("5-failure note mentions the cooldown",
      any("[NOTICE]" in n and "cooldown" in n for n in notes))
life.traits.physiology.body_temp_index = 5.0
notes = life._goal_sanity_notes(t)
check("severe cold → [CRITICAL CONDITION] hint",
      any("[CRITICAL CONDITION]" in n and "cold" in n for n in notes))
w._close_logs()

# ── G2: cooldown enforcement in the tick (same intent blocked) ──
print("G2. cooldown enforcement")
from wrapper.schemas import AgentAction, ActionKind  # noqa: E402
from wrapper.brain_socket import MockBrain  # noqa: E402


class FixedHarvestBrain(MockBrain):
    """Always proposes harvest on a fixed target."""

    def think(self, prompt):
        out = ('{"reflection": "I keep trying.", '
               '"action": {"kind": "harvest", "target_id": "wood_1", '
               '"parameters": {"item_kind": "wood"}}}')
        return out, {"model": "fixed", "tokens_used": 1, "prompt_tokens": 1,
                     "completion_tokens": 1, "latency_ms": 0}


w, life, ctx = _agent(agent_id="gs2")
life.brain = FixedHarvestBrain()
# no cooldown yet: the harvest resolves (rejected by the resolver → failure
# trace recorded → feeds the detector)
_run(w, life, 1)
check("rejected intent recorded in intent_history",
      len(life.intent_history) >= 1
      and life.intent_history[0]["action_kind"] == "harvest",
      str(life.intent_history[:1]))
# force the cooldown state directly (≥5 failures equivalent)
life._intent_cooldowns[("harvest", "wood_1")] = 3
life.intent_history = [{"action_kind": "harvest", "target_uid": "wood_1",
                        "tick": w.tick - 1, "failure_reason": "x"} for _ in range(5)]
before_inv = life.stats.actions_invalid
_run(w, life, 1)
check("cooldown blocks the same intent",
      life.stats.actions_invalid == before_inv + 1)
check("blocked outcome tells the agent",
      "cooldown" in life._last_observation
      or "cooldown" in life.memory.short_term[-1].outcome
      or "cooldown" in str(life.memory.short_term[-1].observation),
      life._last_observation[:120])
w._close_logs()

# ── G3: movement failures recorded + partial-progress feedback ──
print("G3. movement failure recording + partial progress")
w, life, ctx = _agent(agent_id="gs3")
# physics-blocked move (surface blocking itself is covered by the
# surfaces_events suite): stub ONE blocked step → the lifecycle must record
# the failure and surface the block narrative
orig_step = ctx.world_map._surface_step
blocked = {"called": False}

def fake_blocked(agent_pos, nx, ny, world=None):
    if not blocked["called"]:
        blocked["called"] = True
        return (False, agent_pos["x"], agent_pos["y"], 0.0,
                "blocked by deep water", False)
    return orig_step(agent_pos, nx, ny, world)

ctx.world_map._surface_step = fake_blocked
try:
    life.runtime.position = {"x": 0.0, "y": 0.0, "z": 1.0}
    life._prev_position = None
    out = life._resolve_subsystem_action(
        AgentAction(kind=ActionKind.MOVE,
                    parameters={"destination": "tall hill"}), w, w.tick)
    check("blocked move resolution reports the block",
          out["applied"] and ("blocked" in out["outcome"]
                              or "water" in out["outcome"]),
          out["outcome"])
    check("blocked move recorded in intent_history",
          any(h["action_kind"] == "move"
              and "blocked" in h["failure_reason"]
              for h in life.intent_history),
          str(life.intent_history))
finally:
    ctx.world_map._surface_step = orig_step
# partial progress: far landmark → feedback reports remaining distance
life.runtime.position = {"x": 0.0, "y": 0.0, "z": 1.0}
life._prev_position = None
out = life._resolve_subsystem_action(
    AgentAction(kind=ActionKind.MOVE,
                parameters={"destination": "east meadow"}), w, w.tick)
check("far move yields partial-progress feedback",
      out["applied"] and "got closer" in out["outcome"],
      out["outcome"])
w._close_logs()

# ── G4: adaptive cognition throttling ──
print("G4. adaptive cognition throttling")


class CountingBrain(MockBrain):
    def __init__(self):
        super().__init__(mode="healthy")
        self.calls = 0

    def think(self, prompt):
        self.calls += 1
        return super().think(prompt)


w, life, ctx = _agent(agent_id="gs4")
life.brain = CountingBrain()
life.brain_cfg.brain_type = "remote"   # real-brain path → throttling applies
life._cognition_counter = 0
_run(w, life, 6)
check("idle agent cognizes ~1/3 of ticks (6 ticks → ≤3 calls)",
      life.brain.calls <= 3 and life.brain.calls >= 1,
      f"{life.brain.calls} calls")
check("sim ticks advanced during throttling", w.tick >= 6)
# under severe threat → full-rate cognition (use thirst: drifts slowly and
# the healthy action cycle never drinks, so it stays in the critical band)
life.brain.calls = 0
life.brain._counter = 0        # restart the action cycle: no 'rest' in 6 ticks
life.traits.physiology.thirst = 95.0
life._cognition_counter = 0
_run(w, life, 6)
check("threat-exposed agent cognizes EVERY tick",
      life.brain.calls == 6, f"{life.brain.calls} calls")
w._close_logs()

print(f"\n=== {len(PASS)} passed, {len(FAIL)} failed ===")
if FAIL:
    print("FAILED:", FAIL)
    sys.exit(1)
print("ALL GREEN")
