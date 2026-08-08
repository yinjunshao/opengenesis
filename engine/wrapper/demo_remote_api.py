"""OpenGenesis wrapper — remote-API brain smoke-test harness.

Standalone demo script (Phase-3 proof-of-life, remote-API variant).
Runs a configurable simulation span (default ONE sim-day = 1440 ticks;
override with --ticks) with 3 deterministic seeded juvenile agents against
an OpenAI-compatible remote chat endpoint.

Behaviour:
  - Secrets come ONLY from env vars:  OPENGENESIS_API_ENDPOINT, OPENGENESIS_API_KEY.
    CLI flags override the env defaults. Keys are obscured via the wrapper's
    `_obscure()` helper into BrainSocketConfig.api_key_encrypted and are NEVER
    written to logs, reports, or prompts.
  - Pre-flight health probe: a tiny chat completion is sent to the endpoint
    BEFORE the simulation starts. Probe failure of ANY kind (auth, connection,
    rate-limit, context, timeout, malformed...) falls back to MockBrain.
  - Missing key/endpoint also falls back to MockBrain. The fallback reason is
    printed to console and recorded in smoke_report.json["fallback_reason"].
  - Client-side rate-limit mitigation ONLY inside this harness: configurable
    tick_delay_ms (default 750 ms) sleeps between agent tick batches in
    remote_api mode. The engine core is never touched.
  - This file is standalone: it does NOT modify composer.py, brain_socket.py,
    lifecycle.py, or any core wrapper module.

Outputs:
  output/agents/<id>/tick_audit.jsonl   per-tick audit (incl. error taxonomy + prunes)
  output/agents/<id>/memory.json        3-tier memory dumps
  output/smoke/smoke_report.json        aggregate report (schema below)

smoke_report.json:
  {
    "brain_mode": "remote_api" | "mock_fallback",
    "endpoint_url": str,
    "model_identifier": str,
    "total_ticks": int,
    "valid_action_rate": float,
    "error_histogram": {BrainErrorKind: count},
    "agents": [{agent_id, drift_events, memory_prune_events}],
    "fallback_reason": str | ""
  }

Usage:
  export OPENGENESIS_API_ENDPOINT=https://api.openai.com/v1/chat/completions
  export OPENGENESIS_API_KEY=sk-...
  python -m wrapper.demo_remote_api --model gpt-4o-mini --timeout 30 --tick-delay-ms 750
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from world import World  # noqa: E402
from wrapper.brain_socket import RemoteAPIBrain, _obscure  # noqa: E402
from wrapper.config import config as wrapper_config  # noqa: E402
from wrapper.lifecycle import LOG_DIR, _classify_error, create_agent  # noqa: E402
from wrapper.schemas import (  # noqa: E402
    AgentBrainResponse,
    BrainErrorKind,
    BrainSocketConfig,
    MemoryConfig,
    PromptBudgetConfig,
)

TICKS_PER_DAY = 1440
DEFAULT_TICKS = TICKS_PER_DAY   # default smoke-test span (1 sim-day); --ticks overrides
DEFAULT_MODEL = "gpt-4o-mini"
DEFAULT_TIMEOUT_S = 30.0
DEFAULT_TICK_DELAY_MS = 750

# deterministic seeds — same three as demo_ollama.py (juvenile spawns)
AGENT_SEEDS = [
    "9f1a2b3c4d5e6f708192a3b4c5d6e7f80",
    "1a2b3c4d5e6f708192a3b4c5d6e7f8001",
    "2b3c4d5e6f708192a3b4c5d6e7f800102",
]

OUT_ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "output", "smoke")


# ------------------------------------------------------------------ config resolution
def _positive_int(value: str) -> int:
    """argparse type validator: positive integer, rejects zero/negative."""
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError(f"must be a positive integer, got {value!r}") from None
    if parsed < 1:
        raise argparse.ArgumentTypeError(f"must be >= 1, got {parsed}")
    return parsed


def resolve_config(args) -> dict:
    """Resolve endpoint/key/model/timeout/ticks from CLI args + env defaults."""
    endpoint = args.endpoint or os.environ.get("OPENGENESIS_API_ENDPOINT", "")
    api_key = os.environ.get("OPENGENESIS_API_KEY", "")
    # explicit None check — NOT `or DEFAULT_TICKS`, which would swallow 0
    ticks = getattr(args, "ticks", None)
    if ticks is None:
        ticks = DEFAULT_TICKS
    if ticks < 1:  # defensive guard for programmatic callers (argparse already rejects)
        raise ValueError(f"--ticks must be >= 1, got {ticks}")
    return {
        "endpoint": endpoint,
        "api_key": api_key,
        "model": args.model or DEFAULT_MODEL,
        "timeout": args.timeout or DEFAULT_TIMEOUT_S,
        "tick_delay_ms": args.tick_delay_ms if args.tick_delay_ms is not None else DEFAULT_TICK_DELAY_MS,
        "max_context_budget": args.max_context_budget,
        "ticks": ticks,
    }


# ------------------------------------------------------------------ pre-flight probe
def _probe_error_message(diag: dict) -> str:
    """Best-effort human-readable message from brain diagnostics.

    Prefers the API's own error body (OpenAI-compatible {"error": {"message": ...}}
    or short plain-text bodies like "429 Too Many Requests"); falls back to the
    brain's classified error string, then a final "(no error detail)".
    """
    msg = diag.get("error", "")
    body = diag.get("body", "")
    if not body:
        return msg or "(no error detail)"
    try:
        parsed = json.loads(body)
        err_obj = parsed.get("error", {})
        if isinstance(err_obj, dict):
            inner = err_obj.get("message") or err_obj.get("code") or ""
            if inner:
                return str(inner)[:160]
        elif isinstance(err_obj, str):
            return err_obj[:160]
        return str(parsed)[:160]
    except (json.JSONDecodeError, AttributeError):
        snippet = " ".join(body.split())
        if len(snippet) <= 160 and "<html" not in snippet.lower():
            return snippet
        return msg or "(no error detail)"


def preflight_probe(config: dict) -> tuple[bool, AgentBrainResponse]:
    """Send a tiny chat completion to the remote endpoint.

    Exercises the exact same code path (RemoteAPIBrain.think) the simulation
    will use. Returns (ok, AgentBrainResponse) — the FULL response object is
    captured so the real BrainErrorKind and error message are never discarded.

    Any failure — auth, connection, rate-limit, context, timeout, malformed
    body, or an unexpected exception — returns ok=False with the classified
    BrainErrorKind carried on the response.
    """
    brain_cfg = BrainSocketConfig(
        brain_type="remote_api",
        endpoint_url=config["endpoint"],
        api_key_encrypted=_obscure(config["api_key"]),
        model_identifier=config["model"],
        generation_params={"temperature": 0.0, "max_tokens": 8},
        remote_request_timeout_seconds=config["timeout"],
    )
    brain = RemoteAPIBrain(brain_cfg)
    print(f"    [probe] sending pre-flight chat completion to {config['endpoint']} "
          f"(model={config['model']}, timeout={config['timeout']}s) ...")
    try:
        raw, diag = brain.think("Reply with exactly: ok")
    except Exception as e:  # noqa: BLE001 — any unexpected transport/parse failure
        resp = AgentBrainResponse(raw_text="",
                                  error=f"unhandled probe exception: {e}",
                                  error_kind=BrainErrorKind.TRANSPORT_ERROR)
        print(f"    [probe] FAILED — pre-flight probe failed "
              f"({resp.error_kind.value}): {resp.error}")
        return False, resp

    raw = raw or ""  # defensive: brain contract guarantees str, never trust it blindly

    resp = AgentBrainResponse(
        raw_text=raw,
        error=_probe_error_message(diag),
        # missing/empty error_kind on a response means NO error → OK.
        # (do NOT pass "" into _classify_error: it would map to TRANSPORT_ERROR)
        error_kind=(BrainErrorKind.OK
                    if not diag.get("error_kind")
                    else _classify_error(diag["error_kind"])),
        model_diagnostics=diag,
    )
    ok = resp.error_kind == BrainErrorKind.OK and bool(raw and raw.strip())
    if ok:
        print(f"    [probe] OK — endpoint reachable, model responded "
              f"(latency {diag.get('latency_ms', '?')} ms)")
    else:
        if not raw.strip() and resp.error == "(no error detail)":
            resp.error = "endpoint returned an empty response"
        print(f"    [probe] FAILED — pre-flight probe failed "
              f"({resp.error_kind.value}): {resp.error}")
    return ok, resp


# ------------------------------------------------------------------ smoke run
def run_smoke(config: dict) -> dict:
    """Run the config["ticks"]-tick, 3-agent smoke test. Returns the aggregate report dict."""
    print("[smoke] remote-api smoke test (standalone harness)")
    print("[warn] each tick calls your API per agent — 3 agents × {0} ticks = "
          "up to {1} inference calls. Watch billing; tick_delay_ms throttles "
          "at {2:.0f} requests/s max.".format(
              config["ticks"], 3 * config["ticks"],
              1000.0 / max(1, config["tick_delay_ms"])))
    if config.get("dump_llm_transcripts"):
        print("[warn] WARNING: dumping full LLM transcripts; "
              "output file size will be large")
    if config.get("use_llm_orchestrator"):
        print("[warn] WARNING: --use-llm-orchestrator adds one orchestrator LLM "
              "call per tick; billing increases")
    os.makedirs(OUT_ROOT, exist_ok=True)

    # ── brain mode resolution ──
    brain_mode = "remote_api"
    fallback_reason = ""
    if not config["endpoint"]:
        brain_mode, fallback_reason = "mock_fallback", "missing OPENGENESIS_API_ENDPOINT / --endpoint"
    elif not config["api_key"]:
        brain_mode, fallback_reason = "mock_fallback", "missing OPENGENESIS_API_KEY env var"
    else:
        probe_ok, probe_resp = preflight_probe(config)
        if not probe_ok:
            brain_mode = "mock_fallback"
            # real classified kind + real message — never "unknown"
            fallback_reason = (f"pre-flight probe failed "
                               f"({probe_resp.error_kind.value}): {probe_resp.error}")

    # ── optional world orchestrator (one LLM call per tick — billing!) ──
    orch = None
    if config.get("use_llm_orchestrator"):
        from orchestrator.orchestrator import WorldOrchestrator
        if brain_mode == "remote_api":
            orch_brain_cfg = BrainSocketConfig(
                brain_type="remote_api",
                endpoint_url=config["endpoint"],
                api_key_encrypted=_obscure(config["api_key"]),
                model_identifier=config["model"],
                remote_request_timeout_seconds=config["timeout"],
            )
        else:
            orch_brain_cfg = BrainSocketConfig(brain_type="mock")
        orch = WorldOrchestrator(brain_cfg=orch_brain_cfg)
        print(f"    [orch] WorldOrchestrator active "
              f"(context budget={orch.max_context_tokens} tokens)")
    if brain_mode == "mock_fallback":
        print(f"    [fallback] -> MockBrain. Reason: {fallback_reason}")

    # ── world + agents ──
    world = World(seed=7, era=1, output_dir=os.path.join(OUT_ROOT, "world"))

    budget = (PromptBudgetConfig(max_context_budget=config["max_context_budget"])
              if config["max_context_budget"] else PromptBudgetConfig())
    pool = []
    for i in range(3):
        brain_cfg = None
        if brain_mode == "remote_api":
            brain_cfg = BrainSocketConfig(
                brain_type="remote_api",
                endpoint_url=config["endpoint"],
                api_key_encrypted=_obscure(config["api_key"]),
                model_identifier=config["model"],
                generation_params={"temperature": 0.7, "max_tokens": 256},
                remote_request_timeout_seconds=config["timeout"],
            )
        life = create_agent(
            agent_id=f"smoke_{i:03d}", world=world, brain_cfg=brain_cfg,
            seed_hex=AGENT_SEEDS[i % len(AGENT_SEEDS)],
            start_age_ticks=4 * TICKS_PER_DAY + 1,   # juvenile minimum
            memory_config=MemoryConfig(),            # Step-3 defaults
            prompt_budget=budget,                    # Step-1 guard (CLI-tunable)
        )
        life.memory.load()
        pool.append(life)
        print(f"    [{life.agent_id}] seed={life.traits.seed[:12]}... "
              f"anomalies={[a.name for a in life.traits.congenital_anomalies] or 'none'} "
              f"longevity={life.traits.longevity_baseline:.2f}")

    # ── run: config["ticks"] ticks, rate-limited in remote mode ──
    def on_tick(w):
        for ag in pool:
            ag.tick(w)
        if orch is not None:
            orch.orchestrate(w)
        if brain_mode == "remote_api" and config["tick_delay_ms"] > 0:
            time.sleep(config["tick_delay_ms"] / 1000.0)

    world.run(config["ticks"], sample_every=120, on_tick=on_tick)

    # ── collect report ──
    error_hist: collections.Counter = collections.Counter()
    agents_report = []
    total_valid = total_invalid = 0
    for ag in pool:
        ag.memory.save()
        stats = ag.stats.to_dict()
        # error histogram + prune count from this agent's audit trail
        audit_path = os.path.join(LOG_DIR, ag.agent_id, "tick_audit.jsonl")
        kinds: collections.Counter = collections.Counter()
        prunes = 0
        if os.path.exists(audit_path):
            for line in open(audit_path, encoding="utf-8"):
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if rec.get("event_type") == "memory_prune":
                    prunes += 1
                else:
                    kinds[rec.get("error_kind", BrainErrorKind.OK.value)] += 1
        error_hist.update(kinds)
        total_valid += stats["actions_valid"]
        total_invalid += stats["actions_invalid"]
        agents_report.append({
            "agent_id": ag.agent_id,
            "drift_events": stats["drift_events"],
            "memory_prune_events": prunes,
            "alive": ag.is_alive,
            "ticks_processed": stats["ticks_processed"],
            "actions_valid": stats["actions_valid"],
            "actions_invalid": stats["actions_invalid"],
        })

    report = {
        "brain_mode": brain_mode,
        "endpoint_url": config["endpoint"] if brain_mode == "remote_api" else "",
        "model_identifier": config["model"],
        "total_ticks": config["ticks"],
        "valid_action_rate": round(total_valid / max(1, total_valid + total_invalid), 4),
        "error_histogram": dict(error_hist),
        "agents": agents_report,
        "fallback_reason": fallback_reason,
        # aggregate truncation/retry metrics (added fields — schema additive)
        "total_agent_truncations": sum(ag.stats.brain_truncated_count for ag in pool),
        "total_agent_retries": sum(ag.stats.brain_retry_count for ag in pool),
    }
    if orch is not None:
        report["orchestrator_truncated_count"] = orch.truncated_count
        report["orchestrator_retry_count"] = orch.retry_count
    with open(os.path.join(OUT_ROOT, "smoke_report.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2, default=str)

    print_summary(report)
    return report


# ------------------------------------------------------------------ summary table
def print_summary(report: dict):
    """Human-readable summary table to stdout."""
    mode = report["brain_mode"]
    print("\n" + "=" * 68)
    print("  OpenGenesis remote-API smoke test — summary")
    print("=" * 68)
    print(f"  brain_mode      : {mode}" + (f"  (fallback: {report['fallback_reason']})"
                                           if report["fallback_reason"] else ""))
    print(f"  endpoint        : {report['endpoint_url'] or '(none — mock)'}")
    print(f"  model           : {report['model_identifier']}")
    sim_days = report["total_ticks"] / TICKS_PER_DAY
    day_label = f"{sim_days:g} sim-day" + ("s" if sim_days != 1 else "")
    print(f"  total_ticks     : {report['total_ticks']} ({day_label}, 3 agents)")
    print(f"  valid_action_rate : {report['valid_action_rate']:.1%}")
    print("-" * 68)
    print(f"  {'agent':<10} {'ticks':>6} {'valid':>6} {'invalid':>8} {'drift':>6} {'prunes':>7} {'alive':>6}")
    print("-" * 68)
    for a in report["agents"]:
        print(f"  {a['agent_id']:<10} {a['ticks_processed']:>6} {a['actions_valid']:>6} "
              f"{a['actions_invalid']:>8} {a['drift_events']:>6} {a['memory_prune_events']:>7} "
              f"{str(a['alive']):>6}")
    print("-" * 68)
    # aggregate summary block (appended AFTER the agent table — layout unchanged)
    print(f"  total_agent_truncations : {report.get('total_agent_truncations', 0)}")
    print(f"  total_agent_retries     : {report.get('total_agent_retries', 0)}")
    if "orchestrator_truncated_count" in report:
        print(f"  orchestrator_truncated  : {report['orchestrator_truncated_count']}  "
              f"orchestrator_retries: {report['orchestrator_retry_count']}")
    print("-" * 68)
    hist = report["error_histogram"]
    print(f"  error histogram : {dict(hist) if hist else '(all ok)'}")
    print(f"  report          : {os.path.abspath(os.path.join(OUT_ROOT, 'smoke_report.json'))}")
    print("=" * 68)


# ------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser(description="OpenGenesis remote-API brain smoke test "
                                             "(standalone harness)")
    ap.add_argument("--endpoint", default="",
                    help="chat-completions endpoint (default: $OPENGENESIS_API_ENDPOINT)")
    ap.add_argument("--model", default="",
                    help=f"model identifier (default: {DEFAULT_MODEL})")
    ap.add_argument("--timeout", type=float, default=None,
                    help=f"request timeout seconds (default: {DEFAULT_TIMEOUT_S})")
    ap.add_argument("--max-context-budget", type=int, default=None,
                    help="prompt token budget cap (default: PromptBudgetConfig default)")
    ap.add_argument("--tick-delay-ms", type=int, default=None,
                    help=f"rate-limit sleep between agent tick batches (default: {DEFAULT_TICK_DELAY_MS})")
    ap.add_argument("--ticks", type=_positive_int, default=DEFAULT_TICKS,
                    help=f"simulation ticks to run (default: {DEFAULT_TICKS} = 1 sim-day; must be >= 1)")
    ap.add_argument("--dump-llm-transcripts", action="store_true",
                    help="opt-in: dump full LLM conversation transcripts "
                         "(chat history + raw completions) into audit records "
                         "(heavy output volume)")
    ap.add_argument("--max-brain-retries", type=int, default=None,
                    help=f"bounded per-tick LLM retries for truncated responses "
                         f"(default: {wrapper_config.max_brain_retries})")
    ap.add_argument("--agent-max-chat-turns", type=int, default=None,
                    help="hard chat-history turn cap: max (user, assistant) pairs "
                         "kept per agent session (default: ChatSessionConfig.max_turns=20)")
    ap.add_argument("--agent-max-chat-tokens", type=int, default=None,
                    help="soft token cap for agent chat history; oldest pairs are "
                         "pruned when the session exceeds it (default: "
                         f"{wrapper_config.agent_max_chat_tokens}; 0 disables)")
    ap.add_argument("--orc-max-context-tokens", type=int, default=None,
                    help="orchestrator user-prompt token budget; oldest historical "
                         "events are pruned when exceeded (default: "
                         f"{wrapper_config.orc_max_context_tokens})")
    ap.add_argument("--use-llm-orchestrator", action="store_true",
                    help="run the WorldOrchestrator every tick (adds one LLM call "
                         "per tick — watch billing)")
    args = ap.parse_args()

    config = resolve_config(args)
    if args.dump_llm_transcripts:
        config["dump_llm_transcripts"] = True
        wrapper_config.dump_llm_transcripts = True
    if args.max_brain_retries is not None:
        config["max_brain_retries"] = args.max_brain_retries
        wrapper_config.max_brain_retries = args.max_brain_retries
    if args.agent_max_chat_turns is not None:
        config["agent_max_chat_turns"] = args.agent_max_chat_turns
        wrapper_config.agent_max_chat_turns = args.agent_max_chat_turns
    if args.agent_max_chat_tokens is not None:
        config["agent_max_chat_tokens"] = args.agent_max_chat_tokens
        wrapper_config.agent_max_chat_tokens = args.agent_max_chat_tokens
    if args.orc_max_context_tokens is not None:
        config["orc_max_context_tokens"] = args.orc_max_context_tokens
        wrapper_config.orc_max_context_tokens = args.orc_max_context_tokens
    config["use_llm_orchestrator"] = args.use_llm_orchestrator
    wrapper_config.use_llm_orchestrator = args.use_llm_orchestrator
    run_smoke(config)


if __name__ == "__main__":
    main()
