#!/usr/bin/env python3
"""OpenGenesis Ecosystem Factor System - Tier 0 registry validator.

Enforces 11_Ecosystem_Factor_System.md schema + invariants V1-V6, prints a
per-factor report, writes validation_report.txt, and renders catalog_tier0.md
(human-readable full catalog) from the machine-readable registry.

Exit code 0 = green (no errors). Warnings are advisory.
Usage: python validate_factors.py [path/to/tier0_registry.json]
"""
import ast
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
ENGINE_DIR = os.path.join(os.path.dirname(os.path.dirname(ROOT)), "engine")
if ENGINE_DIR not in sys.path:
    sys.path.insert(0, ENGINE_DIR)
REG_PATH = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "tier0_registry.json")
REPORT_PATH = os.path.join(ROOT, "validation_report.txt")
CATALOG_PATH = os.path.join(ROOT, "catalog_tier0.md")

DOMAINS = {"climate", "ecology", "physio", "patho", "resource", "social", "psych", "disaster", "micro"}
SCOPES = {"tile", "agent", "population", "world"}
SYSTEM_TAGS = {
    "02-stage1", "02-stage2", "02-stage3", "02-stage4", "02-stage5", "02-stage6",
    "03-actions", "03-knowledge", "03-craft", "03-experiment", "03-discoveries", "03-build",
    "04-drives", "04-memory", "04-lineage", "04-communication",
    "05-scheduler", "05-fluid-layer", "05-structure",
    "06-gossip", "06-reputation", "06-trade", "06-conflict", "06-culture", "06-governance", "06-norms",
    "07-kpi", "env-weather",
}
V1_MECHANISM_HINTS = (
    "decay", "clamp", "approach", "recurrent", "outflow", "recharge", "discharge", "reset",
    "saturat", "revert", "release", "return", "feedback", "floor", "drift", "recovery",
    "healing", "rebuild", "bounds", "bounded", "drain", "replenish", "re-aeration",
    "die-off", "window", "limited", "consumed", "culling", "pressure", "crash", "re-wild",
    "labor", "bound", "resets", "mean-reverting", "proportional", "buffer", "absorb",
    "burnout", "burns", "depletion", "remove", "clear", "immune", "preservation",
    "seasonal", "replaces", "rebalance", "caps", "expenditure", "losses", "balance",
)
STDLIB = {
    "clamp", "lerp", "sig", "decay", "ou", "eps", "day", "hour", "f", "Q10",
    "max", "min", "abs", "sin", "cos", "pi", "sqrt", "exp", "log", "floor",
    "markov", "base", "dt", "tick", "t", "seed",
}
ERAS = ["0", "1", "2", "3", "4"]
MIN_EVENTS = 2
MIN_LINKS = 3
MIN_COOLDOWN = 60
ID_RE = re.compile(r"^[a-z]+\.[a-z0-9_]+$")
EVENT_RE = re.compile(r"^[a-z]+\.[a-z0-9_.]+$")
NUM_RE = re.compile(r"[-+]?\d*\.?\d+")
IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
ASSIGN_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=")

errors = []
warnings = []


def err(fid, msg):
    errors.append(f"[{fid}] {msg}")


def warn(fid, msg):
    warnings.append(f"[{fid}] {msg}")


def check_numeric_bounds(fid, hooks, key, lo, hi):
    """Verify only the VALUE after the '=>'/'->' arrow (trigger thresholds are conditions, not bounds)."""
    for name, expr in hooks.get(key, {}).items():
        for arrow in ("=>", "->"):
            if arrow in expr:
                expr = expr.rsplit(arrow, 1)[-1]
                break
        nums = [float(n) for n in NUM_RE.findall(expr)]
        if not nums:
            err(fid, f"hook '{key}.{name}' has no numeric value after '=>' to verify")
            continue
        for n in nums:
            if not (lo <= n <= hi):
                err(fid, f"hook '{key}.{name}' value {n} outside [{lo}, {hi}]")


def formula_identifiers(formula):
    """Return (assigned, used) identifier sets from a formula."""
    assigned, used = set(), set()
    for part in formula.split(";"):
        m = ASSIGN_RE.match(part)
        if m:
            assigned.add(m.group(1))
        used.update(IDENT_RE.findall(part))
    return assigned, used


