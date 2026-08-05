"""OpenGenesis engine - formula standard library.

Implements every primitive the registry's tick_formula pseudo-code references
(see 11_Ecosystem_Factor_System.md section 1.2). All stochastic primitives draw
from a per-factor, per-tick seeded RNG so runs are fully replayable:
seed = world_seed ^ (tick * 2654435761) ^ crc32(factor_id).
"""
from __future__ import annotations

import math
import random
import zlib

PI = math.pi


def factor_rng(world_seed: int, tick: int, factor_id: str) -> random.Random:
    """Deterministic per-factor per-tick RNG."""
    h = zlib.crc32(factor_id.encode("utf-8"))
    seed = (world_seed ^ (tick * 2654435761) ^ h) & 0xFFFFFFFF
    return random.Random(seed)


class StdLib:
    """Binds the formula vocabulary to an RNG. One instance per factor per tick."""

    def __init__(self, rng: random.Random):
        self._rng = rng

    # ---- core math ----
    @staticmethod
    def clamp(x, lo, hi):
        return lo if x < lo else (hi if x > hi else x)

    @staticmethod
    def lerp(a, b, t):
        return a + (b - a) * t

    @staticmethod
    def sig(x):
        return 1.0 / (1.0 + math.exp(-x))

    @staticmethod
    def decay(x, rate):
        return x * (1.0 - rate)

    @staticmethod
    def mean(values):
        """Scalar-tolerant mean: mean(5.0) == 5.0 (single-representative population)."""
        if isinstance(values, (int, float)):
            return float(values)
        return sum(values) / len(values) if values else 0.0

    # ---- stochastic (seeded via self._rng) ----
    def eps(self, scale=1.0):
        """Seeded normal draw."""
        return self._rng.gauss(0.0, scale)

    def ou(self, x, target, theta, sigma):
        """Ornstein-Uhlenbeck mean reversion."""
        return x + theta * (target - x) + sigma * self.eps(1.0)

    def markov(self, state, p_up, p_dn, seed=0):
        """4-state precipitation chain (0 none, 1 drizzle, 2 heavy, 3 storm)."""
        r = self._rng.random()
        if r < p_dn:
            return max(0, int(state) - 1)
        if r < p_dn + p_up:
            return min(3, int(state) + 1)
        return int(state)

    # ---- environmental windows ----
    @staticmethod
    def f(x, lo, hi):
        """Plateau window: 0 outside [lo, hi], ramps 0->1->0 within."""
        if x <= lo or x >= hi:
            return 0.0
        mid = (lo + hi) / 2.0
        return (x - lo) / (mid - lo) if x < mid else (hi - x) / (hi - mid)

    @staticmethod
    def Q10(x, T0=20.0):
        """Arrhenius-style temperature scaling: 2^((x-T0)/10)."""
        return 2.0 ** ((x - T0) / 10.0)

    # ---- solar / seasonal geometry ----
    @staticmethod
    def sun_elevation(lat, day, hour):
        """Solar elevation in degrees (approximate)."""
        decl = -23.44 * math.cos(2 * PI * (day + 10) / 365.0)
        lat_r, decl_r = math.radians(lat), math.radians(decl)
        ha = math.radians(15.0 * (hour - 12.0))
        elev = math.asin(
            max(-1.0, min(1.0, math.sin(lat_r) * math.sin(decl_r)
                          + math.cos(lat_r) * math.cos(decl_r) * math.cos(ha)))
        )
        return math.degrees(elev)

    @staticmethod
    def phase_moon(day):
        """Lunar phase 0..1 over a 29.53-day cycle."""
        return (day % 29.53) / 29.53

    @staticmethod
    def season_mult(day):
        """Northern-hemisphere growing-season envelope 0..1."""
        return 0.5 + 0.5 * math.sin(2 * PI * (day - 80) / 365.0)

    @staticmethod
    def season_window(day):
        """1 inside the growing season [day 80, day 265], else 0."""
        d = day % 365
        return 1.0 if 80 <= d <= 265 else 0.0

    # ---- world-config ----
    @staticmethod
    def era_gate(min_era):
        """1.0 if the world's era >= min_era else 0.0 (bound via closure below)."""
        return 1.0 if StdLib._current_era >= min_era else 0.0

    _current_era = 0  # set per tick by the engine

    @staticmethod
    def location_factor(coastal, brine, licks):
        """Salt-style location factor: weighted availability of geological sources."""
        base = 0.3 * coastal + 0.2 * brine + 0.5 * licks
        return StdLib.clamp(base * StdLib._region_mult, 0.0, 1.0)

    _region_mult = 0.7  # set at world init

    @staticmethod
    def exposure(soil_contact, raw_water, undercooked):
        """Parasite exposure function: contact-weighted transmission."""
        return 0.02 * (0.4 * soil_contact + 0.4 * raw_water + 0.2 * undercooked)


def build_env(rng: random.Random, world_seed: int, tick: int, era: int,
              region_mult: float = 0.7) -> dict:
    """The shared formula environment: stdlib + time context."""
    lib = StdLib(rng)
    StdLib._current_era = era
    StdLib._region_mult = region_mult
    env = {
        # math
        "clamp": lib.clamp, "lerp": lib.lerp, "sig": lib.sig, "decay": lib.decay,
        "max": max, "min": min, "abs": abs, "sin": math.sin, "cos": math.cos,
        "sqrt": math.sqrt, "exp": math.exp, "log": math.log, "floor": math.floor,
        "pi": PI, "mean": lib.mean, "sum": sum,
        # stochastic
        "eps": lib.eps, "ou": lib.ou, "markov": lib.markov,
        # windows / geometry
        "f": lib.f, "Q10": lib.Q10, "sun_elevation": lib.sun_elevation,
        "phase_moon": lib.phase_moon, "season_mult": lib.season_mult,
        "season_window": lib.season_window, "era_gate": lib.era_gate,
        "location_factor": lib.location_factor, "exposure": lib.exposure,
        # time context (values, not functions)
        "tick": tick, "day": tick // 1440, "hour": (tick % 1440) / 60.0,
        "t": 0.0, "seed": world_seed ^ (tick * 2654435761),
    }
    return env
