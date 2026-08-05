"""OpenGenesis engine - Layer B viewer-event compiler.

Translates the registry's prose trigger strings into checkable predicates.
Supported trigger grammar:
  comparisons   : X>Y  X<Y  X>=Y  X<=Y  X in [a,b]
  transitions   : X a->b   X ->b        (prev state -> current state)
  crossings     : X crosses Y [upward|downward]   (edge detection with deadband)
  duration      : '<cond> for N ticks'  (must hold N consecutive ticks)
  conjunctions  : A and B | A or B
  extras        : 'while <cond>', seasonal windows ('during spring', 'in winter',
                  'first of season', 'first snow of season')
Variable names resolve in order: local factor states -> dotted 'factor.var' ->
unique global state name -> alias map. Unparseable triggers become MANUAL
events (fired via world.fire_event(), e.g. discovery/knowledge events).
"""
from __future__ import annotations

import re

_DUR_RE = re.compile(r"\s*for\s+(\d+)\+?\s*(ticks?|hours?|days?)\s*$", re.I)
_CROSS_RE = re.compile(
    r"^([\w.]+)\s+crosses\s+([-0-9.]+)\s*([A-Za-z]*)\s*(upward|downward)?\s*$", re.I)
_TRANS_RE = re.compile(r"^([\w.]+)\s+(\d+)\s*->\s*(\d+)$")
_TRANS_ANY_RE = re.compile(r"^([\w.]+)\s*->\s*(\d+)$")
_RANGE_RE = re.compile(r"^([\w.]+)\s+in\s+\[([-0-9.]+)\s*,\s*([-0-9.]+)\s*\]$")
_CMP_RE = re.compile(r"^(.+?)\s*(>=|<=|>|<)\s*(.+?)\s*$")
_WHILE_RE = re.compile(r"^(.*?)\s+while\s+(.+)$", re.I)

DURATION_TICKS = {"tick": 1, "hour": 60, "day": 1440}

SEASON_WINDOWS = {
    "spring": (60, 151), "summer": (151, 243), "autumn": (243, 334),
    "winter": (334, 365 + 59), "bloom season": (90, 200), "growing season": (80, 265),
}

# cross-factor short-name aliases used by trigger prose
ALIASES = {
    "fear": "psych.fear_state.Fr", "soil S": "ecology.soil_moisture.S",
    "Alg": "ecology.water_body.Alg", "T": "climate.temperature.T",
    "H": "climate.humidity.H", "W": "climate.wind.W", "S": "ecology.soil_moisture.S",
    "L": "climate.lux.L", "P_int": "climate.precipitation.P_int",
    "snow_flag": "climate.precipitation.snow_flag",
}


class TriggerError(Exception):
    pass


class _Ctx:
    """Resolution context handed to compiled predicates."""

    def __init__(self, getter, prev_getter, tick, day, hour, flags_getter, latitude=45.0):
        self._get = getter
        self._prev = prev_getter
        self.tick, self.day, self.hour = tick, day, hour
        self._flags = flags_getter
        self.latitude = latitude

    def get(self, name):
        if name == "snow_flag":
            return 1.0 if self._flags("snow_flag") else 0.0
        return self._get(name)

    def prev(self, name):
        return self._prev(name)


class _Resolver:
    def __init__(self, local_states, by_id, aliases=None):
        self.local = set(local_states)
        self.by_id = by_id
        self.aliases = ALIASES | (aliases or {})
        # map unique state name -> (factor_id, var)
        self.global_map = {}
        for fid, spec in by_id.items():
            for s in spec["state"]:
                self.global_map.setdefault(s["name"], []).append((fid, s["name"]))

    def resolve(self, name):
        name = name.strip()
        if name in self.local:
            return (None, name)
        if name in ("era", "latitude"):
            return ("__world__", name)
        if name in self.aliases:
            return self._split(self.aliases[name])
        if "." in name:
            fid, var = name.split(".", 1)
            if fid in self.by_id and var in {s["name"] for s in self.by_id[fid]["state"]}:
                return (fid, var)
            raise TriggerError(f"dotted ref '{name}' does not resolve")
        hits = self.global_map.get(name, [])
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            raise TriggerError(f"ambiguous state name '{name}': {hits}")
        raise TriggerError(f"unknown variable '{name}'")

    @staticmethod
    def _split(dotted):
        fid, var = dotted.split(".", 1)
        return (fid, var)


def _season_cond(text):
    """Return a predicate for seasonal text like 'during spring' / 'first of season'."""
    t = text.lower()
    for key, (lo, hi) in SEASON_WINDOWS.items():
        if key in t:
            if lo <= hi:
                return lambda ctx, lo=lo, hi=hi: lo <= (ctx.day % 365) <= hi
            return lambda ctx, lo=lo, hi=hi: ((ctx.day % 365) >= lo) or ((ctx.day % 365) <= hi - 365)
    if "first of season" in t or "first of the season" in t:
        return lambda ctx: 60 <= (ctx.day % 365) <= 151
    if "first snow" in t:
        return lambda ctx: (ctx.day % 365) >= 300
    return None


