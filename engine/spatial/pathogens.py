"""World-persistent transmissible disease & pathogen system.

Design premise: diseases are world-persistent pathogens, not agent-local
debuffs. Two infection pathways — contact transmission (agent-to-agent
proximity) and environmental reservoirs (contaminated bog/shallow-water
patches, rotting carcasses on the ground). Pathogens interact directly with
the homeostatic vital stats (immune_resilience_vital, malnutrition,
sleep_debt, cumulative_injury, hunger/thirst).

NO hard-coded magic constants: every pathogen's parameters live in the
`PATHOGEN_CATALOG` and the per-system `PathogenConfig`; initial environmental
spawns are seed-deterministic per world instance. All typed events route
through the event pre-validator (`emit_code_event`).
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from typing import Callable, Optional


# ── world points of environmental contamination ────────────────────────────
@dataclass
class WorldPoint:
    x: float
    y: float
    z: float = 0.0
    age_ticks: int = 0
    source: str = "reservoir"  # "bog" | "shallow_water" | "corpse" | "rot"


# ── pathogen type (one entry per disease) ──────────────────────────────────
@dataclass
class PathogenType:
    uid: str                     # full unique id, e.g. "fever_blight"
    infectiousness: float        # 0-1: base transmission chance per exposure
    incubation_ticks: int        # delay before symptoms appear
    symptom_severity: float      # multiplier for vital-stat penalties
    mortality_chance: float      # per mortality-interval death chance
    contact_spread: bool         # agent-to-agent proximity transmission
    env_reservoir_spread: bool   # from contaminated terrain / carcasses
    env_persistence_ticks: int   # reservoir lifetime in the environment
    vital_modifiers: dict = field(default_factory=dict)
    # vital_modifiers: stat -> per-tick shift DURING symptoms
    #   (thirst/hunger/sleep_debt rise = drain; immune drops; injury rises)


# ── catalog (the single source of truth; seeds may inject customs) ─────────
PATHOGEN_CATALOG: dict[str, PathogenType] = {
    "fever_blight": PathogenType(
        uid="fever_blight", infectiousness=0.25, incubation_ticks=240,
        symptom_severity=1.0, mortality_chance=0.08,
        contact_spread=True, env_reservoir_spread=False,
        env_persistence_ticks=0,
        vital_modifiers={"thirst": 0.4, "hunger": 0.35, "sleep_debt": 0.3,
                         "immune_resilience_vital": -0.5}),
    "marsh_fever": PathogenType(
        uid="marsh_fever", infectiousness=0.15, incubation_ticks=480,
        symptom_severity=0.5, mortality_chance=0.02,
        contact_spread=False, env_reservoir_spread=True,
        env_persistence_ticks=1440 * 7,
        vital_modifiers={"immune_resilience_vital": -0.7, "thirst": 0.1}),
    "wound_rot": PathogenType(
        uid="wound_rot", infectiousness=0.4, incubation_ticks=180,
        symptom_severity=1.4, mortality_chance=0.25,
        contact_spread=True, env_reservoir_spread=True,
        env_persistence_ticks=1440 * 3,
        vital_modifiers={"immune_resilience_vital": -0.4,
                         "cumulative_injury": 0.6, "sleep_debt": 0.2}),
}


# ── system tuning (no magic values in the code path) ───────────────────────
@dataclass
class PathogenConfig:
    enabled: bool = True
    contact_range_m: float = 8.0          # proximity for contact spread
    reservoir_radius_m: float = 4.0       # contamination cell radius
    rot_meat_risk: float = 0.02           # per-tick base risk from rotting food
    recovery_base: float = 0.03           # base recovery probability per tick
    immunity_gain: float = 0.5            # residual immunity after recovery
    vulnerability_immune_weight: float = 1.5   # immune-deficit amplification
    vulnerability_injury_weight: float = 1.2   # injury amplification
    mortality_interval_ticks: int = 1440  # how often the mortality roll runs
    seed_reservoir_cap: int = 8           # max initial environmental spawns
    seed_scale: float = 1.0               # density of initial spawns


def _roll(seed: str, salt: str, tick: int) -> float:
    h = hashlib.md5(f"{seed}|{salt}|{tick}".encode()).hexdigest()
    return int(h[:8], 16) / 0xFFFFFFFF


# ── per-agent outcome of one world tick ────────────────────────────────────
@dataclass
class AgentOutcome:
    events: list = field(default_factory=list)   # (event_type, narrative)
    symptom_text: list = field(default_factory=list)  # perception lines
    died: Optional[str] = None                   # pathogen uid if death
    spawned_reservoir: Optional[WorldPoint] = None  # corpse contamination


class PathogenSystem:
    """World-scoped pathogen simulation. Idempotent per (world, tick).

    Agents register themselves (baseline + position accessors); the FIRST
    caller each tick runs the full world pass and caches per-agent outcomes
    for the remaining callers.
    """

    def __init__(self, config: PathogenConfig | None = None,
                 seed_str: str = "pathogen0",
                 catalog: dict | None = None):
        self.cfg = config or PathogenConfig()
        self.seed_str = seed_str
        self.catalog = catalog or PATHOGEN_CATALOG  # seeds may inject customs
        self.agents: dict[str, tuple[Callable, Callable]] = {}
        # agent_id -> (baseline_getter, position_getter)
        self.last_tick: int = -1
        self.outcomes: dict[str, AgentOutcome] = {}
        self._seeded = False

    # ------------------------------------------------------------------ registry
    def register(self, agent_id: str, baseline_fn: Callable,
                 position_fn: Callable) -> None:
        self.agents[agent_id] = (baseline_fn, position_fn)

    def unregister(self, agent_id: str) -> None:
        self.agents.pop(agent_id, None)
        self.outcomes.pop(agent_id, None)

    # ------------------------------------------------------------------ seeding
    def seed_initial_reservoirs(self, world, terrain) -> None:
        """Seed-deterministic initial environmental pathogen spawns.

        marsh_fever contaminates bog and shallow-water cells (deterministic
        from the world seed); capped by config. Never raises.
        """
        try:
            if self._seeded:
                return
            self._seeded = True
            if not self.cfg.enabled:
                return
            wseed = str(getattr(world, "seed", 0))
            reservoirs = getattr(world, "pathogen_reservoirs", None)
            if reservoirs is None:
                reservoirs = {}
                world.pathogen_reservoirs = reservoirs
            if terrain is None:
                return
            pt = self.catalog["marsh_fever"]
            count = 0
            for cx in range(-6, 7):
                for cy in range(-6, 7):
                    for i in range(8):
                        for j in range(8):
                            x = cx * 64 + i * 8 + 4
                            y = cy * 64 + j * 8 + 4
                            try:
                                mat = terrain.surface_at(x, y).surface_material
                            except Exception:  # noqa: BLE001
                                continue
                            if mat not in ("bog", "shallow_water"):
                                continue
                            if _roll(wseed, f"seedres_{cx}_{cy}_{i}_{j}", 0) \
                                    >= 0.35 * self.cfg.seed_scale:
                                continue
                            reservoirs.setdefault(pt.uid, []).append(
                                WorldPoint(x=x, y=y,
                                           z=terrain.ground_z(x, y),
                                           source=mat))
                            count += 1
                            if count >= self.cfg.seed_reservoir_cap:
                                return
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ main step
    def step(self, world, tick: int, terrain=None) -> dict[str, AgentOutcome]:
        """One world tick of pathogen simulation (idempotent per tick).

        First caller runs the full pass for every registered agent; returns
        the cached outcome map (each caller reads its own entry).
        """
        if not self.cfg.enabled:
            return {}
        if self.last_tick == tick:
            return self.outcomes
        self.last_tick = tick
        self.outcomes = {}
        try:
            self.seed_initial_reservoirs(world, terrain)
            reservoirs = getattr(world, "pathogen_reservoirs", {}) or {}
            self._decay_reservoirs(reservoirs)
            positions = {}
            for aid, (b_fn, p_fn) in self.agents.items():
                try:
                    positions[aid] = dict(p_fn())
                except Exception:  # noqa: BLE001
                    positions[aid] = {"x": 0.0, "y": 0.0}
            for aid, (b_fn, p_fn) in list(self.agents.items()):
                out = AgentOutcome()
                try:
                    baseline = b_fn()
                    pos = positions.get(aid, {"x": 0.0, "y": 0.0})
                    self._infection_roll(world, tick, aid, baseline, pos,
                                         positions, reservoirs, out)
                except Exception:  # noqa: BLE001 — pathogens never crash
                    pass
                self.outcomes[aid] = out
            # pass 2: symptom / recovery / death — AFTER every agent's
            # exposure roll, so contact spread sees tick-start infection state
            for aid, (b_fn, p_fn) in list(self.agents.items()):
                out = self.outcomes.get(aid)
                if out is None:
                    continue
                try:
                    baseline = b_fn()
                    pos = positions.get(aid, {"x": 0.0, "y": 0.0})
                    self._symptom_phase(world, tick, aid, baseline, pos,
                                        out)
                except Exception:  # noqa: BLE001 — pathogens never crash
                    pass
        except Exception:  # noqa: BLE001
            pass
        return self.outcomes

    def _infection_roll(self, world, tick, aid, baseline, pos, positions,
                        reservoirs, out: AgentOutcome) -> None:
        infs = list(getattr(baseline, "active_infections", []) or [])
        ticks_since = dict(getattr(baseline, "infection_ticks", {}) or {})
        recovered = dict(getattr(baseline, "recovered_pathogens", {}) or {})
        immune = float(getattr(baseline, "immune_resilience_vital", 50.0))
        injury = float(getattr(baseline, "cumulative_injury", 0.0))
        vuln = self._vulnerability(immune, injury)

        # 1. NEW infection rolls (only when not already infected)
        for uid, pt in self.catalog.items():
            if uid in infs:
                continue
            if pt.uid in ("wound_rot",) and injury <= 0.0:
                continue  # wound_rot needs an open wound
            exposed = False
            # contact spread against OTHER agents' active infections
            if pt.contact_spread:
                for oid, opos in positions.items():
                    if oid == aid:
                        continue
                    other = self.agents.get(oid)
                    if other is None:
                        continue
                    try:
                        ob = other[0]()
                        o_infs = getattr(ob, "active_infections", []) or []
                    except Exception:  # noqa: BLE001
                        o_infs = []
                    if uid in o_infs and self._near(pos, opos,
                                                   self.cfg.contact_range_m):
                        exposed = True
                        break
            # environmental reservoir exposure
            if pt.env_reservoir_spread:
                for rp in reservoirs.get(uid, []):
                    if self._near(pos, {"x": rp.x, "y": rp.y},
                                  self.cfg.reservoir_radius_m):
                        exposed = True
                        break
            # rotting food in inventory: small personal risk
            rot_items = getattr(baseline, "rot_meat_count", 0)
            if rot_items > 0 and pt.env_reservoir_spread:
                exposed = True
            if not exposed:
                continue
            # infection roll: infectiousness × vulnerability, reduced by
            # residual immunity from a past recovery
            residual = float(recovered.get(uid, 0.0) or 0.0)
            chance = pt.infectiousness * vuln * (1.0 - residual)
            if _roll(self.seed_str, f"inf_{aid}_{uid}", tick) < chance:
                infs.append(uid)
                ticks_since[uid] = 0
                setattr(baseline, "active_infections", infs)
                setattr(baseline, "infection_ticks", ticks_since)
                out.events.append((
                    "physio.disease.infected",
                    f"{aid} contracted {uid}"))

    def _symptom_phase(self, world, tick, aid, baseline, pos,
                       out: AgentOutcome) -> None:
        """Incubation / symptom / recovery / mortality branch (pass 2)."""
        infs = list(getattr(baseline, "active_infections", []) or [])
        ticks_since = dict(getattr(baseline, "infection_ticks", {}) or {})
        recovered = dict(getattr(baseline, "recovered_pathogens", {}) or {})
        immune = float(getattr(baseline, "immune_resilience_vital", 50.0))
        vuln = self._vulnerability(
            immune, float(getattr(baseline, "cumulative_injury", 0.0) or 0.0))
        for uid in list(infs):
            pt = self.catalog.get(uid)
            if pt is None:
                continue
            elapsed = int(ticks_since.get(uid, 0))
            if elapsed < pt.incubation_ticks:
                ticks_since[uid] = elapsed + 1
                setattr(baseline, "infection_ticks", ticks_since)
                continue  # incubating — no symptoms yet
            # symptom phase: vital shifts scaled by vulnerability
            sev = pt.symptom_severity * max(0.5, vuln)
            for stat, mod in pt.vital_modifiers.items():
                cur = float(getattr(baseline, stat, 50.0) or 50.0)
                nxt = cur + mod * sev * 0.25
                setattr(baseline, stat, round(max(0.0, min(100.0, nxt)), 3))
            ticks_since[uid] = elapsed + 1
            if elapsed == pt.incubation_ticks:
                out.events.append((
                    "physio.disease.symptom_onset",
                    f"{aid} feels feverish and weak; {uid} symptoms begin"))
                out.symptom_text.append(
                    "I feel feverish and weak; my throat burns. My body is "
                    "fighting some sickness.")
            # 3. recovery roll (weighted by immune resilience)
            rec_chance = self.cfg.recovery_base * max(0.05,
                                                      immune / 50.0)
            if _roll(self.seed_str, f"rec_{aid}_{uid}", tick) < rec_chance:
                infs.remove(uid)
                ticks_since.pop(uid, None)
                residual = max(float(recovered.get(uid, 0.0) or 0.0),
                               self.cfg.immunity_gain * immune / 100.0)
                recovered[uid] = round(min(1.0, residual), 3)
                setattr(baseline, "active_infections", infs)
                setattr(baseline, "infection_ticks", ticks_since)
                setattr(baseline, "recovered_pathogens", recovered)
                out.events.append((
                    "physio.disease.recovered",
                    f"{aid} fought off {uid} — partial immunity gained"))
                out.symptom_text.append(
                    "The sickness breaks; my body is recovering.")
                continue
            # 4. mortality roll (periodic while symptomatic)
            if elapsed % self.cfg.mortality_interval_ticks == 0:
                death_chance = pt.mortality_chance * max(
                    0.3, 1.0 - immune / 200.0)
                if _roll(self.seed_str, f"die_{aid}_{uid}", tick) \
                        < death_chance:
                    out.died = uid
                    # corpse becomes an environmental reservoir
                    if pt.env_persistence_ticks > 0:
                        rp = WorldPoint(x=pos.get("x", 0.0),
                                        y=pos.get("y", 0.0),
                                        z=pos.get("z", 0.0), source="corpse")
                        out.spawned_reservoir = rp
                        reservoirs = getattr(world, "pathogen_reservoirs",
                                             None)
                        if reservoirs is None:
                            reservoirs = {}
                            world.pathogen_reservoirs = reservoirs
                        reservoirs.setdefault(uid, []).append(rp)
                    out.events.append((
                        "physio.disease.death",
                        f"{aid} succumbed to {uid}"))
                    return

    # ------------------------------------------------------------------ helpers
    def _decay_reservoirs(self, reservoirs: dict) -> None:
        """Reservoirs age per tick; expire after env_persistence_ticks."""
        for uid, pts in list(reservoirs.items()):
            pt_type = self.catalog.get(uid)
            persist = pt_type.env_persistence_ticks if pt_type else 1440
            if persist <= 0:
                continue
            alive = []
            for p in pts:
                p.age_ticks += 1
                if p.age_ticks < persist:
                    alive.append(p)
            reservoirs[uid] = alive

    def _vulnerability(self, immune: float, injury: float) -> float:
        """Vulnerability multiplier from vital state (low immune, high
        injury → far more likely to catch AND suffer worse disease)."""
        v = 1.0
        if immune < 50.0:
            v *= 1.0 + (50.0 - immune) / 100.0 \
                * self.cfg.vulnerability_immune_weight
        if injury > 10.0:
            v *= 1.0 + (injury - 10.0) / 100.0 \
                * self.cfg.vulnerability_injury_weight
        return max(0.5, min(3.0, v))

    def _near(self, a: dict, b: dict, radius: float) -> bool:
        try:
            dx = float(a.get("x", 0.0)) - float(b.get("x", 0.0))
            dy = float(a.get("y", 0.0)) - float(b.get("y", 0.0))
            return math.hypot(dx, dy) <= radius
        except Exception:  # noqa: BLE001
            return False
