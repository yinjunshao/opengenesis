"""OpenGenesis API service — FastAPI app.

- REST: /api/status, /api/start, /api/stop, /api/report
- WebSocket: /ws (public-state deltas only; private inventory NEVER on the wire)
- Static debug frontend: /static (pure renderer — all ground truth from backend)

Core engine (engine/, wrapper/) is untouched; all interactive/network
functionality lives in this api/ package.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
import time
from typing import Optional, Set

from pydantic import BaseModel, Field

# engine + wrapper on path (api/ is a sibling of engine/)
_ENGINE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "engine")
for _p in (_ENGINE, os.path.join(_ENGINE, "wrapper")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from api.schemas import (SimStatus, StartRequest, StartResponse, StatusMessage,
                         UserAgentSpawnRequest, TRAIT_KEYS, TRAIT_RANGE_MIN,
                         TRAIT_RANGE_MAX, MAX_TRAIT_BUDGET, total_trait_points,
                         trait_multipliers, validate_spawn_request,
                         WorldLoadRequest)
from api.simulation_worker import SimulationWorker, _WORKER

# auth / user-portal / researcher-portal routes (prototype credit subsystem)
from api.auth.routes import router as auth_router
from api.simulation_worker import _WORKER as worker

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

clients: Set[WebSocket] = set()
_broadcast_queue: Optional[asyncio.Queue] = None


# ------------------------------------------------------------------ broadcast
async def _broadcaster() -> None:
    """Drain the worker's thread-safe queue → every connected client.

    Clients with a chunk subscription (camera viewport) receive only the
    entities inside their subscribed chunks — culled per client; the server
    state is untouched. Clients without a subscription get the full payload.
    """
    while True:
        payload = await _broadcast_queue.get()
        dead: list[WebSocket] = []
        for ws in list(clients):
            try:
                chunks = getattr(ws.state, "og_chunks", None)
                if chunks:
                    from engine.spatial.chunking import cull_payload
                    await ws.send_json(cull_payload(payload, chunks))
                else:
                    await ws.send_json(payload)
            except Exception:  # noqa: BLE001 — drop dead clients
                dead.append(ws)
        for ws in dead:
            clients.discard(ws)


# ------------------------------------------------------------------ lifespan
@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    global _broadcast_queue
    _broadcast_queue = asyncio.Queue()
    worker.bind_loop(asyncio.get_running_loop(), _broadcast_queue)
    task = asyncio.create_task(_broadcaster())
    # ── persistent always-on world: auto-boot on server startup ──
    # Optional boot-from-snapshot via BOOT_FROM_SNAPSHOT=<path.json.gz>;
    # otherwise a fresh primordial world (no intelligent agents yet — the
    # tick loop marches forward immediately, independent of user presence).
    try:
        boot_snapshot = os.environ.get("BOOT_FROM_SNAPSHOT", "").strip()
        if boot_snapshot and os.path.isfile(boot_snapshot):
            ok, msg = worker.load_world_path(boot_snapshot)
            if not ok:
                print(f"[boot] BOOT_FROM_SNAPSHOT load failed: {msg}")
        persistent_cfg = {
            "ticks_limit": int(os.environ.get("OPENGENESIS_PERSISTENT_TICKS",
                                              "2000000")),
            "world_seed": int(os.environ.get("OPENGENESIS_WORLD_SEED", "7")),
            "tick_delay_ms": 0,
            "model": "",
        }
        worker.start_simulation(persistent_cfg)
        print("[boot] persistent simulation started"
              + (f" from snapshot {boot_snapshot}" if boot_snapshot else
                 " (primordial world)"))
    except Exception as e:  # noqa: BLE001 — server must stay up regardless
        print(f"[boot] auto-boot failed: {e}")
    yield
    # graceful shutdown: stop the background simulation worker first
    worker.stop_simulation()
    thread = worker._thread
    if thread is not None and thread.is_alive():
        thread.join(timeout=5.0)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


app = FastAPI(title="OpenGenesis debug API", lifespan=lifespan)
app.include_router(auth_router)   # auth / portal / researcher routes
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],            # local browser development
    allow_methods=["*"],
    allow_headers=["*"],
)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


# ------------------------------------------------------------------ REST
# PUBLIC read-only surface: status / snapshot / report / world save listing.
# Simulation start/stop/reset/load are ADMIN-ONLY (password-guarded) — the
# world is persistent and always-on; users only join in and spawn agents.

@app.get("/api/status")
async def api_status() -> StatusMessage:
    return StatusMessage(status=worker.status, tick=worker.tick,
                         ticks_limit=worker.ticks_limit)


@app.get("/api/snapshot")
async def api_snapshot() -> dict:
    """Full public world snapshot (same payload the WS sends on connect).

    Lets E2E harnesses / researchers fetch the world state via plain REST and
    deserialize it with the shared SnapshotMessage schema.
    """
    return worker.snapshot_message()


@app.post("/api/world/save")
async def api_world_save() -> dict:
    """Serialize the current world + pool to a compressed snapshot file."""
    ok, message, save_id = worker.save_world()
    return {"ok": ok, "message": message, "save_id": save_id}


@app.get("/api/world/saves")
async def api_world_saves() -> dict:
    """Available snapshot identifiers (newest first) for the load picker."""
    return {"saves": worker.list_saves()}


# ------------------------------------------------------------ admin routes
# Password-guarded via X-Admin-Secret (env ADMIN_SECRET / fallback
# OPENGENESIS_ADMIN_SECRET; fail-closed when unset — no hard-coded secret).
# Never surfaced on the main-site UI — admin.html only.
from api.admin import admin_router, require_admin  # noqa: E402

app.include_router(admin_router)

def _start_config(req: StartRequest) -> dict:
    return {
        "model": req.model or "",
        "ticks_limit": req.ticks_limit,
        "use_llm_orchestrator": req.use_llm_orchestrator,
        "dump_llm_transcripts": req.dump_llm_transcripts,
        "tick_delay_ms": req.tick_delay_ms or 0,
        "max_context_budget": req.max_context_budget,
        "timeout": req.timeout,
        "max_brain_retries": req.max_brain_retries,
        "agent_max_chat_turns": req.agent_max_chat_turns,
        "agent_max_chat_tokens": req.agent_max_chat_tokens,
        "orc_max_context_tokens": req.orc_max_context_tokens,
        "world_seed": req.world_seed,
        "biome": req.biome,
        "resource_abundance": req.resource_abundance,
        "fauna_abundance": req.fauna_abundance,
        "sea_level": req.sea_level,
        "amplitude": req.amplitude,
    }


@app.post("/api/admin/sim/start", response_model=StartResponse)
async def api_admin_sim_start(request: Request, req: StartRequest) -> StartResponse:
    require_admin(request)
    ok, message = worker.start_simulation(_start_config(req))
    if not ok:
        raise HTTPException(status_code=409, detail=message)
    return StartResponse(ok=True, message=message)


@app.post("/api/admin/sim/stop", response_model=StartResponse)
async def api_admin_sim_stop(request: Request) -> StartResponse:
    require_admin(request)
    worker.stop_simulation()
    return StartResponse(ok=True, message="stop requested")


@app.post("/api/admin/sim/reset", response_model=StartResponse)
async def api_admin_sim_reset(request: Request, req: StartRequest) -> StartResponse:
    """Stop + bootstrap a fresh primordial world (clears staged snapshots)."""
    require_admin(request)
    ok, message = worker.admin_reset(_start_config(req))
    if not ok:
        raise HTTPException(status_code=409, detail=message)
    return StartResponse(ok=True, message=message)


@app.post("/api/admin/world/load")
async def api_admin_world_load(request: Request, req: WorldLoadRequest) -> dict:
    """Restore a historical checkpoint (admin-only world reset)."""
    require_admin(request)
    ok, message = worker.load_world(req.save_id)
    if not ok:
        raise HTTPException(status_code=404, detail=message)
    return {"ok": True, "message": message}


class AvatarSpawnRequest(BaseModel):
    """POST /api/avatar/spawn body — human avatar configuration."""

    custom_api_endpoint: str = ""
    custom_api_key: str = ""
    model_identifier: str = ""
    seed_traits_override: str | None = None
    spawn_position: dict | None = None   # {"x","y"} world metres (camera center)


class AvatarDespawnRequest(BaseModel):
    """POST /api/avatar/despawn body — which avatar to remove."""

    agent_id: str = Field(min_length=1)


@app.post("/api/avatar/spawn")
async def api_avatar_spawn(req: AvatarSpawnRequest) -> dict:
    """Spawn a human-controlled avatar into the running simulation."""
    ok, message, avatar_id = worker.spawn_avatar(req.model_dump())
    if not ok:
        raise HTTPException(status_code=409 if worker.is_running() else 400,
                            detail=message)
    return {"ok": True, "message": message, "avatar_agent_id": avatar_id}


@app.post("/api/avatar/despawn")
async def api_avatar_despawn(req: AvatarDespawnRequest) -> dict:
    """Remove a human avatar from the world."""
    ok, message = worker.despawn_avatar(req.agent_id)
    if not ok:
        raise HTTPException(status_code=404, detail=message)
    return {"ok": True, "message": message}


@app.get("/api/report")
async def api_report() -> Response:
    """Full audit report download (may include debug-only private data when
    the transcript flag was on — REST only, never over WebSocket)."""
    if not worker.report_json:
        raise HTTPException(status_code=404, detail="no report yet — run a simulation first")
    return Response(
        content=worker.report_json,
        media_type="application/json",
        headers={"Content-Disposition": "attachment; filename=smoke_report.json"},
    )


@app.get("/")
async def index_redirect() -> FileResponse:
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


# ------------------------------------------------------------------ websocket
@app.get("/api/agent/{agent_id}/inventory")
async def api_agent_inventory(agent_id: str, request: Request) -> dict:
    """OWNER-ONLY private inventory view.

    Private inventory contents are NEVER sent to spectators over the
    websocket; this dedicated endpoint requires the owner's session token
    (X-Session-Token header) and the user_agents registry must bind the
    agent to the requesting user. Non-owners get 403 regardless of the
    frontend.
    """
    from api.auth.user_store import get_store
    token = request.headers.get("X-Session-Token", "")
    user = get_store().validate_session(token) if token else None
    if user is None:
        raise HTTPException(status_code=403, detail="owner session required")
    if agent_id not in get_store().agents_of_user(user["id"]):
        raise HTTPException(status_code=403,
                            detail="you do not own this agent")
    dump = worker.inspect_agent(agent_id)
    if dump is None:
        raise HTTPException(status_code=404,
                            detail=f"no agent {agent_id} in the world")
    return {"agent_id": agent_id,
            "inventory": dump.get("inventory", []),
            "vitals": dump.get("vitals"),
            "position": dump.get("position")}


@app.post("/api/user/spawn_agent")
async def api_user_spawn_agent(request: Request,
                               req: UserAgentSpawnRequest) -> dict:
    """User spawn-agent modal (character-point trait tuner).

    Auth: valid X-Session-Token required (401). Every validation rule is
    enforced server-side — the frontend point preview is UX only, so a
    tampered payload cannot bypass the 20-point budget.
    """
    from api.auth.user_store import get_store
    token = request.headers.get("X-Session-Token", "")
    user = get_store().validate_session(token) if token else None
    if user is None:
        raise HTTPException(status_code=401, detail="valid session required")

    err = validate_spawn_request(req.agent_name, req.trait_points)
    if err is not None:
        raise HTTPException(status_code=400, detail=err)

    mults = trait_multipliers(req.trait_points)
    name = req.agent_name.strip()
    ok, msg, aid, pos = worker.spawn_user_agent(
        req.world_id, name, mults, owner_id=user["id"])
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    try:
        get_store().record_user_agent(user["id"], aid,
                                      req.world_id or "default",
                                      trait_seed="")
    except Exception:  # noqa: BLE001 — binding must not fail the spawn
        pass
    return {"agent_id": aid, "agent_name": name, "spawn_pos": pos}


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket) -> None:
    await ws.accept()
    clients.add(ws)
    # per-client chunk subscription state (None = full world, backward
    # compatible default for existing clients / e2e harness)
    ws.state.og_chunks = None
    ws.state.og_last_vp = 0.0
    ws.state.og_user_id = None
    try:
        # full public snapshot first, then only incremental deltas
        await ws.send_json(worker.snapshot_message())
        await ws.send_json(StatusMessage(
            status=worker.status, tick=worker.tick,
            ticks_limit=worker.ticks_limit,
            message="connected").model_dump())
        while True:
            text = await ws.receive_text()
            # client → server channel: viewport camera bounds (terrain load
            # for areas the user scrolls to, even when the sim is stopped),
            # chunk-subscription control, and session auth (always-on world:
            # a user's avatars resume LLM inference while they are connected)
            try:
                msg = json.loads(text)
            except json.JSONDecodeError:
                continue
            if not isinstance(msg, dict):
                continue
            mtype = msg.get("type")
            if mtype == "auth" and msg.get("token"):
                from api.auth.user_store import get_store
                user = get_store().validate_session(msg["token"])
                if user is not None:
                    ws.state.og_user_id = user["id"]
                    worker.set_user_connected(user["id"], True)
                continue
            if mtype == "subscribe" and msg.get("full"):
                ws.state.og_chunks = None   # debug: full world
                continue
            if mtype == "viewport":
                bounds = msg.get("bounds") or {}
                from engine.spatial.chunking import (
                    viewport_chunks, VIEWPORT_THROTTLE_SECONDS)
                now = time.time()
                if now - ws.state.og_last_vp >= VIEWPORT_THROTTLE_SECONDS:
                    ws.state.og_chunks = viewport_chunks(bounds)
                    ws.state.og_last_vp = now
                payloads = worker.request_viewport(bounds)
                for payload in payloads:
                    await ws.send_json(payload)
    except WebSocketDisconnect:
        pass
    finally:
        clients.discard(ws)
        # owner session gone → owned avatars go dormant (no LLM calls)
        if ws.state.og_user_id is not None:
            worker.set_user_connected(ws.state.og_user_id, False)


# ────────────────────────────────────────────────────────────────────────────
# Catch-all static mount — registered LAST so /api, /ws, and the index route
# above always win (Starlette matches routes in registration order). index.html
# uses relative asset paths ("style.css", "canvas.js"), which resolve to the
# ROOT when the page is served at "/"; this makes both http://host/ and
# http://host/static/index.html resolve their assets correctly.
app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static-root")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("api.main:app", host="127.0.0.1", port=8000, reload=False)
