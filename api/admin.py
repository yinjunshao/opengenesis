"""OpenGenesis admin API — password-protected backend routes.

Guard: every request must carry the `X-Admin-Secret` header matching the
env-var `ADMIN_SECRET` (fallback `OPENGENESIS_ADMIN_SECRET`). When neither
is set, admin routes fail CLOSED (403) — there is no hard-coded secret.

Never mounted/linked from the normal user or researcher UIs; the admin page
(static/admin.html) is reached by manual navigation only.

Routes:
  GET    /api/admin/world/list            — active world instance(s)
  POST   /api/admin/world/reset/{world_id} — reset; optional snapshot_path
  DELETE /api/admin/world/delete/{world_id} — destroy the instance
  GET    /api/admin/user/list             — registered users + agent ids
  DELETE /api/admin/user/delete/{user_id} — delete account + kill agents
  POST   /api/admin/agent/kill/{agent_id} — kill an agent in-world
  GET    /api/admin/agent/inspect/{agent_id} — full agent state dump
  POST   /api/admin/agent/influence/{agent_id} — soft|compel one-tick injection

Every admin action is written to the world event log as `admin.audit`
(immutable; replayable from snapshots). Compel mode is DEBUG ONLY and never
persists past one cognitive tick; it biases the agent's OUTPUT intent only —
simulation physics/resolution layers still apply unchanged.
"""
import hashlib
import os

try:  # optional .env support (ADMIN_SECRET=...); no hard dependency
    from dotenv import load_dotenv  # type: ignore
    load_dotenv()
except ImportError:  # pragma: no cover — env vars work without dotenv
    pass


def _load_env_file() -> None:
    """Minimal stdlib .env loader (no dependency): KEY=VALUE lines at the
    repo root (.env is gitignored). Never overrides real environment
    variables — real env vars win."""
    try:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        path = os.path.join(root, ".env")
        if not os.path.isfile(path):
            return
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, val = line.partition("=")
                key = key.strip()
                if key and key not in os.environ:
                    os.environ[key] = val.strip().strip('"').strip("'")
    except Exception:  # noqa: BLE001 — env loading must never crash the app
        pass


_load_env_file()

from fastapi import APIRouter, HTTPException, Request  # noqa: E402

from api.simulation_worker import _WORKER  # noqa: E402

admin_router = APIRouter()


def admin_secret() -> str:
    """Effective admin secret: env ADMIN_SECRET, else OPENGENESIS_ADMIN_SECRET,
    else '' (fail closed — no hard-coded secrets)."""
    return (os.environ.get("ADMIN_SECRET")
            or os.environ.get("OPENGENESIS_ADMIN_SECRET") or "")


def require_admin(request: Request) -> None:
    """Raise 403 unless the request carries the correct admin secret."""
    expected = admin_secret()
    if not expected or request.headers.get("X-Admin-Secret", "") != expected:
        raise HTTPException(status_code=403,
                            detail="admin secret required (X-Admin-Secret)")


def _world_ref() -> dict | None:
    return _WORKER._world


# ---------------------------------------------------------------- worlds
@admin_router.get("/api/admin/world/list")
async def admin_world_list(request: Request) -> dict:
    require_admin(request)
    return {"worlds": _WORKER.world_list()}


@admin_router.post("/api/admin/world/reset/{world_id}")
async def admin_world_reset(request: Request, world_id: str,
                            body: dict | None = None) -> dict:
    require_admin(request)
    body = body or {}
    snapshot = body.get("snapshot_path") or None
    ok, message = _WORKER.reset_world(world_id, snapshot)
    if not ok:
        raise HTTPException(status_code=409, detail=message)
    return {"ok": True, "message": message}


@admin_router.delete("/api/admin/world/delete/{world_id}")
async def admin_world_delete(request: Request, world_id: str) -> dict:
    require_admin(request)
    ok, message = _WORKER.delete_world(world_id)
    if not ok:
        raise HTTPException(status_code=409, detail=message)
    return {"ok": True, "message": message}


# ---------------------------------------------------------------- users
@admin_router.get("/api/admin/user/list")
async def admin_user_list(request: Request) -> dict:
    require_admin(request)
    from api.auth.user_store import get_store
    return {"users": get_store().list_users()}


@admin_router.delete("/api/admin/user/delete/{user_id}")
async def admin_user_delete(request: Request, user_id: int) -> dict:
    require_admin(request)
    from api.auth.user_store import get_store
    store = get_store()
    agent_ids = store.agents_of_user(user_id)
    for aid in agent_ids:
        _WORKER.kill_agent(aid)
    if not store.delete_user(user_id):
        raise HTTPException(status_code=404, detail=f"no user {user_id}")
    _WORKER._audit("user_delete", agent_id=str(user_id))
    return {"ok": True, "message": f"user {user_id} deleted; "
                                   f"{len(agent_ids)} agent(s) killed"}


# ---------------------------------------------------------------- agents
@admin_router.post("/api/admin/agent/kill/{agent_id}")
async def admin_agent_kill(request: Request, agent_id: str) -> dict:
    require_admin(request)
    ok, message = _WORKER.kill_agent(agent_id)
    if not ok:
        raise HTTPException(status_code=404, detail=message)
    return {"ok": True, "message": message}


@admin_router.get("/api/admin/agent/inspect/{agent_id}")
async def admin_agent_inspect(request: Request, agent_id: str) -> dict:
    require_admin(request)
    dump = _WORKER.inspect_agent(agent_id)
    if dump is None:
        raise HTTPException(status_code=404, detail=f"no agent {agent_id}")
    return dump


@admin_router.post("/api/admin/agent/influence/{agent_id}")
async def admin_agent_influence(request: Request, agent_id: str,
                                body: dict) -> dict:
    require_admin(request)
    mode = str(body.get("mode", "")).strip().lower()
    prompt_text = str(body.get("prompt_text", ""))
    if mode not in ("soft", "compel"):
        raise HTTPException(status_code=400,
                            detail="mode must be 'soft' or 'compel'")
    if not prompt_text.strip():
        raise HTTPException(status_code=400, detail="prompt_text required")
    ok, message = _WORKER.inject_agent_influence(agent_id, mode, prompt_text)
    if not ok:
        raise HTTPException(status_code=404, detail=message)
    return {"ok": True, "message": message,
            "mode": mode,
            "prompt_hash": hashlib.sha256(prompt_text.encode()).hexdigest()[:16]}
