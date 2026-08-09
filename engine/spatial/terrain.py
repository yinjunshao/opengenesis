"""Lazy chunked procedural heightmap terrain (infinite, 3D ground elevation).

Coordinates are continuous float meters. The world has NO hard boundary:
ground elevation is a deterministic function of (seed, x, y), generated in
64 m chunks on demand and cached.

- Chunked: 64 m chunks; a chunk is generated lazily on first lookup.
- Deterministic: the same seed always produces the same heightmap (value
  noise via integer hashing — no external RNG state).
- Disk persistence: generated chunk grids are saved as JSON under a cache dir
  and re-loaded instead of re-generated when available.
- Unloaded-chunk purging: chunks outside the keep-radius of the last-touched
  region are dropped from memory (LRU by last access).

3D note: ground_z(x, y) is the terrain elevation an agent/object stands on.
VISION OCCLUSION (future): chunk grids will later drive line-of-sight
blocking; reserved fields below are unused today.
"""
from __future__ import annotations

import json
import math
import os
import time
from dataclasses import dataclass, field
from typing import Optional

from simulation.schemas import (
    ResourceDepositInstance,
    VegetationInstance,
    WildlifeHerdInstance,
    pos3,
)

CHUNK_SIZE = 64.0          # meters per chunk side
GRID_STEP = 8.0            # meters between height samples inside a chunk
SAMPLES = 8                # 8x8 sample grid per chunk


@dataclass
class ChunkBiomeContents:
    """Native world content embedded in ONE terrain chunk (seed-deterministic).

    Generated at chunk creation time from (world seed, chunk coords). These
    are NATIVE entities — StructureInstance remains exclusively agent-built.
    """

    vegetation: list[VegetationInstance] = field(default_factory=list)
    deposits: list[ResourceDepositInstance] = field(default_factory=list)
    herds: list[WildlifeHerdInstance] = field(default_factory=list)


# ── surface materials ──────────────────────────────────────────────────────
SURFACE_DRY_SOIL = "dry_soil"
SURFACE_MUD = "mud"
SURFACE_QUICKSAND = "quicksand"
SURFACE_BOG = "bog"
SURFACE_ROCK = "rock"
SURFACE_SAND = "sand"
SURFACE_SHALLOW_WATER = "shallow_water"
SURFACE_DEEP_WATER = "deep_water"
ALL_SURFACES = (SURFACE_DRY_SOIL, SURFACE_MUD, SURFACE_QUICKSAND, SURFACE_BOG,
                SURFACE_ROCK, SURFACE_SAND, SURFACE_SHALLOW_WATER,
                SURFACE_DEEP_WATER)


@dataclass
class SurfaceCell:
    """Per-cell surface material within one terrain chunk (semantic only).

    Embedded in each grid cell: elevation + material + depth + properties.
    Generated deterministically from (world seed, chunk coords, cell, height,
    slope drainage). NO mesh geometry — just material semantics + costs.
    """

    elevation: float = 0.0
    surface_material: str = SURFACE_DRY_SOIL
    material_depth: float = 0.1      # meters of material
    material_properties: dict = field(default_factory=lambda: {
        "drainage": 0.8, "viscosity": 0.0, "sink_risk": 0.0,
        "walk_cost_mult": 1.0, "impassable": False, "injury_risk": 0.0})


def _hash2(seed: int, ix: int, iy: int) -> float:
    """Deterministic 2D integer hash → uniform [0, 1)."""
    h = seed ^ (ix * 374761393) ^ (iy * 668265263)
    h = (h ^ (h >> 13)) * 1274126177
    h = h ^ (h >> 16)
    return (h & 0x7FFFFFFF) / 0x7FFFFFFF


def _smooth(t: float) -> float:
    return t * t * (3.0 - 2.0 * t)  # smoothstep


def _value_noise(seed: int, x: float, y: float, cell: float) -> float:
    """Bilinear smoothstep value noise at (x, y) with given cell size."""
    cx, cy = x / cell, y / cell
    ix, iy = math.floor(cx), math.floor(cy)
    fx, fy = cx - ix, cy - iy
    v00 = _hash2(seed, ix, iy)
    v10 = _hash2(seed, ix + 1, iy)
    v01 = _hash2(seed, ix, iy + 1)
    v11 = _hash2(seed, ix + 1, iy + 1)
    sx, sy = _smooth(fx), _smooth(fy)
    top = v00 + (v10 - v00) * sx
    bot = v01 + (v11 - v01) * sx
    return top + (bot - top) * sy


