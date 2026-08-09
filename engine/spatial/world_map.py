"""Spatial world map: landmarks, movement resolution, item placement.

All coordinates are continuous FLOAT METERS — pixel scaling is a frontend
concern only. There is NO forced grid snapping anywhere in this module.

VISION OCCLUSION (FUTURE EXTENSION — NOT IMPLEMENTED):
  Reserved fields/comments below mark where occlusion data will plug in.
  Occlusion logic is intentionally NOT executed: Landmark.occlusion_reserved
  and the WorldMap.occlusion_mode flag exist only to keep the schema stable
  for a later occlusion pass (terrain elevation, line-of-sight blocking).
"""
from __future__ import annotations

import hashlib
import math
import random
from dataclasses import dataclass, field
from typing import Optional

from spatial.terrain import (
    SURFACE_BOG,
    SURFACE_DEEP_WATER,
    SURFACE_QUICKSAND,
)

# World bounds in meters (continuous float space)
WORLD_WIDTH = 800.0
WORLD_HEIGHT = 600.0


@dataclass
class Landmark:
    """A named, type-tagged location in meter space (3D)."""

    name: str
    type: str  # e.g. "water", "forest", "hill", "clearing"
    x: float
    y: float
    z: float = 0.0  # base elevation (meters); terrain-adjusted by WorldMap
    radius: float = 50.0

    # ── RESERVED for future vision-occlusion extension (NOT implemented) ──
    # Will hold per-landmark occlusion data (e.g. elevation / blocking
    # footprint) once line-of-sight occlusion lands. Unused today.
    occlusion_reserved: Optional[dict] = field(default=None, repr=False)


DEFAULT_LANDMARKS = [
    Landmark("the sea", "water", 720.0, 80.0, radius=120.0),
    Landmark("old forest", "forest", 150.0, 420.0, radius=140.0),
    Landmark("river bend", "water", 380.0, 120.0, radius=60.0),
    Landmark("tall hill", "hill", 90.0, 150.0, radius=50.0),
    Landmark("east meadow", "grassland", 600.0, 420.0, radius=90.0),
]


def _surface_roll(seed: int, tick: int, salt: str) -> float:
    """Deterministic [0,1) sink roll for quicksand (seed + tick + cell)."""
    h = hashlib.md5(f"{seed}|{tick}|qs|{salt}".encode()).hexdigest()
    return int(h[:8], 16) / 0xFFFFFFFF


def _emit_surface_event(world, event_type: str, narrative: str) -> None:
    """Emit a code-triggered world event THROUGH the event pre-validator."""
    try:
        from orchestrator.event_validator import emit_code_event
        emit_code_event(world, event_type, narrative,
                        prerequisite_tags=["tick:>=0"], source="surface")
    except Exception:  # noqa: BLE001 — event emission never crashes movement
        pass