def main():
    with open(REG_PATH, "r", encoding="utf-8") as fh:
        reg = json.load(fh)

    # ---- registry level ----
    if reg.get("schema_version") not in ("1.0", "1.1"):
        err("REGISTRY", f"schema_version must be 1.0/1.1, got {reg.get('schema_version')}")
    tier = reg.get("tier")
    if tier != 0:
        err("REGISTRY", f"tier must be 0 for this file, got {tier}")
    factors = reg.get("factors", [])
    if not isinstance(factors, list) or len(factors) < 40:
        err("REGISTRY", f"Tier 0 requires 40-60 factors, got {len(factors)}")
    if len(factors) > 60:
        warn("REGISTRY", f"factor count {len(factors)} exceeds Tier 0 ceiling of 60 - move extras to tier1")

    ids = [f["id"] for f in factors]
    if len(ids) != len(set(ids)):
        dupes = {i for i in ids if ids.count(i) > 1}
        err("REGISTRY", f"duplicate factor ids: {dupes}")
    for i in ids:
        if not ID_RE.match(i):
            err("REGISTRY", f"id '{i}' violates domain.qualifier convention")

    engine_context = set(reg.get("engine_context", []))
    registry_stdlib = set(reg.get("stdlib", [])) | STDLIB  # registry vocabulary is source of truth
    by_id = {f["id"]: f for f in factors}
    n_links = 0
    n_micro = 0

    # ---- per-factor checks ----
    for f in factors:
        fid = f["id"]
        if f.get("tier") != 0:
            err(fid, "tier must be 0")
        if f.get("domain") not in DOMAINS:
            err(fid, f"domain '{f.get('domain')}' not in {sorted(DOMAINS)}")
        if f.get("scope") not in SCOPES:
            err(fid, f"scope '{f.get('scope')}' not in {sorted(SCOPES)}")

        # state
        states = f.get("state", [])
        if not states:
            err(fid, "no state variables declared")
        snames = [s["name"] for s in states]
        if len(snames) != len(set(snames)):
            err(fid, f"duplicate state names {snames}")
        for s in states:
            rng = s.get("range")
            if not rng or len(rng) != 2 or rng[0] >= rng[1]:
                err(fid, f"state '{s['name']}' range must be [lo, hi] with lo < hi")
                continue
            init = s.get("init")
            if init is None or not (rng[0] <= init <= rng[1]):
                err(fid, f"state '{s['name']}' init {init} outside range {rng}")

        # restore (V1)
        if not f.get("restore"):
            err(fid, "V1: missing 'restore' (declared negative-feedback mechanism)")
        if f.get("tick_formula") not in (None, ""):
            if f.get("restore") and not any(tok in f["restore"] for tok in V1_MECHANISM_HINTS):
                warn(fid, "V1: restore text does not name an explicit mechanism (decay/clamp/approach/etc)")

        # V7: no use-before-assign of formula intermediates (statement order matters).
        # States, params, stdlib, inputs, engine context, and engine defaults are
        # pre-available; only intermediates assigned later in the same formula count.
        try:
            from evaluator import parse_formula
            formula = f.get("tick_formula", "")
            stmts = parse_formula(formula)
            available = (set(snames) | registry_stdlib | set(engine_context)
                         | set(f.get("params", {}).keys()))
            for inp in f.get("inputs", []):
                if inp in by_id:
                    available.update(s["name"] for s in by_id[inp].get("state", []))
            used_before_assign = []

            def check_expr(expr, available):
                for node in ast.walk(ast.parse(expr, mode="eval")):
                    if isinstance(node, ast.Name) and node.id not in available:
                        used_before_assign.append(node.id)

            def walk(stmts, available):
                for stmt in stmts:
                    if stmt[0] == "assign":
                        check_expr(stmt[3], available)
                        available.add(stmt[1])
                    elif stmt[0] == "if":
                        check_expr(stmt[1], available)
                        walk(stmt[2], available)

            walk(stmts, set(available))
            for name in used_before_assign:
                err(fid, f"V7: intermediate '{name}' used before it is assigned "
                         f"(statement order matters - assign before use)")
        except Exception as e:  # noqa: BLE001 - parse failures reported elsewhere
            if "unparseable" not in str(e):
                warn(fid, f"V7 scan skipped: {e}")

        # formula identifiers
        formula = f.get("tick_formula", "")
        assigned, used = formula_identifiers(formula)
        allowed = set(snames) | registry_stdlib | set(engine_context) | set(f.get("params", {}).keys()) | assigned
        for inp in f.get("inputs", []):
            if inp in by_id:
                allowed.update(s["name"] for s in by_id[inp].get("state", []))
        unknown = used - allowed
        for u in sorted(unknown):
            warn(fid, f"formula identifier '{u}' undeclared (add to params/engine_context/inputs)")
        dead = [s for s in snames if s not in formula and s not in f.get("restore", "")
                and s not in json.dumps(f.get("hooks", {}))]
        for s in dead:
            warn(fid, f"state '{s}' never referenced in formula/restore/hooks (dead state?)")

        # era profile (temporal evolution)
        ep = f.get("era_profile", {})
        esp = f.get("era_scaled_params", [])
        if sorted(ep.keys()) != ERAS:
            err(fid, f"era_profile keys {sorted(ep.keys())} != {ERAS}")
        for era in ERAS:
            vals = ep.get(era, [])
            if len(vals) != len(esp):
                err(fid, f"era_profile[{era}] length {len(vals)} != era_scaled_params length {len(esp)}")
        for p in esp:
            if p not in f.get("params", {}) and p not in registry_stdlib and p not in assigned:
                warn(fid, f"era_scaled_param '{p}' has no default in params")
        # era convention: params base = era-0 value; era_profile[0] must be 1.0
        # (base applies) or 0.0 (technology gate - unavailable at era 0)
        era0 = ep.get("0", [])
        for i, v in enumerate(era0):
            if v not in (0.0, 1.0):
                warn(fid, f"era_profile[0][{i}] = {v} - convention is 1.0 (base) or 0.0 (tech gate); "
                          f"params base should carry the era-0 value")

        # links (V4 / chaining rule)
        links = f.get("links", [])
        if len(links) < MIN_LINKS:
            err(fid, f"cross-system chaining requires >= {MIN_LINKS} links, got {len(links)}")
        n_links += len(links)
        for l in links:
            if l not in by_id and l not in SYSTEM_TAGS:
                err(fid, f"link '{l}' does not resolve to a factor id or system tag")
        if links:
            factor_links = [l for l in links if l in by_id]
            if not factor_links:
                warn(fid, "links are all system tags - no factor-to-factor edges")

        # hooks bounds (V5)
        check_numeric_bounds(fid, f.get("hooks", {}), "difficulty", -1.0, 1.0)
        check_numeric_bounds(fid, f.get("hooks", {}), "modifiers", 0.75, 1.30)
        acc = f.get("hooks", {}).get("accumulators", {})
        for name, expr in acc.items():
            if name not in {"cruelty", "fame", "chaos", "trust", "progress"}:
                warn(fid, f"accumulator '{name}' not in canonical set (cruelty/fame/chaos/trust/progress)")

        # events (V2 + dual-layer)
        evs = f.get("events", [])
        if len(evs) < MIN_EVENTS:
            err(fid, f"dual-layer output requires >= {MIN_EVENTS} viewer events, got {len(evs)}")
        for e in evs:
            if not EVENT_RE.match(e.get("type", "")):
                err(fid, f"event type '{e.get('type')}' violates convention")
            if not e.get("trigger"):
                err(fid, f"event '{e.get('type')}' missing trigger")
            cd = e.get("cooldown")
            if not isinstance(cd, (int, float)) or cd < MIN_COOLDOWN:
                err(fid, f"event '{e.get('type')}' cooldown {cd} < {MIN_COOLDOWN} (V2)")
            if not e.get("viewer"):
                err(fid, f"event '{e.get('type')}' missing viewer-facing text (Layer B)")

        # micro subsystems (infinite expandability)
        ms = f.get("micro_subsystems", [])
        if len(ms) < 1:
            err(fid, "infinite expandability requires >= 1 micro_subsystem")
        n_micro += len(ms)

        # science grounding
        if not f.get("science"):
            err(fid, "missing 'science' (real-world analog citation)")

        # schema 1.1: delta model fields
        if reg.get("schema_version") == "1.1":
            mutable = f.get("mutable", False)
            if not isinstance(mutable, bool):
                err(fid, "'mutable' must be a boolean")
            if mutable:
                dd = f.get("delta_decay")
                if not isinstance(dd, (int, float)) or not (0.0 <= dd <= 1.0):
                    err(fid, f"'delta_decay' must be in [0,1] when mutable, got {dd}")
            for t in f.get("causal_agent_triggers", []):
                if not t.get("action") or t.get("var") not in snames:
                    err(fid, f"causal trigger '{t.get('action')}' targets unknown var '{t.get('var')}'")
                if not isinstance(t.get("delta"), (int, float)):
                    err(fid, f"causal trigger '{t.get('action')}' delta must be numeric")

    # ---- link graph (V4) ----
    # Weak connectivity is UNDIRECTED: a factor that consumes the main cluster is connected to it.
    adj = {fid: [l for l in f["links"] if l in by_id] for fid, f in by_id.items()}
    undirected = {fid: set(adj[fid]) for fid in adj}
    for fid in adj:
        for nbr in adj[fid]:
            undirected.setdefault(nbr, set()).add(fid)
    seen, comps = set(), 0
    for start in undirected:
        if start in seen:
            continue
        comps += 1
        stack = [start]
        while stack:
            v = stack.pop()
            if v in seen:
                continue
            seen.add(v)
            stack.extend(undirected.get(v, []))
    if comps > 1:
        warn("GRAPH", f"factor link graph has {comps} weakly-connected components - isolated clusters reduce emergence")
    # directed cycles (real feedback loops) + V4 sign audit: every cycle must contain >=1
    # factor with an explicit restoring mechanism (negative feedback present in the loop)
    cycles = []
    color = {fid: 0 for fid in by_id}  # 0 white 1 grey 2 black
    stack_path = []

    def dfs(v):
        color[v] = 1
        stack_path.append(v)
        for w in adj.get(v, []):
            if color[w] == 1:
                cycles.append("->".join(stack_path[stack_path.index(w):] + [w]))
            elif color[w] == 0:
                dfs(w)
        stack_path.pop()
        color[v] = 2

    for v in by_id:
        if color[v] == 0:
            dfs(v)
    no_restore_cycles = [
        c for c in cycles
        if all(not by_id.get(i, {}).get("restore") for i in set(c.split("->")))
    ]
    if cycles:
        if no_restore_cycles:
            warn("GRAPH", f"V4: {len(no_restore_cycles)} cycle(s) contain NO restoring term - possible positive-only feedback:")
            for c in no_restore_cycles[:5]:
                warn("GRAPH", f"  cycle: {c}")
        else:
            print(f"V4 audit: all {len(cycles)} directed feedback cycles contain >=1 restoring term (pass)")

    # ---- report ----
    lines = []
    lines.append("OpenGenesis Factor Registry - Validation Report")
    lines.append(f"registry: {os.path.basename(REG_PATH)}  schema v{reg.get('schema_version')}  tier {reg.get('tier')}")
    lines.append(f"factors: {len(factors)}  (Tier 0 spec: 40-60)")
    lines.append("")
    by_domain = {}
    for f in factors:
        by_domain.setdefault(f["domain"], []).append(f["id"])
    lines.append("domain breakdown:")
    for d in sorted(by_domain):
        lines.append(f"  {d:10s} {len(by_domain[d]):2d}  {', '.join(by_domain[d])}")
    lines.append("")
    lines.append(f"link edges (factor->factor): {sum(len(v) for v in adj.values())}  avg {sum(len(v) for v in adj.values())/max(1,len(factors)):.2f}/factor  components: {comps}")
    lines.append(f"micro_subsystems declared: {n_micro}  (avg {n_micro/max(1,len(factors)):.1f}/factor)")
    lines.append("")
    lines.append("invariants:")
    lines.append(f"  V1 restore declared        : {'PASS' if not any('V1' in e for e in errors) else 'FAIL'} ({len([f for f in factors if f.get('restore')])}/{len(factors)} factors)")
    lines.append(f"  V2 event cooldowns >= 60   : {'PASS' if not any('cooldown' in e for e in errors) else 'FAIL'}")
    lines.append(f"  V4 link graph connected    : {'PASS' if comps == 1 else 'WARN'} ({comps} component(s))")
    lines.append(f"  V5 hook numeric bounds     : {'PASS' if not any('hook' in e for e in errors) else 'FAIL'}")
    lines.append(f"  V6 scope/cost profile      : {collections_Counter([f.get('scope') for f in factors])}")
    lines.append("")
    lines.append(f"ERRORS:   {len(errors)}")
    for e in errors:
        lines.append(f"  ERR {e}")
    lines.append(f"WARNINGS: {len(warnings)}")
    for w in warnings:
        lines.append(f"  WRN {w}")
    report = "\n".join(lines)

    with open(REPORT_PATH, "w", encoding="utf-8") as fh:
        fh.write(report + "\n")
    print(report)

    # ---- render catalog ----
    md = render_catalog(reg, by_id)
    with open(CATALOG_PATH, "w", encoding="utf-8") as fh:
        fh.write(md)

    print(f"\nreport  -> {REPORT_PATH}")
    print(f"catalog -> {CATALOG_PATH}")
    sys.exit(1 if errors else 0)


