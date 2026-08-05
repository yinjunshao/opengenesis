"""OpenGenesis wrapper — real-model smoke-test harness (Step 2 of the hardening roadmap).

Phase-3 proof-of-life checkpoint. Runs ONE sim-day (1440 ticks) with 3 agents
at juvenile age against a real LLM brain when Ollama is reachable.

Behaviour:
  - Detects Ollama at localhost:11434 (or $OLLAMA_HOST).
  - If reachable: lists models, picks the requested one (default llama3.2),
    spawns 3 agents on OllamaBrain, runs 1440 ticks.
  - If NOT reachable: prints a clear diagnostic, then runs the same harness
    with a flakey MockBrain so the pipeline + audit path is still exercised
    end-to-end. Re-run the same command once Ollama is up.

Outputs (per agent, under output/agents/<id>/):
  - tick_audit.jsonl   — full per-tick audit incl. error taxonomy + prune events
  - memory.json        — persisted 3-tier memory
  - <id>_stats.json    — lifecycle statistics
  - smoke_report.json  — aggregate: action validity rates, error-kind histogram

Usage:  python -m wrapper.demo_ollama [--model llama3.2] [--ticks 1440] [--agents 3]
"""
from __future__ import annotations

import collections
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from world import World  # noqa: E402
from wrapper.brain_socket import MockBrain, OllamaBrain  # noqa: E402
from wrapper.lifecycle import LOG_DIR, create_agent  # noqa: E402
from wrapper.schemas import BrainSocketConfig, BrainErrorKind  # noqa: E402

TICKS_PER_DAY = 1440
AGENT_SEEDS = [
    "9f1a2b3c4d5e6f708192a3b4c5d6e7f80",
    "1a2b3c4d5e6f708192a3b4c5d6e7f8001",
    "2b3c4d5e6f708192a3b4c5d6e7f800102",
]
OUT_ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "output", "smoke")


def ollama_reachable(base_url: str = "http://localhost:11434") -> tuple[bool, list[str]]:
    """Probe Ollama; return (reachable, model_names)."""
    import urllib.request

    try:
        req = urllib.request.Request(f"{base_url.rstrip('/')}/api/tags")
        with urllib.request.urlopen(req, timeout=3) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        models = [m.get("name", "") for m in body.get("models", [])]
        return True, models
    except Exception as e:  # noqa: BLE001
        print(f"    [probe] Ollama not reachable at {base_url}: {type(e).__name__}: {e}")
        return False, []


def make_brain(brain_type: str, model: str):
    if brain_type == "ollama":
        return BrainSocketConfig(
            brain_type="local_ollama", model_identifier=model,
            endpoint_url="http://localhost:11434",
            generation_params={"temperature": 0.7, "max_tokens": 256},
        )
    return BrainSocketConfig(brain_type="mock")


