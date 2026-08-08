"""Unit tests for the chunk-based spatial streaming subsystem.

Run from the repo root:  python tests/test_chunking.py
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "engine"))
sys.path.insert(0, ROOT)

PASS, FAIL = [], []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))


from engine.spatial.chunking import (
    CHUNK_SIZE, chunk_coords, chunk_key, chunk_key_for, viewport_chunks,
    cull_payload, entity_counts_by_chunk,
)

# ── C1: chunk coordinates ──
print("C1. chunk coordinate mapping")
check("CHUNK_SIZE = 120", CHUNK_SIZE == 120.0)
check("origin maps to chunk 0_0",
      chunk_key_for(10.0, 10.0) == "0_0")
check("boundary maps to the next chunk (floor division)",
      chunk_key_for(120.0, 0.0) == "1_0" and chunk_key_for(119.9, -0.1) == "0_-1")
check("coords/key round-trip",
      chunk_coords(340.0, 250.0) == (2, 2)
      and chunk_key(2, 2) == "2_2")

# ── C2: viewport → chunk set ──
print("C2. viewport→chunks")
# a viewport ending just before the 240 m boundary covers chunks 0..1
chunks = viewport_chunks({"minX": 0, "maxX": 239.9, "minY": 0, "maxY": 239.9},
                         margin=0)
check("2x2 viewport → 4 chunks (no margin)",
      chunks == {"0_0", "0_1", "1_0", "1_1"}, str(sorted(chunks)))
chunks_m = viewport_chunks({"minX": 0, "maxX": 239.9, "minY": 0,
                            "maxY": 239.9}, margin=1)
check("margin=1 expands to 16 chunks",
      len(chunks_m) == 16 and {"0_0", "1_1", "-1_-1", "2_2"} <= chunks_m)
check("empty/missing bounds → empty set",
      viewport_chunks(None) == set() and viewport_chunks({}) == set())
check("inverted bounds → empty set",
      viewport_chunks({"minX": 240, "maxX": 0, "minY": 0, "maxY": 240}) == set())

# ── C3: payload culling ──
print("C3. per-client payload culling")
payload = {
    "tick": 5,
    "events": [{"tick": 5, "event_type": "x"}],
    "agents": [
        {"agent_id": "a1", "position": {"x": 10, "y": 10}},   # chunk 0_0
        {"agent_id": "a2", "position": {"x": 400, "y": 10}},  # chunk 3_0
    ],
    "objects": [
        {"uid": "o1", "position": {"x": 10, "y": 10}},
        {"uid": "o2", "position": {"x": 500, "y": 500}},
    ],
    "structures": [
        {"uid": "s1", "x": 5, "y": 5},
        {"uid": "s2", "x": 999, "y": 999},
    ],
    "fauna": [
        {"fauna_id": "f1", "x": 10, "y": 10},
        {"fauna_id": "f2", "x": 999, "y": 999},
    ],
    "hazards": [
        {"hazard_id": "h1", "center": {"x": 10, "y": 10}},
        {"hazard_id": "h2", "center": {"x": 999, "y": 999}},
    ],
    "terrain": [
        {"cx": 0, "cy": 0}, {"cx": 9, "cy": 9},
    ],
}
culled = cull_payload(payload, {"0_0"})
check("agents culled to subscribed chunk",
      [a["agent_id"] for a in culled["agents"]] == ["a1"])
check("objects/structures culled", len(culled["objects"]) == 1
      and len(culled["structures"]) == 1)
check("fauna/hazards culled", len(culled["fauna"]) == 1
      and len(culled["hazards"]) == 1)
check("terrain culled by cx/cy", len(culled["terrain"]) == 1
      and culled["terrain"][0]["cx"] == 0)
check("non-entity fields untouched",
      culled["tick"] == 5 and len(culled["events"]) == 1)
check("no subscription → full payload (backward compatible)",
      cull_payload(payload, set()) is payload)
check("original payload not mutated", len(payload["agents"]) == 2)

# ── C4: entity counts per chunk ──
print("C4. per-chunk entity counts")
counts = entity_counts_by_chunk(payload["agents"] + payload["objects"]
                                + payload["fauna"])
check("counts aggregate by chunk",
      counts.get("0_0") == 3 and counts.get("3_0") == 1
      and counts.get("4_4") == 1, str(counts))

print(f"\n=== {len(PASS)} passed, {len(FAIL)} failed ===")
if FAIL:
    print("FAILED:", FAIL)
    sys.exit(1)