def _compile_condition(text, resolver, requires_prev):
    """Compile one condition string to a predicate(ctx) -> bool."""
    m = _WHILE_RE.match(text)
    extra = None
    if m:
        text, extra = m.group(1).strip(), m.group(2).strip()
    season = _season_cond(text)
    if season is not None:
        pred = season
    elif m := _CROSS_RE.match(text):
        name, val, unit, direction = m.group(1), float(m.group(2)), m.group(3), (m.group(4) or "").lower()
        fid, var = resolver.resolve(name)
        requires_prev.append((fid, var))

        def crosses(ctx, name=name, fid=fid, var=var, val=val, direction=direction):
            cur = ctx.get(name if fid is None else f"{fid}.{var}")
            prev = ctx.prev(name if fid is None else f"{fid}.{var}")
            if direction == "downward":
                return prev > val >= cur
            if direction == "upward":
                return prev < val <= cur
            return (prev <= val < cur) or (prev >= val > cur)
        pred = crosses
    elif m := _TRANS_RE.match(text):
        name, a, b = m.group(1), int(m.group(2)), int(m.group(3))
        fid, var = resolver.resolve(name)
        requires_prev.append((fid, var))

        def trans(ctx, name=name, fid=fid, var=var, a=a, b=b):
            cur = ctx.get(name if fid is None else f"{fid}.{var}")
            prev = ctx.prev(name if fid is None else f"{fid}.{var}")
            return int(prev) == a and int(cur) == b
        pred = trans
    elif m := _TRANS_ANY_RE.match(text):
        name, b = m.group(1), int(m.group(2))
        fid, var = resolver.resolve(name)
        requires_prev.append((fid, var))

        def trans_any(ctx, name=name, fid=fid, var=var, b=b):
            cur = ctx.get(name if fid is None else f"{fid}.{var}")
            prev = ctx.prev(name if fid is None else f"{fid}.{var}")
            return int(prev) != b and int(cur) == b
        pred = trans_any
    elif m := _RANGE_RE.match(text):
        name, lo, hi = m.group(1), float(m.group(2)), float(m.group(3))
        fid, var = resolver.resolve(name)

        def in_range(ctx, name=name, fid=fid, var=var, lo=lo, hi=hi):
            v = ctx.get(name if fid is None else f"{fid}.{var}")
            return lo <= v <= hi
        pred = in_range
    elif m := _CMP_RE.match(text):
        name, op, rhs = m.group(1).strip(), m.group(2), m.group(3).strip()

        def _parse_rhs(rhs, resolver):
            """Compile-time RHS validation: numbers and name*num products only."""
            try:
                return ([], float(rhs))
            except ValueError:
                pass
            tokens = []
            total = 1.0
            for part in rhs.split("*"):
                part = part.strip()
                try:
                    total *= float(part)
                except ValueError:
                    tokens.append(part)
                    resolver.resolve(part)  # raises TriggerError if unknown
            return (tokens, total)

        rhs_tokens, rhs_base = _parse_rhs(rhs, resolver)
        fid, var = resolver.resolve(name)

        def cmp(ctx, name=name, fid=fid, var=var, op=op,
                tokens=rhs_tokens, base=rhs_base):
            v = ctx.get(name if fid is None else f"{fid}.{var}")
            t = base
            for tok in tokens:
                t *= ctx.get(tok)
            return {"<": v < t, "<=": v <= t, ">": v > t, ">=": v >= t}[op]
        pred = cmp
    else:
        raise TriggerError(f"unparseable condition: '{text}'")

    if extra:
        base = pred
        extra_pred = _compile_condition(extra, resolver, requires_prev)

        def both(ctx, b=base, e=extra_pred):
            return b(ctx) and e(ctx)
        pred = both
    return pred


class CompiledEvent:
    """A compiled viewer event with hysteresis/duration/cooldown logic."""

    def __init__(self, spec, resolver):
        self.type = spec["type"]
        self.cooldown = spec.get("cooldown", 1440)
        self.viewer = spec.get("viewer", "")
        self.trigger_text = spec.get("trigger", "")
        self.requires_prev = []
        self.kind = "state"
        self._conds = []
        self.duration = 0
        self._hold = 0
        self._last_fired = -(10 ** 9)
        self._cold = True
        try:
            text = self.trigger_text.strip()
            text = re.sub(r"\s*\([^)]*\)", "", text).strip()  # drop parenthetical notes
            m = _DUR_RE.search(text)
            if m:
                self.duration = int(m.group(1)) * DURATION_TICKS[m.group(2).rstrip("s").lower()]
                text = text[: m.start()].strip()
            # split top-level conjunctions (and/or + comma = logical AND)
            pieces = [p.strip() for p in re.split(r"\s+(and|or)\s+|,\s*", text, flags=re.I)]
            pieces = [p for p in pieces if p]
            conj = []
            for i in range(1, len(pieces), 2):
                sep = pieces[i].lower() if i < len(pieces) else "and"
                conj.append("or" if sep == "or" else "and")
            conds = []
            for idx, piece in enumerate(pieces[::2]):
                if not piece:
                    continue
                season = _season_cond(piece)
                if season is not None:
                    conds.append(("and", season))
                    continue
                if "high latitude" in piece.lower():
                    conds.append(("and", lambda ctx: ctx.latitude >= 58.0))
                    continue
                c = conj[min(idx, len(conj) - 1)] if conj else "and"
                conds.append((c, _compile_condition(piece, resolver, self.requires_prev)))
            self._conds = conds
        except (TriggerError, Exception) as e:  # noqa: BLE001 - manual fallback
            self._conds = []
            self.kind = "manual"

    @property
    def is_manual(self):
        return self.kind == "manual"

    def step(self, ctx):
        """Evaluate for this tick; returns True when the event should fire."""
        if self._cold:
            # first tick: seed prev references, never fire immediately
            self._cold = False
            return False
        result = True
        for conj, pred in self._conds:
            r = pred(ctx)
            result = (result or r) if conj == "or" else (result and r)
            if not result:
                break
        # duration gating
        if self.duration > 0:
            if result:
                self._hold += 1
            else:
                self._hold = 0
            result = self._hold >= self.duration
        if result:
            if ctx.tick - self._last_fired < self.cooldown:
                return False
            self._last_fired = ctx.tick
            return True
        return False

    def force_fire(self, tick):
        if tick - self._last_fired < self.cooldown:
            return False
        self._last_fired = tick
        return True
