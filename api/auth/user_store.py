"""SQLite-backed user store for the prototype auth subsystem.

- user accounts (username + salted password hash), session tokens, tier
  metadata, character-building credits, observation credits
- credit ledger (character + observation) with reasons
- researcher chunk monitors + observation-credit consumption bookkeeping
- payment fields exist as STUBS (schema only; no real gateway)

NOT a production auth system: password hashing is a prototype salted SHA-256
and session tokens are unexpiring random hex — replaced with real auth
before any public deployment.
"""
from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3
import threading
import time
from typing import Dict, List, Optional

from api.auth.plans import (
    CHARACTER_TUNE_COST,
    PER_CHUNK_PER_MINUTE_COST,
    RESEARCH_PLANS,
    USER_TIERS,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    salt TEXT NOT NULL,
    tier TEXT NOT NULL DEFAULT 'free',
    research_plan TEXT NOT NULL DEFAULT 'research_free',
    character_credits REAL NOT NULL DEFAULT 0,
    observation_credits REAL NOT NULL DEFAULT 0,
    -- payment fields: STUBS only (schema present; billing deferred)
    payment_status TEXT NOT NULL DEFAULT 'none',      -- none|stub_pending
    payment_provider TEXT NOT NULL DEFAULT '',
    payment_external_ref TEXT NOT NULL DEFAULT '',
    concurrent_agents INTEGER NOT NULL DEFAULT 1,
    private_world_seed INTEGER,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS credit_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    kind TEXT NOT NULL,               -- character|observation
    delta REAL NOT NULL,
    reason TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS chunk_monitors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    researcher_id INTEGER NOT NULL,
    world_id TEXT NOT NULL,
    chunk_key TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    UNIQUE(researcher_id, world_id, chunk_key)
);
CREATE TABLE IF NOT EXISTS user_agents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    agent_id TEXT NOT NULL,
    world_id TEXT NOT NULL,
    trait_seed TEXT NOT NULL,
    created_at REAL NOT NULL
);
"""


def _hash_password(password: str, salt: str) -> str:
    return hashlib.sha256(f"{salt}|{password}".encode()).hexdigest()


class UserStore:
    """Thread-safe SQLite store. One instance per process (get_store())."""

    def __init__(self, db_path: Optional[str] = None):
        if db_path is None:
            db_path = os.path.join(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                "opengenesis_users.db")
        self.db_path = db_path
        self._lock = threading.RLock()
        os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
        with self._lock:
            conn = self._connect()
            try:
                conn.executescript(SCHEMA)
            finally:
                conn.close()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    # ------------------------------------------------------------- accounts
    def register(self, username: str, password: str) -> tuple[bool, str]:
        username = (username or "").strip()
        if not username or len(username) < 3:
            return False, "username must be at least 3 characters"
        if not password or len(password) < 6:
            return False, "password must be at least 6 characters"
        salt = secrets.token_hex(8)
        try:
            with self._lock:
                conn = self._connect()
                try:
                    conn.execute(
                        "INSERT INTO users (username, password_hash, salt,"
                        " character_credits, observation_credits,"
                        " concurrent_agents, created_at)"
                        " VALUES (?,?,?,?,?,?,?)",
                        (username, _hash_password(password, salt), salt,
                         USER_TIERS["free"]["character_credits_pool"],
                         RESEARCH_PLANS["research_free"]["observation_refill"],
                         USER_TIERS["free"]["concurrent_agents"],
                         time.time()))
                    conn.commit()
                finally:
                    conn.close()
        except sqlite3.IntegrityError:
            return False, "username already taken"
        return True, "registered"

    def login(self, username: str, password: str) -> tuple[bool, str, str]:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT * FROM users WHERE username=?",
                    (username,)).fetchone()
                if row is None:
                    return False, "invalid credentials", ""
                if _hash_password(password, row["salt"]) != row["password_hash"]:
                    return False, "invalid credentials", ""
                token = secrets.token_hex(24)
                conn.execute("INSERT INTO sessions (token, user_id, created_at)"
                             " VALUES (?,?,?)", (token, row["id"], time.time()))
                conn.commit()
                return True, "logged in", token
            finally:
                conn.close()

    def validate_session(self, token: str) -> Optional[dict]:
        if not token:
            return None
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT u.* FROM sessions s JOIN users u"
                    " ON u.id = s.user_id WHERE s.token=?",
                    (token,)).fetchone()
                return dict(row) if row is not None else None
            finally:
                conn.close()

    def logout(self, token: str) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("DELETE FROM sessions WHERE token=?", (token,))
                conn.commit()
            finally:
                conn.close()

    def get_user(self, user_id: int) -> Optional[dict]:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT * FROM users WHERE id=?",
                                   (user_id,)).fetchone()
                return dict(row) if row is not None else None
            finally:
                conn.close()

    # ------------------------------------------------------------- ledgers
    def _ledger(self, conn, user_id: int, kind: str, delta: float,
                reason: str) -> None:
        conn.execute(
            "INSERT INTO credit_ledger (user_id, kind, delta, reason,"
            " created_at) VALUES (?,?,?,?,?)",
            (user_id, kind, delta, reason, time.time()))

    def spend_character_credits(self, user_id: int, amount: float,
                                reason: str) -> bool:
        """Deduct character-building credits; False when balance is short."""
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT character_credits FROM users WHERE id=?",
                    (user_id,)).fetchone()
                if row is None or row["character_credits"] < amount:
                    return False
                conn.execute(
                    "UPDATE users SET character_credits ="
                    " character_credits - ? WHERE id=?",
                    (amount, user_id))
                self._ledger(conn, user_id, "character", -amount, reason)
                conn.commit()
                return True
            finally:
                conn.close()

    def grant_character_credits(self, user_id: int, amount: float,
                                reason: str) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    "UPDATE users SET character_credits ="
                    " character_credits + ? WHERE id=?",
                    (amount, user_id))
                self._ledger(conn, user_id, "character", amount, reason)
                conn.commit()
            finally:
                conn.close()

    def ledger(self, user_id: int, kind: Optional[str] = None,
               limit: int = 50) -> List[dict]:
        with self._lock:
            conn = self._connect()
            try:
                if kind:
                    rows = conn.execute(
                        "SELECT * FROM credit_ledger WHERE user_id=? AND"
                        " kind=? ORDER BY id DESC LIMIT ?",
                        (user_id, kind, limit)).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM credit_ledger WHERE user_id=?"
                        " ORDER BY id DESC LIMIT ?",
                        (user_id, limit)).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    # ------------------------------------------------- observation credits
    def monitor_chunks(self, researcher_id: int, world_id: str,
                       chunk_keys: List[str]) -> tuple[bool, str]:
        """Select chunks for live monitoring (bounded by the research plan)."""
        user = self.get_user(researcher_id)
        if user is None:
            return False, "unknown researcher"
        plan = RESEARCH_PLANS.get(user["research_plan"], RESEARCH_PLANS["research_free"])
        if not plan["can_live_monitor"]:
            return False, "plan does not allow live monitoring"
        if len(chunk_keys) > plan["max_concurrent_chunks"]:
            return False, (f"plan allows at most {plan['max_concurrent_chunks']}"
                           f" concurrent chunks")
        with self._lock:
            conn = self._connect()
            try:
                for ck in chunk_keys:
                    conn.execute(
                        "INSERT OR REPLACE INTO chunk_monitors"
                        " (researcher_id, world_id, chunk_key, active,"
                        " created_at) VALUES (?,?,?,1,?)",
                        (researcher_id, world_id, ck, time.time()))
                conn.commit()
                return True, f"monitoring {len(chunk_keys)} chunk(s)"
            finally:
                conn.close()

    def clear_monitors(self, researcher_id: int, world_id: str) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    "DELETE FROM chunk_monitors WHERE researcher_id=?"
                    " AND world_id=? AND active=1",
                    (researcher_id, world_id))
                conn.commit()
            finally:
                conn.close()

    def active_monitors(self, world_id: Optional[str] = None) -> List[dict]:
        with self._lock:
            conn = self._connect()
            try:
                if world_id:
                    rows = conn.execute(
                        "SELECT * FROM chunk_monitors WHERE active=1"
                        " AND world_id=?", (world_id,)).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM chunk_monitors WHERE active=1"
                        ).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def deduct_observation_tick(self, world_id: str) -> List[int]:
        """Deduct observation credits for active monitors on `world_id`.

        Called once per simulation tick: each monitored chunk costs
        PER_CHUNK_PER_MINUTE_COST per simulated minute (1 tick = 1 sim
        minute in the default calendar). Researchers whose balance hits
        zero have their live monitors paused (active=0).

        Returns the researcher ids that were paused this tick.
        """
        paused: List[int] = []
        monitors = self.active_monitors(world_id)
        if not monitors:
            return paused
        per_researcher: Dict[int, int] = {}
        for m in monitors:
            per_researcher[m["researcher_id"]] = \
                per_researcher.get(m["researcher_id"], 0) + 1
        with self._lock:
            conn = self._connect()
            try:
                for rid, n_chunks in per_researcher.items():
                    cost = n_chunks * PER_CHUNK_PER_MINUTE_COST
                    row = conn.execute(
                        "SELECT observation_credits FROM users WHERE id=?",
                        (rid,)).fetchone()
                    if row is None:
                        continue
                    if row["observation_credits"] < cost:
                        # credit exhaustion → pause live streaming
                        conn.execute(
                            "UPDATE chunk_monitors SET active=0"
                            " WHERE researcher_id=? AND world_id=? AND active=1",
                            (rid, world_id))
                        self._ledger(conn, rid, "observation", 0.0,
                                     "live monitoring paused (credit exhausted)")
                        paused.append(rid)
                    else:
                        conn.execute(
                            "UPDATE users SET observation_credits ="
                            " observation_credits - ? WHERE id=?",
                            (cost, rid))
                        self._ledger(conn, rid, "observation", -cost,
                                     f"live monitor {n_chunks} chunk(s) x"
                                     f" {PER_CHUNK_PER_MINUTE_COST}/min")
                conn.commit()
                return paused
            finally:
                conn.close()

    # ---------------------------------------------------------- user agents
    def record_user_agent(self, user_id: int, agent_id: str, world_id: str,
                          trait_seed: str) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    "INSERT INTO user_agents (user_id, agent_id, world_id,"
                    " trait_seed, created_at) VALUES (?,?,?,?,?)",
                    (user_id, agent_id, world_id, trait_seed, time.time()))
                conn.commit()
            finally:
                conn.close()

    # ------------------------------------------------------------- admin
    def list_users(self) -> List[dict]:
        """All registered users with tier, credits and spawned agent ids
        (admin world/user manager)."""
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT u.id, u.username, u.tier, u.character_credits,"
                    " u.observation_credits, u.concurrent_agents, u.created_at,"
                    " (SELECT COUNT(*) FROM sessions s WHERE s.user_id = u.id)"
                    " AS active_sessions"
                    " FROM users u ORDER BY u.id").fetchall()
                agents = conn.execute(
                    "SELECT user_id, agent_id FROM user_agents"
                    " ORDER BY created_at").fetchall()
                by_user: dict = {}
                for a in agents:
                    by_user.setdefault(a["user_id"], []).append(a["agent_id"])
                return [{
                    "user_id": r["id"],
                    "username": r["username"],
                    "tier": r["tier"],
                    "character_credits": r["character_credits"],
                    "observation_credits": r["observation_credits"],
                    "concurrent_agents": r["concurrent_agents"],
                    "active_sessions": r["active_sessions"],
                    "created_at": r["created_at"],
                    "agent_ids": by_user.get(r["id"], []),
                } for r in rows]
            finally:
                conn.close()

    def delete_user(self, user_id: int) -> bool:
        """Delete a user account + sessions + ledger rows + agent records."""
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute("DELETE FROM users WHERE id = ?",
                                   (user_id,))
                conn.execute("DELETE FROM sessions WHERE user_id = ?",
                             (user_id,))
                conn.execute("DELETE FROM credit_ledger WHERE user_id = ?",
                             (user_id,))
                conn.execute("DELETE FROM user_agents WHERE user_id = ?",
                             (user_id,))
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()

    def agents_of_user(self, user_id: int) -> List[str]:
        """Agent ids registered to a user (to kill on account deletion)."""
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT agent_id FROM user_agents WHERE user_id = ?",
                    (user_id,)).fetchall()
                return [r["agent_id"] for r in rows]
            finally:
                conn.close()


_STORE: Optional[UserStore] = None
_STORE_LOCK = threading.Lock()


def get_store(db_path: Optional[str] = None) -> UserStore:
    """Process-wide singleton store (tests may pass a temp db_path)."""
    global _STORE
    if _STORE is None:
        with _STORE_LOCK:
            if _STORE is None:
                _STORE = UserStore(db_path)
    return _STORE
