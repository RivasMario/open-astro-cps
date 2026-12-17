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
    """Bytes a string field occupies: a5 characters of char_type bits each (4-bit BCD, 8-bit ASCII, 16-bit)."""
    return (f.get("a5", 0) * f.get("char_type", 8) + 7) // 8


def field_bytes(f: Dict[str, Any]) -> int:
    if f["kind"] in ("num", "name") and f.get("nbits"):
        return (bit_start(f) + f["nbits"] + 7) // 8 - f["byte_off"]
    if f["kind"] in ("str", "char"):
        return str_len(f)
    return 0


# ------------------------------------------------------------------------- schema
@dataclass
class Block:
    tag: str
    partition: Optional[str]
    fields: List[Dict[str, Any]]
    layouts: Dict[int, List[Dict[str, Any]]] = dc_field(default_factory=dict)
    root: int = 0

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
        self.layout = opt("ui_layout")
        self.rules = opt("field_rules")
        self.blocks: Dict[str, Block] = {}
        for key, b in self.fields_doc["blocks"].items():
            blk = Block(tag=key, partition=b.get("partition"), fields=b["fields"])
            for f in b["fields"]:
                blk.layouts.setdefault(f["layout"], []).append(f)
            nested = {f.get("entry_layout") for f in b["fields"] if f["kind"] == "list"}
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

    def placement(self, tag: Any, fid: int) -> List[Dict[str, Any]]:
        return self.layout.get("fields", {}).get(self.key(tag), {}).get(str(fid), [])

    def rules_for(self, fid: int) -> List[Dict[str, Any]]:
        return [r for r in self.rules.get("rules", []) if fid in r.get("target_fields", [])]

    # ---------------------------------------------------------------- decode
    def decode(self, tag: Any, payload: bytes) -> Dict[str, Any]:
        blk = self.block(tag)
        if blk is None:
            return {"tag": self.key(tag), "known": False, "length": len(payload)}
        out = {"tag": blk.tag, "known": True, "length": len(payload), "problems": []}
        out["fields"] = self._decode_layout(blk, blk.root, payload, 0, out["problems"], path=())
        return out

    def _decode_layout(self, blk: Block, layout: int, buf: bytes, base: int,
                       problems: List[str], path: Tuple) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        fields = sorted(blk.layouts.get(layout, []), key=lambda f: (f["byte_off"], f.get("ordinal", 0)))
        for f in fields:
            off = base + f["byte_off"]
            row = {"id": f["id"], "name": f.get("name"), "kind": f["kind"], "offset": off,
                   "path": list(path)}
            if f["kind"] in ("num", "name"):
                n = f.get("nbits") or 0
                st = base * 8 + bit_start(f)
                if n and st + n <= len(buf) * 8:
                    row.update(bits=n, bit=st, value=get_bits(buf, st, n))
                else:
                    row["missing"] = True
            elif f["kind"] in ("str", "char"):
                ln = str_len(f)
                raw = buf[off:off + ln]
                if len(raw) == ln and ln:
                    row.update(bytes=ln, value=raw.split(b"\0")[0].decode("latin1"), raw=raw.hex())
                else:
                    row["missing"] = True
            elif f["kind"] == "list":
                row.update(self._decode_list(blk, f, fields, rows, buf, off, problems, path))
            rows.append(row)
        return rows

    def _decode_list(self, blk, f, siblings, rows, buf, off, problems, path):
        el = f.get("entry_layout")
        size = blk.extent(el) if el is not None else 0
        if not size:
            return {"entries": [], "framing": "unknown entry size"}
        rest = len(buf) - off
        # (a) Non-Distributed ILS header framing: [u16 listType=0][u16 ledSz][u16 maxLeq][u16 leq]
        #     ledSz may exceed the layout's scalar extent when a union branch carries larger entries (0x0fd1).
        if rest >= LIST_HEADER:
            ltype = int.from_bytes(buf[off:off + 2], "big")
            esz = int.from_bytes(buf[off + 2:off + 4], "big")
            cnt = int.from_bytes(buf[off + 6:off + 8], "big")
            if ltype == 0 and esz >= size and LIST_HEADER + cnt * esz == rest:
                ents = [self._decode_layout(blk, el, buf, off + LIST_HEADER + i * esz, problems,
                                            path + (f["id"], i)) for i in range(cnt)]
                return {"framing": "header", "entry_size": esz, "count": cnt,
                        "max": int.from_bytes(buf[off + 4:off + 6], "big"), "entries": ents}
        # (b) Distributed ILS listlet 6-byte header: [u32 nextLink][u16 lleq], then lleq entries.
        #     Entry size (ledSz) lives in the paired 12-byte ILS Header Block and may exceed
        #     a single union branch's scalar extent (0x0fd4: 11 vs 5).
        if rest >= 6:
            cnt = int.from_bytes(buf[off + 4:off + 6], "big")
            if cnt == 0 and rest == 6:
                return {"framing": "header6", "entry_size": size, "count": 0, "entries": []}
            if cnt and (rest - 6) % cnt == 0 and (rest - 6) // cnt >= size:
                esz = (rest - 6) // cnt
                ents = [self._decode_layout(blk, el, buf, off + 6 + i * esz, problems,
                                            path + (f["id"], i)) for i in range(cnt)]
                return {"framing": "header6", "entry_size": esz, "count": cnt, "entries": ents}
        # (c) count from a preceding sibling named like a quantity
        cnt, r = None, None
        for cand in reversed(rows):
            if cand.get("name") and COUNT_NAME.search(cand["name"]) and "value" in cand:
                cnt, r = cand["value"], cand
                break
        if cnt is not None and cnt * size <= rest:
            r["count_for"] = f["id"]          # this field sets the list's length: derived, not free input
            ents = [self._decode_layout(blk, el, buf, off + i * size, problems, path + (f["id"], i))
                    for i in range(cnt)]
            return {"framing": "counted", "entry_size": size, "count": cnt, "entries": ents}
        # (d) fill the rest of the payload with whole entries
        if rest >= 0 and rest % size == 0:
            ents = [self._decode_layout(blk, el, buf, off + i * size, problems, path + (f["id"], i))
                    for i in range(rest // size)]
            return {"framing": "fill", "entry_size": size, "count": rest // size, "entries": ents}
        problems.append(f"list {f['id']}: {rest} bytes left, entry size {size}")
        return {"framing": "unknown", "entry_size": size, "entries": [], "raw": buf[off:].hex()}

    # ---------------------------------------------------------------- encode
    def set_field(self, tag: Any, payload: bytes, fid: int, value: Any,
                  path: Tuple = ()) -> bytes:
        """Return a copy of `payload` with field `fid` (at list `path`, if nested) set."""
        dec = self.decode(tag, payload)
        row = _find(dec.get("fields", []), fid, list(path))
        if row is None:
            raise KeyError(f"field {fid} at {list(path)} not in block {self.key(tag)}")
        buf = bytearray(payload)
        if "bit" in row:
            set_bits(buf, row["bit"], row["bits"], int(value))
        elif "bytes" in row:
            raw = str(value).encode("latin1")
            if len(raw) >= row["bytes"]:
                raise ValueError(f"string longer than {row['bytes'] - 1} characters")
            buf[row["offset"]:row["offset"] + row["bytes"]] = raw.ljust(row["bytes"], b"\0")
        else:
            raise ValueError(f"field {fid} is not a settable scalar")
        return bytes(buf)


def _find(rows, fid, path):
    for r in rows:
        if r["id"] == fid and r["path"] == path:
            return r
        for e in r.get("entries", []):
            hit = _find(e, fid, path)
            if hit:
                return hit
    return None


def flat(rows: List[Dict[str, Any]]):
    """All scalar rows of a decoded block, nested list entries included."""
    for r in rows:
        if r["kind"] == "list":
            for e in r.get("entries", []):
                yield from flat(e)
        else:
            yield r


@lru_cache(maxsize=None)
def schema(family: str = "portable") -> Schema:
    return Schema(family)