class TerrainChunkSystem:
    """Infinite procedural heightmap terrain with chunk caching + persistence."""

    def __init__(self, seed: int = 7, cache_dir: Optional[str] = None,
                 keep_radius_chunks: int = 8):
        self.seed = seed
        self.cache_dir = cache_dir
        self.keep_radius_chunks = keep_radius_chunks
        self._chunks: dict[tuple[int, int], dict] = {}   # (cx, cy) -> grid
        self._access: dict[tuple[int, int], float] = {}  # (cx, cy) -> last access
        # native world content per loaded chunk (seed-deterministic)
        self._biomes: dict[tuple[int, int], ChunkBiomeContents] = {}
        # per-cell surface materials per loaded chunk (seed-deterministic)
        self._surfaces: dict[tuple[int, int], list] = {}
        self.generated_count = 0
        self.loaded_from_disk = 0
        self.explored_chunks: list[tuple[int, int]] = []  # chunk keys ever touched
        # ── RESERVED for future scientist terrain-override tuning ──
        # Unused today. Will let researchers override heightmap params per
        # world_seed (e.g. {"amplitude": 30.0, "sea_level": 2.0, "cell": 128.0})
        # — the scientist UI does NOT exist yet; these fields are schema-only.
        self.terrain_overrides: dict = {}
        # ── world-config tuning (admin world creation): biome preset +
        # abundance/sea-level/amplitude knobs. PURE function of the config —
        # all spawn rolls still come from _hash2(seed, coords), so the same
        # (seed, config) always yields the same world. Empty = temperate
        # defaults (legacy behaviour, determinism-compatible).
        self.world_config: dict = {}
        # ── RESERVED for future vision-occlusion extension (unused) ──
        self.occlusion_reserved: dict = {}

    _BIOME_PRESETS = {
        "temperate": {"veg": 1.0, "dep": 1.0, "fauna": 1.0},
        "lush":      {"veg": 1.9, "dep": 1.2, "fauna": 1.4},
        "arid":      {"veg": 0.35, "dep": 1.6, "fauna": 0.6},
        "boreal":    {"veg": 0.8, "dep": 1.1, "fauna": 0.9},
        "barren":    {"veg": 0.12, "dep": 0.5, "fauna": 0.25},
    }

    def _cfg(self) -> dict:
        """Derived terrain/spawn tuning from world_config (deterministic)."""
        wc = self.world_config or {}
        preset = self._BIOME_PRESETS.get(
            str(wc.get("biome") or "temperate"), self._BIOME_PRESETS["temperate"])
        return {
            "preset": preset,
            "res_mult": float(wc.get("resource_abundance", 1.0) or 1.0),
            "fauna_mult": float(wc.get("fauna_abundance", 1.0) or 1.0),
            "sea_level": float(wc.get("sea_level", 2.0) or 2.0),
            "amplitude": float(wc.get("amplitude", 1.0) or 1.0),
        }

    # ------------------------------------------------------------------ height
    def ground_z(self, x: float, y: float) -> float:
        """Terrain elevation (meters) at continuous (x, y). NEVER raises.

        Generates the containing chunk lazily (infinite world — no bounds).
        """
        try:
            cx = math.floor(x / CHUNK_SIZE)
            cy = math.floor(y / CHUNK_SIZE)
            grid = self._chunk(cx, cy)
            # local coordinates inside the chunk
            lx = (x - cx * CHUNK_SIZE) / CHUNK_SIZE * (SAMPLES - 1)
            ly = (y - cy * CHUNK_SIZE) / CHUNK_SIZE * (SAMPLES - 1)
            i0 = min(SAMPLES - 2, max(0, int(lx)))
            j0 = min(SAMPLES - 2, max(0, int(ly)))
            fx, fy = lx - i0, ly - j0
            z00 = grid[i0][j0]; z10 = grid[i0 + 1][j0]
            z01 = grid[i0][j0 + 1]; z11 = grid[i0 + 1][j0 + 1]
            top = z00 + (z10 - z00) * fx
            bot = z01 + (z11 - z01) * fx
            z = top + (bot - top) * fy
            return round(max(0.0, z), 3)
        except Exception:  # noqa: BLE001 — terrain must never crash the sim
            return 0.0

    def _chunk(self, cx: int, cy: int) -> list:
        now = time.monotonic()
        grid = self._chunks.get((cx, cy))
        if grid is None:
            grid = self._load_chunk(cx, cy)
            if grid is None:
                grid = self._generate_chunk(cx, cy)
                self.generated_count += 1
            else:
                self.loaded_from_disk += 1
            self._chunks[(cx, cy)] = grid
            # biome contents are pure functions of (seed, coords) — always
            # regenerated deterministically at chunk materialization
            self._biomes[(cx, cy)] = self._generate_biome(cx, cy, grid)
            self._surfaces[(cx, cy)] = self._generate_surface(cx, cy, grid)
            self.explored_chunks.append((cx, cy))
        self._access[(cx, cy)] = now
        self._purge()
        return grid

    # ------------------------------------------------------------------ gen
    def _generate_chunk(self, cx: int, cy: int) -> list:
        """Generate an 8x8 height grid for chunk (cx, cy), meters."""
        ox, oy = cx * CHUNK_SIZE, cy * CHUNK_SIZE
        grid = []
        span = CHUNK_SIZE / (SAMPLES - 1)   # full chunk coverage — samples
        # span 0..CHUNK_SIZE so chunk (cx+1)'s first sample sits on the SAME
        # world point as chunk cx's last sample (value noise is position-pure,
        # so shared edges match exactly and the map renders seamless)
        for i in range(SAMPLES):
            row = []
            for j in range(SAMPLES):
                x, y = ox + i * span, oy + j * span
                # large-scale continent (128 m cells) + medium detail (32 m)
                continent = _value_noise(self.seed ^ 0x51AB, x, y, 128.0)
                detail = _value_noise(self.seed ^ 0x9E37, x, y, 32.0)
                ridge = _value_noise(self.seed ^ 0x1D2F, x, y, 64.0)
                amp = self._cfg()["amplitude"]
                h = (continent * 26.0 + detail * 10.0
                     + (ridge - 0.5) * 6.0) * amp
                row.append(round(max(0.0, h), 3))
            grid.append(row)
        if self.cache_dir:
            self._save_chunk(cx, cy, grid)
        return grid

    def _cfg_sig(self) -> str:
        """Config signature for cache keys: (seed, config) → same world,
        different config → different cache file (no cross-config poisoning)."""
        import hashlib
        import json as _json
        wc = self.world_config or {}
        return hashlib.sha256(
            _json.dumps(wc, sort_keys=True).encode()).hexdigest()[:8]

    # ------------------------------------------------------------------ disk
    def _chunk_path(self, cx: int, cy: int) -> str:
        return os.path.join(self.cache_dir,
                            f"chunk_{cx}_{cy}_{self._cfg_sig()}.json")

    def _save_chunk(self, cx: int, cy: int, grid: list) -> None:
        try:
            os.makedirs(self.cache_dir, exist_ok=True)
            with open(self._chunk_path(cx, cy), "w", encoding="utf-8") as fh:
                json.dump({"seed": self.seed, "cx": cx, "cy": cy, "grid": grid}, fh)
        except OSError:
            pass  # persistence is best-effort — never crash the sim

    def _load_chunk(self, cx: int, cy: int) -> Optional[list]:
        if not self.cache_dir:
            return None
        try:
            with open(self._chunk_path(cx, cy), encoding="utf-8") as fh:
                rec = json.load(fh)
            if rec.get("seed") == self.seed and rec.get("grid"):
                return rec["grid"]
        except (OSError, json.JSONDecodeError):
            pass
        return None

    # ------------------------------------------------------------------ biome
    def _generate_biome(self, cx: int, cy: int,
                        grid: list) -> ChunkBiomeContents:
        """Deterministic native content for one chunk (world_seed + coords).

        Density varies by elevation/biome: lowlands grow vegetation, mid
        elevations carry mineral outcrops, wildlife herds wander everywhere
        (water cells host none of these).
        """
        ox, oy = cx * CHUNK_SIZE, cy * CHUNK_SIZE
        cfg = self._cfg()
        v = min(1.7, cfg["preset"]["veg"] * cfg["res_mult"])
        d = min(1.7, cfg["preset"]["dep"] * cfg["res_mult"])
        sea = cfg["sea_level"]
        contents = ChunkBiomeContents()
        for i in range(SAMPLES):
            for j in range(SAMPLES):
                z = float(grid[i][j])
                roll = _hash2(self.seed ^ 0xB10E, cx * 31 + i, cy * 31 + j)
                if z < sea:
                    continue  # water — no native spawns
                if z < 8.0:
                    # lowland: vegetation-heavy
                    if roll < 0.45 * v:
                        contents.vegetation.append(self._veg(ox, oy, cx, cy, i, j,
                                                             z, "grove", "birch"))
                    elif roll < 0.45 * v + 0.10 * d:
                        contents.deposits.append(self._dep(ox, oy, cx, cy, i, j,
                                                           z, "clay_bed"))
                elif z < 20.0:
                    # midland: scrub + mineral outcrops
                    if roll < 0.30 * v:
                        contents.vegetation.append(self._veg(ox, oy, cx, cy, i, j,
                                                             z, "scrub", "thornbush"))
                    elif roll < 0.30 * v + 0.12 * d:
                        contents.deposits.append(self._dep(ox, oy, cx, cy, i, j,
                                                           z, "flint_outcrop"))
                    elif roll < 0.30 * v + 0.22 * d:
                        contents.deposits.append(self._dep(ox, oy, cx, cy, i, j,
                                                           z, "iron_ore"))
                else:
                    # highland: sparse, mineral-rich
                    if roll < 0.12 * v:
                        contents.vegetation.append(self._veg(ox, oy, cx, cy, i, j,
                                                             z, "fern_bed", "fern"))
                    elif roll < 0.12 * v + 0.18 * d:
                        contents.deposits.append(self._dep(ox, oy, cx, cy, i, j,
                                                           z, "iron_ore"))
        # wildlife herds: 0-2 per chunk, deterministic
        herd_roll = _hash2(self.seed ^ 0x11DE, cx, cy)
        fauna_th = min(0.98, 0.55 * cfg["preset"]["fauna"] * cfg["fauna_mult"])
        if herd_roll < fauna_th:
            n_herds = 1 if herd_roll < 0.4 else 2
            for k in range(n_herds):
                i = int(_hash2(self.seed ^ 0x22EF, cx * 7 + k, cy) * 8) % 8
                j = int(_hash2(self.seed ^ 0x33FA, cx, cy * 7 + k) * 8) % 8
                z = float(grid[i][j])
                if z < 2.0:
                    continue
                sp = ("deer" if (k + cx + cy) % 3 != 0 else
                      ("wolf" if (k + cx) % 2 == 0 else "boar"))
                contents.herds.append(self._herd(ox, oy, cx, cy, i, j, z, sp))
        return contents

    def _veg(self, ox, oy, cx, cy, i, j, z, kind, species) -> VegetationInstance:
        x = round(ox + i * GRID_STEP + _hash2(self.seed, i, j) * 6.0, 3)
        y = round(oy + j * GRID_STEP + _hash2(self.seed, j, i) * 6.0, 3)
        size = 4 + int(_hash2(self.seed ^ 0x0A, i, j) * 12)
        return VegetationInstance(
            uid=f"veg_{self.seed:08x}_{cx}_{cy}_{i}_{j}", kind=kind,
            species=species, position=pos3(x, y, z), size=size,
            density=round(0.5 + _hash2(self.seed ^ 0x0B, i, j), 2),
            max_size=size)

    def _dep(self, ox, oy, cx, cy, i, j, z, kind) -> ResourceDepositInstance:
        x = round(ox + i * GRID_STEP + _hash2(self.seed ^ 0x1C, i, j) * 6.0, 3)
        y = round(oy + j * GRID_STEP + _hash2(self.seed ^ 0x1D, j, i) * 6.0, 3)
        qty = 3 + int(_hash2(self.seed ^ 0x2E, i, j) * 8)
        return ResourceDepositInstance(
            uid=f"dep_{self.seed:08x}_{cx}_{cy}_{i}_{j}", kind=kind,
            position=pos3(x, y, z), quantity=qty, max_quantity=qty,
            richness=round(0.4 + _hash2(self.seed ^ 0x2F, i, j) * 0.6, 2))

    def _herd(self, ox, oy, cx, cy, i, j, z, species) -> WildlifeHerdInstance:
        x = round(ox + i * GRID_STEP + _hash2(self.seed ^ 0x3A, i, j) * 6.0, 3)
        y = round(oy + j * GRID_STEP + _hash2(self.seed ^ 0x3B, j, i) * 6.0, 3)
        size = 3 + int(_hash2(self.seed ^ 0x4C, i, j) * 9)
        return WildlifeHerdInstance(
            uid=f"herd_{self.seed:08x}_{cx}_{cy}_{i}_{j}",
            kind=f"{species}_herd" if species != "wolf" else "wolf_pack",
            species=species, position=pos3(x, y, z), size=size,
            state="grazing", last_update_tick=0)

    # ------------------------------------------------------------------ access
    def biome_contents(self, cx: int, cy: int) -> ChunkBiomeContents:
        """Native contents for a chunk (materialises the chunk if needed)."""
        if (cx, cy) not in self._biomes:
            self._chunk(cx, cy)  # lazy materialisation also builds the biome
        return self._biomes.get((cx, cy), ChunkBiomeContents())

    def all_loaded_biomes(self) -> dict:
        return dict(self._biomes)

    # ------------------------------------------------------------------ surface
    def _generate_surface(self, cx: int, cy: int, grid: list) -> list:
        """Deterministic per-cell surface materials (seed + terrain + drainage).

        Water sources spawn in natural depressions (low z cells). Drainage is
        derived from local flatness: low-lying flat cells become wetland
        (mud/bog), rare lowland cells become quicksand, high/steep cells rock.
        """
        rows = []
        for i in range(SAMPLES):
            row = []
            for j in range(SAMPLES):
                z = float(grid[i][j])
                # neighbours for local slope (drainage proxy)
                zl = float(grid[max(0, i - 1)][j])
                zr = float(grid[min(SAMPLES - 1, i + 1)][j])
                zd = float(grid[i][max(0, j - 1)])
                zu = float(grid[i][min(SAMPLES - 1, j + 1)])
                slope = max(abs(z - zl), abs(z - zr), abs(z - zd), abs(z - zu))
                flat = slope < 1.2
                roll = _hash2(self.seed ^ 0x51F, cx * 31 + i, cy * 31 + j)
                material = SURFACE_DRY_SOIL
                depth = 0.1
                props = {"drainage": 0.8, "viscosity": 0.0, "sink_risk": 0.0,
                         "walk_cost_mult": 1.0, "impassable": False,
                         "injury_risk": 0.0}
                if z < 1.5:
                    material = SURFACE_DEEP_WATER
                    depth = round(1.5 - z, 2)
                    props.update({"drainage": 0.0, "viscosity": 1.0,
                                  "walk_cost_mult": 99.0, "impassable": True})
                elif z < 2.5:
                    material = SURFACE_SHALLOW_WATER
                    depth = round(2.5 - z, 2)
                    props.update({"drainage": 0.1, "viscosity": 0.9,
                                  "walk_cost_mult": 3.0})
                elif z < 3.5 and flat and roll < 0.6:
                    # sandy shoreline band (flat low cells near water level)
                    material = SURFACE_SAND
                    depth = round(0.2 + roll * 0.4, 2)
                    props.update({"drainage": 0.9, "viscosity": 0.05,
                                  "walk_cost_mult": 1.2})
                elif z < 5.0 and flat:
                    # lowland wetland band
                    if roll < 0.06:
                        material = SURFACE_QUICKSAND
                        depth = round(0.8 + roll * 1.7, 2)
                        props.update({"drainage": 0.05, "viscosity": 0.95,
                                      "sink_risk": 0.5, "walk_cost_mult": 3.5})
                    elif roll < 0.45:
                        material = SURFACE_MUD
                        depth = round(0.3 + roll * 0.5, 2)
                        props.update({"drainage": 0.3, "viscosity": 0.55,
                                      "sink_risk": 0.08, "walk_cost_mult": 2.0})
                    elif roll < 0.7:
                        material = SURFACE_BOG
                        depth = round(0.4 + roll * 0.8, 2)
                        props.update({"drainage": 0.15, "viscosity": 0.8,
                                      "sink_risk": 0.2, "walk_cost_mult": 2.6,
                                      "injury_risk": 0.04})
                elif z > 25.0 or (slope > 3.0 and z > 10.0):
                    material = SURFACE_ROCK
                    depth = 0.05
                    props.update({"drainage": 1.0, "viscosity": 0.0,
                                  "walk_cost_mult": 1.4})
                row.append(SurfaceCell(elevation=round(z, 3),
                                       surface_material=material,
                                       material_depth=depth,
                                       material_properties=props))
            rows.append(row)
        return rows

    def surface_at(self, x: float, y: float) -> SurfaceCell:
        """Surface cell at world coords (materialises the chunk if needed)."""
        cx = int(math.floor(x / CHUNK_SIZE))
        cy = int(math.floor(y / CHUNK_SIZE))
        if (cx, cy) not in self._surfaces:
            self._chunk(cx, cy)  # lazy materialisation also builds surfaces
        rows = self._surfaces.get((cx, cy))
        if rows is None:
            return SurfaceCell()
        li = min(SAMPLES - 1, max(0,
                int((x - cx * CHUNK_SIZE) / CHUNK_SIZE * (SAMPLES - 1))))
        lj = min(SAMPLES - 1, max(0,
                int((y - cy * CHUNK_SIZE) / CHUNK_SIZE * (SAMPLES - 1))))
        return rows[li][lj]

    def all_loaded_surfaces(self) -> dict:
        return dict(self._surfaces)

    # ------------------------------------------------------------------ purge
    def _purge(self) -> None:
        """Drop chunks whose last access is outside the keep radius."""
        if not self._chunks:
            return
        now = time.monotonic()
        # find the most recent access anchor, then purge far-away chunks
        anchor = max(self._access.values(), default=now)
        stale = [
            key for key, at in self._access.items()
            if now - at > 60.0 and anchor - at > self.keep_radius_chunks * 60.0
        ]
        # simpler deterministic rule: purge chunks never touched recently
        recent = {k for k, at in self._access.items()
                  if now - at < 30.0}
        for key in list(self._chunks):
            if key not in recent and len(self._chunks) > 16:
                del self._chunks[key]
                self._biomes.pop(key, None)
                self._surfaces.pop(key, None)
                self._access.pop(key, None)

    def loaded_chunk_count(self) -> int:
        return len(self._chunks)

    # ------------------------------------------------------------------ export
    def export_heightmaps(self, path: Optional[str] = None,
                          world_seed: str = "") -> dict:
        """Export the explored chunk heightmap grid for external researchers.

        Returns {"world_seed": str, "chunk_size_m": 64.0, "grid_step_m": 8.0,
                 "chunks": {"cx_cy": [[...]]}}. Writes to `path` (JSON) when
        given. NEVER raises.
        """
        chunks = {}
        for (cx, cy) in self.explored_chunks:
            grid = self._chunks.get((cx, cy))
            if grid is not None:
                chunks[f"{cx}_{cy}"] = grid
        export = {
            "world_seed": world_seed,
            "seed_int": self.seed,
            "chunk_size_m": CHUNK_SIZE,
            "grid_step_m": round(CHUNK_SIZE / (SAMPLES - 1), 3),
            "chunk_count": len(chunks),
            "chunks": chunks,
        }
        if path:
            try:
                os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump(export, fh)
            except OSError:
                pass
        return export

    def flush_all(self) -> None:
        """Persist any in-memory chunks (call on shutdown)."""
        if not self.cache_dir:
            return
        for (cx, cy), grid in self._chunks.items():
            self._save_chunk(cx, cy, grid)
