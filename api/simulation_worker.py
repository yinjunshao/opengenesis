"""Background async simulation worker.

Re-uses the OpenGenesis smoke-simulation entrypoint logic (wrapper.demo_remote_api:
same config keys, same brain resolution + pre-flight probe, same 3-seeded-juvenile
pool) WITHOUT modifying any core engine/wrapper file. The worker runs the
simulation in a daemon thread (the world loop is synchronous), and every tick:

  - builds INCREMENTAL delta messages from CHANGED public state only
    (AgentPublicState / world-object diffs / new events),
  - broadcasts them to all connected WebSocket clients via the main event loop,
  - holds the final aggregate audit report for the REST download endpoint.

Exception safety: any worker-side exception stops the simulation, broadcasts an
error status, and never crashes the web server process.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import traceback
from typing import Any, Optional

# engine + wrapper on path (api/ is a sibling of engine/)
_ENGINE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "engine")
for _p in (_ENGINE, os.path.join(_ENGINE, "wrapper")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from api.schemas import (  # noqa: E402
    AgentDelta,
    ErrorMessage,
    EventMessage,
    LandmarkWire,
    NativeEntityDelta,
    ProjectileDelta,
    SimStatus,
    SnapshotMessage,
    StatusMessage,
    StructureDelta,
    TerrainChunkWire,
    TickMessage,
    ViewportBounds,
    WorldObjectDelta,
)

# legacy static circular landmarks (old-map artefacts) — suppressed on new
# world instances and filtered from every transmission to the frontend canvas
LEGACY_LANDMARK_NAMES = {"the sea", "old forest", "river bend", "tall hill",
                         "east meadow"}


class _StopSimulation(Exception):
    """Internal: raised from the tick hook to break world.run() gracefully."""


#: module-level handle to the active worker (set by api.main at startup) —
#: lets the auth/researcher routes reach the running instance
_WORKER: "SimulationWorker | None" = None


class SimulationWorker:
    """One background simulation instance with broadcast + report holding."""
    #: where the aggregate audit report JSON lives (held for /api/report)
    REPORT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "output", "smoke_report.json")

    def __init__(self):
        self._loop = None            # main asyncio loop (bound by the app)
        self._queue = None           # asyncio.Queue for broadcasts
        self._thread: Optional[threading.Thread] = None
        self._stop_flag = threading.Event()
        self._lock = threading.Lock()
        # worker state (read by REST/WS snapshot endpoints under lock)
        self.status = SimStatus.IDLE
        self.tick = 0
        self.ticks_limit = 0
        self.config: dict[str, Any] = {}
        self.report_json: Optional[str] = None
        # per-run context
        self._world = None
        self._pool: list = []
        self._ctx = None
        self._last_public: dict = {}
        self._last_objects: dict = {}
        self._last_structures: dict = {}
        self._last_projectiles: set = set()
        self._last_event_idx = 0
        self._last_audit_lines = 0
        self._last_observations_lines = 0
        self._last_terrain: set = set()
        self._last_native: dict = {}
        self._last_research: set = set()
        self._viewport: dict | None = None   # latest browser viewport (meters)
        self._error: Optional[str] = None

    # ------------------------------------------------------------------ api
    def bind_loop(self, loop, queue) -> None:
        self._loop = loop
        self._queue = queue

    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start_simulation(self, config: dict) -> tuple[bool, str]:
        with self._lock:
            if self.is_running():
                return False, "simulation already running"
            self._stop_flag = threading.Event()
            self.config = dict(config)
            self.status = SimStatus.RUNNING
            self._error = None
            self._broadcast_status("simulation starting")
            self._thread = threading.Thread(target=self._run,
                                            args=(dict(config),), daemon=True)
            self._thread.start()
            return True, "simulation started"

    def stop_simulation(self) -> None:
        self._stop_flag.set()
        if not self.is_running():
            with self._lock:
                self.status = SimStatus.IDLE
            self._broadcast_status("simulation stopped")

    # ------------------------------------------------------------- save-load
    SAVE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "output", "saves")

    def save_world(self, save_dir: str | None = None) -> tuple[bool, str, str]:
        """Serialize the current world + pool to a gzip snapshot file.

        Returns (ok, message, save_id). Safe to call while stopped/idle.
        """
        with self._lock:
            if self._world is None or not self._pool:
                return False, "no simulation state to save", ""
            try:
                from persistence.snapshot_io import (
                    serialize_world, save_snapshot_file)
                snap = serialize_world(self._world, self._pool)
                save_id = save_snapshot_file(
                    snap, save_dir or self.SAVE_DIR)
                return (True, f"world saved as {save_id} "
                              f"(tick {self._world.tick})", save_id)
            except Exception as e:  # noqa: BLE001
                return False, f"save failed: {e}", ""

    def _apply_snapshot(self, snap) -> tuple[bool, str]:
        """Reset + rebuild world/pool from a WorldSnapshot (worker lock held
        by the caller). Returns (ok, message)."""
        try:
            from world import World
            from wrapper.schemas import BrainSocketConfig
            from persistence.snapshot_io import apply_world_snapshot
            out_root = os.path.join(
                os.path.dirname(os.path.abspath(__file__)), "output")
            world = World(seed=snap.world_seed, era=1,
                          output_dir=os.path.join(out_root, "world"))
            pool: list = []
            apply_world_snapshot(snap, world, pool,
                                 brain_cfg=BrainSocketConfig(
                                     brain_type="mock"))
        except Exception as e:  # noqa: BLE001
            return False, f"snapshot apply failed: {e}"
        self._loaded = (world, pool)
        self._world = world
        self._pool = pool
        self._ctx = pool[0]._context if pool else None
        self.tick = world.tick
        self.status = SimStatus.STOPPED
        self._last_public = {}
        self._last_objects = {}
        self._last_structures = {}
        self._last_projectiles = set()
        self._last_event_idx = 0
        self._last_audit_lines = 0
        self._last_observations_lines = 0
        self._last_terrain = set()
        self._last_native = {}
        self._last_orch_result = None
        self._avatar_owners = {}
        self._connected_users = set()
        return True, "snapshot applied"

    def load_world_path(self, path: str) -> tuple[bool, str]:
        """Admin: load a snapshot from an arbitrary .json.gz path (used by
        BOOT_FROM_SNAPSHOT). Rejects while the simulation is running."""
        with self._lock:
            if self.is_running():
                return False, "cannot load while simulation is running"
            try:
                from persistence.snapshot_io import WorldSnapshot
                import gzip
                import json
                with gzip.open(path, "rt", encoding="utf-8") as fh:
                    snap = WorldSnapshot(**json.load(fh))
            except Exception as e:  # noqa: BLE001
                return False, f"cannot load snapshot '{path}': {e}"
            ok, msg = self._apply_snapshot(snap)
            if ok:
                self._broadcast_status(
                    f"world loaded from {os.path.basename(path)}"
                    f" (tick {self.tick})")
            return ok, msg

    def admin_reset(self, config: dict) -> tuple[bool, str]:
        """Admin: stop the current run and bootstrap a FRESH primordial
        world (clears any staged snapshot)."""
        self.stop_simulation()          # takes its own lock
        with self._lock:
            self._loaded = None
            self._broadcast_status("world reset requested")
        return self.start_simulation(dict(config))

    # ------------------------------------------------------------- admin API
    def _audit(self, action: str, agent_id: str = "", mode: str = "",
               prompt_text: str = "") -> None:
        """Append an immutable admin.audit entry to the world event log."""
        import hashlib
        world = self._world_ref() if hasattr(self, "_world_ref") else self._world
        if world is None:
            return
        ph = hashlib.sha256((prompt_text or "").encode()).hexdigest()[:16]
        narr = (f"admin.audit: action={action}, agent_id={agent_id},"
                f" mode={mode}, prompt_hash={ph}, admin_actor=backend-admin")
        if os.environ.get("ADMIN_AUDIT_FULL", "").strip().lower() in (
                "1", "true", "yes"):
            narr += f", prompt_text={prompt_text!r}"
        try:
            from orchestrator.event_validator import emit_code_event
            emit_code_event(world, "admin.audit", narr,
                            prerequisite_tags=["tick:>=0"], source="admin")
        except Exception:  # noqa: BLE001 — audit must never break the sim
            pass

    def world_id(self) -> str:
        world = self._world_ref() if hasattr(self, "_world_ref") else self._world
        if world is None:
            return ""
        return f"seed{int(getattr(world, 'seed', 0))}"

    def world_list(self) -> list[dict]:
        """Active world instance descriptor (single-instance worker)."""
        world = self._world_ref() if hasattr(self, "_world_ref") else self._world
        if world is None or not self.is_running():
            return []
        wc = {}
        terrain = getattr(self._ctx, "terrain", None) if self._ctx else None
        if terrain is not None:
            wc = dict(getattr(terrain, "world_config", {}) or {})
        return [{
            "world_id": self.world_id(),
            "seed": int(getattr(world, "seed", 0)),
            "tick": int(getattr(world, "tick", 0)),
            "agent_count": len(self._pool),
            "status": self.status,
            "config": wc,
            "created_at": float(getattr(world, "_created_at",
                                        getattr(world, "created_at", 0.0))
                                or 0.0),
        }]

    def reset_world(self, world_id: str,
                    snapshot_path: str | None = None) -> tuple[bool, str]:
        """Admin: reset the world; optionally boot from a snapshot file."""
        current = self.world_id()
        if current and world_id and world_id != current:
            return False, f"unknown world {world_id} (current: {current})"
        if snapshot_path:
            ok, msg = self.load_world_path(snapshot_path)
            if not ok:
                return False, msg
            self._audit("world_reset", agent_id=world_id,
                        prompt_text=snapshot_path)
            return True, f"world restored from {snapshot_path}"
        cfg = dict(self.config or {})
        cfg["ticks_limit"] = int(os.environ.get("OPENGENESIS_PERSISTENT_TICKS",
                                                cfg.get("ticks_limit", 2000000)))
        ok, msg = self.admin_reset(cfg)
        self._audit("world_reset", agent_id=world_id)
        return ok, msg

    def delete_world(self, world_id: str) -> tuple[bool, str]:
        """Admin: destroy the instance — stop ticks and discard all state."""
        current = self.world_id()
        if current and world_id and world_id != current:
            return False, f"unknown world {world_id} (current: {current})"
        self.stop_simulation()
        with self._lock:
            self._world = None
            self._pool = []
            self._ctx = None
            self._loaded = None
            self._last_public = {}
            self._last_objects = {}
            self._last_structures = {}
            self._last_projectiles = set()
            self._last_terrain = set()
            self._last_native = {}
            self.status = SimStatus.IDLE
            self.tick = 0
        self._audit("world_delete", agent_id=world_id)
        return True, f"world {world_id or current or '(none)'} deleted"

    def kill_agent(self, agent_id: str) -> tuple[bool, str]:
        """Admin: immediately kill an agent inside the simulation."""
        world = self._world_ref() if hasattr(self, "_world_ref") else self._world
        if world is None:
            return False, "no active world"
        for life in list(self._pool):
            if life.agent_id == agent_id:
                life._die(world, int(getattr(world, "tick", 0)), "admin_kill")
                self._audit("agent_kill", agent_id=agent_id)
                return True, f"agent {agent_id} killed"
        return False, f"no agent {agent_id} in the world"

    def inspect_agent(self, agent_id: str) -> dict | None:
        """Full agent dump: vitals, inventory, position, memories, sleep
        state, pending admin influence, recent prompt context."""
        world = self._world_ref() if hasattr(self, "_world_ref") else self._world
        for life in self._pool:
            if life.agent_id != agent_id:
                continue
            ph = getattr(life.traits, "physiology", None)
            return {
                "agent_id": agent_id,
                "alive": bool(getattr(life.runtime, "alive", True)),
                "position": dict(getattr(life.runtime, "position", {})),
                "vitals": ph.model_dump() if ph is not None else None,
                "inventory": [
                    {"kind": getattr(i, "kind", "?"),
                     "display_name": getattr(i, "display_name", ""),
                     "weight": getattr(i, "weight", 0.0)}
                    for i in getattr(life.runtime, "inventory", [])],
                "sleeping": bool(getattr(life, "sleeping", False)),
                "sleep_mode": getattr(life, "sleep_mode", None),
                "sleep_ticks": getattr(life, "_sleep_ticks", 0),
                "suspended": bool(getattr(life, "suspended", False)),
                "memory": {
                    "short_term": len(getattr(life.memory, "short_term", [])),
                    "episodic": len(getattr(life.memory, "episodic", [])),
                    "semantic": len(getattr(life.memory, "semantic", [])),
                    "recent_short_term": [
                        {"tick": getattr(r, "tick", 0),
                         "outcome": getattr(r, "outcome", ""),
                         "observation": (getattr(r, "observation", "") or "")[:120]}
                        for r in list(getattr(life.memory, "short_term", []))[-5:]],
                },
                "last_observation":
                    (getattr(life, "_last_observation", "") or "")[:400],
                "pending_influence": getattr(life, "_admin_influence", None),
                "chat_history_len": len(getattr(life, "chat_history", [])),
                "chat_tail": [
                    {"role": m.get("role"), "content": (m.get("content") or "")[:200]}
                    for m in list(getattr(life, "chat_history", []))[-3:]],
            }
        return None

    def inject_agent_influence(self, agent_id: str, mode: str,
                               prompt_text: str) -> tuple[bool, str]:
        """Admin influence: soft (in-world observation, agent may resist) or
        compel (top-level one-tick directive, DEBUG ONLY). Both are transient
        — consumed by the agent's next cognitive tick and then discarded."""
        mode = str(mode or "").strip().lower()
        if mode not in ("soft", "compel"):
            return False, f"unknown mode {mode!r} (soft|compel)"
        if not prompt_text or not str(prompt_text).strip():
            return False, "prompt_text must not be empty"
        for life in self._pool:
            if life.agent_id == agent_id:
                life._admin_influence = {
                    "mode": mode, "prompt_text": str(prompt_text),
                    "injected_at": int(getattr(
                        self._world_ref() if hasattr(self, "_world_ref")
                        else self._world, "tick", 0)),
                }
                self._audit("agent_influence", agent_id=agent_id, mode=mode,
                            prompt_text=str(prompt_text))
                return True, f"{mode} influence queued for {agent_id} (one tick)"
        return False, f"no agent {agent_id} in the world"

    def load_world(self, save_id: str) -> tuple[bool, str]:
        """Reset the simulation and load a snapshot file. Rejects while the
        simulation is actively running (the guard is enforced here AND at
        the HTTP layer). The loaded world resumes on the next /api/start."""
        with self._lock:
            if self.is_running():
                return False, "cannot load while simulation is running"
            try:
                from persistence.snapshot_io import load_snapshot_file
                snap = load_snapshot_file(self.SAVE_DIR, save_id)
            except Exception as e:  # noqa: BLE001
                return False, f"cannot load snapshot '{save_id}': {e}"
            ok, msg = self._apply_snapshot(snap)
            if ok:
                self._broadcast_status(
                    f"world loaded from {save_id} (tick {self.tick})")
                return True, f"world loaded from {save_id} (tick {self.tick})"
            return ok, msg

    def list_saves(self) -> list[str]:
        try:
            from persistence.snapshot_io import list_saves
            return list_saves(self.SAVE_DIR)
        except Exception:  # noqa: BLE001
            return []

    # ------------------------------------------------------------- avatars
    def _find_safe_spawn(self) -> Optional[dict]:
        """Safe spawn position near the centroid of recently loaded chunks.

        Rejects deep water / quicksand / bog cells and steep slopes.
        Deterministic scan (no world-state mutation).
        """
        try:
            import math as _m
            ctx = getattr(self, "_ctx", None)
            if ctx is None:
                return None
            terrain = (getattr(ctx, "terrain", None)
                       or getattr(getattr(ctx, "world_map", None),
                                  "terrain", None))
            if terrain is None:
                return None
            chunks = list(getattr(terrain, "explored_chunks", None)
                          or [(0, 0)])
            recent = chunks[-8:] or [(0, 0)]
            cx = _m.fsum(c[0] for c in recent) / len(recent)
            cy = _m.fsum(c[1] for c in recent) / len(recent)
            bad = ("deep_water", "quicksand", "bog")
            for attempt in range(100):
                ox = (_m.sin(attempt * 12.9898) * 43758.5453) % 1.0
                oy = (_m.cos(attempt * 78.233) * 12543.11) % 1.0
                wx = cx * 64.0 + (ox - 0.5) * 64.0
                wy = cy * 64.0 + (oy - 0.5) * 64.0
                try:
                    surf = terrain.surface_at(wx, wy).surface_material
                except Exception:  # noqa: BLE001
                    continue
                if surf in bad:
                    continue
                z = terrain.ground_z(wx, wy)
                dz = max(abs(z - terrain.ground_z(wx + 3, wy)),
                         abs(z - terrain.ground_z(wx - 3, wy)),
                         abs(z - terrain.ground_z(wx, wy + 3)),
                         abs(z - terrain.ground_z(wx, wy - 3)))
                if dz > 2.0:
                    continue   # steep slope
                return {"x": round(wx, 3), "y": round(wy, 3),
                        "z": round(z, 3)}
            return None
        except Exception:  # noqa: BLE001
            return None

    def spawn_user_agent(self, world_id: str, agent_name: str,
                         trait_multipliers: dict,
                         owner_id: int | None = None,
                         ) -> tuple[bool, str, str, dict]:
        """Spawn a user agent with trait multipliers as innate birth
        baselines.

        Multipliers apply ONLY to this user-spawned agent (stored on the
        agent instance; vigilance also scales its vision radius). Native
        NPC agents stay seed-deterministic and global config is untouched.

        Returns (ok, message, agent_id, spawn_pos{x,y,z}).
        """
        # NOTE: no `with self._lock` here — spawn_avatar takes the lock
        # itself (plain non-reentrant threading.Lock); the running check is
        # re-validated inside spawn_avatar under the lock.
        if not self.is_running() or self._world is None:
            return False, "simulation is not running", "", {}
        pos = self._find_safe_spawn()
        if pos is None:
            return False, ("no safe spawn position found near the "
                           "loaded world"), "", {}
        ok, msg, aid = self.spawn_avatar(
            {"spawn_position": pos,
             "name": (agent_name or "")[:32]},
            owner_id=owner_id)
        if not ok:
            return False, msg, "", {}
        life = (self._world._avatar_lives or {}).get(aid)
        if life is not None:
            life.runtime.innate_traits = dict(trait_multipliers or {})
            vm = float((trait_multipliers or {}).get("vigilance", 1.0))
            life.runtime.vision_radius_base = round(25.0 * vm, 2)
        return True, "agent spawned", aid, pos

    def spawn_avatar(self, config: dict,
                     owner_id: int | None = None) -> tuple[bool, str, str]:
        """Spawn a human-controlled avatar into the RUNNING world.

        Returns (ok, message, avatar_agent_id). Rejected when the
        simulation is not running (no world/pool to join). `owner_id`
        links the avatar to a user account so its LLM inference suspends
        when that user's session disconnects (always-on world)."""
        with self._lock:
            if not self.is_running() or self._world is None:
                return False, "simulation is not running", ""
            try:
                from engine.avatar.human_avatar import (
                    HumanAvatarConfig, spawn_human_avatar)
                cfg_dict = dict(config or {})
                spawn_pos = cfg_dict.pop("spawn_position", None)
                cfg = HumanAvatarConfig(**cfg_dict)
                avatar_id = spawn_human_avatar(self._world, cfg)
                life = self._world._avatar_lives[avatar_id]
                if isinstance(spawn_pos, dict) and "x" in spawn_pos:
                    try:
                        ctx = getattr(self, "_ctx", None)
                        gz = (ctx.world_map.ground_z(
                            float(spawn_pos["x"]), float(spawn_pos["y"]))
                              if ctx is not None else 0.0)
                        life.runtime.position = {
                            "x": float(spawn_pos["x"]),
                            "y": float(spawn_pos["y"]), "z": gz}
                    except Exception:  # noqa: BLE001
                        pass
                self._pool.append(life)
                self._avatar_ids.add(avatar_id)
                if owner_id is not None:
                    self._avatar_owners[avatar_id] = owner_id
                    # the user just interacted (spawn) → treat as connected;
                    # suspension engages once their WS session drops
                    self._connected_users.add(owner_id)
                    life.suspended = False
                else:
                    life.suspended = False
                self._broadcast_status(f"avatar {avatar_id} spawned")
                return True, f"avatar {avatar_id} spawned", avatar_id
            except Exception as e:  # noqa: BLE001
                return False, f"avatar spawn failed: {e}", ""

    def set_user_connected(self, user_id: int, connected: bool) -> None:
        """Session-presence hook: suspends/resumes the user's avatars.

        Always-on world semantics: a user-owned agent whose owner's WS
        session is gone goes DORMANT — it stays in-world, perceives and its
        vitals keep ticking, but makes NO LLM calls and generates no new
        actions until the owner reconnects. Native sim-born agents are
        never affected."""
        with self._lock:
            if connected:
                self._connected_users.add(user_id)
            else:
                self._connected_users.discard(user_id)
            for avatar_id, owner in self._avatar_owners.items():
                if owner != user_id:
                    continue
                life = next((a for a in self._pool
                             if a.agent_id == avatar_id), None)
                if life is not None:
                    life.suspended = not connected

    def despawn_avatar(self, agent_id: str) -> tuple[bool, str]:
        """Manually remove an avatar from the world (pool + registry)."""
        with self._lock:
            try:
                from engine.avatar.human_avatar import despawn_human_avatar
                world = self._world
                if world is None:
                    return False, "no simulation world"
                removed = despawn_human_avatar(world, agent_id)
                if not removed:
                    return False, f"no avatar with id {agent_id}"
                life = next((a for a in self._pool
                             if a.agent_id == agent_id), None)
                if life is not None:
                    self._pool.remove(life)
                self._avatar_ids.discard(agent_id)
                self._broadcast_status(f"avatar {agent_id} despawned")
                return True, f"avatar {agent_id} despawned"
            except Exception as e:  # noqa: BLE001
                return False, f"avatar despawn failed: {e}"

    def _despawn_dead_avatars(self, world) -> None:
        """Auto-despawn avatars that died in-sim (no god-mode revival)."""
        try:
            for aid in list(getattr(world, "_avatar_lives", {}) or {}):
                life = world._avatar_lives.get(aid)
                if life is None or not getattr(life.runtime, "alive", True):
                    self.despawn_avatar(aid)
        except Exception:  # noqa: BLE001
            pass

    def _avatar_summary(self) -> list[str]:
        """Bounded avatar metadata for the wire (agent ids only)."""
        return sorted(getattr(self, "_avatar_ids", set()))

    def chunk_entity_counts(self, bounds: dict | None) -> dict:
        """Per-chunk live entity counts (agents + objects + fauna + hazards)
        for the researcher monitoring grid; empty bounds → empty result."""
        from engine.spatial.chunking import (
            viewport_chunks, entity_counts_by_chunk, chunk_key_for)
        items = []
        try:
            ctx = self._ctx
            if ctx is not None:
                for pub in ctx.agents_public.values():
                    items.append({"x": pub.position.get("x", 0.0),
                                  "y": pub.position.get("y", 0.0)})
                for obj in (ctx.world_objects or {}).values():
                    pos = getattr(obj, "position", None) or {}
                    items.append({"x": pos.get("x", 0.0),
                                  "y": pos.get("y", 0.0)})
                for f in (getattr(self._world, "fauna", {}) or {}).values():
                    items.append({"x": f.position.x, "y": f.position.y})
                for h in getattr(self._world, "_active_hazards", []):
                    items.append({"x": h.center[0], "y": h.center[1]})
        except Exception:  # noqa: BLE001
            pass
        counts = entity_counts_by_chunk(items)
        if bounds:
            wanted = viewport_chunks(bounds, margin=0)
            return {ck: counts.get(ck, 0) for ck in sorted(wanted)}
        return counts

    def _tick_observation_accounting(self, world) -> None:
        """Per-tick observation-credit deduction for researcher monitors.
        Researchers whose balance is exhausted get their live chunk streams
        paused (server-side); completed-run snapshot exports stay free."""
        try:
            from api.auth.user_store import get_store
            world_id = f"seed{int(getattr(world, 'seed', 0))}"
            get_store().deduct_observation_tick(world_id)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ run
    def _run(self, config: dict) -> None:
        """Worker thread body. NEVER lets exceptions escape to the process."""
        try:
            self._execute(config)
            self.status = SimStatus.STOPPED
            self._broadcast_status(f"simulation finished ({self.tick} ticks)")
        except _StopSimulation:
            self.status = SimStatus.STOPPED
            self._broadcast_status(f"simulation stopped ({self.tick} ticks)")
        except Exception as e:  # noqa: BLE001 — worker must never crash the server
            self.status = SimStatus.STOPPED
            self._error = str(e)
            traceback.print_exc()
            self._broadcast({"type": "error",
                             "message": f"simulation error: {e}"})
            self._broadcast_status("simulation failed — see server log")
        finally:
            self._stop_flag.set()

    def _execute(self, config: dict) -> None:
        """One full simulation run (mirrors demo_remote_api.run_smoke)."""
        from world import World  # noqa
        from wrapper.brain_socket import RemoteAPIBrain, _obscure
        from wrapper.config import config as wrapper_config
        from wrapper.demo_remote_api import (
            AGENT_SEEDS,
            OUT_ROOT,
            TICKS_PER_DAY,
            preflight_probe,
        )
        from wrapper.lifecycle import create_agent
        from wrapper.schemas import BrainSocketConfig, MemoryConfig, PromptBudgetConfig

        # ── apply global wrapper config (CLI-mirrored knobs) ──
        wrapper_config.dump_llm_transcripts = bool(config.get("dump_llm_transcripts"))
        wrapper_config.use_llm_orchestrator = bool(config.get("use_llm_orchestrator"))
        if config.get("max_brain_retries") is not None:
            wrapper_config.max_brain_retries = int(config["max_brain_retries"])
        if config.get("agent_max_chat_turns") is not None:
            wrapper_config.agent_max_chat_turns = int(config["agent_max_chat_turns"])
        if config.get("agent_max_chat_tokens") is not None:
            wrapper_config.agent_max_chat_tokens = int(config["agent_max_chat_tokens"])
        if config.get("orc_max_context_tokens") is not None:
            wrapper_config.orc_max_context_tokens = int(config["orc_max_context_tokens"])

        # ── brain mode resolution (env-only secrets, demo semantics) ──
        endpoint = os.environ.get("OPENGENESIS_API_ENDPOINT", "")
        api_key = os.environ.get("OPENGENESIS_API_KEY", "")
        model = config.get("model") or ""
        timeout = float(config.get("timeout") or 30.0)
        self._endpoint = endpoint
        brain_mode, fallback_reason = "remote_api", ""
        probe_cfg = {"endpoint": endpoint, "api_key": api_key, "model": model,
                     "timeout": timeout}
        if not endpoint:
            brain_mode, fallback_reason = "mock_fallback", "missing OPENGENESIS_API_ENDPOINT"
        elif not api_key:
            brain_mode, fallback_reason = "mock_fallback", "missing OPENGENESIS_API_KEY env var"
        else:
            probe_ok, probe_resp = preflight_probe(probe_cfg)
            if not probe_ok:
                brain_mode = "mock_fallback"
                fallback_reason = (f"pre-flight probe failed "
                                   f"({probe_resp.error_kind.value}): {probe_resp.error}")

        # ── world + agents (same shape as the smoke harness) ──
        out_root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output")
        os.makedirs(out_root, exist_ok=True)
        # resume from a loaded snapshot if one is staged (save-load support);
        # brain sockets are rebuilt fresh from memory stores, never imported
        loaded = getattr(self, "_loaded", None)
        if loaded is not None:
            self._loaded = None
            world, pool = loaded
            self._world = world
            self._pool = pool
            brain_mode = "loaded_snapshot"
        else:
            world_seed = int(config.get("world_seed") or 7)
            world = World(seed=world_seed, era=1,
                          output_dir=os.path.join(out_root, "world"))
            self._world = world

            budget = (PromptBudgetConfig(max_context_budget=config["max_context_budget"])
                      if config.get("max_context_budget") else PromptBudgetConfig())
            # ── PRIMORDIAL BOOT: no characters. The always-on world starts
            # in the pre-agent era (terrain, climate, fauna, seasonal cycles)
            # and stays that way until humans spawn their own agents in.
            pool = []
            brain_cfg = None
            if brain_mode == "remote_api":
                brain_cfg = BrainSocketConfig(
                    brain_type="remote_api", endpoint_url=endpoint,
                    api_key_encrypted=_obscure(api_key),
                    model_identifier=model,
                    generation_params={"temperature": 0.7, "max_tokens": 256},
                    remote_request_timeout_seconds=timeout,
                )
            self._pool = pool
        # avatar subsystem state (per-run): default brain for fallback,
        # live avatar registry on the world, and the worker's avatar set
        world._avatar_default_brain = (brain_cfg if brain_mode == "remote_api"
                                       else BrainSocketConfig(brain_type="mock"))
        world._avatar_lives = {}
        self._avatar_ids = set()
        self._avatar_owners = {}       # avatar_id -> owner user_id (or None)
        self._connected_users = set()  # user_ids with an active WS session

        # ── optional orchestrator ──
        orch = None
        if config.get("use_llm_orchestrator"):
            from orchestrator.orchestrator import WorldOrchestrator
            if brain_mode == "remote_api":
                orch_brain_cfg = BrainSocketConfig(
                    brain_type="remote_api", endpoint_url=endpoint,
                    api_key_encrypted=_obscure(api_key),
                    model_identifier=model,
                    remote_request_timeout_seconds=timeout,
                )
            else:
                orch_brain_cfg = BrainSocketConfig(brain_type="mock")
            orch = WorldOrchestrator(brain_cfg=orch_brain_cfg)

        if pool:
            self._ctx = pool[0]._context  # shared per-world context
        else:
            from simulation.context import get_context
            self._ctx = get_context(world)   # primordial boot: no agents yet

        # ── world-config tuning (admin world creation): biome preset,
        # resource/fauna abundance, sea level, height amplitude. Applied to
        # the terrain BEFORE any chunk is generated — spawn rolls stay
        # _hash2(seed, coords)-driven, so (seed, config) is fully
        # deterministic and re-runnable.
        terrain = getattr(self._ctx, "terrain", None)
        if terrain is not None:
            terrain.world_config = {
                "biome": config.get("biome") or "temperate",
                "resource_abundance": float(config.get("resource_abundance")
                                            or 1.0),
                "fauna_abundance": float(config.get("fauna_abundance") or 1.0),
                "sea_level": float(config.get("sea_level") or 2.0),
                "amplitude": float(config.get("amplitude") or 1.0),
            }
            wm = getattr(self._ctx, "world_map", None)
            if wm is not None and getattr(wm, "terrain", None) is not None \
                    and wm.terrain is not terrain:
                wm.terrain.world_config = terrain.world_config
        self._last_public = {}
        self._last_objects = {}
        self._last_structures = {}
        self._last_projectiles = set()
        self._last_event_idx = 0
        self._last_audit_lines = 0
        self._last_observations_lines = 0
        self._last_terrain = set()
        self._last_native = {}
        self._last_orch_result = None
        self.ticks_limit = int(config.get("ticks_limit") or 1440)
        tick_delay_ms = int(config.get("tick_delay_ms") or 0)

        # ── suppress legacy static circular landmarks on this new instance ──
        # (old-map artefacts; schema preserved for backward compatibility)
        ctx = self._ctx
        ctx.world_map.landmarks = [
            lm for lm in ctx.world_map.landmarks
            if lm.name not in LEGACY_LANDMARK_NAMES]

        # ── seed initial agent spawn positions (3D): scattered spawns trigger
        # chunk generation at simulation start so terrain arrives on the
        # frontend immediately (backend terrain stays lazy/deterministic) ──
        spawns = [(0.0, 0.0), (300.0, 0.0), (0.0, 300.0)]
        for i, life in enumerate(pool):
            sx, sy = spawns[i % len(spawns)]
            life.runtime.position = {
                "x": sx, "y": sy,
                "z": ctx.world_map.ground_z(sx, sy)}

        def hook(w):
            if self._stop_flag.is_set():
                raise _StopSimulation()
            for ag in pool:
                ag.tick(w)
            self._despawn_dead_avatars(w)
            self._tick_observation_accounting(w)
            if orch is not None:
                self._last_orch_result = orch.orchestrate(w)
            self.tick = w.tick
            self._broadcast_tick(w, pool, orch)
            if tick_delay_ms > 0:
                threading.Event().wait(tick_delay_ms / 1000.0)
            if w.tick >= self.ticks_limit:
                raise _StopSimulation()

        try:
            world.run(self.ticks_limit, sample_every=120, on_tick=hook)
        except _StopSimulation:
            pass
        finally:
            world._write_final_state()

        # ── aggregate audit report (same schema as the smoke harness) ──
        self.report_json = self._build_report(pool, brain_mode, fallback_reason,
                                              config, orch)
        os.makedirs(os.path.dirname(self.REPORT_PATH), exist_ok=True)
        with open(self.REPORT_PATH, "w", encoding="utf-8") as fh:
            fh.write(self.report_json)

    # ------------------------------------------------------------------ deltas
    def _wanted_chunk_keys(self, radius_chunks: int = 3) -> set:
        """Agent-adjacent ∪ browser-viewport chunk keys (hard-capped)."""
        ctx = self._ctx
        import math
        wanted: set = set()
        for ag in self._pool:
            pos = getattr(ag.runtime, "position", None) or {}
            cx = math.floor(float(pos.get("x", 0.0)) / 64.0)
            cy = math.floor(float(pos.get("y", 0.0)) / 64.0)
            for dx in range(-radius_chunks, radius_chunks + 1):
                for dy in range(-radius_chunks, radius_chunks + 1):
                    wanted.add((cx + dx, cy + dy))
        vp = self._viewport
        if vp:
            try:
                min_cx = math.floor(float(vp.get("minX", 0.0)) / 64.0)
                max_cx = math.floor(float(vp.get("maxX", 0.0)) / 64.0)
                min_cy = math.floor(float(vp.get("minY", 0.0)) / 64.0)
                max_cy = math.floor(float(vp.get("maxY", 0.0)) / 64.0)
                for cx in range(min_cx, max_cx + 1):
                    for cy in range(min_cy, max_cy + 1):
                        wanted.add((cx, cy))
            except Exception:  # noqa: BLE001
                pass
        if len(wanted) > 96:  # hard cap on serialized set
            wanted = set(sorted(wanted)[:96])
        return wanted

    def _broadcast_tick(self, world, pool, orch) -> None:
        agents, objects, structures, projectiles = self._collect_deltas()
        events = self._collect_events(world, orch)
        terrain = self._collect_terrain_chunks(new_only=True)
        native = self._collect_native(self._wanted_chunk_keys(), new_only=True)
        fauna = self._collect_fauna(self._wanted_chunk_keys())
        msg = TickMessage(tick=world.tick, agents=agents, objects=objects,
                          structures=structures, projectiles=projectiles,
                          terrain_chunks=terrain, native_entities=native,
                          fauna=fauna, events=events,
                          hazards=self._hazard_summary(),
                          groups=self._group_summary(),
                          conflicts=self._conflict_summary(),
                          trades=self._trade_summary(),
                          avatars=self._avatar_summary()).model_dump()
        self._broadcast(msg)
        # spatial research records (chunk-bound): pushed as a separate
        # lightweight message only when NEW records appeared since the last
        # broadcast; frontend markers obey chunk culling like fauna/objects
        research = self._collect_research(self._wanted_chunk_keys(),
                                          new_only=True)
        if research:
            self._broadcast({"type": "research", "records": research})

    def _collect_research(self, chunk_keys: set,
                          new_only: bool = False) -> list[dict]:
        """Compact summaries of ResearchRecords bound to the given chunks.

        Spatial: a record belongs to a chunk by its XYZ position — spectators
        only receive records for subscribed chunks. Fields are deliberately
        compact (title, short summary, author, tick, position); full record
        data stays backend-side.
        """
        import math
        ctx = self._ctx
        if ctx is None or getattr(ctx, "research", None) is None:
            return []
        out: list[dict] = []
        for uid, rec in ctx.research.records.items():
            if new_only and uid in self._last_research:
                continue
            p = rec.position or {}
            cx = math.floor(float(p.get("x", 0.0)) / 64.0)
            cy = math.floor(float(p.get("y", 0.0)) / 64.0)
            if (cx, cy) not in chunk_keys:
                continue
            out.append({
                "uid": uid,
                "title": rec.title,
                "short_summary": (rec.summary or "")[:120],
                "researcher_agent_id": rec.credit_agent or "",
                "tick_completed": int(rec.tick),
                "x": float(p.get("x", 0.0)),
                "y": float(p.get("y", 0.0)),
                "z": float(p.get("z", 0.0)),
            })
            self._last_research.add(uid)
        return out

    def _collect_terrain_chunks(self, new_only: bool = False,
                                radius_chunks: int = 3) -> list[dict]:
        """Serialise only agent-adjacent OR viewport-intersecting terrain
        chunks (never the full infinite terrain). new_only=True → chunks
        since the last broadcast."""
        ctx = self._ctx
        terrain = getattr(ctx, "terrain", None)
        if terrain is None:
            return []
        wanted = self._wanted_chunk_keys(radius_chunks=radius_chunks)
        if new_only:
            wanted = {k for k in wanted if k not in self._last_terrain}
        out = []
        for (cx, cy) in sorted(wanted):
            grid = terrain._chunks.get((cx, cy))
            if grid is not None:
                out.append(self._chunk_wire(terrain, cx, cy, grid))
        self._last_terrain |= {k for k in wanted}
        return out

    def _chunk_wire(self, terrain, cx: int, cy: int, grid) -> dict:
        """Serialize one chunk (height grid + per-cell surface metadata)."""
        surfaces = None
        rows = terrain._surfaces.get((cx, cy))
        if rows is not None:
            surfaces = [[{
                "elevation": cell.elevation,
                "material": cell.surface_material,
                "depth": cell.material_depth,
                "props": dict(cell.material_properties),
            } for cell in row] for row in rows]
        return TerrainChunkWire(cx=cx, cy=cy, grid=grid,
                                surfaces=surfaces,
                                biomass=self._chunk_biomass(cx, cy)
                                ).model_dump()

    def _chunk_biomass(self, cx: int, cy: int) -> float:
        try:
            world = self._world_ref()
            sys_ = getattr(world, "_biomass_system", None)
            if sys_ is None:
                return 0.0
            return round(sys_.chunk_biomass(world, cx, cy), 2)
        except Exception:  # noqa: BLE001
            return 0.0

    def _collect_native(self, chunk_keys: set, new_only: bool = False) -> list[dict]:
        """Native entities (vegetation/deposits/herds) for the given chunks.
        Herds additionally send position/size updates when they change."""
        ctx = self._ctx
        terrain = getattr(ctx, "terrain", None)
        if terrain is None:
            return []
        out: list[dict] = []
        for (cx, cy) in chunk_keys:
            contents = terrain._biomes.get((cx, cy))
            if contents is None:
                continue
            for v in contents.vegetation:
                uid = v.uid
                key = (tuple(sorted(v.position.items())), v.size, v.exhausted)
                if new_only and uid in self._last_native \
                        and self._last_native[uid] == key:
                    continue
                label = (f"{v.species} {v.kind} (cut over)" if v.exhausted
                         else f"{v.species} {v.kind} ({v.size})")
                out.append(NativeEntityDelta(
                    action="add" if uid not in self._last_native else "update",
                    uid=uid, category="vegetation", kind=v.kind,
                    position=dict(v.position), size=float(v.size),
                    label=label).model_dump())
                self._last_native[uid] = key
            for d in contents.deposits:
                uid = d.uid
                key = (tuple(sorted(d.position.items())), d.quantity, d.exhausted)
                if new_only and uid in self._last_native \
                        and self._last_native[uid] == key:
                    continue
                label = (f"{d.kind} (exhausted)" if d.exhausted
                         else f"{d.kind} ({d.quantity})")
                out.append(NativeEntityDelta(
                    action="add" if uid not in self._last_native else "update",
                    uid=uid, category="deposit", kind=d.kind,
                    position=dict(d.position), size=float(d.quantity),
                    label=label).model_dump())
                self._last_native[uid] = key
            for h in contents.herds:
                uid = h.uid
                key = (tuple(sorted(h.position.items())), h.size, h.state)
                if new_only and uid in self._last_native \
                        and self._last_native[uid] == key:
                    continue
                out.append(NativeEntityDelta(
                    action="add" if uid not in self._last_native else "update",
                    uid=uid, category="herd", kind=h.kind,
                    position=dict(h.position), size=float(h.size),
                    label=f"{h.species} herd ({h.size})").model_dump())
                self._last_native[uid] = key
        return out

    def request_viewport(self, bounds: dict) -> list[dict]:
        """Handle a frontend viewport message: store bounds, lazily generate
        intersecting chunks, and return any newly-serializable terrain + native
        payload for immediate delivery (works even when the sim is stopped)."""
        try:
            vp = ViewportBounds(**bounds)
            self._viewport = vp.model_dump()
            ctx = self._ctx
            terrain = getattr(ctx, "terrain", None)
            if terrain is None:
                return []
            import math
            wanted = set()
            min_cx = math.floor(vp.minX / 64.0)
            max_cx = math.floor(vp.maxX / 64.0)
            min_cy = math.floor(vp.minY / 64.0)
            max_cy = math.floor(vp.maxY / 64.0)
            for cx in range(min_cx, max_cx + 1):
                for cy in range(min_cy, max_cy + 1):
                    wanted.add((cx, cy))
            # lazily materialise viewport chunks (deterministic generation)
            for (cx, cy) in wanted:
                if (cx, cy) not in terrain._chunks:
                    terrain.ground_z(cx * 64.0 + 1.0, cy * 64.0 + 1.0)
            chunks = [self._chunk_wire(terrain, k[0], k[1],
                                       terrain._chunks[k])
                      for k in sorted(wanted) if k in terrain._chunks]
            native = self._collect_native(wanted)
            self._last_terrain |= wanted
            if not chunks and not native:
                return []
            return [{"type": "terrain", "chunks": chunks,
                     "native_entities": native,
                     "fauna": self._collect_fauna(wanted),
                     "research_records": self._collect_research(wanted)}]
        except Exception:  # noqa: BLE001 — viewport handling never crashes
            return []

    def _collect_fauna(self, chunk_keys: set) -> list[dict]:
        """Simplified fauna summary for the frontend: species count + a
        bounded position subset (never every individual)."""
        try:
            world = self._world
            fauna = getattr(world, "fauna", {}) if world is not None else {}
            per: dict[str, list] = {}
            for fid, f in fauna.items():
                key = (int(f.position.x // 64), int(f.position.y // 64))
                if key not in chunk_keys:
                    continue
                per.setdefault(f.species_uid, []).append(f)
            out = []
            for uid, inds in sorted(per.items()):
                inds = sorted(inds, key=lambda f: (f.state == "dead",
                                                   f.fauna_id))
                out.append({
                    "species": uid,
                    "count": len(inds),
                    "individuals": [{
                        "fauna_id": f.fauna_id,
                        "x": round(f.position.x, 2),
                        "y": round(f.position.y, 2),
                        "state": f.state,
                    } for f in inds[:8]],  # bounded — no wire flooding
                })
            return out
        except Exception:  # noqa: BLE001
            return []

    def _public_carried(self, ag) -> dict[str, int]:
        """Public projection of what the agent visibly carries: item KIND →
        count. Raw item internals (weight/decay/props) stay private — this
        is the spectator-visible carried view only."""
        try:
            counts: dict[str, int] = {}
            for item in getattr(ag.runtime, "inventory", []) or []:
                kind = getattr(item, "kind", "?")
                counts[kind] = counts.get(kind, 0) + 1
            return counts
        except Exception:  # noqa: BLE001
            return {}

    def _agent_vitals(self, ag) -> Optional[dict]:
        """Research-visible vital-stat summary (0-100 homeostat bars)."""
        try:
            phys = getattr(ag.traits, "physiology", None)
            if phys is None:
                return None
            return {
                "hunger": round(float(phys.hunger), 1),
                "thirst": round(float(phys.thirst), 1),
                "sleep_debt": round(float(phys.sleep_debt), 1),
                "body_temp_index": round(float(phys.body_temp_index), 1),
                "nutrient_balance": round(float(phys.nutrient_balance), 1),
                "immune_resilience": round(float(phys.immune_resilience_vital), 1),
                "cumulative_injury": round(float(phys.cumulative_injury), 1),
                "penalties": dict(getattr(ag.runtime, "vital_penalties", {}) or {}),
                "infections": list(getattr(phys, "active_infections", []) or []),
                "recovered": dict(getattr(phys, "recovered_pathogens", {}) or {}),
            }
        except Exception:  # noqa: BLE001
            return None

    def _collect_deltas(self) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
        agents, objects, structures, projectiles = [], [], [], []
        ctx = self._ctx
        if ctx is None:
            return agents, objects, structures, projectiles
        for ag in self._pool:
            pub = ctx.agents_public.get(ag.agent_id)
            if pub is None:
                continue
            pos = (round(pub.position["x"], 3), round(pub.position["y"], 3))
            equip = tuple(sorted(
                (s, i.kind if i else "") for s, i in pub.visible_equipment.items()
                if i is not None))
            carried = tuple(sorted(
                (k, c) for k, c in self._public_carried(ag).items()))
            intent = getattr(ag.runtime, "movement_intent", None)
            alive = bool(getattr(ag.runtime, "alive", True))
            vitals = self._agent_vitals(ag)
            key = (pos, equip, carried, intent, alive, vitals)
            if self._last_public.get(ag.agent_id) == key:
                continue  # unchanged — incremental delta only
            agents.append(AgentDelta(
                agent_id=ag.agent_id,
                position=dict(pub.position),
                visible_equipment={s: i.kind for s, i in pub.visible_equipment.items()
                                   if i is not None},
                visible_carried=self._public_carried(ag),
                movement_intent=intent,
                vitals=vitals,
                alive=alive,
            ).model_dump())
            self._last_public[ag.agent_id] = key
        # dead agents: public state removed — broadcast the death marker once
        for aid in list(self._last_public):
            if aid not in ctx.agents_public:
                ag = next((a for a in self._pool if a.agent_id == aid), None)
                if ag is not None and not getattr(ag.runtime, "alive", True):
                    agents.append(AgentDelta(
                        agent_id=aid,
                        position=dict(getattr(ag.runtime, "position",
                                              {"x": 0, "y": 0})),
                        vitals=self._agent_vitals(ag), alive=False,
                    ).model_dump())
                del self._last_public[aid]
        # world objects diff
        seen = set()
        for uid, obj in ctx.world_objects.items():
            seen.add(uid)
            posk = (round(obj.position["x"], 3), round(obj.position["y"], 3))
            desc = obj.item.visual_descriptor
            if uid not in self._last_objects or self._last_objects[uid] != (posk, desc):
                objects.append(WorldObjectDelta(
                    action="add" if uid not in self._last_objects else "update",
                    uid=uid, position=dict(obj.position),
                    visual_descriptor=desc).model_dump())
                self._last_objects[uid] = (posk, desc)
        for uid in list(self._last_objects):
            if uid not in seen:
                objects.append(WorldObjectDelta(action="remove", uid=uid).model_dump())
                del self._last_objects[uid]

        # structures diff (3D vertical constructions — mostly static)
        struct_seen = set()
        for uid, st in ctx.structures.items():
            struct_seen.add(uid)
            key = (tuple(sorted(st.position.items())), st.kind,
                   round(st.height_m, 3), len(st.floors),
                   round(st.lean_angle_deg, 2), round(st.structural_risk_score, 3),
                   len(st.custom_features))
            if uid not in self._last_structures or self._last_structures[uid] != key:
                structures.append(StructureDelta(
                    action="add" if uid not in self._last_structures else "update",
                    uid=uid, kind=st.kind, display_name=st.display_name,
                    position=dict(st.position), height_m=st.height_m,
                    floors=len(st.floors),
                    width_m=st.width_m, depth_m=st.depth_m,
                    lean_angle_deg=st.lean_angle_deg,
                    lean_direction_deg=st.lean_direction_deg,
                    risk_score=st.structural_risk_score,
                    features=[f.model_dump() for f in st.custom_features],
                    material_manifest=[m.model_dump() for m in st.material_manifest],
                    exterior_nl_descriptor=st.exterior_nl_descriptor
                    or st.exterior_visual).model_dump())
                self._last_structures[uid] = key
        for uid in list(self._last_structures):
            if uid not in struct_seen:
                structures.append(StructureDelta(action="remove", uid=uid).model_dump())
                del self._last_structures[uid]

        # projectiles/crafts: every tick (trajectory points) — XYZ triplets
        if ctx.physics is not None:
            live = set()
            for proj in ctx.physics.projectiles.values():
                live.add(proj.uid)
                projectiles.append(ProjectileDelta(
                    uid=proj.uid, kind=proj.kind, craft=False,
                    position=dict(proj.position), state=proj.state,
                    action="add" if proj.uid not in self._last_projectiles
                    else "update").model_dump())
            for craft in ctx.physics.crafts.values():
                live.add(craft.uid)
                projectiles.append(ProjectileDelta(
                    uid=craft.uid, kind=craft.kind, craft=True,
                    position=dict(craft.position), state=craft.state,
                    action="add" if craft.uid not in self._last_projectiles
                    else "update").model_dump())
            for uid in self._last_projectiles - live:
                projectiles.append(ProjectileDelta(
                    uid=uid, kind="", craft=False, position={"x": 0, "y": 0, "z": 0},
                    state="gone", action="remove").model_dump())
            self._last_projectiles = live
        return agents, objects, structures, projectiles

    def _event_spatial(self, ev: dict, world, pool):
        """Spatial enrichment for the viewport-local event overlay.

        Returns (pos_x, pos_y, pos_z, is_global). Position comes from the
        event's own data (position/pos dicts) or from the owning agent's
        runtime position; weather/disaster/fauna-world events and
        highlights are tagged GLOBAL (shown regardless of the viewport).
        """
        data = ev.get("data") or {}
        if not isinstance(data, dict):
            data = {}
        x = y = z = None
        pos = data.get("position") or data.get("pos")
        if isinstance(pos, dict):
            x = pos.get("x"); y = pos.get("y"); z = pos.get("z")
        if x is None and data.get("agent_id"):
            aid = data["agent_id"]
            for ag in pool:
                if getattr(ag, "agent_id", None) == aid:
                    p = ag.runtime.position
                    x, y, z = p.get("x"), p.get("y"), p.get("z")
                    break
        etype = str(ev.get("event_type", ""))
        is_global = (etype.startswith(("climate.", "disaster.", "fauna."))
                     or etype in ("highlight", "admin.audit")
                     or data.get("is_global") is True)
        return (x, y, z, bool(is_global))

    def _collect_events(self, world, orch) -> list[dict]:
        events = []
        # 1. engine events (new since last broadcast)
        evs = world.events
        for ev in evs[self._last_event_idx:]:
            x, y, z, g = self._event_spatial(ev, world, self._pool)
            payload = {"narrative": ev.get("narrative", ""),
                       "factor_id": ev.get("factor_id", ""),
                       "is_global": g}
            if x is not None:
                payload["pos_x"] = x
                payload["pos_y"] = y
                payload["pos_z"] = z
            events.append(EventMessage(
                tick=ev.get("tick", world.tick),
                event_type=ev.get("event_type", "event"),
                payload=payload,
            ).model_dump())
        self._last_event_idx = len(evs)
        # 2/4. orchestrator notable highlights (from this tick's result)
        if self._last_orch_result is not None:
            for hl in self._last_orch_result.notable_highlights:
                hl_dump = hl.model_dump()
                hl_dump["is_global"] = True
                events.append(EventMessage(
                    tick=hl.tick_context, event_type="highlight",
                    payload=hl_dump).model_dump())
        # 3. craft verdicts via the orchestrator audit tail (debug feed)
        audit_path = os.path.join(world.output_dir, "orchestrator_audit.jsonl")
        if os.path.exists(audit_path):
            with open(audit_path, encoding="utf-8") as fh:
                lines = fh.readlines()
            for line in lines[self._last_audit_lines:]:
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if rec.get("kind") == "craft_validation":
                    events.append(EventMessage(
                        tick=rec.get("tick", 0), event_type="craft_verdict",
                        payload={"verdict": rec.get("craft_verdict"),
                                 "proposal": rec.get("craft_proposal")}).model_dump())
            self._last_audit_lines = len(lines)
        # 4. observations dataset tail: research records + trajectory datasets
        obs_path = os.path.join(world.output_dir, "observations.jsonl")
        if os.path.exists(obs_path):
            with open(obs_path, encoding="utf-8") as fh:
                obs_lines = fh.readlines()
            for line in obs_lines[self._last_observations_lines:]:
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if rec.get("kind") == "research_record":
                    events.append(EventMessage(
                        tick=rec["record"].get("tick", world.tick),
                        event_type="research",
                        payload={"category": rec["record"].get("category"),
                                 "title": rec["record"].get("title"),
                                 "summary": rec["record"].get("summary")}).model_dump())
                elif rec.get("kind") == "trajectory_dataset":
                    events.append(EventMessage(
                        tick=rec.get("tick", world.tick),
                        event_type="flight",
                        payload={"object_type": rec.get("object_type"),
                                 "state": rec.get("state"),
                                 "summary": rec.get("summary")}).model_dump())
            self._last_observations_lines = len(obs_lines)
        return events

    # ------------------------------------------------------------------ snapshot
    def snapshot_message(self) -> dict:
        """Full PUBLIC world snapshot for a newly connected client."""
        with self._lock:
            agents, objects = [], []
            ctx = self._ctx
            if ctx is not None:
                for aid, pub in ctx.agents_public.items():
                    ag = next((a for a in self._pool if a.agent_id == aid), None)
                    agents.append(AgentDelta(
                        agent_id=aid, position=dict(pub.position),
                        visible_equipment={s: i.kind for s, i in
                                           pub.visible_equipment.items() if i is not None},
                        movement_intent=None,
                        vitals=self._agent_vitals(ag) if ag else None,
                        alive=bool(getattr(ag.runtime, "alive", True)) if ag else True,
                    ).model_dump())
                for uid, obj in ctx.world_objects.items():
                    objects.append(WorldObjectDelta(
                        action="add", uid=uid, position=dict(obj.position),
                        visual_descriptor=obj.item.visual_descriptor).model_dump())
            landmarks = []
            if ctx is not None:
                for lm in ctx.world_map.landmarks:
                    if lm.name in LEGACY_LANDMARK_NAMES:
                        continue  # legacy circular artefacts never transmitted
                    landmarks.append(LandmarkWire(
                        name=lm.name, type=lm.type, x=lm.x, y=lm.y, z=lm.z,
                        radius=lm.radius).model_dump())
            structures = []
            projectiles = []
            if ctx is not None:
                for uid, st in ctx.structures.items():
                    structures.append(StructureDelta(
                        action="add", uid=uid, kind=st.kind,
                        display_name=st.display_name, position=dict(st.position),
                        height_m=st.height_m, floors=len(st.floors)).model_dump())
                if ctx.physics is not None:
                    for proj in ctx.physics.projectiles.values():
                        projectiles.append(ProjectileDelta(
                            uid=proj.uid, kind=proj.kind, craft=False,
                            position=dict(proj.position), state=proj.state,
                            action="add").model_dump())
                    for craft in ctx.physics.crafts.values():
                        projectiles.append(ProjectileDelta(
                            uid=craft.uid, kind=craft.kind, craft=True,
                            position=dict(craft.position), state=craft.state,
                            action="add").model_dump())
            terrain = self._collect_terrain_chunks(new_only=False)
            native = self._collect_native(self._wanted_chunk_keys(),
                                          new_only=False)
            fauna = self._collect_fauna(self._wanted_chunk_keys())
            return SnapshotMessage(
                status=self.status, tick=self.tick,
                agents=agents, objects=objects,
                structures=structures, projectiles=projectiles,
                terrain_chunks=terrain, native_entities=native,
                fauna=fauna, landmarks=landmarks,
                biomass=self._biomass_summary(),
                hazards=self._hazard_summary(),
                groups=self._group_summary(),
                conflicts=self._conflict_summary(),
                trades=self._trade_summary(),
                avatars=self._avatar_summary()).model_dump()

    def _trade_summary(self) -> list[dict]:
        """Bounded trade-proposal summary for research export."""
        try:
            world = self._pool[0].world if self._pool else None
            ts = getattr(world, "_trade_system", None) if world else None
            if ts is None:
                return []
            return ts.summary(world)
        except Exception:  # noqa: BLE001
            return []

    def _conflict_summary(self) -> list[dict]:
        """Bounded inter-group conflict summary for research export."""
        try:
            world = self._pool[0].world if self._pool else None
            cs = getattr(world, "_conflict_system", None) if world else None
            if cs is None:
                return []
            return cs.summary(world)
        except Exception:  # noqa: BLE001
            return []

    def _group_summary(self) -> list[dict]:
        """Bounded social-group summary for research export / canvas overlay."""
        try:
            world = self._pool[0].world if self._pool else None
            gs = getattr(world, "_group_system", None) if world else None
            if gs is None:
                return []
            return gs.summary(world)
        except Exception:  # noqa: BLE001
            return []

    def _hazard_summary(self) -> list[dict]:
        """Active weather-hazard summary for research export / canvas overlay."""
        try:
            world = self._pool[0].world if self._pool else None
            hs = getattr(world, "_hazard_system", None) if world else None
            if hs is None:
                return []
            return hs.summary(world)
        except Exception:  # noqa: BLE001
            return []

    def _biomass_summary(self, limit: int = 200) -> list[dict]:
        """Bounded terrain-biomass summary for the research snapshot."""
        try:
            world = self._pool[0].world if self._pool else None
            sys_ = getattr(world, "_biomass_system", None) if world else None
            if sys_ is None:
                return []
            return sys_.summary(world, limit=limit)
        except Exception:  # noqa: BLE001
            return []

    # ------------------------------------------------------------------ report
    def _build_report(self, pool, brain_mode, fallback_reason, config, orch) -> str:
        import collections
        from wrapper.demo_remote_api import LOG_DIR
        from wrapper.schemas import BrainErrorKind

        error_hist: collections.Counter = collections.Counter()
        agents_report = []
        total_valid = total_invalid = 0
        for ag in pool:
            stats = ag.stats.to_dict()
            kinds: collections.Counter = collections.Counter()
            audit_path = os.path.join(LOG_DIR, ag.agent_id, "tick_audit.jsonl")
            if os.path.exists(audit_path):
                for line in open(audit_path, encoding="utf-8"):
                    try:
                        rec = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if rec.get("event_type") != "memory_prune":
                        kinds[rec.get("error_kind", BrainErrorKind.OK.value)] += 1
            error_hist.update(kinds)
            total_valid += stats["actions_valid"]
            total_invalid += stats["actions_invalid"]
            agents_report.append({
                "agent_id": ag.agent_id, "drift_events": stats["drift_events"],
                "memory_prune_events": 0, "alive": ag.is_alive,
                "ticks_processed": stats["ticks_processed"],
                "actions_valid": stats["actions_valid"],
                "actions_invalid": stats["actions_invalid"],
            })
        report = {
            "brain_mode": brain_mode,
            "endpoint_url": getattr(self, "_endpoint", "") if brain_mode == "remote_api" else "",
            "model_identifier": self.config.get("model", ""),
            "total_ticks": self.tick,
            "valid_action_rate": round(total_valid / max(1, total_valid + total_invalid), 4),
            "error_histogram": dict(error_hist),
            "agents": agents_report,
            "fallback_reason": fallback_reason,
            "total_agent_truncations": sum(ag.stats.brain_truncated_count for ag in pool),
            "total_agent_retries": sum(ag.stats.brain_retry_count for ag in pool),
        }
        if orch is not None:
            report["orchestrator_truncated_count"] = orch.truncated_count
            report["orchestrator_retry_count"] = orch.retry_count
        # ── semantic structure export (external reconstruction by researchers) ──
        ctx = self._ctx
        if ctx is not None and ctx.structures:
            report["structures"] = [
                {"uid": st.uid, "kind": st.kind, "display_name": st.display_name,
                 "position": st.position, "height_m": st.height_m,
                 "floors": len(st.floors),
                 "width_m": st.width_m, "depth_m": st.depth_m,
                 "lean_angle_deg": st.lean_angle_deg,
                 "lean_direction_deg": st.lean_direction_deg,
                 "structural_risk_score": st.structural_risk_score,
                 "exterior_nl_descriptor": st.exterior_nl_descriptor,
                 "custom_features": [f.model_dump() for f in st.custom_features],
                 "material_manifest": [m.model_dump() for m in st.material_manifest],
                 "built_by": st.built_by, "built_tick": st.built_tick}
                for st in ctx.structures.values()]
        # ── terrain heightmap export pointer (chunk grids on disk) ──
        if ctx is not None and ctx.terrain is not None:
            terrain_path = os.path.join(os.path.dirname(self.REPORT_PATH),
                                        "terrain_export.json")
            try:
                ctx.terrain.export_heightmaps(path=terrain_path,
                                              world_seed=ctx.world_seed)
                report["terrain_export_path"] = terrain_path
                report["world_seed"] = ctx.world_seed
                report["terrain_chunks_exported"] = len(
                    ctx.terrain.explored_chunks)
            except Exception:  # noqa: BLE001 — export is best-effort
                pass
        # ── fauna population snapshot (research endpoints) ──
        try:
            fsys = getattr(self._world, "_fauna_system", None)
            if fsys is not None:
                report["fauna_snapshot"] = fsys.snapshot(self._world)
        except Exception:  # noqa: BLE001
            pass
        return json.dumps(report, indent=2, default=str)

    # ------------------------------------------------------------------ broadcast
    def _broadcast(self, payload: dict) -> None:
        if self._loop is None or self._queue is None:
            return
        try:
            self._loop.call_soon_threadsafe(self._queue.put_nowait, payload)
        except RuntimeError:
            pass  # loop closed during shutdown

    def _broadcast_status(self, message: str) -> None:
        self._broadcast(StatusMessage(status=self.status, tick=self.tick,
                                      ticks_limit=self.ticks_limit,
                                      message=message).model_dump())


# ── process-wide simulation instance ──
# All route modules (api.main, api.auth.routes, api.admin) share ONE worker;
# main.py's lifespan binds the loop and auto-boots the persistent world.
_WORKER = SimulationWorker()
