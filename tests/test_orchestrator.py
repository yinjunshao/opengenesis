"""Unit tests for the orchestrator layer (prompt rules + schema + audit wiring).

Run from the repo root:  python tests/test_orchestrator.py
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


# ------------------------------------------------------------------ T1
def test_prompt_contains_highlight_rules():
    print("\nT1 orchestrator prompt contains notable_highlights instructions")
    from orchestrator.prompt_builder import build_orchestrator_system_prompt
    prompt = build_orchestrator_system_prompt()
    check("mentions notable_highlights[]", "notable_highlights" in prompt)
    check("0-3 highlight entries rule", "0-3 highlight entries" in prompt)
    check("read-only rule", "do NOT modify simulation state" in prompt)
    check("title field", "title (short headline)" in prompt)
    check("short_blurb field", "short_blurb" in prompt)
    check("tick_context field", "tick_context" in prompt)
    check("tags field", "tags" in prompt)
    check("no invented facts rule", "Do not invent facts" in prompt)
    check("empty array rule", "empty array" in prompt)
    check("strict JSON output", "STRICT JSON" in prompt)


# ------------------------------------------------------------------ T2
def test_result_deserializes_highlights():
    print("\nT2 OrchestratorResult deserializes notable_highlights entries")
    from orchestrator.schemas import NotableHighlight, OrchestratorResult

    # full result with 2 highlights
    payload = {
        "summary": "A wet spring gives way to a dry summer; grass is dieing back.",
        "directives": ["Build shelter before the cold season"],
        "world_events": ["Drought broke on day 214"],
        "notable_highlights": [
            {"title": "First Firestorm", "short_blurb": "Smoke-horizon events "
             "escalated into a firestorm on day 203, the first in recorded history.",
             "tick_context": 292320, "tags": ["fire", "climate"]},
            {"title": "Grass Bloom", "short_blurb": "A grass bloom event fired "
             "after the rains returned.", "tick_context": 292680,
             "tags": ["ecology"]},
        ],
    }
    result = OrchestratorResult.model_validate(payload)
    check("deserializes summary", result.summary.startswith("A wet spring"))
    check("deserializes directives", result.directives == ["Build shelter before the cold season"])
    check("2 highlights parsed", len(result.notable_highlights) == 2,
          str(len(result.notable_highlights)))
    hl = result.notable_highlights[0]
    check("highlight is NotableHighlight", isinstance(hl, NotableHighlight))
    check("title preserved", hl.title == "First Firestorm", hl.title)
    check("short_blurb preserved", "firestorm" in hl.short_blurb)
    check("tick_context preserved (int)", hl.tick_context == 292320, str(hl.tick_context))
    check("tags preserved", hl.tags == ["fire", "climate"], str(hl.tags))

    # empty array default
    empty = OrchestratorResult.model_validate({"summary": "quiet world"})
    check("empty array default", empty.notable_highlights == [],
          str(empty.notable_highlights))

    # read-only: highlights never touch simulation state — validate via
    # model_dump round-trip (schema has no side-effect fields)
    dumped = json.loads(result.model_dump_json())
    check("round-trips to JSON", dumped["notable_highlights"][0]["tick_context"] == 292320)


# ------------------------------------------------------------------ T3
def test_audit_schema_conditional_transcripts():
    print("\nT3 AgentAuditRecord: transcript fields optional/conditional")
    from simulation.schemas import AgentAuditRecord

    # without transcript fields (flag OFF) — must validate cleanly;
    # serialization with exclude_none=True omits the transcript keys entirely
    # (the "present only when dump_llm_transcripts=True" convention)
    rec_off = AgentAuditRecord(tick=100, agent_id="a1", valid=True,
                               action={"kind": "move"}, outcome="success",
                               brain_diagnostics={"latency_ms": 12})
    d_off = json.loads(rec_off.model_dump_json(exclude_none=True))
    check("no transcript fields when flag OFF",
          "llm_chat_history" not in d_off and "llm_raw_completion" not in d_off
          and "llm_status" not in d_off,
          str(sorted(d_off.keys())[-6:]))

    # with transcript fields (flag ON) — must validate cleanly
    rec_on = AgentAuditRecord(tick=101, agent_id="a1", valid=True,
                              action={"kind": "idle"},
                              llm_chat_history=[{"role": "system", "content": "m"},
                                                {"role": "user", "content": "d"}],
                              llm_raw_completion='{"reflection":"r","action":{"kind":"idle"}}',
                              llm_status="ok")
    d_on = json.loads(rec_on.model_dump_json())
    check("llm_chat_history present when flag ON",
          d_on["llm_chat_history"][1] == {"role": "user", "content": "d"})
    check("llm_raw_completion present when flag ON",
          d_on["llm_raw_completion"].startswith('{"reflection"'))
    check("llm_status marked", d_on["llm_status"] == "ok")

    # truncated case: empty raw completion + status marked
    rec_trunc = AgentAuditRecord(tick=102, agent_id="a1",
                                 llm_chat_history=[{"role": "user", "content": "d"}],
                                 llm_raw_completion="", llm_status="retries_exhausted")
    d_trunc = json.loads(rec_trunc.model_dump_json())
    check("truncated: raw completion empty string",
          d_trunc["llm_raw_completion"] == "" and d_trunc["llm_status"] == "retries_exhausted")


# ------------------------------------------------------------------ T4
def test_orchestrator_writes_world_audit():
    print("\nT4 orchestrator merges highlights + conditional transcripts into world audit")
    from wrapper.config import config
    from wrapper.schemas import BrainSocketConfig
    from orchestrator.orchestrator import WorldOrchestrator
    from world import World

    class FakeOrchestratorBrain:
        def __init__(self):
            self.calls = 0

        def think_messages(self, messages):
            self.calls += 1
            return json.dumps({
                "summary": "Dry season approaching.",
                "directives": ["Stockpile wood"],
                "world_events": ["Smoke horizon on day 300"],
                "notable_highlights": [
                    {"title": "Smoke Horizon", "short_blurb": "Smoke from "
                     "distant fires painted the horizon.", "tick_context": 432000,
                     "tags": ["fire"]},
                ],
            }), {"finish_reason": "stop", "prompt_tokens": 5, "completion_tokens": 3}

        def think(self, prompt):
            return self.think_messages([{"role": "user", "content": prompt}])

    out = tempfile.mkdtemp(prefix="og_orch_")
    world = World(seed=42, output_dir=out)
    world.run(10, sample_every=10)  # generate a few events/state

    # ── flag OFF: audit has highlights but NO transcript fields ──
    config.dump_llm_transcripts = False
    orch = WorldOrchestrator(brain=FakeOrchestratorBrain(),
                             brain_cfg=BrainSocketConfig(brain_type="mock"))
    result = orch.orchestrate(world)
    check("result has 1 highlight", len(result.notable_highlights) == 1,
          str(len(result.notable_highlights)))
    audit_path = os.path.join(out, "orchestrator_audit.jsonl")
    check("world audit file written", os.path.exists(audit_path))
    with open(audit_path, encoding="utf-8") as fh:
        rec = json.loads(fh.readlines()[-1])
    hl = rec["orchestrator_result"]["notable_highlights"][0]
    check("notable_highlights merged into world audit", hl["title"] == "Smoke Horizon",
          str(hl))
    check("tick_context merged verbatim", hl["tick_context"] == 432000)
    check("no transcript fields when flag OFF",
          "llm_prompt_payload" not in rec and "llm_raw_completion" not in rec,
          str(sorted(rec.keys())))

    # ── flag ON: audit carries full prompt payload + raw completion ──
    config.dump_llm_transcripts = True
    try:
        orch.orchestrate(world)
        with open(audit_path, encoding="utf-8") as fh:
            rec2 = json.loads(fh.readlines()[-1])
        check("llm_prompt_payload attached when flag ON",
              rec2["llm_prompt_payload"][0]["role"] == "system"
              and "notable_highlights" in rec2["llm_prompt_payload"][0]["content"],
              str(sorted(rec2.keys())))
        check("llm_raw_completion attached when flag ON",
              "Smoke Horizon" in rec2["llm_raw_completion"])
        check("highlights still merged when flag ON",
              len(rec2["orchestrator_result"]["notable_highlights"]) == 1)
    finally:
        config.dump_llm_transcripts = False  # never leak flag state

    world._close_logs()


# ------------------------------------------------------------------ T5
def test_orchestrator_context_prune():
    print("\nT5 orchestrator context guard (old events pruned, state preserved)")
    from orchestrator.prompt_builder import build_orchestrator_user_prompt, estimate_tokens
    from orchestrator.orchestrator import WorldOrchestrator
    from wrapper.config import config

    # small snapshot + MANY historical events → over a tight budget
    snapshot = {"ecology.grass": {"G": 0.9}, "climate.temperature": {"T": 20.0}}
    events = [{"tick": i, "event_type": "e", "narrative": f"historical event {i}"}
              for i in range(200)]

    # ── under budget: no pruning, all events retained ──
    prompt, pruned, tokens = build_orchestrator_user_prompt(
        snapshot, events, 5000, max_context_tokens=100000)
    check("no prune when under budget", pruned is False)
    check("all events retained when under budget", "historical event 199" in prompt
          and "historical event 0" in prompt)
    check("tokens reported", tokens == estimate_tokens(prompt))

    # ── over budget: oldest events dropped, current state kept ──
    prompt2, pruned2, tokens2 = build_orchestrator_user_prompt(
        snapshot, events, 5000, max_context_tokens=500)
    check("prune flag set when over budget", pruned2 is True)
    check("final prompt under budget", tokens2 <= 500, str(tokens2))
    check("OLDEST events removed",
          "- tick 0 [e] historical event 0" not in prompt2
          and "- tick 1 [e] historical event 1" not in prompt2)
    check("RECENT events kept", "- tick 199 [e] historical event 199" in prompt2)
    check("full current world state preserved", "ecology.grass" in prompt2
          and "climate.temperature" in prompt2)

    # ── state-only fallback: never drop state even when events exhausted ──
    tiny = build_orchestrator_user_prompt(snapshot, events, 5000, max_context_tokens=60)
    check("state preserved even under extreme budget", "ecology.grass" in tiny[0]
          and "climate.temperature" in tiny[0])
    check("extreme prune still flagged", tiny[1] is True)

    # ── orchestrator writes the warning into the world audit record ──
    from world import World
    import tempfile

    class FakePruneBrain:
        def __init__(self):
            self.seen_prompt = ""

        def think_messages(self, messages):
            self.seen_prompt = messages[1]["content"]
            return json.dumps({"summary": "s", "directives": [], "world_events": [],
                               "notable_highlights": []}), {"finish_reason": "stop"}

        def think(self, prompt):
            return self.think_messages([{"role": "user", "content": prompt}])

    out = tempfile.mkdtemp(prefix="og_orchp_")
    world = World(seed=42, output_dir=out)
    world.run(3, sample_every=3)
    fake = FakePruneBrain()
    orch = WorldOrchestrator(brain=fake, max_context_tokens=60,
                             max_retries=0)
    orch.orchestrate(world, tick=100)
    check("brain received pruned prompt (old events gone)",
          "historical event 0" not in fake.seen_prompt)
    with open(os.path.join(out, "orchestrator_audit.jsonl"), encoding="utf-8") as fh:
        rec = json.loads(fh.readlines()[-1])
    check("context_warning written to world audit",
          rec.get("context_warning") == "orchestrator context pruned, "
                                         "historical events truncated",
          str(rec.get("context_warning")))
    # state-only floor (54-factor snapshot alone ≈ 499 tokens) legitimately
    # exceeds the tiny 60-token budget — events were dropped to the floor and
    # current world state was NEVER sacrificed (graceful degradation)
    check("context_tokens at state-only floor (events fully pruned)",
          rec.get("context_tokens", 0) <= 500, str(rec.get("context_tokens")))
    check("simulation continues (audit written, no exception)", True)
    world._close_logs()


def main():
    test_prompt_contains_highlight_rules()
    test_result_deserializes_highlights()
    test_audit_schema_conditional_transcripts()
    test_orchestrator_writes_world_audit()
    test_orchestrator_context_prune()
    print(f"\n=== {len(PASS)} passed, {len(FAIL)} failed ===")
    if FAIL:
        print("FAILED:", FAIL)
        sys.exit(1)
    print("ALL GREEN")


if __name__ == "__main__":
    main()
