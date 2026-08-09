"""Human-controlled avatar injection subsystem.

Humans spawn as REGULAR agents inside the OpenGenesis simulation:
- The avatar re-uses the existing Agent / BrainSocket architecture 100%
  (same AgentLifecycle, same resolvers, same perception/vitals/hazard/
  group/inventory mechanics) — NO god-mode privileges.
- The avatar can bring its own API credentials (custom endpoint + key +
  model); falls back to the world default brain config when omitted.
- Seed-derived congenital traits by default; optional seed_traits_override
  for a custom deterministic trait seed.
- Despawn works manually, or automatically when the avatar dies in-sim.
"""
from __future__ import annotations

import hashlib
import re
import uuid
from typing import Optional

from pydantic import BaseModel, Field

_HEX_SEED_RE = re.compile(r"^[0-9a-fA-F]{8,}$")


class HumanAvatarConfig(BaseModel, extra="forbid"):
    """Spawn parameters for a human-controlled avatar agent."""

    custom_api_endpoint: str = ""
    custom_api_key: str = ""
    model_identifier: str = ""
    name: str = ""   # user-given agent name (spawn-agent modal)
    seed_traits_override: Optional[str] = Field(
        default=None, description="hex seed (>=8 chars) for deterministic "
                                  "congenital traits; None = seed-derived")


def _avatar_seed_hex(world, avatar_id: str, override: Optional[str]) -> str:
    """Deterministic trait seed: override when valid, else derived from
    (world seed, avatar id) — same seed reproduces the same traits."""
    if override and _HEX_SEED_RE.match(override):
        return override.strip().lower()
    try:
        seed = int(getattr(world, "seed", 0))
        h = hashlib.md5(f"{seed}|avatar|{avatar_id}".encode()).hexdigest()
        return h[:16]
    except Exception:  # noqa: BLE001
        return "deadbeef00"


def spawn_human_avatar(world, config: HumanAvatarConfig,
                       agent_id: Optional[str] = None) -> str:
    """Create the avatar lifecycle on `world`; returns the avatar agent_id.

    The avatar is NOT yet inside any tick loop — the caller (simulation
    worker / harness) appends the created lifecycle to the running agent
    pool so it ticks on every subsequent tick like any native agent.
    """
    from wrapper.lifecycle import create_agent
    from wrapper.schemas import BrainSocketConfig, MemoryConfig, \
        PromptBudgetConfig

    avatar_id = agent_id or f"avatar_{uuid.uuid4().hex[:6]}"
    # custom credentials win; otherwise fall back to the world default brain
    brain_cfg = None
    if config.custom_api_endpoint and config.custom_api_key:
        from wrapper.brain_socket import _obscure
        brain_cfg = BrainSocketConfig(
            brain_type="remote_api",
            endpoint_url=config.custom_api_endpoint,
            api_key_encrypted=_obscure(config.custom_api_key),
            model_identifier=config.model_identifier or "",
            generation_params={"temperature": 0.7, "max_tokens": 256},
            remote_request_timeout_seconds=30.0,
        )
    else:
        brain_cfg = getattr(world, "_avatar_default_brain", None)

    life = create_agent(
        agent_id=avatar_id, world=world, brain_cfg=brain_cfg,
        seed_hex=_avatar_seed_hex(world, avatar_id,
                                  config.seed_traits_override),
        memory_config=MemoryConfig(),
        prompt_budget=PromptBudgetConfig())
    if config.name:
        life.agent_name = config.name
    lives = getattr(world, "_avatar_lives", None)
    if lives is None:
        lives = {}
        world._avatar_lives = lives
    lives[avatar_id] = life
    return avatar_id


def despawn_human_avatar(world, agent_id: str) -> bool:
    """Remove an avatar from the world (manual despawn).

    Cleans up its public registration and pathogen/fauna system membership
    exactly like the death path; returns True when an avatar was removed.
    The caller drops the lifecycle from its own agent pool.
    """
    lives = getattr(world, "_avatar_lives", None) or {}
    life = lives.pop(agent_id, None)
    if life is None:
        return False
    try:
        ctx = getattr(life, "_context", None)
        if ctx is not None:
            ctx.agents_public.pop(agent_id, None)
        p_sys = getattr(world, "_pathogen_system", None)
        if p_sys is not None:
            p_sys.unregister(agent_id)
        f_sys = getattr(world, "_fauna_system", None)
        if f_sys is not None:
            f_sys.unregister(agent_id)
        life._is_alive = False
        life.runtime.alive = False
    except Exception:  # noqa: BLE001
        pass
    return True
