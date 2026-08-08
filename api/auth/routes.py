"""Auth / user-portal / researcher-portal API routes (prototype).

No real payment processing: all billing-related fields are schema stubs.
Character-building credits tune spawn-time seed traits only (bounded by the
engine); observation credits gate researcher live chunk monitoring while
completed-run snapshot exports stay free.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from api.auth.plans import (
    CHARACTER_TUNE_COST,
    RESEARCH_PLANS,
    USER_TIERS,
)
from api.auth.user_store import get_store

router = APIRouter(prefix="/api", tags=["auth-portal"])


def _require_user(token: str) -> dict:
    user = get_store().validate_session(token)
    if user is None:
        raise HTTPException(status_code=401, detail="invalid or missing session")
    return user


# ------------------------------------------------------------------- auth
class AuthRequest(BaseModel):
    username: str = Field(min_length=1)
    password: str = Field(min_length=1)


class TokenRequest(BaseModel):
    token: str = Field(min_length=1)


@router.post("/auth/register")
async def auth_register(req: AuthRequest) -> dict:
    ok, message = get_store().register(req.username, req.password)
    if not ok:
        raise HTTPException(status_code=400, detail=message)
    return {"ok": True, "message": message}


@router.post("/auth/login")
async def auth_login(req: AuthRequest) -> dict:
    ok, message, token = get_store().login(req.username, req.password)
    if not ok:
        raise HTTPException(status_code=401, detail=message)
    return {"ok": True, "message": message, "token": token}


@router.post("/auth/logout")
async def auth_logout(req: TokenRequest) -> dict:
    get_store().logout(req.token)
    return {"ok": True, "message": "logged out"}


@router.get("/auth/me")
async def auth_me(token: str = "") -> dict:
    user = _require_user(token)
    tier = USER_TIERS.get(user["tier"], USER_TIERS["free"])
    plan = RESEARCH_PLANS.get(user["research_plan"],
                              RESEARCH_PLANS["research_free"])
    return {
        "username": user["username"],
        "tier": user["tier"],
        "tier_label": tier["label"],
        "research_plan": user["research_plan"],
        "research_plan_label": plan["label"],
        "character_credits": user["character_credits"],
        "observation_credits": user["observation_credits"],
        "concurrent_agents": user["concurrent_agents"],
        "payment": {   # STUB fields only — billing deferred
            "status": user["payment_status"],
            "provider": user["payment_provider"],
            "external_ref": user["payment_external_ref"],
        },
    }


# ------------------------------------------------------------- user portal
class UserAgentSpawnRequest(BaseModel):
    token: str = Field(min_length=1)
    seed_traits_override: str | None = None
    custom_api_endpoint: str = ""
    custom_api_key: str = ""
    model_identifier: str = ""


@router.post("/user/agent/spawn")
async def user_agent_spawn(req: UserAgentSpawnRequest) -> dict:
    """Spawn a user-owned agent into the running world.

    Character-building credits are consumed ONLY when the user tunes
    spawn-time traits (seed_traits_override); tuning never exceeds the
    engine's trait bounds and never modifies alive agents.
    """
    user = _require_user(req.token)
    store = get_store()
    if req.seed_traits_override:
        if user["character_credits"] < CHARACTER_TUNE_COST:
            raise HTTPException(
                status_code=402,
                detail=f"insufficient character-building credits"
                       f" ({CHARACTER_TUNE_COST} required)")
    from api.simulation_worker import _WORKER  # noqa: PLC0415
    ok, message, avatar_id = _WORKER.spawn_avatar({
        "custom_api_endpoint": req.custom_api_endpoint,
        "custom_api_key": req.custom_api_key,
        "model_identifier": req.model_identifier,
        "seed_traits_override": req.seed_traits_override,
    }, owner_id=user["id"])
    if not ok:
        raise HTTPException(status_code=400 if "not running" in message
                            else 500, detail=message)
    if req.seed_traits_override:
        spent = store.spend_character_credits(
            user["id"], CHARACTER_TUNE_COST,
            f"character tuning for agent {avatar_id}")
        if not spent:
            # spawn succeeded but the spend raced — keep the agent, refund
            # the portal view by reporting the stale balance
            pass
    store.record_user_agent(user["id"], avatar_id, f"seed{_WORKER._world.seed}",
                            req.seed_traits_override or "")
    return {"ok": True, "message": message,
            "avatar_agent_id": avatar_id,
            "character_credits_spent": CHARACTER_TUNE_COST
            if req.seed_traits_override else 0}


@router.get("/user/profile")
async def user_profile(token: str = "") -> dict:
    user = _require_user(token)
    return {
        "username": user["username"],
        "tier": user["tier"],
        "character_credits": user["character_credits"],
        "ledger": get_store().ledger(user["id"], "character", limit=20),
    }


@router.get("/user/tiers")
async def user_tiers() -> dict:
    """Tier definitions (character-building credits, agent slots)."""
    return {"tiers": USER_TIERS}


# -------------------------------------------------------- researcher portal
@router.get("/researcher/plans")
async def researcher_plans() -> dict:
    return {"plans": RESEARCH_PLANS}


@router.get("/researcher/worlds")
async def researcher_worlds(token: str = "") -> dict:
    """Available world instances: the running sim + saved snapshots."""
    _require_user(token)
    from api.simulation_worker import _WORKER  # noqa: PLC0415
    return {
        "running": _WORKER.is_running(),
        "tick": _WORKER.tick,
        "world_seed": _WORKER._world.seed if _WORKER._world else None,
        "saves": _WORKER.list_saves(),
    }


class MonitorRequest(BaseModel):
    token: str = Field(min_length=1)
    chunk_keys: list[str] = Field(default_factory=list)


@router.post("/researcher/monitor")
async def researcher_monitor(req: MonitorRequest) -> dict:
    """Select chunks for live observation (bounded by the research plan)."""
    user = _require_user(req.token)
    from api.simulation_worker import _WORKER  # noqa: PLC0415
    world_id = f"seed{_WORKER._world.seed}" if _WORKER._world else "world"
    ok, message = get_store().monitor_chunks(user["id"], world_id,
                                             req.chunk_keys)
    if not ok:
        raise HTTPException(status_code=402, detail=message)
    return {"ok": True, "message": message}


@router.delete("/researcher/monitor")
async def researcher_monitor_clear(req: TokenRequest) -> dict:
    user = _require_user(req.token)
    from api.simulation_worker import _WORKER  # noqa: PLC0415
    world_id = f"seed{_WORKER._world.seed}" if _WORKER._world else "world"
    get_store().clear_monitors(user["id"], world_id)
    return {"ok": True, "message": "monitoring cleared"}


@router.get("/researcher/balance")
async def researcher_balance(token: str = "") -> dict:
    user = _require_user(token)
    plan = RESEARCH_PLANS.get(user["research_plan"],
                              RESEARCH_PLANS["research_free"])
    from api.simulation_worker import _WORKER  # noqa: PLC0415
    world_id = f"seed{_WORKER._world.seed}" if _WORKER._world else "world"
    monitors = [m["chunk_key"] for m in get_store().active_monitors(world_id)
                if m["researcher_id"] == user["id"]]
    return {
        "observation_credits": user["observation_credits"],
        "per_chunk_per_minute_cost": 0 if not plan["can_live_monitor"]
        else 2,
        "max_concurrent_chunks": plan["max_concurrent_chunks"],
        "can_live_monitor": plan["can_live_monitor"],
        "active_monitor_chunks": monitors,
        "snapshot_export_free": plan["snapshot_export"],
    }


@router.get("/researcher/ledger")
async def researcher_ledger(token: str = "") -> dict:
    user = _require_user(token)
    return {"ledger": get_store().ledger(user["id"], "observation", limit=50)}


@router.get("/researcher/chunks")
async def researcher_chunks(token: str = "", bounds: str = "") -> dict:
    """Per-chunk live entity counts for the researcher monitoring grid."""
    user = _require_user(token)
    import json as _json
    try:
        b = _json.loads(bounds) if bounds else None
    except ValueError:
        b = None
    from api.simulation_worker import _WORKER  # noqa: PLC0415
    counts = _WORKER.chunk_entity_counts(b)
    return {"chunks": counts, "world_id":
            f"seed{_WORKER._world.seed}" if _WORKER._world else "world"}


class ExportRequest(BaseModel):
    token: str = Field(min_length=1)
    save_id: str = Field(min_length=1)


@router.post("/researcher/export")
async def researcher_export(req: ExportRequest) -> dict:
    """Export a completed-run snapshot — FREE for every plan (reproducibility
    escape hatch; live observation credits are never required for finished
    runs)."""
    user = _require_user(req.token)
    from api.simulation_worker import _WORKER  # noqa: PLC0415
    if _WORKER.is_running():
        raise HTTPException(status_code=409,
                            detail="export only available for completed runs")
    save_dir = _WORKER.SAVE_DIR
    import gzip
    import os
    path = os.path.join(save_dir, f"{req.save_id}.json.gz")
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="snapshot not found")
    from fastapi.responses import FileResponse
    return FileResponse(path, media_type="application/gzip",
                        filename=f"{req.save_id}.json.gz")
