"""Advisory evaluator for the translated `Am_Formula` constraint rules.

`schema/formula_logic[_mobile].json` holds LLM-translated summaries and pseudo
expressions for the programmer's constraint callbacks (see
`tools/decompile_formulas.py`). The expressions are a *hint*, not ground truth:
only a small, side-effect-free subset can be evaluated against a decoded
codeplug. This module parses that subset safely (no `eval`, whitelisted AST
nodes only) and reports, per rule, whether it passes, fails, or cannot be
decided from the codeplug data alone.

Nothing here writes or enforces: results are advisory diagnostics for the
editor / CLI (`open-astro validate-cpg`).
"""
from __future__ import annotations

import ast
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

from . import flat

BOOL_PROPS = {"enabled", "valid", "applicable", "editable"}
VALUE_PROPS = {"value", "display_subst", "range_bound"}

_FIELD_RE = re.compile(r"\bfield\((\d+)\)")
_SLOT_RE = re.compile(r"\bslot\((\d+)\)")
# tokens that make an expression non-trivial / unsafe to interpret
_REJECT_RE = re.compile(r"[.\[\]{}\"']|\?|=>|(?<![=!<>])=(?!=)")


def _to_python(expr: str) -> Optional[str]:
    """Rewrite a pseudo-expression to Python syntax; return None if unsupported."""
    if not expr or _REJECT_RE.search(expr):
        return None
    s = expr
    s = s.replace("&&", " and ").replace("||", " or ")
    # `!` negation but not `!=`
    s = re.sub(r"!(?!=)", " not ", s)
    s = _FIELD_RE.sub(r"F(\1)", s)
    s = _SLOT_RE.sub(r"S(\1)", s)
    s = re.sub(r"\btrue\b", "True", s, flags=re.I)
    s = re.sub(r"\bfalse\b", "False", s, flags=re.I)
    return s


_ALLOWED = (
    ast.Expression, ast.BoolOp, ast.And, ast.Or, ast.UnaryOp, ast.Not, ast.Invert,
    ast.USub, ast.UAdd, ast.BinOp, ast.BitAnd, ast.BitOr, ast.BitXor, ast.LShift,
    ast.RShift, ast.Add, ast.Sub, ast.Mult, ast.FloorDiv, ast.Mod,
    ast.Compare, ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE,
    ast.Constant, ast.Call, ast.Name, ast.Load,
)


class Unevaluable(Exception):
    pass


def compile_expr(expr: str) -> Optional[ast.Expression]:
    """Parse the supported subset; None if the expression is outside it."""
    py = _to_python(expr)
    if py is None:
        return None
    try:
        tree = ast.parse(py, mode="eval")
    except SyntaxError:
        return None
    for node in ast.walk(tree):
        if not isinstance(node, _ALLOWED):
            return None
        if isinstance(node, ast.Call):
            if not (isinstance(node.func, ast.Name) and node.func.id in ("F", "S")
                    and len(node.args) == 1 and not node.keywords
                    and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, int)):
                return None
        if isinstance(node, ast.Constant) and not isinstance(node.value, (int, bool)):
            return None
    return tree


class _Ctx:
    """Resolves field ids and slots to integer values from a decoded codeplug."""

    def __init__(self, by_field: Dict[int, Optional[int]], by_slot: Dict[int, Optional[int]]):
        self.by_field = by_field
        self.by_slot = by_slot

    def F(self, fid: int) -> int:
        v = self.by_field.get(fid)
        if v is None:
            raise Unevaluable(f"field {fid} has no unique value")
        return v

    def S(self, slot: int) -> int:
        v = self.by_slot.get(slot)
        if v is None:
            raise Unevaluable(f"slot {slot} has no unique field value")
        return v


