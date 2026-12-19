"""Schema loader: decode and encode any codeplug block from the recovered schema.

The schema files under ``schema/`` were recovered from the original programmer
(see docs/SESSION_LOG_20261214.md):

  block_fields[_mobile].json  where each field is (layout, byte offset, msb, width, kind)
  field_values[_mobile].json  what is allowed (option lists, ranges, refs, defaults)
  ui_layout[_mobile].json     where the programmer shows it (sheet > page), tree order
  field_rules[_mobile].json   dependency formulas (enabled / valid / value ...)

Encoding is done by patching bits into a copy of the original payload, so every
field that is not changed round-trips byte for byte.

Bit convention (same as tools/check_block_fields.py): a num/name field covers
absolute bits ``byte_off*8 + (7 - msb)`` .. ``+ nbits``, MSB first, big-endian.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field as dc_field
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCHEMA_DIR = Path(__file__).resolve().parents[3] / "schema"
FAMILIES = {"portable": "", "mobile": "_mobile"}
LIST_HEADER = 8          # [u16 ?][u16 entry_size][u16 max][u16 count] (seen on 0x000d)
COUNT_NAME = re.compile(r"quantity|count|number of entries|num entries", re.I)


# --------------------------------------------------------------------------- bits
def get_bits(buf: bytes, start: int, n: int) -> int:
    v = 0
    for b in range(start, start + n):
        v = (v << 1) | ((buf[b >> 3] >> (7 - (b & 7))) & 1)
    return v


def set_bits(buf: bytearray, start: int, n: int, value: int) -> None:
    if value < 0 or value >= (1 << n):
        raise ValueError(f"value {value} does not fit {n} bits")
    for k in range(n):
        b = start + k
        bit = (value >> (n - 1 - k)) & 1
        mask = 1 << (7 - (b & 7))
        buf[b >> 3] = (buf[b >> 3] | mask) if bit else (buf[b >> 3] & ~mask)


def bit_start(f: Dict[str, Any]) -> int:
    return f["byte_off"] * 8 + (7 - f["msb"])


def str_len(f: Dict[str, Any]) -> int:
    """Bytes a string field occupies: num_chars/a5 characters of char_type bits each (4-bit BCD, 8-bit ASCII, 16-bit)."""
    return (f.get("num_chars", f.get("a5", 0)) * f.get("char_type", 8) + 7) // 8


def field_bytes(f: Dict[str, Any]) -> int:
    if f["kind"] in ("num", "name") and f.get("nbits"):
        return (bit_start(f) + f["nbits"] + 7) // 8 - f["byte_off"]
    if f["kind"] in ("str", "char"):
        return str_len(f)
    return 0


# -------------------------------------------------------------------- scaling
def eval_to_display(rule_info: Dict[str, Any], stored: int) -> Any:
    """Convert a raw stored integer to its CPS display value using a recovered scaling rule."""
    r = rule_info.get("rule")
    if r in (None, "as_shown", "as_shown_ver_gated"):
        return stored
    if r == "scale_mul":
        shown = stored * rule_info["factor"]
        if "clamp" in rule_info:
            lo, hi = rule_info["clamp"]
            shown = max(lo, min(hi, shown))
        return shown
    if r == "scale_mul_zero_default":
        return rule_info["zero_maps_to"] if stored == 0 else stored * rule_info["factor"]
    if r == "scale_mul_zero_sentinel":
        if stored == rule_info["sentinel_stored"]:
            return rule_info["sentinel_label"]
        return stored * rule_info["factor"]
    if r == "scale_div":
        return stored / float(rule_info["divisor"])
    if r == "offset_mul":
        return (stored + rule_info["add_before_mul"]) * rule_info["factor"]
    if r == "offset_add":
        return stored + rule_info["offset"]
    if r == "logical_index":
        step = rule_info.get("step")
        return stored if step is None else round(rule_info["min"] + stored * step, 6)
    if r == "logical_index_zero_sentinel":
        if stored == rule_info["sentinel_stored"]:
            return rule_info["sentinel_label"]
        step = rule_info.get("step")
        return stored if step is None else round(rule_info["min"] + stored * step, 6)
    if r == "as_shown_sentinel":
        if stored == rule_info["sentinel_stored"]:
            return rule_info["sentinel_label"]
        if rule_info.get("alt_zero_sentinel_when_mode4") and stored == 0:
            return "None"
        return stored
    if r == "as_shown_zero_remap":
        return rule_info["zero_maps_to"] if stored == 0 else stored
    if r == "as_shown_clamped":
        lo, hi = rule_info["clamp"]
        if "out_of_range_maps_to" in rule_info:
            return stored if lo <= stored <= hi else rule_info["out_of_range_maps_to"]
        return max(lo, min(hi, stored))
    if r == "neg_minus_12":
        return 12 - stored
    if r == "signed_int8":
        return stored - 256 if stored > 128 else stored
    if r == "lookup_table":
        tbl = rule_info["table_stored_values"]
        return tbl.index(stored) + rule_info["table_min"] if stored in tbl else None
    if r == "ext_time_to_retry_rate":
        v = math.floor((stored + 17) * 9.5 * 0.025 + 0.5)
        return "Disabled" if v <= 4 else v
    if r == "conv_freq_5hz":
        return (stored * 5) / 1_000_000.0
    if r == "apco_failsoft_channel_num":
        return "default" if stored in (0, 0xFFF) else f"chan#{stored}"
    if r == "band_plan_freq":
        return round(rule_info.get("base_mhz", 851.0) + stored * rule_info.get("step_mhz", 0.00625), 6)
    return stored


def eval_to_stored(rule_info: Dict[str, Any], display: Any) -> int:
    """Invert a CPS display value (number or sentinel label) back to a raw stored integer."""
    r = rule_info.get("rule")
    if r in (None, "as_shown", "as_shown_ver_gated", "as_shown_zero_remap", "as_shown_clamped"):
        return int(display)
    if r == "as_shown_sentinel":
        if isinstance(display, str) and display.strip().lower() == str(rule_info["sentinel_label"]).lower():
            return int(rule_info["sentinel_stored"])
        return int(display)
    if r == "scale_mul":
        fac = rule_info["factor"]
        v = int(round(float(display)))
        if v % fac != 0:
            raise ValueError(f"display value {display} is not a multiple of step/factor {fac}")
        return v // fac
    if r == "scale_mul_zero_default":
        fac = rule_info["factor"]
        v = int(round(float(display)))
        if v % fac != 0:
            raise ValueError(f"display value {display} is not a multiple of factor {fac}")
        return v // fac
    if r == "scale_mul_zero_sentinel":
        if isinstance(display, str) and display.strip().lower() == str(rule_info["sentinel_label"]).lower():
            return int(rule_info["sentinel_stored"])
        fac = rule_info["factor"]
        v = int(round(float(display)))
        if v % fac != 0:
            raise ValueError(f"display value {display} is not a multiple of factor {fac}")
        return v // fac
    if r == "scale_div":
        return int(round(float(display) * float(rule_info["divisor"])))
    if r == "offset_mul":
        fac = rule_info["factor"]
        v = int(round(float(display)))
        if v % fac != 0:
            raise ValueError(f"display value {display} is not a multiple of factor {fac}")
        return (v // fac) - rule_info["add_before_mul"]
    if r == "offset_add":
        return int(display) - int(rule_info["offset"])
    if r == "logical_index":
        return int(round((float(display) - float(rule_info["min"])) / float(rule_info["step"])))
    if r == "logical_index_zero_sentinel":
        if isinstance(display, str) and display.strip().lower() == str(rule_info["sentinel_label"]).lower():
            return int(rule_info["sentinel_stored"])
        return int(round((float(display) - float(rule_info["min"])) / float(rule_info["step"])))
    if r == "neg_minus_12":
        return 12 - int(display)
    if r == "signed_int8":
        v = int(display)
        return (256 + v) & 0xFF if v < 0 else v
    if r == "lookup_table":
        idx = int(display) - int(rule_info["table_min"])
        tbl = rule_info["table_stored_values"]
        if not (0 <= idx < len(tbl)):
            raise ValueError(f"display value {display} outside lookup table")
        return int(tbl[idx])
    if r == "conv_freq_5hz":
        return int(round(float(display) * 1_000_000.0 / 5.0))
    if r == "band_plan_freq":
        base = rule_info.get("base_mhz", 851.0)
        step = rule_info.get("step_mhz", 0.00625)
        return int(round((float(display) - base) / step))
    raise ValueError(f"scaling rule {r!r} cannot be inverted automatically")


# ------------------------------------------------------------------------- schema
@dataclass
class Block:
    tag: str
    partition: Optional[str]
    fields: List[Dict[str, Any]]
    layouts: Dict[int, List[Dict[str, Any]]] = dc_field(default_factory=dict)
    root: int = 0
    num_cfg_bytes: int = 0
    is_ils: bool = False
    is_dist_ils: bool = False
    is_hdr_blk: bool = False

    def extent(self, layout: int) -> int:
        """Size in bytes of one record of `layout` (max end of its scalar fields)."""
        end = 0
        for f in self.layouts.get(layout, []):
            end = max(end, f["byte_off"] + field_bytes(f))
        return end


class Schema:
    def __init__(self, family: str = "portable", schema_dir: Path = SCHEMA_DIR):
        if family not in FAMILIES:
            raise ValueError(f"family must be one of {sorted(FAMILIES)}")
        sfx = FAMILIES[family]
        self.family = family
        load = lambda n: json.load(open(schema_dir / f"{n}{sfx}.json", encoding="utf-8"))
        opt = lambda n: load(n) if (schema_dir / f"{n}{sfx}.json").exists() else {}
        self.fields_doc = load("block_fields")
        self.values = opt("field_values")
        self.scaling = opt("range_scaling")
        self.layout = opt("ui_layout")
        self.rules = opt("field_rules")
        self.formula_logic = opt("formula_logic")
        self.blocks: Dict[str, Block] = {}
        for key, b in self.fields_doc["blocks"].items():
            bl = (b.get("blk_layouts") or [{}])[0]
            blk = Block(
                tag=key,
                partition=b.get("partition"),
                fields=b["fields"],
                num_cfg_bytes=int(bl.get("num_cfg_bytes") or 0),
                is_ils=bool(bl.get("is_ils")),
                is_dist_ils=bool(bl.get("is_dist_ils")),
                is_hdr_blk=bool(bl.get("is_hdr_blk")),
            )
            for f in b["fields"]:
                blk.layouts.setdefault(f["layout"], []).append(f)
            if bl.get("root_layout") is not None:
                blk.root = bl["root_layout"]
            else:
                nested = {f.get("entry_layout") for f in b["fields"] if f["kind"] == "list"}
                for f in b["fields"]:
                    for uo in f.get("union_options", []):
                        nested.add(uo.get("layout"))
                roots = [l for l in blk.layouts if l not in nested]
                blk.root = min(roots) if roots else 0
            self.blocks[key] = blk

    @staticmethod
    def key(tag: Any) -> str:
        return f"0x{int(tag, 16) if isinstance(tag, str) else int(tag):04x}"

    def block(self, tag: Any) -> Optional[Block]:
        return self.blocks.get(self.key(tag))

    def value_info(self, tag: Any, fid: int) -> Dict[str, Any]:
        k = self.key(tag)
        v = self.values.get("fields", {}).get(k, {}).get(str(fid))
        if v:
            return v
        u = self.values.get("unlinked", {}).get(k, {})
        return {"type": "hidden", "class": u[str(fid)]} if str(fid) in u else {}

    def scaling_info(self, tag: Any, fid: int) -> Dict[str, Any]:
        return self.scaling.get("fields", {}).get(self.key(tag), {}).get(str(fid), {})

    def to_display(self, tag: Any, fid: int, stored: int) -> Any:
        info = self.scaling_info(tag, fid)
        return eval_to_display(info, stored) if info else stored

    def to_stored(self, tag: Any, fid: int, display: Any) -> int:
        info = self.scaling_info(tag, fid)
        return eval_to_stored(info, display) if info else int(display)

    def placement(self, tag: Any, fid: int) -> List[Dict[str, Any]]:
        return self.layout.get("fields", {}).get(self.key(tag), {}).get(str(fid), [])

    def rules_for(self, fid: int) -> List[Dict[str, Any]]:
        return [r for r in self.rules.get("rules", []) if fid in r.get("target_fields", [])]

    # ---------------------------------------------------------------- decode
    def decode(
        self,
        tag: Any,
        payload: bytes,
        context: Optional[Dict[Any, Any]] = None,
        instance: int = 0,
    ) -> Dict[str, Any]:
        blk = self.block(tag)
        if blk is None:
            return {"tag": self.key(tag), "known": False, "length": len(payload)}
        out = {"tag": blk.tag, "known": True, "length": len(payload), "problems": []}
        out["fields"] = self._decode_layout(
            blk, blk.root, payload, 0, out["problems"], path=(), context=context, instance=instance
        )
        return out

    def build_context(self, objects: List[Dict[str, Any]]) -> Dict[Any, int]:
        """Extract discriminator field values from a full list of decoded/raw `.cpg` objects
        so cross-block unions (0x0fe6, 0x0fe1, 0x0fd3, 0x003c, 0x0ffb, etc.) auto-select."""
        discr_tags = {"0x000a", "0x1004", "0x1005", "0x003e", "0x0fe7", "0x0fe4", "0x0fe2", "0x0ffb", "0x0fd5"}
        ctx: Dict[Any, int] = {}

        def _collect(tag_k: str, inst: int, rows: List[Dict[str, Any]]) -> None:
            for r in rows:
                if "value" in r and isinstance(r["value"], int):
                    ctx[(f"{tag_k}:{inst}", r["id"])] = r["value"]
                    ctx.setdefault((tag_k, r["id"]), r["value"])
                if r["kind"] == "union" and r.get("fields"):
                    _collect(tag_k, inst, r["fields"])
                elif r["kind"] == "list":
                    for ent in r.get("entries", []):
                        _collect(tag_k, inst, ent)

        # Pass 1: independent / same-block discriminator blocks; Pass 2: 0x0fd5 (depends on 0x1004)
        for pass_tags in (discr_tags - {"0x0fd5"}, {"0x0fd5"}):
            for o in objects:
                if not o.get("crc_ok", True):
                    continue
                tk = self.key(o["tag"])
                if tk in pass_tags:
                    inst = int(o.get("instance", 0))
                    dec = self.decode(o["tag"], o["payload"], context=ctx if ctx else None, instance=inst)
                    _collect(tk, inst, dec.get("fields", []))
        return ctx

    def decode_cpg(self, objects: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Decode all objects of a codeplug with a shared cross-block union discriminator context."""
        ctx = self.build_context(objects)
        out = []
        for o in objects:
            dec = self.decode(o["tag"], o["payload"], context=ctx, instance=int(o.get("instance", 0)))
            dec["instance"] = int(o.get("instance", 0))
            out.append(dec)
        return out

    def _decode_layout(
        self,
        blk: Block,
        layout: int,
        buf: bytes,
        base: int,
        problems: List[str],
        path: Tuple,
        context: Optional[Dict[Any, Any]] = None,
        instance: int = 0,
    ) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        fields = sorted(blk.layouts.get(layout, []), key=lambda f: (f["byte_off"], f.get("ordinal", 0)))
        dyn_str_off: Optional[int] = None
        for f in fields:
            off = base + f["byte_off"]
            row = {"id": f["id"], "name": f.get("name"), "kind": f["kind"], "offset": off,
                   "path": list(path)}
            if f["kind"] in ("num", "name"):
                n = f.get("nbits") or 0
                st = base * 8 + bit_start(f)
                if n and st + n <= len(buf) * 8:
                    val = get_bits(buf, st, n)
                    row.update(bits=n, bit=st, value=val)
                    sc = self.scaling_info(blk.tag, f["id"])
                    if sc and sc.get("rule") != "multi_field_transform":
                        row["display"] = eval_to_display(sc, val)
                else:
                    row["missing"] = True
            elif f["kind"] in ("str", "char"):
                ln = str_len(f)
                # Dynamic-length prefix strings (e.g. 0x0048 ID Disp List Vector: Prefix ID/EM/CA
                # have static num_chars=0; width comes from preceding sibling Num Of Prefix Chars 4858).
                if ln == 0 and blk.tag == "0x0048":
                    pref_row = next((r for r in rows if r["id"] == 4858 and isinstance(r.get("value"), int)), None)
                    pref = pref_row["value"] if pref_row else 0
                    if pref > 0:
                        pref_row["count_for"] = 4859
                        if dyn_str_off is None:
                            dyn_str_off = off
                        off = dyn_str_off
                        row["offset"] = off
                        ln = pref
                        dyn_str_off += pref
                raw = buf[off:off + ln]
                if len(raw) == ln and ln:
                    row.update(bytes=ln, value=raw.split(b"\0")[0].decode("latin1"), raw=raw.hex())
                else:
                    row["missing"] = True
            elif f["kind"] == "list":
                row.update(self._decode_list(blk, f, fields, rows, buf, off, problems, path, context, instance))
            elif f["kind"] == "union":
                row.update(self._decode_union(blk, f, rows, buf, off, problems, path, context, instance))
            rows.append(row)
        return rows

    @staticmethod
    def _ctx_get(context: Optional[Dict[Any, Any]], tag: str, fid: int, instance: int = 0) -> Optional[int]:
        if not context:
            return None
        v = context.get((f"{tag}:{instance}", fid))
        return context.get((tag, fid)) if v is None else v

    def _resolve_cross_union(
        self,
        blk: Block,
        f: Dict[str, Any],
        siblings: List[Dict[str, Any]],
        context: Optional[Dict[Any, Any]],
        instance: int,
    ) -> Optional[int]:
        """Resolve the union option key for the 13 cross-block / same-block discriminator families."""
        t, fid = blk.tag, f["id"]
        cg = lambda tag, field_id: self._ctx_get(context, tag, field_id, instance)
        sib = lambda field_id: next((r.get("value") for r in siblings if r["id"] == field_id), None)

        # Same-block 0x0fe2:10545 (Emergency Protocol Type 10613)
        if t == "0x0fe2" and fid == 10545:
            pt_row = next((r for r in siblings if r["id"] == 10613), None)
            v = pt_row.get("value") if pt_row else cg("0x0fe2", 10613)
            if v is not None:
                if pt_row is not None:
                    pt_row["discriminates"] = fid
                return 10543 if v == 0 else (11650 if v in (1, 2, 3) else 10546)

        # Same-block 0x0013:9420 (mobile VRS Mode Steering 9364)
        if t == "0x0013" and fid == 9420:
            ms_row = next((r for r in siblings if r["id"] == 9364), None)
            v = ms_row.get("value") if ms_row else cg("0x0013", 9364)
            if v is not None:
                if ms_row is not None:
                    ms_row["discriminates"] = fid
                return 9421 if v == 0 else 9422

        if not context:
            return None

        band = cg("0x1004", 5832)
        is_800 = band in (0, 1) if band is not None else None
        sys_type = cg("0x0fe7", 11053)
        is_apco = sys_type == 2 if sys_type is not None else None

        if t == "0x0fe1" and fid == 11665:
            v = cg("0x0fe2", 10613)
            return (11666 if v == 1 else 11667) if v is not None else None
        if t in ("0x0fe3", "0x0fe4") and fid == 10724:
            v = sib(10617)
            if v is None:
                v = cg("0x0fe4", 10617)
            return (10723 if v in (0, 1) else 10854) if v is not None else None
        if t == "0x0fd5" and fid == 10558 and is_800 is not None:
            return 10552 if is_800 else 10554
        if t == "0x0fe6" and fid == 11264 and sys_type is not None:
            return {0: 11028, 1: 11028, 2: 11265, 3: 13655}.get(sys_type)
        if t == "0x0fd3" and fid == 11694 and is_800 is not None:
            fs = cg("0x0fd5", 10605)
            if fs is None:
                fs = cg("0x0fd5", 10610)
            reband = bool(cg("0x003e", 14212))
            if fs == 0:
                return 10546
            if is_800:
                return 11772 if reband else 11709
            return {1: 10529, 2: 10528}.get(fs, 11709)
        if t == "0x0ff1" and fid == 9630:
            v = cg("0x1005", 8324)
            return (9628 if v == 1 else 9629) if v is not None else None
        if t == "0x0fe5" and fid == 13598 and is_800 is not None:
            if is_800:
                return 13401 if is_apco else 11399
            return 13402 if is_apco else 13403
        if t == "0x0fe0" and fid == 13591:
            v96 = cg("0x1005", 8417)
            vmm = cg("0x1005", 8438)
            if v96 is not None or vmm is not None or is_800 is not None:
                return 13592 if (v96 or vmm or (is_800 is False)) else 13593
        if t in ("0x0fe7", "0x0ff3", "0x0ffb") and fid == 14033:
            v = cg("0x1005", 8325)
            return (14034 if v else 14035) if v is not None else None
        if t in ("0x003c", "0x003d") and is_800 is not None:
            return 11399 if is_800 else 13403
        if t == "0x0ffb" and fid == 4727:
            v = cg("0x1005", 8331)
            return (4725 if v else 4726) if v is not None else None
        if t in ("0x0021", "0x0023") and fid == 11925:
            v = cg("0x000a", 25542)
            return (11926 if v else 11927) if v is not None else None
        if t == "0x0fdd" and fid == 11264 and sys_type is not None:
            return 11028 if sys_type in (0, 1) else 11265
        if t == "0x0fcd" and fid == 4582:
            v = cg("0x0ffb", 4623)
            return {0: 2015, 1: 4603, 2: 2015, 3: 4747, 4: 4756}.get(v) if v is not None else None
        return None

    def _decode_union(
        self,
        blk: Block,
        f: Dict[str, Any],
        siblings: List[Dict[str, Any]],
        buf: bytes,
        off: int,
        problems: List[str],
        path: Tuple,
        context: Optional[Dict[Any, Any]] = None,
        instance: int = 0,
    ) -> Dict[str, Any]:
        opts = f.get("union_options") or []
        out: Dict[str, Any] = {
            "union_options": [
                {"key": o.get("key"), "layout": o.get("layout"), "padded_bits": o.get("padded_bits")}
                for o in opts
            ]
        }
        chosen = None
        # (a) Top-level ILS unions (e.g. 0x0fd1, 0x0fd4): match branch whose list entry size equals ledSz.
        if blk.is_ils and blk.num_cfg_bytes in (6, 8) and off == blk.num_cfg_bytes:
            target_esz: Optional[int] = None
            if blk.num_cfg_bytes == 8 and len(buf) >= 8:
                ltype = int.from_bytes(buf[0:2], "big")
                if ltype == 0:
                    target_esz = int.from_bytes(buf[2:4], "big")
            elif blk.num_cfg_bytes == 6 and len(buf) >= 6:
                cnt = int.from_bytes(buf[4:6], "big")
                if cnt and (len(buf) - 6) % cnt == 0:
                    target_esz = (len(buf) - 6) // cnt
            if target_esz is not None:
                best_le: Optional[Tuple[int, Dict[str, Any]]] = None
                for o in opts:
                    ol = o.get("layout")
                    sub = blk.layouts.get(ol, []) if ol is not None else []
                    if len(sub) == 1 and sub[0]["kind"] == "list":
                        el = sub[0].get("entry_layout")
                        if el is not None:
                            ext = blk.extent(el)
                            if ext == target_esz:
                                chosen = o
                                break
                            if ext < target_esz and (best_le is None or ext > best_le[0]):
                                best_le = (ext, o)
                if chosen is None and best_le is not None:
                    chosen = best_le[1]
        # (b) Same-block discriminator: 0x0ffd Zone Channel Assignment (11501 Personality Type:
        #     0x0FE4 = Trunking -> key 11554, 0x0FFB = Conventional -> key 11555).
        if chosen is None and blk.tag == "0x0ffd" and f["id"] == 11556:
            pt_row = next((r for r in siblings if r["id"] == 11501), None)
            ptype = pt_row.get("value") if pt_row else None
            want_key = 11554 if ptype == 0x0FE4 else (11555 if ptype == 0x0FFB else None)
            if want_key is not None:
                pt_row["discriminates"] = f["id"]
                chosen = next((o for o in opts if o.get("key") == want_key), None)
        # (c) Cross-block & 0x0fe2 same-block discriminators (when context is provided or 0x0fe2).
        if chosen is None:
            want_key = self._resolve_cross_union(blk, f, siblings, context, instance)
            if want_key is not None:
                chosen = next((o for o in opts if o.get("key") == want_key), None)
        if chosen is not None and chosen.get("layout") is not None:
            out["selected"] = chosen["key"]
            out["fields"] = self._decode_layout(
                blk, chosen["layout"], buf, off, problems, path + (f["id"], chosen["key"]),
                context=context, instance=instance,
            )
        return out

    def _decode_list(self, blk, f, siblings, rows, buf, off, problems, path, context=None, instance=0):
        el = f.get("entry_layout")
        size = blk.extent(el) if el is not None else 0
        if not size:
            return {"entries": [], "framing": "unknown entry size"}
        # For ILS blocks with exact cfg prefix, the 8B/6B ILS header starts at byte 0 (off - num_cfg_bytes),
        # while the list field's byte_off points to the first entry right after the header.
        hdr_off = off - blk.num_cfg_bytes if (blk.is_ils and blk.num_cfg_bytes in (6, 8) and off == blk.num_cfg_bytes) else off
        rest = len(buf) - hdr_off
        extra = {"header_offset": hdr_off} if hdr_off != off else {}
        # (a) Non-Distributed ILS header framing: [u16 listType=0][u16 ledSz][u16 maxLeq][u16 leq]
        #     ledSz may exceed the layout's scalar extent when a union branch carries larger entries.
        if rest >= LIST_HEADER:
            ltype = int.from_bytes(buf[hdr_off:hdr_off + 2], "big")
            esz = int.from_bytes(buf[hdr_off + 2:hdr_off + 4], "big")
            cnt = int.from_bytes(buf[hdr_off + 6:hdr_off + 8], "big")
            if ltype == 0 and esz >= size and LIST_HEADER + cnt * esz == rest:
                ents = [self._decode_layout(blk, el, buf, hdr_off + LIST_HEADER + i * esz, problems,
                                            path + (f["id"], i), context, instance) for i in range(cnt)]
                return {**extra, "framing": "header", "entry_size": esz, "count": cnt,
                        "max": int.from_bytes(buf[hdr_off + 4:hdr_off + 6], "big"), "entries": ents}
        # (b) Distributed ILS listlet 6-byte header: [u32 nextLink][u16 lleq], then lleq entries.
        if rest >= 6:
            cnt = int.from_bytes(buf[hdr_off + 4:hdr_off + 6], "big")
            if cnt == 0 and rest == 6:
                return {**extra, "framing": "header6", "entry_size": size, "count": 0, "entries": []}
            if cnt and (rest - 6) % cnt == 0 and (rest - 6) // cnt >= size:
                esz = (rest - 6) // cnt
                ents = [self._decode_layout(blk, el, buf, hdr_off + 6 + i * esz, problems,
                                            path + (f["id"], i), context, instance) for i in range(cnt)]
                return {**extra, "framing": "header6", "entry_size": esz, "count": cnt, "entries": ents}
        # (c) count from a preceding sibling named like a quantity
        cnt, r = None, None
        for cand in reversed(rows):
            if cand.get("name") and COUNT_NAME.search(cand["name"]) and "value" in cand:
                cnt, r = cand["value"], cand
                break
        if cnt is not None and cnt * size <= len(buf) - off:
            r["count_for"] = f["id"]          # this field sets the list's length: derived, not free input
            ents = [self._decode_layout(blk, el, buf, off + i * size, problems, path + (f["id"], i), context, instance)
                    for i in range(cnt)]
            return {"framing": "counted", "entry_size": size, "count": cnt, "entries": ents}
        # (d) fill the rest of the payload with whole entries
        tail = len(buf) - off
        if tail >= 0 and tail % size == 0:
            ents = [self._decode_layout(blk, el, buf, off + i * size, problems, path + (f["id"], i), context, instance)
                    for i in range(tail // size)]
            return {"framing": "fill", "entry_size": size, "count": tail // size, "entries": ents}
        problems.append(f"list {f['id']}: {rest} bytes left, entry size {size}")
        return {**extra, "framing": "unknown", "entry_size": size, "entries": [], "raw": buf[off:].hex()}

    # ---------------------------------------------------------------- encode
    def set_field(self, tag: Any, payload: bytes, fid: int, value: Any,
                  path: Tuple = (), display: bool = False) -> bytes:
        """Return a copy of `payload` with field `fid` (at list `path`, if nested) set.
        When `display=True`, converts a CPS display value (or sentinel string) to raw stored bits."""
        dec = self.decode(tag, payload)
        row = _find(dec.get("fields", []), fid, list(path))
        if row is None:
            raise KeyError(f"field {fid} at {list(path)} not in block {self.key(tag)}")
        buf = bytearray(payload)
        if "bit" in row:
            raw_val = self.to_stored(tag, fid, value) if display else int(value)
            set_bits(buf, row["bit"], row["bits"], raw_val)
        elif "bytes" in row:
            raw = str(value).encode("latin1")
            if len(raw) >= row["bytes"]:
                raise ValueError(f"string longer than {row['bytes'] - 1} characters")
            buf[row["offset"]:row["offset"] + row["bytes"]] = raw.ljust(row["bytes"], b"\0")
        else:
            raise ValueError(f"field {fid} is not a settable scalar")
        return bytes(buf)

    def _locate_list(self, tag: Any, payload: bytes, list_id: int) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        dec = self.decode(tag, payload)
        def _find_list(rows):
            for r in rows:
                if r["kind"] == "list" and r["id"] == list_id:
                    return r
                if r["kind"] == "union" and r.get("fields"):
                    hit = _find_list(r["fields"])
                    if hit is not None:
                        return hit
            return None
        row = _find_list(dec.get("fields", []))
        if row is None:
            raise KeyError(f"list field {list_id} not found in block {self.key(tag)}")
        return dec, row

    def add_list_entry(
        self,
        tag: Any,
        payload: bytes,
        list_id: int,
        entry_bytes: Optional[bytes] = None,
        index: Optional[int] = None,
        max_entries: Optional[int] = None,
    ) -> bytes:
        """Insert one entry into a `header` (Non-Dist ILS 8B), `header6` (Dist ILS 6B),
        or `counted` (`ListFormat=1`) list field and return the resized payload bytes."""
        dec, row = self._locate_list(tag, payload, list_id)
        fr = row.get("framing")
        esz = int(row.get("entry_size") or 0)
        cnt = int(row.get("count") or 0)
        off = int(row.get("header_offset", row["offset"]))
        if fr not in ("header", "header6", "counted") or esz <= 0:
            raise ValueError(f"list {list_id} framing {fr!r} does not support resizing")
        item = bytes(esz) if entry_bytes is None else bytes(entry_bytes)
        if len(item) != esz:
            raise ValueError(f"entry_bytes length {len(item)} != entry_size {esz}")
        pos = cnt if index is None else index
        if not (0 <= pos <= cnt):
            raise IndexError(f"insert index {pos} out of range 0..{cnt}")

        buf = bytearray(payload)
        if fr == "header":
            max_leq = int.from_bytes(buf[off + 4:off + 6], "big")
            if max_leq and cnt + 1 > max_leq:
                raise ValueError(f"list {list_id} is full ({cnt}/{max_leq})")
            buf[off + 6:off + 8] = (cnt + 1).to_bytes(2, "big")
            ins_at = off + LIST_HEADER + pos * esz
        elif fr == "header6":
            if max_entries is not None and cnt + 1 > max_entries:
                raise ValueError(f"list {list_id} is full ({cnt}/{max_entries})")
            buf[off + 4:off + 6] = (cnt + 1).to_bytes(2, "big")
            ins_at = off + 6 + pos * esz
        else:  # counted
            cnt_row = next((r for r in dec["fields"] if r.get("count_for") == list_id), None)
            if cnt_row is None or "bit" not in cnt_row:
                raise ValueError(f"missing count_for field for counted list {list_id}")
            set_bits(buf, cnt_row["bit"], cnt_row["bits"], cnt + 1)
            ins_at = off + pos * esz
        buf[ins_at:ins_at] = item
        return bytes(buf)

    def remove_list_entry(self, tag: Any, payload: bytes, list_id: int, index: int) -> bytes:
        """Remove entry `index` from a `header`, `header6`, or `counted` list field."""
        dec, row = self._locate_list(tag, payload, list_id)
        fr = row.get("framing")
        esz = int(row.get("entry_size") or 0)
        cnt = int(row.get("count") or 0)
        off = int(row.get("header_offset", row["offset"]))
        if fr not in ("header", "header6", "counted") or esz <= 0:
            raise ValueError(f"list {list_id} framing {fr!r} does not support resizing")
        if not (0 <= index < cnt):
            raise IndexError(f"remove index {index} out of range 0..{cnt - 1}")

        buf = bytearray(payload)
        if fr == "header":
            buf[off + 6:off + 8] = (cnt - 1).to_bytes(2, "big")
            del_at = off + LIST_HEADER + index * esz
        elif fr == "header6":
            buf[off + 4:off + 6] = (cnt - 1).to_bytes(2, "big")
            del_at = off + 6 + index * esz
        else:  # counted
            cnt_row = next((r for r in dec["fields"] if r.get("count_for") == list_id), None)
            if cnt_row is None or "bit" not in cnt_row:
                raise ValueError(f"missing count_for field for counted list {list_id}")
            set_bits(buf, cnt_row["bit"], cnt_row["bits"], cnt - 1)
            del_at = off + index * esz
        del buf[del_at:del_at + esz]
        return bytes(buf)


def _find(rows, fid, path):
    for r in rows:
        if r["id"] == fid and r["path"] == path:
            return r
        for e in r.get("entries", []):
            hit = _find(e, fid, path)
            if hit:
                return hit
        if r.get("kind") == "union" and r.get("fields"):
            hit = _find(r["fields"], fid, path)
            if hit:
                return hit
    return None


def flat(rows: List[Dict[str, Any]]):
    """All scalar rows of a decoded block, nested list entries and selected union branches included."""
    for r in rows:
        if r["kind"] == "list":
            for e in r.get("entries", []):
                yield from flat(e)
        elif r["kind"] == "union" and r.get("fields"):
            yield from flat(r["fields"])
        else:
            yield r


@lru_cache(maxsize=None)
def schema(family: str = "portable") -> Schema:
    return Schema(family)
