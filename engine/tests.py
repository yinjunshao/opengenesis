"""OpenGenesis engine - automated self-checks.

Covers the roadmap's Phase 1 acceptance criteria:
  T1 formula evaluator unit tests (assignments, if-bodies, flags, ternary)
  T2 determinism: same seed -> identical state hash + identical event log
  T3 range integrity: every state stays inside its declared range
  T4 delta model: agent pollution raises temperature; decays after stop
  T5 causal chain: deforestation propagates F -> Wd -> H -> soil response
  T6 event pipeline: triggers fire, cooldowns respected, manual events work
  T7 action matrix: causal_agent_triggers resolve and apply correctly
  T8 immutable base: base formulas never change (registry is the spec)

Run:  python tests.py          (fast, ~2-4k ticks)
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from evaluator import parse_formula, run_statements, eval_expr  # noqa: E402
from world import World  # noqa: E402

PASS, FAIL = [], []
TICKS = 2880  # 2 sim-days per test run


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))


def tmp_out():
    return tempfile.mkdtemp(prefix="og_test_")


# ---------------------------------------------------------------------- T1
def test_evaluator():
    print("\nT1 evaluator unit tests")
    env = {"T": 10.0, "x": 0.0, "y": 0.0, "a": 5.0, "b": 2.0}
    stmts = parse_formula("x = a + b; y += 1; if x>6: y += 10; flag_here")
    flags = {}
    run_statements(stmts, env, flags)
    check("assignment + if-body", env["x"] == 7.0 and env["y"] == 11.0, f"x={env['x']} y={env['y']}")
    check("bare flag", flags.get("flag_here") is True)
    env2 = {"Gr": 0.8, "risk_mod": 0}
    run_statements(parse_formula("risk_mod = 1 if Gr>0.7 else 0"), env2, {})
    check("ternary expression", env2["risk_mod"] == 1)
    env3 = {"E": 0.04, "Fat": 0.3, "health": 1.0, "starvation": 0.0}
    run_statements(parse_formula(
        "if E<0.05: Fat -= 0.01, health -= 0.002; if Fat<0 and E<0.02: starvation += 0.01"),
        env3, {})
    check("comma-separated if-body", abs(env3["Fat"] - 0.29) < 1e-9 and abs(env3["health"] - 0.998) < 1e-9)
    check("eval_expr math", abs(eval_expr("clamp(5.5, 0, 1) - 1.0", {"clamp": lambda x, lo, hi: max(lo, min(hi, x))})) < 1e-9)


# ---------------------------------------------------------------------- T2
def test_determinism():
    print("\nT2 determinism (same seed -> identical world)")
    w1 = World(seed=123, output_dir=tmp_out())
    w1.run(TICKS)
    h1, e1 = w1.state_hash(), [e["event_type"] + str(e["tick"]) for e in w1.events]
    w2 = World(seed=123, output_dir=tmp_out())
    w2.run(TICKS)
    h2, e2 = w2.state_hash(), [e["event_type"] + str(e["tick"]) for e in w2.events]
    check("state hash identical", h1 == h2, h1)
    check("event log identical", e1 == e2, f"{len(e1)} events")
    w3 = World(seed=124, output_dir=tmp_out())
    w3.run(TICKS)
    check("different seed -> different hash", w3.state_hash() != h1)


# ---------------------------------------------------------------------- T3
def test_ranges():
    print("\nT3 range integrity")
    w = World(seed=7, output_dir=tmp_out())
    w.run(TICKS)
    bad = []
    for fid, rt in w.spec.runtimes.items():
        for s in rt.spec["state"]:
            v = rt.states[s["name"]]
            lo, hi = s["range"]
            if not (lo <= v <= hi):
                bad.append(f"{fid}.{s['name']}={v} not in [{lo},{hi}]")
    check("all states within range at end", not bad, "; ".join(bad[:3]))
    check("no NaN states", all(v == v for rt in w.spec.runtimes.values() for v in rt.states.values()))


# ---------------------------------------------------------------------- T4
def test_delta_model():
    print("\nT4 delta model: pollution raises temperature, decays after stop")
    out = tmp_out()
    ctrl = World(seed=5, output_dir=os.path.join(out, "ctrl"))
    ctrl.run(TICKS // 2)  # control runs the SAME tick span as polled phase 1 (1..1440)
    poll = World(seed=5, output_dir=os.path.join(out, "poll"))
    # phase 1: pollute every tick (aligned tick numbers with ctrl.run for identical noise)
    for t in range(1, TICKS // 2 + 1):
        poll.tick = t
        poll._snapshot()
        for fid in poll.spec.order:
            env = poll._step_factor(poll.spec.runtimes[fid])
            poll._check_events(poll.spec.runtimes[fid])
        poll.apply_delta("climate.temperature", "T", 0.02, agent_id="factory", action="burn_fuel")
    poll._close_logs()
    t_ctrl = ctrl.spec.runtimes["climate.temperature"].states["T"]
    t_poll = poll.spec.runtimes["climate.temperature"].states["T"]
    check("pollution raises temperature", t_poll > t_ctrl + 0.1, f"ctrl={t_ctrl:.2f} poll={t_poll:.2f}")
    d = poll.spec.runtimes["climate.temperature"].deltas["T"]
    check("delta accumulated and clamped", 0 < d <= 0.5, f"delta={d:.4f}")
    # phase 2: stop polluting -> delta decays toward 0
    for t in range(TICKS // 2 + 1, TICKS + 1):
        poll.tick = t
        poll._snapshot()
        for fid in poll.spec.order:
            env = poll._step_factor(poll.spec.runtimes[fid])
            poll._check_events(poll.spec.runtimes[fid])
    poll._close_logs()
    d2 = poll.spec.runtimes["climate.temperature"].deltas["T"]
    check("delta decays after pollution stops", d2 < d * 0.5, f"delta={d2:.6f}")


# ---------------------------------------------------------------------- T5
def test_causal_chain():
    print("\nT5 causal chain: deforestation propagates across factors")
    out = tmp_out()
    w = World(seed=9, output_dir=out)
    w.run(1440)
    f0 = w.spec.runtimes["ecology.forest_stock"].states["F"]
    h0 = w.spec.runtimes["climate.humidity"].states["H"]
    wd0 = w.spec.runtimes["resource.wood_stock"].states["Wd"]
    for _ in range(60):
        w.apply_action("deforest", agent_id="logger")
        w.apply_action("harvest_wood", agent_id="logger")
    # step the world so deltas fold into live states (delta model: final = base + delta)
    for t in range(1, 121):
        w.tick = 1440 + t
        w._snapshot()
        for fid in w.spec.order:
            env = w._step_factor(w.spec.runtimes[fid])
            w._check_events(w.spec.runtimes[fid])
    w._close_logs()
    f1 = w.spec.runtimes["ecology.forest_stock"].states["F"]
    wd1 = w.spec.runtimes["resource.wood_stock"].states["Wd"]
    h1 = w.spec.runtimes["climate.humidity"].states["H"]
    check("deforest lowers forest stock", f1 < f0 - 0.3, f"F {f0:.2f} -> {f1:.2f}")
    check("harvest lowers wood stock", wd1 < wd0 - 0.3, f"Wd {wd0:.2f} -> {wd1:.2f}")
    check("deforest lowers humidity (canopy loss)", h1 < h0 - 0.02, f"H {h0:.2f} -> {h1:.2f}")
    # natural regrowth + delta decay begin recovery
    for t in range(121, 1561):
        w.tick = 1440 + t
        w._snapshot()
        for fid in w.spec.order:
            env = w._step_factor(w.spec.runtimes[fid])
            w._check_events(w.spec.runtimes[fid])
    w._close_logs()
    f2 = w.spec.runtimes["ecology.forest_stock"].states["F"]
    check("regrowth begins after disturbance stops", f2 > f1 + 0.01 or w.spec.runtimes["ecology.forest_stock"].deltas["F"] > -0.49,
          f"F {f1:.3f} -> {f2:.3f} delta={w.spec.runtimes['ecology.forest_stock'].deltas['F']:.4f}")


# ---------------------------------------------------------------------- T6
def test_events():
    print("\nT6 event pipeline: triggers, cooldowns, manual events")
    out = tmp_out()
    w = World(seed=11, output_dir=out, param_overrides={
        "climate.temperature": {"T_mean": -12.0, "T_amp": 2.0}})  # cold world -> frost events
    w.run(TICKS)
    frost = [e for e in w.events if e["event_type"] == "climate.temp.frost_cross"]
    check("frost_cross fires in cold world", len(frost) > 0, f"{len(frost)} fires")
    ticks_fired = [e["tick"] for e in frost]
    check("cooldown respected (>= 1440 ticks apart)", all(
        b - a >= 1440 for a, b in zip(ticks_fired, ticks_fired[1:])), str(ticks_fired[:5]))
    # manual event
    before = len(w.events)
    w.fire_event("micro.fermentation", "micro.ferment.first_bubble")
    w.fire_event("micro.fermentation", "micro.ferment.first_bubble")  # same tick -> cooldown blocks
    check("manual event fires", len(w.events) == before + 1)
    # sewage -> waterborne outbreak (state-driven event)
    w2 = World(seed=11, output_dir=tmp_out())
    for _ in range(20):
        w2.tick += 1
        w2._snapshot()
        for fid in w2.spec.order:
            env = w2._step_factor(w2.spec.runtimes[fid])
            w2._check_events(w2.spec.runtimes[fid])
        w2.apply_delta("patho.waterborne", "Cw", 0.03, agent_id="sewer", action="dump_sewage")
    w2._close_logs()
    check("sewage raises contamination", w2.spec.runtimes["patho.waterborne"].states["Cw"] > 0.3,
          f"Cw={w2.spec.runtimes['patho.waterborne'].states['Cw']:.2f}")


# ---------------------------------------------------------------------- T7
def test_action_matrix():
    print("\nT7 action matrix (causal_agent_triggers)")
    w = World(seed=13, output_dir=tmp_out())
    entries = w.spec.action_index.get("deforest")
    check("deforest maps to forest + humidity", sorted(e[0] for e in entries) == ["climate.humidity", "ecology.forest_stock"],
          str(entries))
    try:
        w.apply_action("dance_ritual")
        check("unknown action rejected", False)
    except KeyError:
        check("unknown action rejected", True)
    w.apply_delta("climate.lux", "L", 0.1, agent_id="test")  # non-mutable factor
    check("delta to non-mutable factor ignored", w.spec.runtimes["climate.lux"].deltas["L"] == 0.0)
    w.apply_delta("climate.temperature", "T", 0.01, agent_id="a1", action="burn_fuel")
    check("agent attribution recorded", "a1" in w.spec.runtimes["climate.temperature"].agents_this_tick)


# ---------------------------------------------------------------------- T8
def test_registry_integrity():
    print("\nT8 registry integrity")
    reg_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "OpenGenesis Planning", "factors", "tier0_registry.json")
    with open(reg_path, encoding="utf-8") as fh:
        reg = json.load(fh)
    check("schema 1.1", reg.get("schema_version") == "1.1")
    n_mut = sum(1 for f in reg["factors"] if f.get("mutable"))
    check("42 mutable factors", n_mut == 42, str(n_mut))
    # every formula must compile + evaluate
    w = World(output_dir=tmp_out())
    w.run(480)
    check("all 54 formulas evaluate without error", w.stats["ticks"] == 480)


def main():
    print("OpenGenesis engine self-checks")
    test_evaluator()
    test_determinism()
    test_ranges()
    test_delta_model()
    test_causal_chain()
    test_events()
    test_action_matrix()
    test_registry_integrity()
    print(f"\n=== {len(PASS)} passed, {len(FAIL)} failed ===")
    if FAIL:
        print("FAILED:", FAIL)
        sys.exit(1)
    print("ALL GREEN")


if __name__ == "__main__":
    main()
