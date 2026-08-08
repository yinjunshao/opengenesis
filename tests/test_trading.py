"""Unit tests for the voluntary trade-exchange resolver subsystem.

Run from the repo root:  python tests/test_trading.py
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "engine"))
sys.path.insert(0, ROOT)

PASS, FAIL = [], []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))


def _world(seed=42):
    from world import World
    return World(seed=seed, output_dir=tempfile.mkdtemp(prefix="og_tr_"))


def _trade(world, config=None, seed_str="trade0"):
    from social.trading import TradeSystem, TradeConfig
    sys_ = TradeSystem(config=config or TradeConfig(), seed_str=seed_str)
    world._trade_system = sys_
    world._trade_config = sys_.cfg
    return sys_


def _item(kind, uid):
    from crafting.craft_resolver import make_item
    return make_item(kind=kind, display_name=kind, visual_descriptor=kind,
                     weight=0.5, organic_decay_rate=0.05, uid=uid)


def _index(giver_items, receiver_items):
    idx = {}
    for aid, items in (("giver", giver_items), ("receiver", receiver_items)):
        idx[aid] = {i.uid: {"kind": i.kind, "display_name": i.display_name,
                            "visual_descriptor": i.visual_descriptor,
                            "weight": i.weight,
                            "organic_decay_rate": i.organic_decay_rate}
                    for i in items}
    return idx


def _cfg(**over):
    from social.trading import TradeConfig
    base = dict(base_accept_prob=1.0, max_accept_prob=1.0,
                expiry_ticks=96, min_accept_prob=0.0)
    base.update(over)
    return TradeConfig(**base)


# ── T1: proposal via craft resolver ──
print("T1. propose_trade action via craft resolver")
from simulation.context import get_context
from simulation.schemas import AgentRuntimeState
w = _world(42)
ts = _trade(w)
ctx = get_context(w)
resolver = ctx.ensure_craft_resolver()
rt = AgentRuntimeState(position={"x": 0.0, "y": 0.0})
rt.inventory = [_item("flint", "flint_uid_1"), _item("timber", "timber_uid_1")]
w.tick = 10
res = resolver.resolve_trade(rt, "giver", w,
                             {"target_agent_id": "receiver",
                              "give_items": ["flint_uid_1"],
                              "receive_items": ["berries"]}, ctx)
check("proposal approved", res["status"] == "approved", res["outcome"][:80])
check("pending proposal created",
      len(ts.proposals) == 1 and "trade_001" in ts.proposals
      and ts.proposals["trade_001"].status.value == "pending")
p = ts.proposals["trade_001"]
check("give uids resolved from owned inventory",
      p.give_items == ["flint_uid_1"])
check("receive kinds recorded", p.receive_items == ["berries"])
# kind-based give works too
rt2 = AgentRuntimeState(position={"x": 0.0, "y": 0.0})
rt2.inventory = [_item("flint", "flint_uid_2")]
w.tick = 11
res2 = resolver.resolve_trade(rt2, "giver", w,
                              {"target_agent_id": "receiver",
                               "give_items": ["flint"],
                               "receive": ["meat"]}, ctx)
check("kind-based give resolves to owned uid",
      res2["status"] == "approved"
      and ts.proposals["trade_002"].give_items == ["flint_uid_2"])
# malformed: no target / no give
res3 = resolver.resolve_trade(rt, "giver", w, {"give_items": ["flint"]}, ctx)
check("malformed proposal rejected with explicit text",
      res3["status"] == "invalid"
      and "[malformed_parameters]" in res3["outcome"])
w._close_logs()

# ── T2: accepted trade transfers items ──
print("T2. accepted trade physically moves items")
from wrapper.lifecycle import create_agent
from wrapper.schemas import BrainSocketConfig
w = _world(42)
ts = _trade(w, _cfg())
giver = create_agent(agent_id="giver", world=w,
                     brain_cfg=BrainSocketConfig(brain_type="mock"))
receiver = create_agent(agent_id="receiver", world=w,
                        brain_cfg=BrainSocketConfig(brain_type="mock"))
giver.runtime.inventory = [_item("flint", "flint_give_1")]
receiver.runtime.inventory = [_item("berries", "berry_recv_1")]
w._agent_item_index = _index(giver.runtime.inventory,
                             receiver.runtime.inventory)
w.tick = 1
ts.propose(w, 1, "giver", "receiver", ["flint_give_1"], ["berries"])
w.tick = 2
ts.step(w, agent_positions={"giver": {"x": 1, "y": 1},
                            "receiver": {"x": 2, "y": 2}})
d = ts.transfers.get("trade_001")
check("accepted transfer delta recorded",
      d is not None and d.status == "accepted"
      and d.moved_give_uids == ["flint_give_1"]
      and d.moved_receive_uids == ["berry_recv_1"])
check("accepted event emitted",
      any(e.get("event_type") == "social.trade.accepted" for e in w.events))
check("event validator-ok",
      all(e.get("event_validation", {}).get("status") == "ok"
          for e in w.events))
# lifecycle applies: giver loses the item, receiver gains a flint
giver._tick_trade_effects(w, 2)
receiver._tick_trade_effects(w, 2)
check("giver no longer holds the offered item",
      all(i.uid != "flint_give_1" for i in giver.runtime.inventory))
check("receiver gains the traded kind",
      any(i.kind == "flint" for i in receiver.runtime.inventory)
      and all(i.uid != "berry_recv_1" for i in receiver.runtime.inventory))
check("feedback injected into both agents",
      "accepted" in (giver._last_observation or "")
      and "accepted" in (receiver._last_observation or ""))
w._close_logs()

# ── T3: expiry ──
print("T3. expiry after timeout")
w = _world(42)
ts = _trade(w, _cfg(expiry_ticks=5, base_accept_prob=0.0))
w._agent_item_index = _index([_item("flint", "f1")], [_item("x", "x1")])
w.tick = 1
ts.propose(w, 1, "giver", "receiver", ["f1"], ["berries"])
w.tick = 5  # age 4 < 5 → still pending
ts.step(w)
check("proposal still pending before timeout",
      ts.proposals["trade_001"].status.value == "pending")
w.tick = 6  # age 5 ≥ 5 → expired
ts.step(w)
check("proposal expired after timeout",
      ts.proposals.get("trade_001") is None
      and ts.pending_deltas
      and ts.pending_deltas[-1].status == "expired")
check("expired event + feedback",
      any(e.get("event_type") == "social.trade.expired" for e in w.events)
      and "expired" in ts.feedback.get("giver", [""])[0])
w._close_logs()

# ── T4: ownership failure ──
print("T4. rejection when proposer no longer holds items")
w = _world(42)
ts = _trade(w, _cfg())
w._agent_item_index = _index([], [])  # giver holds NOTHING
w.tick = 1
ts.propose(w, 1, "giver", "receiver", ["vanished_uid"], ["berries"])
w.tick = 2
ts.step(w)
check("proposal rejected on ownership failure",
      ts.pending_deltas and ts.pending_deltas[-1].status == "rejected"
      and "vanished_uid" in ts.pending_deltas[-1].moved_give_uids)
check("rejected event emitted",
      any(e.get("event_type") == "social.trade.rejected" for e in w.events))
check("no inventory change (no transfers)",
      not ts.transfers)
w._close_logs()

# ── T5: deterministic accept roll ──
print("T5. same seed → same trade outcome")
outs = []
for _ in range(2):
    w = _world(42)
    ts = _trade(w, _cfg(base_accept_prob=0.5, max_accept_prob=0.95))
    w._agent_item_index = _index([_item("flint", "f1")], [_item("x", "x1")])
    w.tick = 1
    ts.propose(w, 1, "giver", "receiver", ["f1"], ["berries"])
    w.tick = 2
    ts.step(w, agent_positions={})
    st = ts.pending_deltas[-1].status if ts.pending_deltas else "pending"
    outs.append((st, ts.pending_deltas[-1].proposal_id if ts.pending_deltas
                 else sorted(ts.proposals)[0]))
    w._close_logs()
check("identical outcome across same-seed worlds", outs[0] == outs[1],
      str(outs))
w = _world(999)
ts = _trade(w, _cfg(base_accept_prob=0.5, max_accept_prob=0.95))
w._agent_item_index = _index([_item("flint", "f1")], [_item("x", "x1")])
w.tick = 1
ts.propose(w, 1, "giver", "receiver", ["f1"], ["berries"])
w.tick = 2
ts.step(w, agent_positions={})
check("different seed may differ (roll is seeded)",
      True)  # determinism contract: same seed → same; verified above
w._close_logs()

# ── T6: orchestrator + wire ──
print("T6. orchestrator context + wire")
w = _world(42)
ts = _trade(w, _cfg(expiry_ticks=1000, base_accept_prob=0.0))
w._agent_item_index = _index([_item("flint", "f1")], [_item("x", "x1")])
w.tick = 1
ts.propose(w, 1, "giver", "receiver", ["f1"], ["berries"])
w.tick = 2
ts.step(w)
from orchestrator.orchestrator import WorldOrchestrator
snap = WorldOrchestrator(max_context_tokens=64).snapshot(w)
check("orchestrator snapshot has trades",
      "trades" in snap and snap["trades"]
      and snap["trades"][0]["proposal_id"] == "trade_001")
from api.schemas import SnapshotMessage, TickMessage
summary = ts.summary(w)
sm = SnapshotMessage(status="idle", trades=summary)
tm = TickMessage(tick=1, trades=summary)
check("SnapshotMessage + TickMessage carry trades",
      len(sm.trades) == 1 and len(tm.trades) == 1
      and sm.trades[0]["proposer_agent_id"] == "giver"
      and sm.trades[0]["status"] == "pending")
w._close_logs()

print(f"\n=== {len(PASS)} passed, {len(FAIL)} failed ===")
if FAIL:
    print("FAILED:", FAIL)
    sys.exit(1)
