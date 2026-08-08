"""Plan / tier definitions for the auth + credit subsystems.

Payment-related fields are STUBS only — no real billing integration in this
iteration (schema + bookkeeping + UI stubs; gateway wiring deferred).
"""

# ---------------------------------------------------------- research plans
#: observation credit cost per monitored chunk per simulated minute
PER_CHUNK_PER_MINUTE_COST = 2

RESEARCH_PLANS = {
    "research_free": {
        "label": "Research-Free",
        "can_live_monitor": False,
        "observation_refill": 0,
        "max_concurrent_chunks": 0,
        "snapshot_export": True,       # completed-run snapshots always free
        "event_log_depth": "summary",
    },
    "research_standard": {
        "label": "Research-Standard",
        "can_live_monitor": True,
        "observation_refill": 120,     # periodic refill (simulated minutes)
        "max_concurrent_chunks": 8,
        "snapshot_export": True,
        "event_log_depth": "extended",
    },
    "research_pro": {
        "label": "Research-Pro",
        "can_live_monitor": True,
        "observation_refill": 480,
        "max_concurrent_chunks": 32,
        "snapshot_export": True,
        "event_log_depth": "full",
    },
}

# ------------------------------------------------------------- user tiers
#: character-building credits — spent ONLY at agent spawn time to tune
#: seed-derived congenital traits (never modifies alive agents; all traits
#: stay within engine-defined bounds — no god-mode).
CHARACTER_TUNE_COST = 2

USER_TIERS = {
    "free": {
        "label": "Free",
        "character_credits_pool": 6,      # per new agent spawn budget
        "concurrent_agents": 1,
        "private_worlds": False,
    },
    "basic": {
        "label": "Tier-Basic",
        "character_credits_pool": 12,
        "concurrent_agents": 3,
        "private_worlds": False,
    },
    "extended": {
        "label": "Tier-Extended",
        "character_credits_pool": 30,
        "concurrent_agents": 6,
        "private_worlds": True,           # reserved isolated world instances
    },
}
