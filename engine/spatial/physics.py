"""Ballistic & propulsion physics resolver (3D).

- ProjectileInstance: gravity-driven arc physics for thrown/launched solid
  objects (m/tick^2 gravity, per-tick velocity integration).
- PropelledCraftInstance: fuel / thrust / atmospheric drag / orbital-threshold
  simulation for rockets (drag thins with altitude).

Per-tick step integrated into the lifecycle tick flow (context-guarded so it
runs once per tick regardless of agent count). Collisions checked against
terrain (ground_z), structures (footprint + height) and agents (public state).
Trajectory data is serialized to the world audit (observations.jsonl,
kind="trajectory_dataset") and terminal states auto-generate ResearchRecords
via the ResearchRegistry.
"""
from __future__ import annotations

import json
import math
import os
import uuid
from typing import Optional

from research.research_registry import (
    CATEGORY_BALLISTIC,
    CATEGORY_ORBITAL,
    CATEGORY_PROPULSION,
    ResearchRegistry,
)
from simulation.schemas import ProjectileInstance, PropelledCraftInstance, pos3

GRAVITY = 0.5          # m/tick^2
ORBIT_ALTITUDE = 300.0  # m — high above terrain → orbital regime
MAX_TRAJECTORY_SAMPLES = 200


class PhysicsResolver:
    """One world's ballistic + propulsion state and per-tick stepping."""

    def __init__(self, terrain, research: Optional[ResearchRegistry] = None):
        self.terrain = terrain
        self.research = research or ResearchRegistry()
        self.projectiles: dict[str, ProjectileInstance] = {}
        self.crafts: dict[str, PropelledCraftInstance] = {}
        self.observations_path: Optional[str] = None

    # ------------------------------------------------------------------ audit
    def _write_dataset(self, world, obj_type: str, obj) -> None:
        """Serialize a trajectory dataset into the world audit."""
        try:
            out = getattr(world, "output_dir", None) or "."
            os.makedirs(out, exist_ok=True)
            path = self.observations_path or os.path.join(out, "observations.jsonl")
            self.observations_path = path
            line = {
                "kind": "trajectory_dataset",
                "object_type": obj_type,
                "uid": obj.uid,
                "tick": int(getattr(world, "tick", 0)),
                "state": obj.state,
                "trajectory": obj.trajectory,
                "summary": {
                    "max_altitude": round(obj.max_altitude, 2),
                    "distance_traveled": round(obj.distance_traveled, 2),
                    "impact_position": obj.impact_position
                    if isinstance(obj, ProjectileInstance) else obj.crash_position,
                },
            }
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(line, default=str) + "\n")
        except Exception:  # noqa: BLE001 — audit is best-effort
            pass

    # ------------------------------------------------------------------ launch
    def launch_projectile(self, agent_id: str, world, params: dict) -> ProjectileInstance:
        """Launch a solid object on a ballistic arc. NEVER raises."""
        try:
            p = params or {}
            kind = str(p.get("kind") or p.get("target") or "thrown_rock")
            speed = float(p.get("speed", 8.0))
            angle_deg = float(p.get("angle_deg", 45.0))
            heading = float(p.get("heading_deg", 0.0))
            ox = float(p.get("x", 0.0)); oy = float(p.get("y", 0.0))
            oz = float(p.get("z", self.terrain.ground_z(ox, oy) + 1.5))
            rad = math.radians(angle_deg)
            hd = math.radians(heading)
            proj = ProjectileInstance(
                uid=f"proj_{uuid.uuid4().hex[:10]}",
                kind=kind,
                position=pos3(ox, oy, oz),
                velocity=pos3(math.cos(hd) * math.cos(rad) * speed,
                              math.sin(hd) * math.cos(rad) * speed,
                              math.sin(rad) * speed),
                launched_by=agent_id,
                launched_tick=int(getattr(world, "tick", 0)),
                trajectory=[pos3(ox, oy, oz)],
            )
            self.projectiles[proj.uid] = proj
            return proj
        except Exception:  # noqa: BLE001
            return ProjectileInstance(uid="proj_err", position=pos3(0, 0, 0))

    def launch_craft(self, agent_id: str, world, params: dict) -> PropelledCraftInstance:
        """Launch a fuel-burning rocket. NEVER raises."""
        try:
            p = params or {}
            ox = float(p.get("x", 0.0)); oy = float(p.get("y", 0.0))
            oz = float(p.get("z", self.terrain.ground_z(ox, oy)))
            craft = PropelledCraftInstance(
                uid=f"craft_{uuid.uuid4().hex[:10]}",
                kind=str(p.get("kind", "rocket")),
                position=pos3(ox, oy, oz),
                velocity=pos3(0.0, 0.0, 1.0),
                fuel=float(p.get("fuel", 100.0)),
                fuel_burn_rate=float(p.get("fuel_burn_rate", 0.5)),
                thrust_accel=float(p.get("thrust_accel", 1.2)),
                drag_coeff=float(p.get("drag_coeff", 0.002)),
                mass=float(p.get("mass", 10.0)),
                orbital_threshold_speed=float(p.get("orbital_threshold_speed", 28.0)),
                launched_by=agent_id,
                launched_tick=int(getattr(world, "tick", 0)),
                trajectory=[pos3(ox, oy, oz)],
            )
            self.crafts[craft.uid] = craft
            return craft
        except Exception:  # noqa: BLE001
            return PropelledCraftInstance(uid="craft_err", position=pos3(0, 0, 0))

    # ------------------------------------------------------------------ step
    def step(self, world, structures: dict | None = None,
             agents_public: dict | None = None) -> list[dict]:
        """Advance all active projectiles/crafts by one tick. Returns events.

        NEVER raises; collisions and completions produce event dicts which the
        caller may broadcast / inject into perception.
        """
        events: list[dict] = []
        structures = structures or {}
        agents_public = agents_public or {}
        try:
            for proj in list(self.projectiles.values()):
                ev = self._step_projectile(proj, world, structures, agents_public)
                if ev:
                    events.append(ev)
            for craft in list(self.crafts.values()):
                ev = self._step_craft(craft, world, structures, agents_public)
                if ev:
                    events.append(ev)
        except Exception:  # noqa: BLE001 — physics must never crash the sim
            events.append({"type": "physics_error", "message": "physics step degraded"})
        return events

    def _sample(self, obj) -> None:
        if len(obj.trajectory) < MAX_TRAJECTORY_SAMPLES:
            obj.trajectory.append(pos3(obj.position["x"], obj.position["y"],
                                       obj.position["z"]))

    def _step_projectile(self, proj, world, structures, agents_public):
        if proj.state != "flying":
            return None
        v = proj.velocity
        v["z"] = v.get("z", 0.0) - proj.gravity
        p = proj.position
        nx = p["x"] + v.get("x", 0.0)
        ny = p["y"] + v.get("y", 0.0)
        nz = max(0.0, p["z"] + v["z"])
        p["x"], p["y"], p["z"] = round(nx, 3), round(ny, 3), round(nz, 3)
        proj.distance_traveled = round(
            proj.distance_traveled + math.hypot(v.get("x", 0.0), v.get("y", 0.0)), 3)
        proj.max_altitude = max(proj.max_altitude, p["z"])
        self._sample(proj)

        ground = self.terrain.ground_z(nx, ny)
        if nz <= ground:
            proj.state = "impacted"
            proj.impact_tick = int(getattr(world, "tick", 0))
            proj.impact_position = pos3(nx, ny, ground)
            p["z"] = ground
            self._write_dataset(world, "projectile", proj)
            rec = self.research.add_record(
                CATEGORY_BALLISTIC,
                "Ballistic arc observed",
                f"A {proj.kind} arced {proj.distance_traveled:.1f} m and struck "
                f"the ground at elevation {ground:.1f} m (peak {proj.max_altitude:.1f} m).",
                world, position=proj.impact_position, credit_agent=proj.launched_by,
                data={"distance": proj.distance_traveled,
                      "peak_altitude": proj.max_altitude})
            return {"type": "impact", "uid": proj.uid, "kind": proj.kind,
                    "position": proj.impact_position, "research": rec.uid}

        # structure collision: within footprint and below its height
        for st in structures.values():
            d = math.hypot(st.position["x"] - nx, st.position["y"] - ny)
            if d <= (st.floors[0].footprint_radius if st.floors else 2.0) \
                    and nz <= st.height_m:
                proj.state = "impacted"
                proj.impact_tick = int(getattr(world, "tick", 0))
                proj.impact_position = pos3(nx, ny, nz)
                self._write_dataset(world, "projectile", proj)
                return {"type": "structure_hit", "uid": proj.uid,
                        "structure": st.uid, "kind": st.kind}

        # agent collision (public positions only)
        for aid, pub in agents_public.items():
            if aid == proj.launched_by:
                continue
            d = math.hypot(pub.position["x"] - nx, pub.position["y"] - ny)
            if d <= 2.0:
                proj.state = "near_miss"
                proj.impact_tick = int(getattr(world, "tick", 0))
                proj.impact_position = pos3(nx, ny, nz)
                self._write_dataset(world, "projectile", proj)
                return {"type": "near_miss", "uid": proj.uid, "agent": aid}
        return None

    def _step_craft(self, craft, world, structures, agents_public):
        if craft.state in ("orbiting", "crashed", "landed"):
            return None
        v = craft.velocity
        p = craft.position
        z = p["z"]
        # atmospheric drag thins with altitude
        density = math.exp(-z / 400.0)
        speed = math.sqrt(v["x"] ** 2 + v["y"] ** 2 + v["z"] ** 2)
        if speed > 0:
            drag = craft.drag_coeff * density * speed * speed
            for k in ("x", "y", "z"):
                v[k] = v.get(k, 0.0) - v[k] / speed * drag
        if craft.fuel > 0:
            # thrust along current velocity direction (assume near-vertical)
            craft.fuel = max(0.0, craft.fuel - craft.fuel_burn_rate)
            v["z"] = v.get("z", 0.0) + craft.thrust_accel
            if craft.fuel <= 0:
                craft.state = "coasting"
        else:
            v["z"] = v.get("z", 0.0) - GRAVITY
        nx = p["x"] + v.get("x", 0.0)
        ny = p["y"] + v.get("y", 0.0)
        nz = max(0.0, p["z"] + v.get("z", 0.0))
        p["x"], p["y"], p["z"] = round(nx, 3), round(ny, 3), round(nz, 3)
        craft.distance_traveled = round(craft.distance_traveled + speed, 3)
        if nz > craft.altitude_max:
            craft.altitude_max = nz
            craft.apogee_tick = int(getattr(world, "tick", 0))
        self._sample(craft)

        ground = self.terrain.ground_z(nx, ny)
        if nz <= ground:
            craft.state = "crashed"
            craft.crash_position = pos3(nx, ny, ground)
            craft.altitude_max = max(craft.altitude_max, nz)
            self._write_dataset(world, "craft", craft)
            rec = self.research.add_record(
                CATEGORY_PROPULSION,
                "Propelled ascent observed",
                f"A {craft.kind} climbed to {craft.altitude_max:.0f} m before "
                f"gravity won; it crashed at ({nx:.0f}, {ny:.0f}).",
                world, position=craft.crash_position, credit_agent=craft.launched_by,
                data={"altitude_max": craft.altitude_max,
                      "fuel_used": craft.fuel, "distance": craft.distance_traveled})
            return {"type": "crash", "uid": craft.uid, "kind": craft.kind,
                    "position": craft.crash_position, "research": rec.uid}

        if nz >= ORBIT_ALTITUDE and speed >= craft.orbital_threshold_speed:
            craft.state = "orbiting"
            craft.orbit_altitude = round(nz, 2)
            self._write_dataset(world, "craft", craft)
            rec = self.research.add_record(
                CATEGORY_ORBITAL,
                "ORBITAL FLIGHT — first sustained orbit",
                f"A {craft.kind} reached sustained orbital flight at "
                f"{nz:.0f} m, speed {speed:.1f} m/tick. Skyward knowledge advances.",
                world, position=pos3(nx, ny, nz), credit_agent=craft.launched_by,
                data={"altitude": nz, "speed": speed})
            return {"type": "orbit", "uid": craft.uid, "kind": craft.kind,
                    "position": pos3(nx, ny, nz), "research": rec.uid}
        return None
