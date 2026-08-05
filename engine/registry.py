"""OpenGenesis engine - registry loader.

Loads tier0_registry.json, compiles each factor's formula + events, and
computes a deterministic evaluation order (topological over factor inputs;
cycle members appended in registry order - results remain deterministic).
"""
from __future__ import annotations

import json
import os
import re

from evaluator import parse_formula, FormulaError
from events import CompiledEvent, _Resolver

REGISTRY_DEFAULT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "OpenGenesis Planning", "factors", "tier0_registry.json")


class FactorRuntime:
    __slots__ = ("spec", "states", "prev", "deltas", "env", "flags",
                 "statements", "events", "agents_this_tick", "id")

    def __init__(self, spec):
        self.spec = spec
        self.id = spec["id"]
        self.states = {s["name"]: float(s["init"]) for s in spec["state"]}
        self.prev = dict(self.states)
        self.deltas = {s["name"]: 0.0 for s in spec["state"]}
        self.env = {}
        self.flags = {}
        self.statements = parse_formula(spec["tick_formula"])
        self.agents_this_tick = set()
        self.events = []


class WorldSpec:
    """Loaded registry: runtimes, ordering, vocabularies, action index."""

    def __init__(self, registry_path=None):
        path = registry_path or REGISTRY_DEFAULT
        with open(path, encoding="utf-8") as fh:
            self.registry = json.load(fh)
        self.runtimes = {f["id"]: FactorRuntime(f) for f in self.registry["factors"]}
        self.by_id = {f["id"]: f for f in self.registry["factors"]}
        self.stdlib = set(self.registry.get("stdlib", []))
        self.engine_context = set(self.registry.get("engine_context", []))
        self.resolver = _Resolver({}, self.by_id)

        # compile events (per-factor resolver: local states win over global names)
        for rt in self.runtimes.values():
            resolver = _Resolver(set(rt.states), self.by_id)
            for e in rt.spec.get("events", []):
                rt.events.append(CompiledEvent(e, resolver))

        self.order = self._topo_order()

        # action -> [(factor_id, var, delta)] index from causal_agent_triggers
        self.action_index = {}
        for f in self.registry["factors"]:
            for t in f.get("causal_agent_triggers", []):
                self.action_index.setdefault(t["action"], []).append(
                    (f["id"], t["var"], float(t["delta"])))

        # engine-provided defaults for names formulas reference but that are
        # neither states, params, stdlib, nor input states
        self.engine_defaults = self._engine_defaults()

        # precompile every formula expression once (keeps the tick loop ast-free)
        from evaluator import prepare_statements
        for rt in self.runtimes.values():
            allowed = set(rt.states) | set(rt.spec.get("params", {})) | self.stdlib
            for inp in rt.spec.get("inputs", []):
                if inp in self.runtimes:
                    allowed |= set(self.runtimes[inp].states)
            allowed |= set(self.engine_context) | set(self.engine_defaults)
            rt.statements = prepare_statements(rt.statements, allowed)

    def _topo_order(self):
        """Tarjan SCC + condensation topological order.

        Factors inside a strongly-connected component (e.g. the climate feedback
        core temperature<->precipitation) evaluate in registry order with live
        reads; the condensation DAG guarantees inputs-before-consumers globally.
        """
        edges = {fid: [] for fid in self.runtimes}
        for fid, rt in self.runtimes.items():
            for inp in rt.spec.get("inputs", []):
                if inp in self.runtimes:
                    edges[inp].append(fid)

        index, low, onstack, stack, comps, counter = {}, {}, set(), [], [], [0]

        def strong(v):
            index[v] = low[v] = counter[0]
            counter[0] += 1
            stack.append(v)
            onstack.add(v)
            for w in edges.get(v, []):
                if w not in index:
                    strong(w)
                    low[v] = min(low[v], low[w])
                elif w in onstack:
                    low[v] = min(low[v], index[w])
            if low[v] == index[v]:
                comp = []
                while True:
                    w = stack.pop()
                    onstack.discard(w)
                    comp.append(w)
                    if w == v:
                        break
                comps.append(comp)

        for v in self.runtimes:
            if v not in index:
                strong(v)

        comp_id = {v: i for i, comp in enumerate(comps) for v in comp}
        comp_edges = {i: set() for i in range(len(comps))}
        for v in self.runtimes:
            for w in edges.get(v, []):
                if comp_id[w] != comp_id[v]:
                    comp_edges[comp_id[v]].add(comp_id[w])
        indeg = {c: 0 for c in comp_edges}
        for outs in comp_edges.values():
            for o in outs:
                indeg[o] += 1
        queue = [c for c, d in indeg.items() if d == 0]
        order_comps = []
        while queue:
            c = queue.pop(0)
            order_comps.append(c)
            for o in comp_edges[c]:
                indeg[o] -= 1
                if indeg[o] == 0:
                    queue.append(o)

        order = []
        for c in order_comps:
            order.extend(comps[c])
        feedback = [sorted(c) for c in comps if len(c) > 1]
        if feedback and not getattr(WorldSpec, "_scc_reported", False):
            WorldSpec._scc_reported = True
            print(f"[registry] feedback-loop SCC(s) evaluated with live reads "
                  f"({sum(len(c) for c in feedback)} factors):")
            for c in feedback:
                print(f"  SCC({len(c)}): {', '.join(c[:8])}{'...' if len(c) > 8 else ''}")
        return order

    def _engine_defaults(self):
        overrides = {
            "noise": 0.3, "temp_comfort": 0.7, "nutrition": 1.0, "rest_bonus": 0.2,
            "activity_mult": 1.0, "fitness": 0.5, "awake": 1.0, "action_energy": 0.0,
            "intake_rate": 0.0, "drink_rate": 0.0, "action_load": 0.0,
            "danger_near": 0.0, "T_storage": 15.0, "health": 1.0, "age_factor": 0.5,
            "era_intensity": 1.0, "cult_area": 0.3, "density": 1.0,
            "structure_quality": 0.3, "era": 0.0, "drift": 1.0,
            "hunt_actions": [],  # list-typed engine input (summed in game_stock)
            "pop": 0.0,          # no settlement population until agents exist (Phase 3)
        }
        ident_re = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
        defaults = {}
        for fid, rt in self.runtimes.items():
            spec = rt.spec
            states = set(rt.states)
            params = set(spec.get("params", {}))
            inputs = set()
            for inp in spec.get("inputs", []):
                if inp in self.runtimes:
                    inputs |= set(self.runtimes[inp].states)
            allowed = states | params | self.stdlib | inputs
            for tok in ident_re.findall(spec["tick_formula"]):
                if tok not in allowed and tok not in defaults:
                    defaults[tok] = overrides.get(tok, 0.0)
        defaults["era"] = 0.0
        return defaults
