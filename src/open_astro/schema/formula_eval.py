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


def block_slot_maps(schema_obj) -> Dict[str, Dict[int, List[int]]]:
    """block tag -> {slot id -> [field ids]} from `field_values` (per-block slot namespace)."""
    out: Dict[str, Dict[int, List[int]]] = {}
    for blk, blk_fields in schema_obj.values.get("fields", {}).items():
        slots: Dict[int, List[int]] = {}
        for fid, info in blk_fields.items():
            for s in info.get("slot", []) or []:
                slots.setdefault(int(s), []).append(int(fid))
        out[blk] = slots
    return out


class _BlockCtx(_Ctx):
    """Block-scoped context: field ids resolve inside the block first, then fall back to
    a globally unique value; slots resolve in the block's slot namespace; context slots
    916 (own value) and 917 (record index, 1-based) come from the evaluated target row."""

    def __init__(self, block_values, global_values, blk_slots, own_value=None, record_index=1):
        self.block_values = block_values
        self.global_values = global_values
        self.blk_slots = blk_slots
        self.own_value = own_value
        self.record_index = record_index

    def F(self, fid: int) -> int:
        if fid in self.block_values and self.block_values[fid] is not None:
            return self.block_values[fid]
        v = self.global_values.get(fid)
        if v is None:
            raise Unevaluable(f"field {fid} has no value")
        return v

    def S(self, slot: int) -> int:
        if slot == 916:
            if self.own_value is None:
                raise Unevaluable("slot 916 (own value) unknown")
            return self.own_value
        if slot == 917:
            return self.record_index
        fids = self.blk_slots.get(slot, [])
        if len(fids) == 1:
            return self.F(fids[0])
        if not fids:
            # fall back to a globally unique slot -> field mapping
            v = self.global_slot_value(slot)
            if v is not None:
                return v
        raise Unevaluable(f"slot {slot} has no unique field in block")

    def global_slot_value(self, slot: int):
        return self.global_slot_values.get(slot) if hasattr(self, "global_slot_values") else None


def _row_index(row: Dict[str, Any], default: int = 1) -> int:
    path = row.get("path") or []
    if path and isinstance(path[-1], int):
        return path[-1] + 1
    return default


# ------------------------------------------------------------------- validate
def evaluate_rules(schema_obj, decoded: List[Dict[str, Any]], logic: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """Evaluate every translated rule with a usable expression against a decoded codeplug.

    Evaluation is block-scoped: a rule's target field is looked up in each decoded block
    that carries it, and its slots resolve inside that block (with slot 916 = the field's
    own value and 917 = the 1-based record index). Rules evaluated over several rows or
    blocks yield 'pass' when every evaluation is true, 'fail' when every one is false, and
    'mixed' when they disagree.

    Returns one dict per rule: name, property, target_fields, summary, expr,
    status ('pass' | 'fail' | 'mixed' | 'value' | 'unevaluable' | 'skipped'), detail.
    """
    logic = logic if logic is not None else schema_obj.formula_logic.get("formulas", {})
    values, _ = field_values_from_decoded(decoded)
    s2f = slot_to_field_map(schema_obj)
    by_slot: Dict[int, Optional[int]] = {s: (values.get(f) if f is not None else None) for s, f in s2f.items()}
    global_slot_values = {s: v for s, v in by_slot.items() if v is not None}

    # per-block first values + rows carrying target ids
    block_values: Dict[str, Dict[int, Optional[int]]] = {}
    target_rows: Dict[int, List[Tuple[str, int, Dict[str, Any]]]] = {}
    for dec in decoded:
        if not dec.get("known"):
            continue
        tag = dec.get("tag")
        bv = block_values.setdefault(tag, {})
        for r in flat(dec.get("fields", [])):
            if r.get("kind") not in (None, "num"):
                continue
            v = r.get("value")
            if isinstance(v, bool):
                v = int(v)
            if isinstance(v, int):
                if r["id"] not in bv:
                    bv[r["id"]] = v
                target_rows.setdefault(r["id"], []).append((tag, dec.get("instance", 0), r))
    blk_slots = block_slot_maps(schema_obj)
    ctx_global = _Ctx(values, by_slot)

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

        evals: List[Any] = []
        first_err: Optional[str] = None
        # 1) per-row block-scoped evaluation for every row holding a target field
        for tid in rule.get("target_fields", []) or []:
            for tag, inst, row in target_rows.get(tid, []):
                ctx = _BlockCtx(block_values.get(tag, {}), values, blk_slots.get(tag, {}),
                                own_value=row.get("value") if isinstance(row.get("value"), int) else None,
                                record_index=_row_index(row, inst + 1))
                ctx.global_slot_values = global_slot_values
                try:
                    evals.append(_eval(tree, ctx))
                except Unevaluable as exc:
                    first_err = first_err or str(exc)
        # 2) fall back to the global unique-value context (rules with no decoded target row)
        if not evals:
            try:
                evals.append(_eval(tree, ctx_global))
            except Unevaluable as exc:
                base.update(status="unevaluable", detail=first_err or str(exc))
                results.append(base)
                continue

        if any(p in BOOL_PROPS for p in props):
            oks = [bool(v) for v in evals]
            if all(oks):
                base.update(status="pass", value=True)
            elif not any(oks):
                base.update(status="fail", value=False)
            else:
                base.update(status="mixed", value=oks)
        else:
            uniq = {repr(v) for v in evals}
            base.update(status="value", value=evals[0] if len(uniq) == 1 else evals[:8])
        results.append(base)
    return results


def summarize(results: List[Dict[str, Any]]) -> Dict[str, int]:
    counts: Dict[str, int] = {"pass": 0, "fail": 0, "mixed": 0, "value": 0, "unevaluable": 0, "skipped": 0}
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return counts
