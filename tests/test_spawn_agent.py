"""Unit tests for the user spawn-agent trait tuner (character points).

Covers the point-economy formula, per-trait multiplier mapping + clamps,
full server-side validation (tamper-proof budget), safe spawn-position
selection, and the worker's spawn_user_agent innate-baseline application.

Run from the repo root:  python tests/test_spawn_agent.py
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "engine"))

PASS, FAIL = [], []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))


def _six(**over):
    base = {"physique": 0, "endurance": 0, "fortitude": 0,
            "vigilance": 0, "cunning": 0, "sociability": 0}
    base.update(over)
    return base


# ── S1: point-economy formula ──
print("S1. point-economy formula")
from api.schemas import (trait_net_points, total_trait_points,  # noqa: E402
                         trait_multipliers, validate_spawn_request)
check("+3 costs 3", trait_net_points(3) == -3)
check("-4 refunds 2 (floor(4/2))", trait_net_points(-4) == 2)
check("0 is neutral", trait_net_points(0) == 0)
check("all-zero totals 0 (baseline)",
      total_trait_points(_six()) == 0)
check("+2/-4 mix: -2 + 2 = 0",
      total_trait_points(_six(physique=2, endurance=-4)) == 0)

# ── S2: budget validation (tamper-proof) ──
print("S2. budget validation")
ok_ = _six(physique=5, endurance=5, fortitude=5,
           vigilance=5, cunning=5, sociability=5)
check("+5 across all six → rejected (costs 30 > budget)",
      validate_spawn_request("N", ok_) is not None,
      str(total_trait_points(ok_)))
neg = _six(physique=5, endurance=-5)   # -5 (cost) + 2 (refund) = -3
check("net-negative build → rejected",
      validate_spawn_request("N", neg) == "Point budget cannot be negative.",
      str(total_trait_points(neg)))
check("max refund build (-5 all six → +12) is VALID",
      validate_spawn_request("N", _six(physique=-5, endurance=-5,
                                       fortitude=-5, vigilance=-5,
                                       cunning=-5, sociability=-5)) is None,
      str(total_trait_points(_six(physique=-5, endurance=-5, fortitude=-5,
                                  vigilance=-5, cunning=-5, sociability=-5))))
check("negative traits fund positive ones (-4 refund 2 → +2 elsewhere)",
      validate_spawn_request("N", _six(physique=2, endurance=-4,
                                       fortitude=2, vigilance=-4,
                                       cunning=2, sociability=-4)) is None,
      str(total_trait_points(_six(physique=2, endurance=-4, fortitude=2,
                                  vigilance=-4, cunning=2, sociability=-4))))
check("empty name rejected",
      validate_spawn_request("   ", _six()) == "agent name cannot be empty")
check("33-char name rejected",
      validate_spawn_request("A" * 33, _six())
      == "agent name must be 32 characters or fewer")
check("missing trait key rejected",
      "exactly the six traits" in validate_spawn_request(
          "N", {"physique": 0, "endurance": 0, "fortitude": 0,
                "vigilance": 0, "cunning": 0}))
check("out-of-range value rejected",
      "out of range" in validate_spawn_request("N", _six(physique=6)))
check("valid build accepted", validate_spawn_request("Nova", _six()) is None)

# ── S3: multiplier mapping + clamps ──
print("S3. multiplier mapping + clamps")
m = trait_multipliers(_six(physique=5, endurance=5, fortitude=5,
                           vigilance=5, cunning=5, sociability=5))
check("physique +5 → 1.4 (clamped at max)",
      m["physique"] == 1.4, str(m["physique"]))
check("endurance +5 → 0.65 (clamped at min — slower drive drift)",
      m["endurance"] == 0.65, str(m["endurance"]))
check("fortitude +5 → 1.45 (clamp max)",
      m["fortitude"] == 1.45, str(m["fortitude"]))
check("cunning +5 → 1.3 (clamp max)", m["cunning"] == 1.3)
check("sociability -5 → 0.65 (clamp min)",
      trait_multipliers(_six(sociability=-5))["sociability"] == 0.65)
check("all-zero → all 1.0 (vanilla baseline)",
      set(trait_multipliers(_six()).values()) == {1.0})

# ── S4: safe spawn position ──
print("S4. safe spawn position")
from api.simulation_worker import SimulationWorker  # noqa: E402
import time  # noqa: E402
wk = SimulationWorker()
ok, msg = wk.start_simulation({"ticks_limit": 2000, "world_seed": 7,
                               "tick_delay_ms": 0})
check("worker boots for spawn test", ok, msg)
dl = 0
while (wk._world is None or wk._ctx is None
       or not wk._ctx.terrain.world_config) and dl < 600:
    time.sleep(0.05)
    dl += 1
pos = wk._find_safe_spawn()
check("safe spawn found", pos is not None, str(pos))
if pos is not None:
    surf = wk._ctx.terrain.surface_at(pos["x"], pos["y"]).surface_material
    check("spawn not on deep-water/quicksand/bog",
          surf not in ("deep_water", "quicksand", "bog"), surf)
    z = pos["z"]
    dz = max(abs(z - wk._ctx.terrain.ground_z(pos["x"] + 3, pos["y"])),
             abs(z - wk._ctx.terrain.ground_z(pos["x"], pos["y"] + 3)))
    check("spawn not on a steep slope", dz <= 2.0, f"dz={dz:.2f}")
# spawn_user_agent applies innate baselines
ok2, msg2, aid, pos2 = wk.spawn_user_agent(
    "default", "TestAgent", trait_multipliers(_six(vigilance=2)))
check("spawn_user_agent succeeds", ok2 and aid, msg2)
if ok2:
    life = wk._world._avatar_lives.get(aid)
    check("name stored on the agent",
          getattr(life, "agent_name", "") == "TestAgent")
    check("innate_traits stored on the agent instance",
          life.runtime.innate_traits.get("vigilance") == 1.16,
          str(life.runtime.innate_traits))
    check("vigilance scales the vision radius (25 × 1.16)",
          abs(life.runtime.vision_radius_base - 29.0) < 0.01,
          str(life.runtime.vision_radius_base))
wk.stop_simulation()

# ── S5: full route flow (auth + validation + binding) via TestClient ──
print("S5. route flow via TestClient")
import api.main as mainmod  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
mainmod.worker.stop_simulation()
okb, msgb = mainmod.worker.start_simulation(
    {"ticks_limit": 2000, "world_seed": 7, "tick_delay_ms": 0})
check("app worker boots for route test", okb, msgb)
dl = 0
while (mainmod.worker._world is None or mainmod.worker._ctx is None
       or not mainmod.worker._ctx.terrain.world_config) and dl < 600:
    time.sleep(0.05)
    dl += 1
client = TestClient(mainmod.app)
import uuid  # noqa: E402
uname = f"spawner_{uuid.uuid4().hex[:8]}"
r0 = client.post("/api/auth/register",
                 json={"username": uname, "password": "pw123456"})
check("auth register ok", r0.status_code == 200, str(r0.text[:80]))
r1 = client.post("/api/auth/login",
                 json={"username": uname, "password": "pw123456"})
tok = (r1.json() or {}).get("token", "")
check("auth login returns a session token", bool(tok),
      str(r1.text[:80]))
r2 = client.post("/api/user/spawn_agent",
                 headers={"X-Session-Token": tok},
                 json={"agent_name": "Nova",
                       "trait_points": {"physique": 2, "endurance": -4,
                                        "fortitude": 2, "vigilance": -4,
                                        "cunning": 2, "sociability": -4},
                       "world_id": ""})
check("spawn without token → 401",
      client.post("/api/user/spawn_agent",
                  json={"agent_name": "X",
                        "trait_points": {"physique": 0, "endurance": 0,
                                         "fortitude": 0, "vigilance": 0,
                                         "cunning": 0, "sociability": 0},
                        "world_id": ""}).status_code == 401)
check("valid spawn → 200 with agent_id/name/spawn_pos",
      r2.status_code == 200 and r2.json().get("agent_id")
      and r2.json().get("agent_name") == "Nova"
      and r2.json().get("spawn_pos", {}).get("x") is not None,
      str(r2.text[:120]))
r3 = client.post("/api/user/spawn_agent",
                 headers={"X-Session-Token": tok},
                 json={"agent_name": "Hacker",
                       "trait_points": {"physique": 5, "endurance": 5,
                                        "fortitude": 5, "vigilance": 5,
                                        "cunning": 5, "sociability": 5},
                       "world_id": ""})
check("tampered payload (+5×6) → 400 (backend blocks, frontend bypassable)",
      r3.status_code == 400, str(r3.text[:100]))
r4 = client.post("/api/user/spawn_agent",
                 headers={"X-Session-Token": tok},
                 json={"agent_name": "Sturdy",
                       "trait_points": {"physique": 2, "endurance": -4,
                                        "fortitude": 2, "vigilance": -4,
                                        "cunning": 0, "sociability": 0},
                       "world_id": ""})
check("balanced build spawns with the token",
      r4.status_code == 200 and r4.json().get("agent_id"), str(r4.text[:100]))
if r4.status_code == 200:
    aid4 = r4.json()["agent_id"]
    life4 = mainmod.worker._world._avatar_lives.get(aid4)
    check("spawned agent carries innate_traits",
          life4 is not None and life4.runtime.innate_traits.get("physique")
          == 1.16, str(life4.runtime.innate_traits if life4 else None))
mainmod.worker.stop_simulation()

print(f"\n=== {len(PASS)} passed, {len(FAIL)} failed ===")
if FAIL:
    print("FAILED:", FAIL)
    sys.exit(1)
print("ALL GREEN")
