"""Unit tests for the prototype auth + credit subsystem.

Run from the repo root:  python tests/test_auth.py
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


def fresh_store():
    from api.auth.user_store import UserStore
    return UserStore(os.path.join(tempfile.mkdtemp(prefix="og_auth_"),
                                  "test.db"))


# ── A1: accounts ──
print("A1. register / login / session")
s = fresh_store()
ok, msg = s.register("researcher_one", "secret1")
check("register ok", ok and "registered" in msg)
ok2, msg2 = s.register("researcher_one", "secret1")
check("duplicate username rejected", not ok2 and "taken" in msg2)
ok3, _ = s.register("ab", "secret1")
check("short username rejected", not ok3)
ok4, _ = s.register("validuser", "123")
check("short password rejected", not ok4)
ok5, msg5, token = s.login("researcher_one", "secret1")
check("login issues session token", ok5 and len(token) >= 20)
ok6, _, _ = s.login("researcher_one", "wrongpass")
check("wrong password rejected", not ok6)
me = s.validate_session(token)
check("session validates to the user",
      me is not None and me["username"] == "researcher_one")
check("free tier defaults (credits + concurrent agents)",
      me["tier"] == "free" and me["research_plan"] == "research_free"
      and me["character_credits"] == 6 and me["concurrent_agents"] == 1)
check("payment fields are STUBS", me["payment_status"] == "none"
      and me["payment_provider"] == "" and me["payment_external_ref"] == "")
check("invalid session rejected", s.validate_session("bogus") is None)
s.logout(token)
check("logout invalidates the session", s.validate_session(token) is None)

# ── A2: character-building credits ──
print("A2. character-building credits (spawn-time tuning only)")
_, _, token = s.login("researcher_one", "secret1")
uid = s.validate_session(token)["id"]
check("spend deducts + ledger entry",
      s.spend_character_credits(uid, 2, "tuning agent av_1")
      and s.get_user(uid)["character_credits"] == 4
      and s.ledger(uid, "character")[0]["reason"].startswith("tuning"))
check("overspend rejected (no negative balance)",
      not s.spend_character_credits(uid, 99, "over"))
check("grant adds credits",
      s.grant_character_credits(uid, 10, "stub purchase") is None
      and s.get_user(uid)["character_credits"] == 14)

# ── A3: research plans ──
print("A3. research plan gating")
ok, msg = s.monitor_chunks(uid, "seed7", ["0_0", "1_1"])
check("research-free cannot live-monitor",
      not ok and "does not allow" in msg)
import sqlite3
with sqlite3.connect(s.db_path) as conn:
    conn.execute("UPDATE users SET research_plan='research_standard'"
                 " WHERE id=?", (uid,))
ok, msg = s.monitor_chunks(uid, "seed7", ["0_0", "1_1"])
check("research-standard can monitor",
      ok and "2 chunk(s)" in msg)
ok9, msg9 = s.monitor_chunks(uid, "seed7", [f"9_{i}" for i in range(20)])
check("concurrent chunk cap enforced",
      not ok9 and "at most 8" in msg9)
check("active monitors registered",
      len(s.active_monitors("seed7")) == 2)
s.clear_monitors(uid, "seed7")
check("monitors cleared", s.active_monitors("seed7") == [])

# ── A4: observation credits per simulated minute ──
print("A4. observation credit consumption + exhaustion pause")
with sqlite3.connect(s.db_path) as conn:
    conn.execute("UPDATE users SET observation_credits=10 WHERE id=?", (uid,))
s.monitor_chunks(uid, "seed7", ["0_0", "1_1"])   # 2 chunks x 2/min = 4/tick
paused = s.deduct_observation_tick("seed7")
check("no pause while funded", paused == [])
check("2 chunks x cost 2 deducted per tick",
      s.get_user(uid)["observation_credits"] == 6)
for _ in range(2):   # 6 → 2 → exhausted
    s.deduct_observation_tick("seed7")
check("exhaustion pauses monitors",
      s.get_user(uid)["observation_credits"] == 2
      and s.active_monitors("seed7") == []
      and s.ledger(uid, "observation")[0]["reason"]
      .startswith("live monitoring paused"))
check("no deduction without monitors",
      s.deduct_observation_tick("other_world") == [])

# ── A5: user-agent record + tier caps ──
print("A5. user-agent records + tier stubs")
s.record_user_agent(uid, "avatar_xyz", "seed7", "feedf00d")
with sqlite3.connect(s.db_path) as conn:
    row = conn.execute("SELECT agent_id, trait_seed FROM user_agents"
                       " WHERE user_id=?", (uid,)).fetchone()
check("user agent recorded with trait seed",
      row is not None and row[0] == "avatar_xyz" and row[1] == "feedf00d")

print(f"\n=== {len(PASS)} passed, {len(FAIL)} failed ===")
if FAIL:
    print("FAILED:", FAIL)
    sys.exit(1)
