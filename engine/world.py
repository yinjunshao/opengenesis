"""OpenGenesis engine - the world.

Discrete tick loop (1 tick = 1 sim-minute, 1440 ticks = 1 sim-day) over the
54-factor Tier 0 registry. Implements the roadmap's dual-state model:

    final = clamp( base_formula(prev_state - accumulated_delta) + accumulated_delta,
                   declared_range )
    accumulated_delta *= (1 - delta_decay) each tick

Base formulas are immutable; agents only write deltas (with attribution).
Layer A (research): daily per-factor summaries + sampled full-resolution series.
Layer B (spectator): compiled viewer events with cooldowns, logged to JSONL.
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import random

from evaluator import run_statements
from events import _Ctx
from formulas import build_env, factor_rng
from orchestrator.event_validator import filter_world_record
from registry import WorldSpec

DELTA_CLAMP = 0.5       # max |accumulated agent delta| per state var (balance cap)
TICKS_PER_DAY = 1440


class World:
    def __init__(self, registry_path=None, seed=42, era=0, region_mult=0.7,
                 output_dir="output", param_overrides=None, latitude=45.0):
        self.spec = WorldSpec(registry_path)
        # world-persistent environmental pathogen reservoirs
        # pathogen_uid -> list[WorldPoint] (bog patches, corpses, rot)
        self.pathogen_reservoirs: dict = {}
        self.seed = seed
        self.era = era
        self.region_mult = region_mult
        self.latitude = latitude
        self.tick = 0
        self.events = []
        self.audit = []
        self._day_stats = {}          # factor_id -> var -> [sum, min, max, n, delta_sum]
        self._lightning_rng = random.Random(seed ^ 0x5EED)
        self._world_rng = random.Random(seed)
        self.param_overrides = param_overrides or {}
        self.output_dir = output_dir
        os.makedirs(output_dir, exist_ok=True)
        self._series_fh = None
        self._daily_fh = None
        self._event_fh = None
        self._audit_fh = None
        self.stats = {"ticks": 0, "events_fired": 0, "manual_events": 0,
                      "deltas_applied": 0, "compile_warnings": []}
        self._compile_warnings()

    # ------------------------------------------------------------------ setup
    def _compile_warnings(self):
        for rt in self.spec.runtimes.values():
            for ev in rt.events:
                if ev.is_manual:
                    self.stats["compile_warnings"].append(
                        f"{rt.id} / {ev.type}: trigger '{ev.trigger_text}' -> MANUAL event")

    def _open_logs(self):
        base = self.output_dir
        self._series_fh = open(os.path.join(base, "state_series.csv"), "w", newline="", encoding="utf-8")
        self._daily_fh = open(os.path.join(base, "daily_summary.csv"), "w", newline="", encoding="utf-8")
        self._event_fh = open(os.path.join(base, "events.jsonl"), "w", encoding="utf-8")
        self._audit_fh = open(os.path.join(base, "delta_audit.csv"), "w", newline="", encoding="utf-8")
        csv.writer(self._series_fh).writerow(["tick", "factor_id", "var", "base", "delta", "final"])
        csv.writer(self._daily_fh).writerow(
            ["day", "factor_id", "var", "mean", "min", "max", "delta_sum", "final"])
        csv.writer(self._audit_fh).writerow(
            ["tick", "factor_id", "var", "delta", "agent_id", "action", "seed_used"])

    def _close_logs(self):
        for fh in (self._series_fh, self._daily_fh, self._event_fh, self._audit_fh):
            if fh:
                fh.close()

    # ------------------------------------------------------------------ deltas
    def apply_delta(self, factor_id, var, amount, agent_id="system", action="manual"):
        """Agent writes a tick-delta to a factor state (attributed + audited)."""
        rt = self.spec.runtimes.get(factor_id)
        if rt is None:
            raise KeyError(f"unknown factor {factor_id}")
        if var not in rt.deltas:
            raise KeyError(f"{factor_id} has no state '{var}'")
        if not rt.spec.get("mutable", False):
            self.stats["compile_warnings"].append(
                f"delta to non-mutable factor {factor_id}.{var} ignored")
            return
        new_delta = max(-DELTA_CLAMP, min(DELTA_CLAMP, rt.deltas.get(var, 0.0) + amount))
        rt.deltas[var] = new_delta
        rt.agents_this_tick.add(agent_id)
        self.audit.append((self.tick, factor_id, var, amount, agent_id, action,
                           f"{self.seed}+{self.tick}"))
        self.stats["deltas_applied"] += 1

    def apply_action(self, action, agent_id="agent", repeat=1):
        """Apply a named action from the registry's causal_agent_triggers matrix."""
        entries = self.spec.action_index.get(action)
        if not entries:
            raise KeyError(f"unknown action '{action}' (registry causal_agent_triggers)")
        for _ in range(repeat):
            for fid, var, delta in entries:
                self.apply_delta(fid, var, delta, agent_id=agent_id, action=action)

    def fire_event(self, factor_id, event_type, narrative=None):
        """Fire a manual/discovery event (e.g. knowledge unlocks, Phase 3 hooks)."""
        rt = self.spec.runtimes.get(factor_id)
        if rt is None:
            return
        for ev in rt.events:
            if ev.type == event_type:
                if ev.force_fire(self.tick):
                    self._emit(rt, ev, narrative or ev.viewer)
                return

    # ------------------------------------------------------------------ tick
    def _snapshot(self):
        for rt in self.spec.runtimes.values():
            rt.prev = dict(rt.states)
            rt.agents_this_tick = set()

    def _factor_env(self, rt):
        rng = factor_rng(self.seed, self.tick, rt.id)
        env = build_env(rng, self.seed, self.tick, self.era, self.region_mult)
        spec = rt.spec
        # base state = prev minus agent delta (delta handled additively after formula)
        for var, val in rt.prev.items():
            env[var] = val - rt.deltas.get(var, 0.0)
        # params with era scaling
        esp = spec.get("era_scaled_params", [])
        prof = spec.get("era_profile", {})
        era_mult = prof.get(str(self.era), [1.0] * len(esp))
        for i, p in enumerate(esp):
            base = spec.get("params", {}).get(p, 0.0)
            env[p] = base * (era_mult[i] if i < len(era_mult) else 1.0)
        for p, v in spec.get("params", {}).items():
            env.setdefault(p, v)
        for p, v in self.param_overrides.get(rt.id, {}).items():
            env[p] = v
        # input factors' live states (local states/params win on name collision)
        for inp in spec.get("inputs", []):
            inp_rt = self.spec.runtimes.get(inp)
            if inp_rt is not None:
                for var, val in inp_rt.states.items():
                    env.setdefault(var, val)
        # engine-provided context
        for name, val in self.spec.engine_defaults.items():
            env.setdefault(name, val)
        # persist last tick's intermediates (shiver, T_target, stagnation, ...):
        # formulas may read an intermediate assigned in a prior tick
        for name, val in rt.env.items():
            env.setdefault(name, val)
        env["era"] = float(self.era)
        env["lightning"] = self._lightning()
        return env, rng

    def _lightning(self):
        fi = self.spec.runtimes["disaster.fire_index"].states.get("Fi", 0.0)
        h = self.spec.runtimes["climate.humidity"].states.get("H", 0.5)
        if fi > 0.5 and h < 0.4:
            return self._lightning_rng.random() < 0.005
        return False

    def _step_factor(self, rt):
        env, rng = self._factor_env(rt)
        rt.flags = {}
        run_statements(rt.statements, env, rt.flags)
        rt.env = env
        spec = rt.spec
        # final = clamp(computed + delta), decay the delta
        for s in spec["state"]:
            var = s["name"]
            lo, hi = s["range"]
            computed = env.get(var, rt.prev.get(var, 0.0))
            delta = rt.deltas.get(var, 0.0)
            final = max(lo, min(hi, computed + delta))
            rt.states[var] = final
            rt.deltas[var] = 0.0 if abs(delta) < 1e-4 else delta * (1 - spec.get("delta_decay", 0.0))
        return env

    def _event_ctx(self, rt):
        def getter(name):
            if name.startswith("__world__."):
                attr = name.split(".", 1)[1]
                return float(getattr(self, attr))
            if "." in name:
                fid, var = name.rsplit(".", 1)
                r = self.spec.runtimes[fid]
                return r.states.get(var, r.env.get(var, 0.0))
            if name in rt.states:
                return rt.states[name]
            if name in rt.env:
                return rt.env[name]
            return 0.0

        def prev_getter(name):
            if "." in name:
                fid, var = name.rsplit(".", 1)
                return self.spec.runtimes[fid].prev.get(var, 0.0)
            return rt.prev.get(name, 0.0)

        return _Ctx(getter, prev_getter, self.tick, self.tick // TICKS_PER_DAY,
                    (self.tick % TICKS_PER_DAY) / 60.0,
                    lambda name: rt.flags.get(name, False) or bool(rt.env.get(name, False)),
                    latitude=self.latitude)

    def _check_events(self, rt):
        ctx = self._event_ctx(rt)
        for ev in rt.events:
            if ev.is_manual:
                continue
            if ev.step(ctx):
                self._emit(rt, ev, ev.viewer)

    def _emit(self, rt, ev, narrative):
        record = {
            "tick": self.tick,
            "seed_used": f"{self.seed}+{self.tick}+{rt.id}",
            "factor_id": rt.id,
            "event_type": ev.type,
            "narrative": narrative,
            "targets": [rt.id],
            "causal_agent_ids": sorted(rt.agents_this_tick),
            "state": {v: round(rt.states[v], 4) for v in rt.states},
            # hard-coded engine events carry prerequisite tags and are routed
            # through the event pre-validator (anachronism guard etc.)
            "prerequisite_tags": ["tick:>=0"],
        }
        if not filter_world_record(self, record):
            return  # rejected → debug rejected_events audit only (never log)
        self.events.append(record)
        self.stats["events_fired"] += 1
        if self._event_fh is not None and not self._event_fh.closed:
            self._event_fh.write(json.dumps(record) + "\n")

    # ------------------------------------------------------------------ logging
    def _track_day_stats(self, rt, base_env):
        for s in rt.spec["state"]:
            var = s["name"]
            final = rt.states[var]
            base = base_env.get(var, final)
            delta = rt.deltas.get(var, 0.0) / (1 - rt.spec.get("delta_decay", 0.0)) if rt.spec.get("mutable") else 0.0
            st = self._day_stats.setdefault(rt.id, {}).setdefault(var, [0.0, 1e18, -1e18, 0, 0.0])
            st[0] += final
            st[1] = min(st[1], final)
            st[2] = max(st[2], final)
            st[3] += 1
            st[4] += delta

    def _flush_day(self):
        if self._daily_fh is None:
            self._day_stats = {}
            return
        day = self.tick // TICKS_PER_DAY
        w = csv.writer(self._daily_fh)
        for fid in sorted(self._day_stats):
            for var, (s, mn, mx, n, ds) in sorted(self._day_stats[fid].items()):
                w.writerow([day, fid, var, round(s / max(1, n), 4), round(mn, 4),
                            round(mx, 4), round(ds, 4),
                            round(self.spec.runtimes[fid].states[var], 4)])
        self._day_stats = {}

    def _write_series_sample(self, sample_every):
        if self._series_fh is None:
            return
        if self.tick % sample_every == 0:
            w = csv.writer(self._series_fh)
            for rt in self.spec.runtimes.values():
                for var, final in rt.states.items():
                    base = rt.env.get(var, final)
                    delta = rt.deltas.get(var, 0.0)
                    w.writerow([self.tick, rt.id, var, round(base, 4), round(delta, 4), round(final, 4)])

    # ------------------------------------------------------------------ run
    def run(self, ticks, sample_every=60, progress_every=0, on_tick=None):
        """Run `ticks` sim-minutes. on_tick(world) is called after each tick's
        world-state update (agents act here - they observe the fresh state)."""
        self._open_logs()
        try:
            for _ in range(ticks):
                self.tick += 1
                self._snapshot()
                for fid in self.spec.order:
                    rt = self.spec.runtimes[fid]
                    env = self._step_factor(rt)
                    self._check_events(rt)
                    if self.tick % TICKS_PER_DAY == 0:
                        self._track_day_stats(rt, env)
                if self.tick % TICKS_PER_DAY == 0:
                    self._flush_day()
                    if self._audit_fh and self.audit:
                        for row in self.audit:
                            self._audit_fh.write(",".join(str(x) for x in row) + "\n")
                        self.audit.clear()
                if on_tick is not None:
                    on_tick(self)
                self._write_series_sample(sample_every)
                if progress_every and self.tick % progress_every == 0:
                    print(f"  tick {self.tick} ({self.tick // TICKS_PER_DAY}d) "
                          f"events={self.stats['events_fired']}")
            self.stats["ticks"] = self.tick
            self._write_final_state()
        finally:
            self._close_logs()

    def _write_final_state(self):
        final = {"tick": self.tick, "seed": self.seed, "era": self.era,
                 "states": {fid: {v: round(rt.states[v], 4) for v in rt.states}
                            for fid, rt in self.spec.runtimes.items()}}
        with open(os.path.join(self.output_dir, "final_state.json"), "w", encoding="utf-8") as fh:
            json.dump(final, fh, indent=2)

    def state_hash(self):
        """Determinism fingerprint of the whole world."""
        h = hashlib.sha256()
        for fid in sorted(self.spec.runtimes):
            rt = self.spec.runtimes[fid]
            for var in sorted(rt.states):
                h.update(f"{fid}.{var}={rt.states[var]:.6f}".encode())
        return h.hexdigest()[:16]

    def factor_states(self, factor_id):
        rt = self.spec.runtimes[factor_id]
        return dict(rt.states)
