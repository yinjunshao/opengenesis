"""Unit tests for lifecycle chat-history pruning (turn-count AND token-aware).

Run from the repo root:  python tests/test_lifecycle.py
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


def _make_world_and_agent(agent_id, max_turns=20):
    from world import World
    from wrapper.lifecycle import create_agent
    from wrapper.schemas import BrainSocketConfig, ChatSessionConfig

    out = tempfile.mkdtemp(prefix="og_lc_")
    world = World(seed=42, output_dir=out)
    life = create_agent(
        agent_id=agent_id, world=world,
        brain_cfg=BrainSocketConfig(brain_type="mock"),
        start_age_ticks=40 * 1440 + 1,
        session_config=ChatSessionConfig(max_turns=max_turns, max_history_tokens=1000000),
    )
    return world, life


def _tick(world, life, n):
    world.run(n, sample_every=max(1, n), on_tick=lambda w: life.tick(w))


# ------------------------------------------------------------------ L1
def test_token_based_chat_pruning():
    print("\nL1 token-aware chat pruning (soft cap, oldest pairs dropped, "
          "system preserved, counter increments)")
    from wrapper.config import config

    saved_tokens = config.agent_max_chat_tokens
    saved_turns = config.agent_max_chat_turns
    world = None
    try:
        world, life = _make_world_and_agent("lc_token", max_turns=50)
        # tiny token cap → token pressure dominates
        config.agent_max_chat_tokens = 300
        config.agent_max_chat_turns = 0  # use per-agent max_turns (huge)

        _tick(world, life, 30)  # many turns, tiny token budget

        check("chat_history_pruned_total incremented",
              life.stats.chat_history_pruned_total > 0,
              str(life.stats.chat_history_pruned_total))
        check("history_truncations also counted",
              life.stats.history_truncations >= life.stats.chat_history_pruned_total)
        roles = [m["role"] for m in life.chat_history]
        check("system message preserved", roles[0] == "system")
        check("no split pairs (alternating after system)",
              all(r in ("user", "assistant") for r in roles[1:]) and
              len([r for r in roles if r == "user"]) == len([r for r in roles if r == "assistant"]),
              str(roles))
        # 300-token budget with ~1400-token system prompt → token loop drops
        # down to the minimum 1 pair (system + user + assistant)
        check("bounded to minimum session", len(roles) <= 5, str(len(roles)))
        # the surviving user delta must be the NEWEST turn (oldest dropped)
        newest_user = [m for m in life.chat_history if m["role"] == "user"][-1]
        check("newest turn retained", "Tick" in newest_user["content"]
              or "energy:" in newest_user["content"])
    finally:
        config.agent_max_chat_tokens = saved_tokens
        config.agent_max_chat_turns = saved_turns
        world._close_logs()


# ------------------------------------------------------------------ L2
def test_turn_cap_pruning_with_global_override():
    print("\nL2 hard turn cap via config.agent_max_chat_turns (system preserved)")
    from wrapper.config import config

    saved_turns = config.agent_max_chat_turns
    saved_tokens = config.agent_max_chat_tokens
    world = None
    try:
        world, life = _make_world_and_agent("lc_turns", max_turns=100)
        config.agent_max_chat_turns = 2      # global override beats per-agent 100
        config.agent_max_chat_tokens = 0     # disable token cap

        _tick(world, life, 10)

        roles = [m["role"] for m in life.chat_history]
        # system + 2 pairs max (turn cap) — token cap disabled
        check("2 pairs retained under global turn cap",
              roles.count("user") == 2 and roles.count("assistant") == 2, str(roles))
        check("system preserved", roles[0] == "system")
        check("pruned counter fired", life.stats.chat_history_pruned_total >= 1,
              str(life.stats.chat_history_pruned_total))
    finally:
        config.agent_max_chat_turns = saved_turns
        config.agent_max_chat_tokens = saved_tokens
        world._close_logs()


# ------------------------------------------------------------------ L3
def test_token_cap_disabled_no_prune():
    print("\nL3 token cap disabled (0) → no token-pressure pruning")
    from wrapper.config import config

    saved_tokens = config.agent_max_chat_tokens
    saved_turns = config.agent_max_chat_turns
    world = None
    try:
        world, life = _make_world_and_agent("lc_none", max_turns=8)
        config.agent_max_chat_tokens = 0     # disabled
        config.agent_max_chat_turns = 0      # per-agent max_turns=8

        _tick(world, life, 5)

        roles = [m["role"] for m in life.chat_history]
        check("all 5 pairs retained (no pruning under limits)",
              roles.count("user") == 5 and roles.count("assistant") == 5, str(roles))
        check("pruned counter stays 0", life.stats.chat_history_pruned_total == 0,
              str(life.stats.chat_history_pruned_total))
    finally:
        config.agent_max_chat_tokens = saved_tokens
        config.agent_max_chat_turns = saved_turns
        world._close_logs()


# ------------------------------------------------------------------ L4
def test_max_brain_retries_from_config():
    print("\nL4 max_brain_retries driven by WrapperConfig")
    from wrapper.config import config

    saved = config.max_brain_retries
    world = None
    try:
        config.max_brain_retries = 1
        world, life = _make_world_and_agent("lc_retry")
        check("agent honors config max_brain_retries",
              life.max_brain_retries == 1, str(life.max_brain_retries))

        # truncated brain → 1 initial + 1 retry = 2 calls, then idle fallback
        class TruncBrain:
            def think_messages(self, messages):
                return "", {"error_kind": "response_truncated", "finish_reason": None,
                            "prompt_tokens": 10, "completion_tokens": 5}
            def think(self, prompt):
                return self.think_messages([{"role": "user", "content": prompt}])

        life.brain = TruncBrain()
        _tick(world, life, 1)
        check("bounded: 1 + 1 retry = 2 calls", life.stats.llm_calls == 2,
              str(life.stats.llm_calls))
        check("retry count == 1", life.stats.brain_retry_count == 1,
              str(life.stats.brain_retry_count))
        check("no invalid-action penalty (idle fallback)",
              life.stats.actions_invalid == 0)
        check("tick advanced", life.stats.ticks_processed == 1)
    finally:
        config.max_brain_retries = saved
        world._close_logs()


def main():
    test_token_based_chat_pruning()
    test_turn_cap_pruning_with_global_override()
    test_token_cap_disabled_no_prune()
    test_max_brain_retries_from_config()
    print(f"\n=== {len(PASS)} passed, {len(FAIL)} failed ===")
    if FAIL:
        print("FAILED:", FAIL)
        sys.exit(1)
    print("ALL GREEN")


if __name__ == "__main__":
    main()