def _eval(node: ast.AST, ctx: _Ctx) -> Any:
    if isinstance(node, ast.Expression):
        return _eval(node.body, ctx)
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.BoolOp):
        vals = [_eval(v, ctx) for v in node.values]
        return all(vals) if isinstance(node.op, ast.And) else any(vals)
    if isinstance(node, ast.UnaryOp):
        v = _eval(node.operand, ctx)
        if isinstance(node.op, ast.Not):
            return not v
        if isinstance(node.op, ast.Invert):
            return ~v
        if isinstance(node.op, ast.USub):
            return -v
        return +v
    if isinstance(node, ast.BinOp):
        a, b = _eval(node.left, ctx), _eval(node.right, ctx)
        op = node.op
        if isinstance(op, ast.BitAnd):
            return a & b
        if isinstance(op, ast.BitOr):
            return a | b
        if isinstance(op, ast.BitXor):
            return a ^ b
        if isinstance(op, ast.LShift):
            return a << b
        if isinstance(op, ast.RShift):
            return a >> b
        if isinstance(op, ast.Add):
            return a + b
        if isinstance(op, ast.Sub):
            return a - b
        if isinstance(op, ast.Mult):
            return a * b
        if isinstance(op, ast.FloorDiv):
            if b == 0:
                raise Unevaluable("division by zero")
            return a // b
        if isinstance(op, ast.Mod):
            if b == 0:
                raise Unevaluable("modulo by zero")
            return a % b
        raise Unevaluable("unsupported operator")
    if isinstance(node, ast.Compare):
        left = _eval(node.left, ctx)
        for op, comp in zip(node.ops, node.comparators):
            right = _eval(comp, ctx)
            ok = {
                ast.Eq: left == right, ast.NotEq: left != right,
                ast.Lt: left < right, ast.LtE: left <= right,
                ast.Gt: left > right, ast.GtE: left >= right,
            }[type(op)]
            if not ok:
                return False
            left = right
        return True
    if isinstance(node, ast.Call):
        name = node.func.id
        arg = node.args[0].value
        return ctx.F(arg) if name == "F" else ctx.S(arg)
    raise Unevaluable("unsupported node")


# --------------------------------------------------------------------- index
def field_values_from_decoded(decoded: Iterable[Dict[str, Any]]) -> Tuple[Dict[int, Optional[int]], Dict[int, str]]:
    """Map field id -> unique integer value across all decoded blocks.

    Returns (values, status): a field id whose occurrences disagree (same id in
    several blocks with different values) maps to None with status 'ambiguous';
    a missing id maps to None with status 'missing'.
    """
    seen: Dict[int, set] = {}
    for dec in decoded:
        if not dec.get("known"):
            continue
        for r in flat(dec.get("fields", [])):
            if r.get("kind") not in (None, "num"):
                continue
            v = r.get("value")
            if isinstance(v, bool):
                v = int(v)
            if not isinstance(v, int):
                continue
            seen.setdefault(r["id"], set()).add(v)
    values: Dict[int, Optional[int]] = {}
    status: Dict[int, str] = {}
    for fid, vals in seen.items():
        if len(vals) == 1:
            values[fid] = next(iter(vals))
            status[fid] = "ok"
        else:
            values[fid] = None
            status[fid] = "ambiguous"
    return values, status


def slot_to_field_map(schema_obj) -> Dict[int, Optional[int]]:
    """slot id -> field id when unique in `field_values` (None when shared)."""
    out: Dict[int, Optional[int]] = {}
    fields = schema_obj.values.get("fields", {})
    for blk_fields in fields.values():
        for fid, info in blk_fields.items():
            for s in info.get("slot", []) or []:
                fid_i = int(fid)
                if s in out and out[s] != fid_i:
                    out[s] = None
                else:
                    out[s] = fid_i
    return out


# ------------------------------------------------------------------- validate
def evaluate_rules(schema_obj, decoded: List[Dict[str, Any]], logic: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """Evaluate every translated rule with a usable expression against a decoded codeplug.

    Returns one dict per rule: name, property, target_fields, summary, expr,
    status ('pass' | 'fail' | 'unevaluable' | 'skipped'), detail.
    """
    logic = logic if logic is not None else schema_obj.formula_logic.get("formulas", {})
    values, _ = field_values_from_decoded(decoded)
    s2f = slot_to_field_map(schema_obj)
    by_slot: Dict[int, Optional[int]] = {s: (values.get(f) if f is not None else None) for s, f in s2f.items()}
    ctx = _Ctx(values, by_slot)
    results: List[Dict[str, Any]] = []
    for name, rule in logic.items():
        props = rule.get("property") or []
        base = {
            "name": name, "property": props, "target_fields": rule.get("target_fields", []),
            "summary": rule.get("summary"), "expr": rule.get("expr"),
            "confidence": rule.get("confidence"),
        }
        if rule.get("truncated") or rule.get("manual") or not rule.get("expr"):
            base.update(status="skipped", detail="no evaluable expression")
            results.append(base)
            continue
        tree = compile_expr(rule["expr"])
        if tree is None:
            base.update(status="skipped", detail="expression outside supported subset")
            results.append(base)
            continue
        try:
            val = _eval(tree, ctx)
        except Unevaluable as exc:
            base.update(status="unevaluable", detail=str(exc))
            results.append(base)
            continue
        if any(p in BOOL_PROPS for p in props):
            ok = bool(val)
            base.update(status="pass" if ok else "fail", value=val)
        else:
            base.update(status="value", value=val)
        results.append(base)
    return results


def summarize(results: List[Dict[str, Any]]) -> Dict[str, int]:
    counts: Dict[str, int] = {"pass": 0, "fail": 0, "value": 0, "unevaluable": 0, "skipped": 0}
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return counts
