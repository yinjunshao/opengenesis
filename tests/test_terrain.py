"""Unit tests for the chunked procedural terrain system.

Run from the repo root:  python tests/test_terrain.py
"""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENGINE = os.path.join(ROOT, "engine")
sys.path.insert(0, ENGINE)

PASS, FAIL = [], []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))


def test_lazy_infinite_generation():
    print("\nT1 lazy infinite chunk generation (no hard world boundary)")
    from spatial.terrain import TerrainChunkSystem

    t = TerrainChunkSystem(seed=7)
    z0 = t.ground_z(0.0, 0.0)
    check("ground_z at origin", isinstance(z0, float) and z0 >= 0.0, str(z0))
    # far-away chunks (beyond any world bounds) generate lazily
    far = t.ground_z(5000.0, -3200.0)
    check("far chunk generates (infinite world)", isinstance(far, float) and far >= 0.0,
          str(far))
    check("chunks materialize on demand", t.loaded_chunk_count() >= 2,
          str(t.loaded_chunk_count()))
    # heights in a sane band
    zs = [t.ground_z(x * 40.0, y * 40.0) for x in range(4) for y in range(4)]
    check("heights within sane band", all(0.0 <= z <= 80.0 for z in zs),
          f"{min(zs):.1f}..{max(zs):.1f}")
    # nearby points are continuous (no cliffs between adjacent samples)
    a, b = t.ground_z(10.0, 10.0), t.ground_z(11.0, 10.0)
    check("neighbouring points continuous", abs(a - b) < 5.0, f"{a} vs {b}")


def test_determinism():
    print("\nT2 determinism (same seed → same terrain; different seed → different)")
    from spatial.terrain import TerrainChunkSystem

    t1 = TerrainChunkSystem(seed=7)
    t2 = TerrainChunkSystem(seed=7)
    t3 = TerrainChunkSystem(seed=99)
    pts = [(12.3, 45.6), (-8.0, 130.0), (255.5, 12.1), (999.0, -55.0)]
    same = all(t1.ground_z(x, y) == t2.ground_z(x, y) for x, y in pts)
    check("same seed reproduces heights", same)
    diff = any(t1.ground_z(x, y) != t3.ground_z(x, y) for x, y in pts)
    check("different seed differs", diff)


def test_disk_persistence():
    print("\nT3 disk persistence (chunks survive a fresh system instance)")
    from spatial.terrain import TerrainChunkSystem

    d = tempfile.mkdtemp(prefix="og_ter_")
    t1 = TerrainChunkSystem(seed=7, cache_dir=d)
    probe = [(10.0, 10.0), (70.0, 70.0), (140.0, 5.0)]
    expected = [t1.ground_z(x, y) for x, y in probe]
    check("chunks generated", t1.generated_count > 0, str(t1.generated_count))
    t1.flush_all()
    # fresh instance reads from disk (no regeneration)
    t2 = TerrainChunkSystem(seed=7, cache_dir=d)
    got = [t2.ground_z(x, y) for x, y in probe]
    check("loaded from disk", t2.loaded_from_disk > 0, str(t2.loaded_from_disk))
    check("disk values match", got == expected, str(got))
    # seed mismatch → regenerate
    t3 = TerrainChunkSystem(seed=5, cache_dir=d)
    t3.ground_z(10.0, 10.0)
    check("wrong seed ignored (regenerated)", t3.loaded_from_disk == 0)


def test_purge():
    print("\nT4 unloaded-chunk purging (stale chunks dropped from memory)")
    from spatial.terrain import TerrainChunkSystem

    t = TerrainChunkSystem(seed=7)
    for x in range(0, 800, 64):
        for y in range(0, 600, 64):
            t.ground_z(x + 1, y + 1)
    before = t.loaded_chunk_count()
    check("many chunks loaded", before > 10, str(before))
    # simulate staleness: mark all but one chunk as accessed long ago
    import time
    for key in t._access:
        t._access[key] = time.monotonic() - 120.0
    t._access[(0, 0)] = time.monotonic()
    t._purge()
    after = t.loaded_chunk_count()
    check("stale chunks purged", after < before, f"{before} -> {after}")
    # purged chunk regenerates on demand (still deterministic)
    z = t.ground_z(100.0, 100.0)
    check("purged chunk regenerates", isinstance(z, float) and z >= 0.0, str(z))


def main():
    test_lazy_infinite_generation()
    test_determinism()
    test_disk_persistence()
    test_purge()
    print(f"\n=== {len(PASS)} passed, {len(FAIL)} failed ===")
    if FAIL:
        print("FAILED:", FAIL)
        sys.exit(1)
    print("ALL GREEN")


if __name__ == "__main__":
    main()