def collections_Counter(items):
    counts = {}
    for i in items:
        counts[i] = counts.get(i, 0) + 1
    return dict(sorted(counts.items()))


def render_catalog(reg, by_id):
    out = []
    out.append("# Tier 0 Factor Catalog (generated by validate_factors.py - DO NOT EDIT BY HAND)")
    out.append("")
    out.append(f"Source: `factors/tier0_registry.json` (schema v{reg.get('schema_version')}, tier {reg.get('tier')}).")
    out.append(f"{len(reg['factors'])} factors. Tick unit: {reg.get('tick_unit')}.")
    out.append("")
    out.append("| id | domain | scope | state | core formula | key events | links | micro-subsystems |")
    out.append("|---|---|---|---|---|---|---|---|")
    for f in sorted(reg["factors"], key=lambda x: x["id"]):
        states = ", ".join(f"{s['name']}({s.get('init')})" for s in f["state"])
        evs = "; ".join(e["type"] for e in f["events"][:2])
        links = ", ".join(f["links"][:4]) + ("..." if len(f["links"]) > 4 else "")
        micro = ", ".join(f["micro_subsystems"])
        formula = f["tick_formula"].replace("|", "/").replace("\n", " ")
        if len(formula) > 110:
            formula = formula[:107] + "..."
        out.append(f"| `{f['id']}` | {f['domain']} | {f['scope']} | {states} | `{formula}` | {evs} | {links} | {micro} |")
    out.append("")
    out.append("## Full entries")
    out.append("")
    for f in sorted(reg["factors"], key=lambda x: x["id"]):
        out.append(f"### {f['name']} (`{f['id']}`)")
        out.append("")
        out.append(f"- **domain:** {f['domain']} · **scope:** {f['scope']} · **tier:** {f['tier']}")
        out.append(f"- **science:** {f['science']}")
        out.append(f"- **state:** " + "; ".join(f"{s['name']} init {s.get('init')} range {s.get('range')} ({s.get('unit')})" for s in f["state"]))
        out.append(f"- **tick:** `{f['tick_formula']}`")
        out.append(f"- **restore (V1):** {f['restore']}")
        if f.get("params"):
            out.append(f"- **params:** " + ", ".join(f"{k}={v}" for k, v in f["params"].items()))
        out.append(f"- **hooks:** " + "; ".join(f"{k}: {v}" for k, d in f.get("hooks", {}).items() for v in [d] and [", ".join(f'{n}->{e}' for n, e in d.items())]))
        out.append("")
        out.append("**Viewer events (Layer B):**")
        for e in f["events"]:
            out.append(f"- `{e['type']}` (cooldown {e.get('cooldown')} ticks, trigger: {e.get('trigger')}) — *{e.get('viewer')}*")
        out.append("")
        out.append(f"**Cross-system links ({len(f['links'])}):** " + ", ".join(f"`{l}`" for l in f["links"]))
        out.append(f"**Micro-subsystems (unlock path):** " + ", ".join(f"`{m}`" for m in f["micro_subsystems"]))
        if f.get("era_scaled_params"):
            out.append(f"**Era profile** (`{', '.join(f['era_scaled_params'])}`): " + " | ".join(f"era {k}: {v}" for k, v in f["era_profile"].items()))
        if f.get("notes"):
            out.append(f"**Notes:** {f['notes']}")
        out.append("")
        out.append("---")
        out.append("")
    return "\n".join(out)


if __name__ == "__main__":
    main()
