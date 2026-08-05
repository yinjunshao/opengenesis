"""OpenGenesis engine - tick_formula parser and safe evaluator.

The registry's tick_formula strings are a small domain language:
  stmt      := assign | if_stmt
  assign    := target op expr [',' target op expr ...]
  target    := identifier          (state var, intermediate, or bare flag)
  op        := '=' | '+=' | '-=' | '*=' | '/='
  if_stmt   := 'if' cond ':' body   (body extends until the next 'if' or end)
  expr      := Python expression over the formula environment (states, params,
               inputs, stdlib functions). Ternary 'x if c else y' is supported.

Bare identifiers (e.g. 'ignition', 'flood_event') set a trigger flag on the
factor instead of assigning a value. All evaluation is restricted: only names
present in the provided environment may be referenced (no builtins, no
attribute access, no imports).
"""
from __future__ import annotations

import ast
import re

_STMT_RE = re.compile(r"^\s*(if\s+.+)$", re.S)
_IF_RE = re.compile(r"^\s*if\s+(.+?):\s*(.*)$", re.S)
_ASSIGN_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*(\+|-|\*|/)?=\s*(.*)$", re.S)
_FLAG_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_CALL_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)\s*$", re.S)


class FormulaError(Exception):
    pass


def _split_top_level(text: str, sep: str = ";") -> list[str]:
    """Split on sep at paren/bracket depth 0."""
    parts, depth, cur = [], 0, []
    for ch in text:
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        if ch == sep and depth == 0:
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    if "".join(cur).strip():
        parts.append("".join(cur).strip())
    return [p for p in parts if p]


def _split_commas(text: str) -> list[str]:
    return [p.strip() for p in _split_top_level(text, ",") if p.strip()]


def parse_formula(formula: str) -> list:
    """Parse a tick_formula string into statement tuples.

    Returns a list of:
      ("assign", target, op, expr)            op in "= += -= *= /="
      ("if", cond_expr, [statements])
      ("flag", name)                          bare identifier -> trigger flag
      ("action", name, args)                  engine-action call, e.g. conflict_ladder_roll(06)
    """
    raw = _split_top_level(formula)
    statements: list = []
    i = 0
    while i < len(raw):
        piece = raw[i]
        m = _IF_RE.match(piece)
        if m:
            cond, body = m.group(1).strip(), m.group(2).strip()
            body_parts = [body] if body else []
            j = i + 1
            while j < len(raw) and not _IF_RE.match(raw[j]):
                body_parts.append(raw[j])
                j += 1
            body_stmts = []
            for bp in body_parts:
                body_stmts.extend(_parse_assignments(bp))
            statements.append(("if", cond, body_stmts))
            i = j
        else:
            statements.extend(_parse_assignments(piece))
            i += 1
    return statements


def _parse_assignments(piece: str) -> list:
    out = []
    for sub in _split_commas(piece):
        sub = sub.strip()
        if not sub:
            continue
        m = _ASSIGN_RE.match(sub)
        if m:
            op = (m.group(2) or "") + "="
            out.append(("assign", m.group(1), op, m.group(3).strip()))
        elif (m := _CALL_RE.match(sub)):
            out.append(("action", m.group(1), m.group(2).strip()))
        elif _FLAG_RE.match(sub):
            out.append(("flag", sub))
        else:
            raise FormulaError(f"unparseable statement: '{sub}'")
    return out


def _check_node(node: ast.AST, env: dict, where: str):
    """Reject anything outside the whitelisted environment."""
    if isinstance(node, ast.Name):
        if node.id not in env:
            raise FormulaError(f"unknown identifier '{node.id}' in {where}")
    elif isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in env:
            raise FormulaError(f"unknown function call in {where}: {ast.dump(node.func)}")
    elif isinstance(node, ast.Attribute):
        raise FormulaError(f"attribute access forbidden in {where}: {ast.dump(node)}")
    elif isinstance(node, ast.Import) or isinstance(node, ast.ImportFrom):
        raise FormulaError("imports forbidden")
    for child in ast.iter_child_nodes(node):
        _check_node(child, env, where)


def compile_expr(expr: str, allowed: set, where: str = "formula"):
    """Validate against the allowed-name set and precompile to a code object.

    Compiling once at load time removes ast.parse/compile from the hot loop
    (~50-100us per expression per tick at 54 factors x ~10 statements).
    """
    tree = ast.parse(expr, mode="eval")
    _check_node(tree, allowed, where)
    return compile(tree, "<formula>", "eval")


def eval_expr(expr: str, env: dict, where: str = "formula"):
    """Safely evaluate one expression against the environment."""
    return exec_prepared(compile_expr(expr, set(env), where), env)


def exec_prepared(code, env: dict):
    """Evaluate a precompiled code object against the environment."""
    return eval(code, {"__builtins__": {}}, env)


def prepare_statements(statements: list, allowed: set) -> list:
    """Replace expression strings with precompiled code objects.

    `allowed` = states | params | stdlib | input states | engine context |
    assigned intermediates for the factor.
    """
    assigned = set()
    for stmt in statements:
        if stmt[0] == "assign":
            assigned.add(stmt[1])
    allowed = allowed | assigned

    def prep(stmt):
        kind = stmt[0]
        if kind == "assign":
            return ("assign", stmt[1], stmt[2], compile_expr(stmt[3], allowed, f"assign {stmt[1]}"))
        if kind == "if":
            return ("if", compile_expr(stmt[1], allowed, "if-condition"),
                    [prep(s) for s in stmt[2]])
        return stmt  # flag / action: nothing to compile

    return [prep(s) for s in statements]


def run_statements(statements: list, env: dict, flags: dict) -> None:
    """Execute parsed/prepared statements, writing into env; flags into `flags`."""
    for stmt in statements:
        kind = stmt[0]
        if kind == "assign":
            _, target, op, code = stmt
            value = exec_prepared(code, env)
            if op == "+=":
                env[target] = env.get(target, 0.0) + value
            elif op == "-=":
                env[target] = env.get(target, 0.0) - value
            elif op == "*=":
                env[target] = env.get(target, 0.0) * value
            elif op == "/=":
                env[target] = env.get(target, 0.0) / (value if value else 1e-9)
            else:
                env[target] = value
        elif kind == "flag":
            flags[stmt[1]] = True
        elif kind == "action":
            flags[stmt[1]] = True   # engine-action trigger (e.g. conflict_ladder_roll)
        elif kind == "if":
            _, cond, body = stmt
            if exec_prepared(cond, env):
                run_statements(body, env, flags)
        else:
            raise FormulaError(f"unknown statement kind {kind}")
