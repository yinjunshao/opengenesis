"""Chunk-based spatial streaming subsystem.

World coordinates map to a fixed chunk grid (CHUNK_SIZE metres per side).
WebSocket clients subscribe to a SET of chunks derived from their camera
viewport; the broadcaster culls entities outside those chunks from the
client payload. The server retains the FULL world state unchanged — this is
pure wire/render culling.

- CHUNK_SIZE = 120.0 m (tunable via `chunking.CHUNK_SIZE`).
- chunk ids are (cx, cy) tuples; JSON-safe keys are "cx_cy" strings.
- A client that never subscribes (default) receives the FULL payload —
  backward compatible with existing clients / the e2e harness.
"""
from __future__ import annotations

import math
from typing import Dict, Iterable, List, Optional, Set, Tuple

#: chunk side length in metres (tunable config for the spatial grid)
CHUNK_SIZE = 120.0
#: extra ring of chunks subscribed around the viewport (smooth panning)
MARGIN_CHUNKS = 1
#: minimum seconds between viewport subscription updates (abuse throttle)
VIEWPORT_THROTTLE_SECONDS = 0.25


def chunk_coords(x: float, y: float) -> Tuple[int, int]:
    """World metres → chunk grid coordinates (floor division)."""
    return (math.floor(float(x) / CHUNK_SIZE),
            math.floor(float(y) / CHUNK_SIZE))


def chunk_key(cx: int, cy: int) -> str:
    """JSON-safe chunk id."""
    return f"{cx}_{cy}"


def chunk_key_for(x: float, y: float) -> str:
    cx, cy = chunk_coords(x, y)
    return chunk_key(cx, cy)


def viewport_chunks(bounds: Optional[dict], margin: int = MARGIN_CHUNKS,
                    ) -> Set[str]:
    """All chunk keys intersecting a viewport bounds dict.

    bounds: {"minX"/"xmin", "maxX"/"xmax", "minY"/"ymin", "maxY"/"ymax"}
    (any casing / key naming accepted). Returns an empty set for missing
    bounds (callers treat empty as 'no subscription').
    """
    if not bounds:
        return set()
    try:
        def _g(*keys, default: float) -> float:
            for k in keys:
                if k in bounds and bounds.get(k) is not None:
                    try:
                        return float(bounds.get(k))
                    except (TypeError, ValueError):
                        continue
            return default

        min_x = _g("minX", "xmin", "min_x", default=0.0)
        max_x = _g("maxX", "xmax", "max_x", default=min_x + 1.0)
        min_y = _g("minY", "ymin", "min_y", default=0.0)
        max_y = _g("maxY", "ymax", "max_y", default=min_y + 1.0)
    except (TypeError, ValueError):
        return set()
    if max_x < min_x or max_y < min_y:
        return set()
    c0 = chunk_coords(min_x, min_y)
    c1 = chunk_coords(max_x, max_y)
    out: Set[str] = set()
    for cx in range(c0[0] - margin, c1[0] + margin + 1):
        for cy in range(c0[1] - margin, c1[1] + margin + 1):
            out.add(chunk_key(cx, cy))
    return out


def _entity_chunk(entity: dict) -> Optional[str]:
    """Chunk key for an entity wire dict (tolerant of common shapes)."""
    try:
        if isinstance(entity, dict):
            pos = entity.get("position")
            if isinstance(pos, dict) and "x" in pos:
                return chunk_key_for(float(pos.get("x", 0.0)),
                                     float(pos.get("y", 0.0)))
            center = entity.get("center")
            if isinstance(center, dict) and "x" in center:
                return chunk_key_for(float(center.get("x", 0.0)),
                                     float(center.get("y", 0.0)))
            if "x" in entity and "y" in entity:
                return chunk_key_for(float(entity.get("x", 0.0)),
                                     float(entity.get("y", 0.0)))
    except (TypeError, ValueError):
        pass
    return None


def cull_payload(payload: dict, chunks: Set[str]) -> dict:
    """Return a shallow copy of `payload` with entity lists culled to the
    subscribed chunk set. Fields without positions (events, status, tick…)
    and unknown entity kinds pass through untouched."""
    if not chunks:
        return payload  # no subscription → full payload
    out = dict(payload)
    for field in ("agents", "objects", "structures", "fauna", "hazards",
                  "landmarks", "natives"):
        items = out.get(field)
        if not isinstance(items, list):
            continue
        kept = [e for e in items
                if isinstance(e, dict) and _entity_chunk(e) in chunks]
        out[field] = kept
    # terrain chunks carry explicit cx/cy grid coords
    terrain = out.get("terrain")
    if isinstance(terrain, list):
        kept = [t for t in terrain
                if isinstance(t, dict)
                and chunk_key(int(t.get("cx", 0)), int(t.get("cy", 0)))
                in chunks]
        out["terrain"] = kept
    return out


def entity_counts_by_chunk(items: Iterable[dict]) -> Dict[str, int]:
    """Chunk key → entity count (for researcher monitoring dashboards)."""
    counts: Dict[str, int] = {}
    for e in items:
        if isinstance(e, dict):
            c = _entity_chunk(e)
            if c is not None:
                counts[c] = counts.get(c, 0) + 1
    return counts
