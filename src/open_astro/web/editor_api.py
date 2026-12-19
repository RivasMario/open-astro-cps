"""Schema-driven generic codeplug editor API (offline only; never opens a serial port).

Endpoints (all under /api/editor): blocks, block, tree, apply.
Writes always go to a NEW .cpg inside the repo; the source is never modified and
blocks in partition 0x82 (RF alignment) are refused.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter
from pydantic import BaseModel, Field

from ..parsers.cpg_parser import CpgParser
from ..parsers.cpg_writer import CpgWriter
from ..schema import FAMILIES, flat, schema
from .app import REPO_ROOT, ApiError, _resolve_in_repo

router = APIRouter(prefix="/api/editor", tags=["editor"])


def _rel(p) -> str:
    return str(p.relative_to(REPO_ROOT)).replace("\\", "/")


def _family(family: str):
    if family not in FAMILIES:
        raise ApiError(f"family must be one of {sorted(FAMILIES)}")
    return schema(family)


def _tag_int(tag: str) -> int:
    try:
        return int(str(tag), 16) if isinstance(tag, str) else int(tag)
    except ValueError:
        raise ApiError(f"bad tag: {tag!r}")


def _is_82(sch, tag: int, partition: Any = None) -> bool:
    blk = sch.block(tag)
    for p in (blk.partition if blk else None, partition):
        if p is None:
            continue
        if isinstance(p, int):
            if p == 0x82:
                return True
        elif str(p).strip().lower() in ("0x82", "82"):
            return True
    return False


def _objects(cpg) -> List[Dict[str, Any]]:
    if cpg.suffix.lower() != ".cpg":
        raise ApiError(f"not a .cpg file: {cpg.name!r}")
    try:
        with CpgParser(str(cpg)) as p:
            return p.objects()
    except ApiError:
        raise
    except Exception as exc:
        raise ApiError(f"could not open .cpg: {exc}")


def _find_obj(objs, tag: int, inst: int) -> Dict[str, Any]:
    for o in objs:
        if o["tag"] == tag and o["instance"] == inst:
            return o
    raise ApiError(f"block 0x{tag:04x} instance {inst} not in this file", status=404)


def _hex(partition: Any) -> Any:
    return f"0x{partition:02x}" if isinstance(partition, int) else partition


def _page_label(sch, tag: int, rows) -> Optional[str]:
    """Best human label: UI sheet/page caption of the first placed field, else first field name."""
    for r in rows:
        for pl in sch.placement(tag, r["id"]):
            cap = pl.get("page") or pl.get("sheet")
            if cap:
                return cap
    for r in rows:
        if r.get("name"):
            return r["name"]
    return None


# ------------------------------------------------------------------ enrichment
def _option_label(info: Dict[str, Any], value: Any) -> Optional[str]:
    opts = info.get("options")
    if isinstance(opts, list) and isinstance(value, int) and 0 <= value < len(opts):
        o = opts[value]
        return o if isinstance(o, str) else (o.get("label") if isinstance(o, dict) else str(o))
    if isinstance(opts, dict):
        o = opts.get(str(value))
        return o if isinstance(o, str) else None
    return None


def _enrich(sch, tag: int, rows, locked: bool) -> None:
    for r in rows:
        if r["kind"] == "list":
            for ent in r.get("entries", []):
                _enrich(sch, tag, ent, locked)
            continue
        info = sch.value_info(tag, r["id"])
        r["info"] = info
        r["placement"] = sch.placement(tag, r["id"])
        r["rules"] = [{"name": x.get("name"), "kind": x.get("kind"),
                       "depends_on_fields": x.get("depends_on_fields", [])}
                      for x in sch.rules_for(r["id"])]
        r["editable"] = bool("value" in r and not r.get("count_for") and not r.get("missing")
                             and not locked and info.get("type") != "hidden")
        if info.get("type") == "list" and "value" in r:
            lbl = _option_label(info, r["value"])
            if lbl is not None:
                r["option_label"] = lbl
        sc = sch.scaling_info(tag, r["id"])
        if sc:
            r["scaling"] = {k: sc[k] for k in ("rule", "formula", "factor", "divisor", "offset",
                                               "min", "step", "sentinel_label", "sentinel_stored",
                                               "zero_maps_to", "clamp", "note") if k in sc}


# ------------------------------------------------------------------- endpoints
@router.get("/blocks")
def editor_blocks(path: str, family: str = "portable") -> Dict[str, Any]:
    sch = _family(family)
    cpg = _resolve_in_repo(path)
    out = []
    for o in _objects(cpg):
        tag = o["tag"]
        dec = sch.decode(tag, o["payload"])
        known = bool(dec.get("known"))
        rows = dec.get("fields", []) if known else []
        out.append({
            "tag": f"0x{tag:04x}", "instance": o["instance"],
            "partition": _hex(o["partition"]), "length": len(o["payload"]),
            "known": known, "field_count": sum(1 for _ in flat(rows)),
            "problems": len(dec.get("problems", [])),
            "label": _page_label(sch, tag, rows) if known else None,
        })
    out.sort(key=lambda b: (b["tag"], b["instance"]))
    return {"path": _rel(cpg), "family": family, "blocks": out}


@router.get("/block")
def editor_block(path: str, tag: str, instance: int = 0, family: str = "portable") -> Dict[str, Any]:
    sch = _family(family)
    cpg = _resolve_in_repo(path)
    t = _tag_int(tag)
    o = _find_obj(_objects(cpg), t, instance)
    dec = sch.decode(t, o["payload"])
    known = bool(dec.get("known"))
    rows = dec.get("fields", []) if known else []
    _enrich(sch, t, rows, _is_82(sch, t, o["partition"]))
    return {"tag": f"0x{t:04x}", "instance": instance, "partition": _hex(o["partition"]),
            "length": len(o["payload"]), "known": known,
            "problems": dec.get("problems", []), "fields": rows}


@router.get("/tree")
def editor_tree(family: str = "portable") -> Dict[str, Any]:
    sch = _family(family)
    pages: Dict[str, Any] = {}
    for pg in sch.layout.get("pages", {}).values():
        pages.setdefault(pg.get("sheet") or "", []).append(pg.get("page"))
    summary = [{"sheet": s or None, "pages": sorted({p for p in ps if p})}
               for s, ps in sorted(pages.items())]
    return {"tree": sch.layout.get("tree", []), "pages": summary}


class Edit(BaseModel):
    tag: str
    instance: int = 0
    field: int
    path: List[int] = Field(default_factory=list)
    value: Any
    display: bool = False


class ApplyRequest(BaseModel):
    path: str
    family: str = "portable"
    out_path: Optional[str] = None
    edits: List[Edit]


def _validate(info: Dict[str, Any], row: Dict[str, Any], value: Any) -> None:
    typ = info.get("type")
    if typ == "hidden":
        raise ApiError(f"field {row['id']} is hidden/not editable")
    if "bytes" in row:
        if not isinstance(value, str):
            raise ApiError(f"field {row['id']} expects a string")
        try:
            raw = value.encode("latin1")
        except UnicodeEncodeError:
            raise ApiError(f"field {row['id']}: string must be latin-1")
        if len(raw) >= row["bytes"]:
            raise ApiError(f"field {row['id']}: string longer than {row['bytes'] - 1} characters")
        return
    if isinstance(value, bool):
        value = int(value)
    if not isinstance(value, int):
        raise ApiError(f"field {row['id']} expects an integer")
    if value < 0 or value >= (1 << row["bits"]):
        raise ApiError(f"field {row['id']}: value {value} does not fit {row['bits']} bits")
    if typ == "range" and isinstance(info.get("range"), dict):
        rg = info["range"]
        lo, hi, step = rg.get("min"), rg.get("max"), rg.get("step") or 1
        if lo is not None and hi is not None:
            raw_hi = (hi - lo) / step
            if not (lo <= value <= hi or 0 <= value <= raw_hi):
                raise ApiError(f"field {row['id']}: {value} outside range {lo}..{hi}")
    elif typ == "list" and info.get("options"):
        opts = info["options"]
        n = len(opts)
        if not (0 <= value < n):
            raise ApiError(f"field {row['id']}: {value} not an option (0..{n - 1})")


@router.get("/validate")
def editor_validate(path: str, family: str = "portable", show: str = "fail") -> Dict[str, Any]:
    """Advisory: evaluate translated constraint formulas against a .cpg."""
    from ..schema.formula_eval import evaluate_rules, summarize
    sch = _family(family)
    src = _resolve_in_repo(path)
    objs = [o for o in _objects(src) if o.get("crc_ok", True)]
    res = evaluate_rules(sch, sch.decode_cpg(objs))
    counts = summarize(res)
    shown = res if show == "all" else [r for r in res if r["status"] == show]
    return {"counts": counts, "results": shown, "advisory": True}


@router.post("/apply")
def editor_apply(req: ApplyRequest) -> Dict[str, Any]:
    from ..schema import _find
    sch = _family(req.family)
    src = _resolve_in_repo(req.path)
    if src.suffix.lower() != ".cpg":
        raise ApiError(f"not a .cpg file: {req.path!r}")
    if not req.edits:
        raise ApiError("no edits given")
    out = _resolve_in_repo(req.out_path or f"exports/edited/{src.stem}_edited.cpg", must_exist=False)
    if out == src:
        raise ApiError("refusing to overwrite the source file; choose a different out_path")
    if out.suffix.lower() != ".cpg":
        raise ApiError("out_path must end in .cpg")

    objs = _objects(src)
    try:
        w = CpgWriter(str(src))
    except Exception as exc:
        raise ApiError(f"could not open .cpg for writing: {exc}")

    payloads: Dict[tuple, bytes] = {}
    applied: List[Dict[str, Any]] = []
    for e in req.edits:
        t = _tag_int(e.tag)
        o = _find_obj(objs, t, e.instance)
        if _is_82(sch, t, o["partition"]):
            raise ApiError(f"block 0x{t:04x} is in partition 0x82 (RF alignment); edits refused")
        if sch.block(t) is None:
            raise ApiError(f"block 0x{t:04x} is not in the schema")
        key = (t, e.instance)
        cur = payloads.get(key, bytes(o["payload"]))
        dec = sch.decode(t, cur)
        row = _find(dec.get("fields", []), e.field, list(e.path))
        if row is None:
            raise ApiError(f"field {e.field} at {e.path} not in block 0x{t:04x}")
        if "value" not in row or row.get("missing") or row.get("count_for"):
            raise ApiError(f"field {e.field} is not editable (derived or missing)")
        val = e.value
        if e.display and "bit" in row:
            try:
                val = sch.to_stored(t, e.field, val)
            except ValueError as exc:
                raise ApiError(str(exc))
        _validate(sch.value_info(t, e.field), row, val)
        try:
            new_payload = sch.set_field(t, cur, e.field, val, tuple(e.path))
        except (ValueError, KeyError) as exc:
            raise ApiError(str(exc))
        payloads[key] = new_payload
        new_row = _find(sch.decode(t, new_payload)["fields"], e.field, list(e.path))
        applied.append({"tag": f"0x{t:04x}", "instance": e.instance, "field": e.field,
                        "path": list(e.path), "old": row["value"], "new": new_row["value"]})

    try:
        for (t, inst), pl in payloads.items():
            w.set_block_payload(t, inst, pl, req.family)
        out.parent.mkdir(parents=True, exist_ok=True)
        w.write(str(out))
    except PermissionError as exc:
        raise ApiError(str(exc))
    except (ValueError, KeyError) as exc:
        raise ApiError(str(exc))
    return {"out_path": _rel(out), "applied": applied}