def run_smoke(ticks: int = TICKS_PER_DAY, agents: int = 3, model: str = "llama3.2",
              brain_type: str = "auto") -> dict:
    """Run the smoke test; returns aggregate report dict."""
    print(f"[smoke] {ticks} ticks ({ticks/TICKS_PER_DAY:.1f} sim-days), {agents} agents, "
          f"model={model}, brain={brain_type}")
    os.makedirs(OUT_ROOT, exist_ok=True)

    # ── brain resolution ──
    if brain_type == "auto":
        reachable, models = ollama_reachable()
        if reachable:
            brain_type = "ollama"
            print(f"    [probe] Ollama reachable, models: {models}")
            if not any(model in m for m in models):
                print(f"    [warn] requested model '{model}' not found; will try anyway "
                      f"(Ollama may auto-pull)")
        else:
            brain_type = "mock"
            print("    [fallback] running with flakey MockBrain — start Ollama and re-run "
                  "for the real-model proof-of-life.")

    world = World(seed=7, era=1, output_dir=os.path.join(OUT_ROOT, "world"))

    pool = []
    for i in range(agents):
        cfg = make_brain(brain_type, model)
        if brain_type == "mock":
            cfg.brain_type = "mock"
        life = create_agent(
            agent_id=f"smoke_{i:03d}", world=world, brain_cfg=cfg,
            seed_hex=AGENT_SEEDS[i % len(AGENT_SEEDS)],
            start_age_ticks=4 * TICKS_PER_DAY + 1,  # juvenile minimum
        )
        if brain_type == "mock":
            life.brain = MockBrain(mode="flakey", flake_chance=0.2)  # exercise failure paths
        life.memory.load()
        pool.append(life)
        print(f"    [{life.agent_id}] seed={life.traits.seed[:12]}... "
              f"anomalies={[a.name for a in life.traits.congenital_anomalies] or 'none'} "
              f"longevity={life.traits.longevity_baseline:.2f}")

    world.run(ticks, sample_every=120, on_tick=lambda w: [a.tick(w) for a in pool])

    # ── collect & save ──
    report = {"ticks": ticks, "brain_type": brain_type, "model": model,
              "agents": [], "totals": {}}
    err_hist: collections.Counter = collections.Counter()
    total_ticks = total_valid = total_invalid = 0
    for ag in pool:
        ag.memory.save()
        stats = ag.stats.to_dict()
        with open(os.path.join(OUT_ROOT, f"{ag.agent_id}_stats.json"), "w", encoding="utf-8") as fh:
            json.dump(stats, fh, indent=2, default=str)
        # error-kind histogram from the audit trail
        audit_path = os.path.join(LOG_DIR, ag.agent_id, "tick_audit.jsonl")
        kinds = collections.Counter()
        if os.path.exists(audit_path):
            for line in open(audit_path, encoding="utf-8"):
                try:
                    rec = json.loads(line)
                    kinds[rec.get("error_kind", BrainErrorKind.OK.value)] += 1
                except json.JSONDecodeError:
                    pass
        agent_report = {
            "agent_id": ag.agent_id, "alive": ag.is_alive,
            "ticks_processed": stats["ticks_processed"],
            "actions_valid": stats["actions_valid"],
            "actions_invalid": stats["actions_invalid"],
            "actions_submitted": stats["actions_submitted"],
            "brain_timeouts": stats["brain_timeouts"],
            "parse_failures": stats["parse_failures"],
            "drift_events": stats["drift_events"],
            "error_kinds": dict(kinds),
        }
        report["agents"].append(agent_report)
        err_hist.update(kinds)
        total_ticks += stats["ticks_processed"]
        total_valid += stats["actions_valid"]
        total_invalid += stats["actions_invalid"]
        print(f"    [{ag.agent_id}] ticks={stats['ticks_processed']} "
              f"valid={stats['actions_valid']} invalid={stats['actions_invalid']} "
              f"timeouts={stats['brain_timeouts']} drift={stats['drift_events']} alive={ag.is_alive}")

    report["totals"] = {
        "agent_ticks": total_ticks,
        "valid_actions": total_valid,
        "invalid_actions": total_invalid,
        "valid_rate": round(total_valid / max(1, total_valid + total_invalid), 4),
        "error_kind_histogram": dict(err_hist),
    }
    with open(os.path.join(OUT_ROOT, "smoke_report.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2, default=str)

    print(f"\n[smoke] report -> {os.path.abspath(os.path.join(OUT_ROOT, 'smoke_report.json'))}")
    print(f"[smoke] error-kind histogram: {dict(err_hist)}")
    print(f"[smoke] valid action rate: {report['totals']['valid_rate']:.1%}")
    return report


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="OpenGenesis real-model smoke test")
    ap.add_argument("--model", default="llama3.2")
    ap.add_argument("--ticks", type=int, default=TICKS_PER_DAY)
    ap.add_argument("--agents", type=int, default=3)
    ap.add_argument("--brain", choices=["auto", "ollama", "mock"], default="auto",
                    help="force brain type (default: auto-detect Ollama)")
    args = ap.parse_args()
    run_smoke(ticks=args.ticks, agents=args.agents, model=args.model, brain_type=args.brain)