class WorldMap:
    """Landmark registry + movement/placement resolvers (3D terrain-aware)."""

    def __init__(self, landmarks: list[Landmark] | None = None,
                 width: float = WORLD_WIDTH, height: float = WORLD_HEIGHT,
                 terrain=None):
        self.landmarks = list(landmarks) if landmarks else list(DEFAULT_LANDMARKS)
        self.width = width
        self.height = height
        # lazy infinite procedural terrain (64 m chunks) — optional injection
        if terrain is None:
            from spatial.terrain import TerrainChunkSystem
            terrain = TerrainChunkSystem(seed=7)
        self.terrain = terrain
        # ── RESERVED for future vision-occlusion extension (NOT implemented) ──
        self.occlusion_mode: str = "none"  # "none" | (future) "elevation" | "line_of_sight"
        self.occlusion_data: dict = {}     # reserved payload for occlusion pass

    # ------------------------------------------------------------------ terrain
    def _wander_angle(self, world, agent_pos: dict) -> float:
        """Deterministic wander direction 0..2π from (seed, position, tick)."""
        try:
            seed = int(getattr(world, "seed", 0))
            tick = int(getattr(world, "tick", 0))
            x = round(float(agent_pos.get("x", 0.0)), 3)
            y = round(float(agent_pos.get("y", 0.0)), 3)
            h = hashlib.md5(
                f"{seed}|wander|{x}|{y}|{tick}".encode()).hexdigest()
            return (int(h[:8], 16) / 0xFFFFFFFF) * 2.0 * math.pi
        except Exception:  # noqa: BLE001
            return 0.0

    def ground_z(self, x: float, y: float) -> float:
        """Terrain elevation (meters) at continuous (x, y) — used as the base
        elevation for placement and construction. Never raises."""
        return self.terrain.ground_z(x, y)

    # ------------------------------------------------------------------ helpers
    def find_landmark(self, query: str) -> Landmark | None:
        """Resolve a fuzzy name/type query ('walk towards sea') to a landmark."""
        q = (query or "").strip().lower()
        if not q:
            return None
        for lm in self.landmarks:
            if q == lm.name.lower() or q == lm.type.lower():
                return lm
            if lm.name.lower() in q or q in lm.name.lower():
                return lm
        # type fallback
        for lm in self.landmarks:
            if q in lm.type.lower() or lm.type.lower() in q:
                return lm
        # token fallback: 'walk towards sea' → token 'sea' matches 'the sea'
        stopwords = {"walk", "walking", "towards", "toward", "to", "the", "go",
                     "going", "head", "heading", "move", "moving", "a", "an"}
        tokens = [t for t in q.replace(",", " ").split()
                  if t not in stopwords and len(t) >= 3]
        for token in tokens:
            for lm in self.landmarks:
                if token in lm.name.lower() or token in lm.type.lower():
                    return lm
        return None

    def clamp(self, pos: dict[str, float]) -> dict[str, float]:
        out = {"x": round(min(max(pos["x"], 0.0), self.width), 3),
               "y": round(min(max(pos["y"], 0.0), self.height), 3)}
        if "z" in pos:
            out["z"] = round(max(0.0, pos["z"]), 3)
        return out

    def _ground_at(self, pos: dict[str, float]) -> float:
        """Terrain elevation at a position (z passthrough when present)."""
        if pos.get("z") is not None:
            return float(pos["z"])
        return self.ground_z(pos.get("x", 0.0), pos.get("y", 0.0))

    # ------------------------------------------------------------------ movement
    def resolve_movement(self, agent_pos: dict[str, float],
                         intent_params: dict,
                         fatigue: float = 0.0,
                         energy: float = 1.0,
                         speed_base_m_per_tick: float = 2.5,
                         max_step_climb_m: float = 2.5,
                         world=None) -> dict:
        """Resolve a high-level movement intent ('walk towards sea') in 3D.

        Movement speed is limited by physio.fatigue, energy_balance AND the
        terrain slope: ascending a slope costs extra effort
            speed = speed_base * (1 - 0.5*fatigue) * (0.4 + 0.6*energy)
                    / (1 + 0.5 * max(0, dz))
        where dz = ground elevation gained this tick. A climb steeper than
        `max_step_climb_m` per tick is refused (the agent contours instead).
        SURFACE MATERIALS (per-cell): deep water is impassable, shallow water
        is slow, mud/bog cost extra fatigue, and quicksand carries a
        deterministic sink risk (position unchanged + sink event). The
        returned dict carries the new 3D position (x/y/z), the resolved
        landmark, a narrative, and `extra_fatigue` (0.0–1.0) for the caller
        to fold into physio. NEVER raises; always returns a clamped position.
        """
        params = intent_params or {}
        destination = params.get("destination") or params.get("target") or ""
        landmark = self.find_landmark(destination) if destination else None
        old_z = self._ground_at(agent_pos)
        speed = speed_base_m_per_tick * max(0.05, 1.0 - 0.5 * max(0.0, fatigue)) \
            * max(0.05, 0.4 + 0.6 * max(0.0, energy))
        if landmark is None:
            # wander: deterministic step (no grid snap) — angle derived from
            # (world seed, agent position, tick) so save-load round-trips and
            # same-seed runs reproduce the identical movement stream
            ang = self._wander_angle(world, agent_pos)
            nx = agent_pos["x"] + math.cos(ang) * speed
            ny = agent_pos["y"] + math.sin(ang) * speed
            ok, nx, ny, surf_fat, surf_narr, surf_inj = self._surface_step(
                agent_pos, nx, ny, world)
            new_pos = self.clamp({"x": nx, "y": ny})
            new_pos["z"] = self.ground_z(new_pos["x"], new_pos["y"])
            dz = max(0.0, new_pos["z"] - old_z)
            return {"position": new_pos, "landmark": None,
                    "narrative": surf_narr or "wandered aimlessly",
                    "moved": ok, "surface_injury": surf_inj,
                    "extra_fatigue": round(min(0.6, dz * 0.1) + surf_fat, 3)}

        dx, dy = landmark.x - agent_pos["x"], landmark.y - agent_pos["y"]
        dist = math.hypot(dx, dy)
        if dist <= max(1e-6, speed):
            ok, lx, ly, surf_fat, surf_narr, surf_inj = self._surface_step(
                agent_pos, landmark.x, landmark.y, world)
            if not ok:
                new_pos = self.clamp({"x": agent_pos["x"], "y": agent_pos["y"]})
                new_pos["z"] = self.ground_z(new_pos["x"], new_pos["y"])
                return {"position": new_pos, "landmark": landmark.name,
                        "narrative": surf_narr or "blocked near the landmark",
                        "moved": False, "surface_injury": surf_inj,
                        "extra_fatigue": surf_fat}
            new_pos = self.clamp({"x": landmark.x, "y": landmark.y})
            new_pos["z"] = self.ground_z(new_pos["x"], new_pos["y"])
            return {"position": new_pos, "landmark": landmark.name,
                    "narrative": f"arrived at {landmark.name}", "moved": True,
                    "surface_injury": surf_inj, "extra_fatigue": surf_fat}
        nx = agent_pos["x"] + dx / dist * speed
        ny = agent_pos["y"] + dy / dist * speed
        new_z = self.ground_z(nx, ny)
        dz = new_z - old_z
        if dz > max_step_climb_m:
            # slope too steep — contour along the same elevation line instead
            nx = agent_pos["x"] + dy / dist * speed * 0.6
            ny = agent_pos["y"] - dx / dist * speed * 0.6
            new_z = self.ground_z(nx, ny)
            ok, nx, ny, surf_fat, surf_narr, surf_inj = self._surface_step(
                agent_pos, nx, ny, world)
            new_pos = self.clamp({"x": nx, "y": ny})
            new_pos["z"] = new_z
            return {"position": new_pos, "landmark": landmark.name,
                    "narrative": surf_narr or (
                        f"slope too steep toward {landmark.name}; "
                        "contoured along the hillside"),
                    "moved": ok, "surface_injury": surf_inj,
                    "extra_fatigue": round(min(0.6, dz * 0.1) + surf_fat, 3),
                    "distance_remaining": round(max(0.0, dist - speed), 1)}
        # slope penalty: ascent costs speed, descent is free
        slope_factor = 1.0 / (1.0 + 0.5 * max(0.0, dz))
        ok, nx, ny, surf_fat, surf_narr, surf_inj = self._surface_step(
            agent_pos, nx, ny, world)
        new_pos = self.clamp({"x": nx, "y": ny})
        new_pos["z"] = round(max(0.0, new_z), 3)
        return {"position": new_pos, "landmark": landmark.name,
                "narrative": surf_narr or f"walked towards {landmark.name}",
                "moved": ok, "surface_injury": surf_inj,
                "extra_fatigue": round(min(0.6, max(0.0, dz) * 0.1) + surf_fat, 3),
                "slope_factor": round(slope_factor, 3),
                "distance_remaining": round(max(0.0, dist - speed), 1)}

    # ------------------------------------------------------------------ surface
    def _surface_step(self, agent_pos: dict, nx: float, ny: float,
                      world=None) -> tuple:
        """Apply per-cell surface rules to a movement step.

        Returns (ok, px, py, extra_fatigue, narrative, injury):
          ok=False → movement blocked (deep water / quicksand sink); px/py is
          the position the agent ends at (unchanged when blocked).
          injury=True → the surface caused a minor injury (bog rolls).
        """
        terr = getattr(self, "terrain", None)
        if terr is None:
            return True, nx, ny, 0.0, None, False
        try:
            cell = terr.surface_at(nx, ny)
            props = getattr(cell, "material_properties", {}) or {}
            if cell.surface_material == SURFACE_DEEP_WATER:
                return False, agent_pos["x"], agent_pos["y"], 0.1, \
                    "deep water blocks the way (no boat or flotation)", False
            mult = float(props.get("walk_cost_mult", 1.0))
            extra = 0.0
            if 1.0 < mult < 90.0:
                extra = min(0.5, (mult - 1.0) * 0.18)
            if cell.surface_material == SURFACE_QUICKSAND:
                risk = float(props.get("sink_risk", 0.5))
                tick = int(getattr(world, "tick", 0)) if world is not None else 0
                seed = getattr(terr, "seed", 0)
                roll = _surface_roll(seed, tick, f"{nx:.1f},{ny:.1f}")
                if roll < risk:
                    if world is not None:
                        _emit_surface_event(
                            world, "surface.quicksand.sink",
                            f"An agent sank into quicksand at "
                            f"({nx:.0f},{ny:.0f})!")
                    return False, agent_pos["x"], agent_pos["y"], 0.7, \
                        "sank into quicksand up to the waist", False
            if cell.surface_material == SURFACE_BOG:
                # bog: elevated fatigue + minor injury chance
                risk = float(props.get("injury_risk", 0.04))
                tick = int(getattr(world, "tick", 0)) if world is not None else 0
                seed = getattr(terr, "seed", 0)
                roll = _surface_roll(seed, tick, f"{nx:.1f},{ny:.1f}|bog")
                if roll < risk:
                    if world is not None:
                        _emit_surface_event(
                            world, "surface.bog.injury",
                            f"An agent stumbled in a bog at "
                            f"({nx:.0f},{ny:.0f}) and twisted an ankle")
                    return True, nx, ny, round(extra + 0.15, 3), \
                        "stumbled in the bog and twisted an ankle", True
            return True, nx, ny, round(extra, 3), None, False
        except Exception:  # noqa: BLE001 — surfaces never crash movement
            return True, nx, ny, 0.0, None, False

    # ------------------------------------------------------------------ placement
    def resolve_placement(self, agent_pos: dict[str, float],
                          world_objects: dict,
                          rng: random.Random | None = None) -> dict[str, float]:
        """Resolve 'place item nearby': sample a small random float offset.

        NO forced grid snapping. Soft bias against heavy object overlap: up to
        6 candidate samples are tested; candidates closer than 0.5 m to an
        existing object are skipped. If all fail, the last candidate is used
        (minor overlap allowed). Returns continuous float meters with Z set to
        the terrain elevation at the candidate (placement base elevation).
        """
        rng = rng or random
        best = None
        for _ in range(6):
            ang = rng.uniform(0.0, 2.0 * math.pi)
            radius = rng.uniform(1.5, 3.5)
            cand = {"x": agent_pos["x"] + math.cos(ang) * radius,
                    "y": agent_pos["y"] + math.sin(ang) * radius}
            cand = self.clamp(cand)
            cand["z"] = self.ground_z(cand["x"], cand["y"])
            if best is None:
                best = cand
            # soft overlap bias: skip if too close to an existing object
            crowded = any(
                math.hypot(cand["x"] - obj.position["x"],
                           cand["y"] - obj.position["y"]) < 0.5
                for obj in world_objects.values())
            if not crowded:
                return cand
        return best  # minor overlap allowed after retries

    # ------------------------------------------------------------------ occlusion
    def enable_occlusion(self, mode: str) -> None:
        """RESERVED for future vision-occlusion extension.

        NOT implemented: stores the requested mode only. Perception will read
        `occlusion_mode` once the occlusion pass exists; no occlusion logic
        runs today.
        """
        self.occlusion_mode = mode if mode in ("elevation", "line_of_sight") else "none"
