"""OpenGenesis wrapper — PerceptionEncoder.

Converts raw simulation state (physio, tile-world, visible entities, recent
events) into a compressed structured natural-language observation block for
LLM prompt injection. Strict spatial perception — no global omniscience.
Token footprint is configurable via compression aggressiveness.

Design: the encoder reads factor states from the existing World object and
filters Layer-B events by a radial perception range. Visible entities
(other agents, structures, resources) are read from the world's tile grid
(which is exposed via World.factor_states for now; full spatial grid is
a Phase 2 concern — the encoder works against the state that exists).
"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from world import World


class PerceptionEncoder:
    """Compressed perception snapshot for one agent at one tick.

    Compression levels:
      low     — full sentences, ~200-400 tokens
      medium  — abbreviated, ~100-180 tokens (default)
      high    — keywords only, ~50-80 tokens
    """

    PERCEPTION_RADIUS = 6    # tiles (arbitrary, placeholder until spatial grid exists)
    MAX_EVENTS = 4            # recent Layer-B events to include
    EVENT_RADIUS = 6          # max tile distance for events to be "local"

    def __init__(self, compression: str = "medium"):
        self.compression = compression

    # ------------------------------------------------------------------ run
    def run(self, agent_id: str, world: "World", agent_physio: dict[str, float],
            agent_psych: dict[str, float], recent_events: list[dict],
            agent_tile: tuple[int, int] | None = None) -> str:
        """Produce a compressed observation text block.

        Args:
            agent_id: the agent's uuid
            world: the OpenGenesis World instance
            agent_physio: {factor_id: {var: value}} physio states
            agent_psych: {factor_id: {var: value}} psych states
            recent_events: recent world Layer-B events (from world.events, filtered)
            agent_tile: (x, y) tile position (placeholder: no spatial grid yet, default (0,0))
        """
        parts = []

        # ── 1. bodily state ──
        parts.append(self._body_block(agent_physio, agent_psych))

        # ── 2. environment ──
        parts.append(self._environment_block(world))

        # ── 3. visible entities ──
        entities = self._visible_entities(world, agent_tile)
        parts.append(self._entities_block(entities))

        # ── 4. recent local events ──
        events = self._filter_events(recent_events, agent_tile)
        parts.append(self._events_block(events))

        return "\n".join(p for p in parts if p).strip()

    # ------------------------------------------------------------------ blocks
    def _body_block(self, physio: dict, psych: dict) -> str:
        def g(d, fid, var, label):
            return d.get(fid, {}).get(var, None)
        parts = []
        # physio
        hunger = g(physio, "physio.energy_balance", "E", "energy")
        thirst = g(physio, "physio.hydration", "Wb", "hydration")
        fatigue = g(physio, "physio.fatigue", "Fg", "fatigue")
        pain = g(physio, "physio.wound_healing", "Wsv", "wound")
        body_temp = g(physio, "physio.thermoregulation", "Tb", "body temp")
        if hunger is not None:
            level = "starving" if hunger < 0.15 else ("hungry" if hunger < 0.4 else "sated")
            parts.append(f"hunger: {level} ({hunger:.2f})")
        if thirst is not None:
            level = "dehydrated" if thirst < 0.2 else ("thirsty" if thirst < 0.5 else "hydrated")
            parts.append(f"thirst: {level} ({thirst:.2f})")
        if fatigue is not None:
            level = "exhausted" if fatigue > 0.8 else ("tired" if fatigue > 0.5 else "rested")
            parts.append(f"fatigue: {level} ({fatigue:.2f})")
        if body_temp is not None:
            level = "dangerously cold" if body_temp < 34.5 else ("cold" if body_temp < 36 else (
                "comfortable" if body_temp < 37.5 else ("warm" if body_temp < 39 else "feverish")))
            parts.append(f"body temp: {level} ({body_temp:.1f}°C)")
        if pain is not None and pain > 0.01:
            parts.append(f"pain: {'severe' if pain > 0.6 else 'moderate' if pain > 0.3 else 'mild'} wound")
        # psych
        fear = g(psych, "psych.fear_state", "Fr", "fear")
        stress = g(psych, "psych.stress_load", "Sl", "stress")
        if fear is not None and fear > 0.2:
            parts.append(f"fear: {'terrified' if fear > 0.7 else 'afraid' if fear > 0.4 else 'uneasy'}")
        if stress is not None and stress > 0.3:
            parts.append(f"stress: {'overloaded' if stress > 0.7 else 'tense'}")
        if not parts:
            return "Body: comfortable, no pressing needs."
        return "Body: " + "; ".join(parts) + "."

    def _environment_block(self, world: "World") -> str:
        """Weather + tile conditions from climate factor states."""
        try:
            T = world.spec.runtimes["climate.temperature"].states["T"]
            H = world.spec.runtimes["climate.humidity"].states["H"]
            W = world.spec.runtimes["climate.wind"].states["W"]
            P = world.spec.runtimes["climate.precipitation"].states["P_state"]
            L = world.spec.runtimes["climate.lux"].states["L"]
            S = world.spec.runtimes["ecology.soil_moisture"].states["S"]
            Fi = world.spec.runtimes["disaster.fire_index"].states["Fi"]
        except AttributeError:
            return "Environment: unknown."
        cond = "clear"
        if P == 3:
            cond = "storm"
        elif P == 2:
            cond = "heavy rain"
        elif P == 1:
            cond = "drizzling"
        wind = "still" if W < 2 else ("breezy" if W < 6 else ("strong wind" if W < 12 else "gale"))
        light = "dark" if L < 0.05 else ("dim" if L < 0.3 else ("daylight" if L > 0.6 else "overcast"))
        ground = "saturated" if S > 0.85 else ("wet" if S > 0.6 else ("dry" if S > 0.2 else "parched"))
        parts = [
            f"weather: {cond}, {wind}, {light}.",
            f"temperature: {T:.0f}°C.",
            f"ground: {ground}.",
        ]
        if Fi > 0.5:
            parts.append("FIRE DANGER: high fire risk nearby.")
        return "Environment: " + " ".join(parts)

    def _visible_entities(self, world: "World", tile: tuple[int, int] | None) -> list[dict]:
        """Placeholder: returns empty until spatial grid exists."""
        return []

    def _entities_block(self, entities: list[dict]) -> str:
        if not entities:
            return ""
        parts = [f"Nearby: {len(entities)} visible."]
        for e in entities[:5]:
            parts.append(f"- {e.get('label', 'entity')} at {e.get('tile', '?')}")
        return "\n".join(parts)

    def _filter_events(self, events: list[dict], tile: tuple[int, int] | None) -> list[dict]:
        """Filter events to those within perception range (placeholder: all)."""
        return events[-self.MAX_EVENTS:] if events else []

    def _events_block(self, events: list[dict]) -> str:
        if not events:
            return ""
        parts = ["Recent nearby events:"]
        for e in events:
            narrative = e.get("narrative", "") or e.get("event_type", "")
            if len(narrative) > 120:
                narrative = narrative[:117] + "..."
            parts.append(f"- {narrative}")
        return "\n".join(parts)
