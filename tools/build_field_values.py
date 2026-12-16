"""Join the value emulator's raw output onto block_fields.json -> schema/field_values.json.

    python tools/build_field_values.py scratch/fv_raw.json [schema/block_fields.json] [-o schema/field_values.json]

Per field (keyed "0xBLOCK": {"<field id>": ...}):
  type    list | range | ref | bool | int | long | string | char | other
  slot    UI database slot id(s) the editor binds the field to
  options [labels...]          (list; index i is the stored value i unless `values` is given)
  values  [ints...]            (list, when the programmer pairs labels with explicit ints)
  range   {"min","max","default","step"} (display units; step None when computed at run time)
Fields without a UI slot (checksums, counts, pointers ...) are listed under `unlinked`.
"""
from __future__ import annotations

import json
import re
import os
import struct
import sys
from collections import Counter, defaultdict

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AM_INT, AM_LONG, AM_FLOAT, AM_DOUBLE = 2, 3, 5, 6   # CDbRange::Make accepts only these (Rdb50c)


def decode_value(v):
    """A range bound: either a value the fake toolkit created, or ["raw", type_dword, data]."""
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, list) and v and v[0] == "raw":
        t, data = v[1] & 0xFFFF, v[2]
        if t in (AM_INT, AM_LONG):
            return struct.unpack("<i", struct.pack("<I", data & 0xFFFFFFFF))[0]
        if t == AM_FLOAT:
            return struct.unpack("<f", struct.pack("<I", data & 0xFFFFFFFF))[0]
        return None                      # not a literal at the call site (computed value)
    return v


LABEL_SLOT = "917"   # 0x395: the display string the programmer Sets on each list entry object


def resolve_item(x, objs):
    """List entries are either literals or objects (rdkStringObj etc.) carrying the
    label in slot 0x395 and, when present, the stored value in another int slot."""
    if isinstance(x, list) and x and x[0] == "wrap":
        o = objs.get(f"{x[1]:#x}")
        if o and isinstance(o["slots"].get(LABEL_SLOT), str):
            return o["slots"][LABEL_SLOT]
    return x


def type_of(h, made, objs):
    if h in made:
        m = made[h]
        if m["kind"] == "list":
            items = [resolve_item(x, objs) for x in m["items"]]
            labels = [x for x in items if isinstance(x, str)]
            ints = [x for x in items if isinstance(x, int) and not isinstance(x, bool)]
            out = {"type": "list", "options": labels}
            if ints and len(ints) == len(labels):
                out["values"] = ints
            elif ints and not labels:
                out["options"] = [str(i) for i in ints]
                out["values"] = ints
            if any(not isinstance(x, (str, int)) for x in items):
                out["unresolved_items"] = sum(1 for x in items if not isinstance(x, (str, int)))
            return out
        vals = [decode_value(v) for v in m["values"]]
        # Order (min, max, default, step) read from the data: e.g. "Data Application Number of
        # Attempts" = (1, 10, 5, 1); "XL Scan Unsquelch Duration" = (0, 6375, 875, 25) in an
        # 8-bit field, i.e. 25 ms per stored count. Display value = min + stored * step.
        return {"type": "range", "range": {"min": vals[0], "max": vals[1], "default": vals[2], "step": vals[3]}}
    if h in objs:
        p = str(objs[h].get("proto") or "")
        for k in ("Bool", "Int", "Long", "String", "Char"):
            if f"rdk{k}Obj" in p:
                return {"type": k.lower()}
        return {"type": "other"}
    return {"type": "other"}


REF_NAME_RE = re.compile(r"\bzone\b|\bchannel\b|member|key select|\bkey\b|recref|item name|pointer|"
                         r"otar system|mpl entry|cai data id", re.I)
COUNT_RE = re.compile(r"quantity|count|number of|num of|size|length", re.I)
OPAQUE_RE = re.compile(r"pwd|password|checksum|crc", re.I)


def classify_unlinked(f):
    """Fields with no UI slot, by layout kind and name. Rule-based (not measured):
    tells an editor to preserve / recompute them rather than offer an input."""
    name = f.get("name") or ""
    if f["kind"] == "list":
        return "nested list"            # a record list laid out inside the block
    if f["kind"] == "name":
        return "block pointer"          # offset / link to another block
    if OPAQUE_RE.search(name):
        return "opaque"                 # stored secret or check value: copy as-is
    if COUNT_RE.search(name):
        return "count"                  # follows from a list's length
    return "hidden setting"             # a value the programmer never shows


def main(argv):
    args = [a for a in argv[1:] if not a.startswith("-")]
    raw = json.load(open(args[0], encoding="utf-8"))
    bf_path = args[1] if len(args) > 1 else os.path.join(REPO, "schema", "block_fields.json")
    out = argv[argv.index("-o") + 1] if "-o" in argv else os.path.join(REPO, "schema", "field_values.json")
    bf = json.load(open(bf_path, encoding="utf-8"))
    made, objs, links = raw["made"], raw["objs"], raw["links"]
    refs = set(raw.get("refs", []))   # index into another record list (keys, zones, scan lists ...)
    slot_type = defaultdict(list)
    for o in objs.values():
        for s, v in o["parts"].items():
            if v not in slot_type[int(s)]:
                slot_type[int(s)].append(v)
    # Plain value slots: record objects get `Set(slot, value)` with no type object.
    # The Set overload's value type is the field's type and the value its default.
    slot_set = defaultdict(Counter)
    for o in objs.values():
        for s, v in o["slots"].items():
            if isinstance(v, (bool, int, str)):
                slot_set[int(s)][(type(v).__name__, v)] += 1
    res, unlinked, untyped, stats = {}, {}, {}, Counter()
    for key, blk in bf["blocks"].items():
        for f in blk["fields"]:
            fid = str(f["id"])
            slots = links.get(fid, [])
            if not slots:
                unlinked.setdefault(key, {})[fid] = classify_unlinked(f)
                stats["no UI slot"] += 1
                continue
            if any(s in refs for s in slots):
                res.setdefault(key, {})[fid] = {"slot": slots, "type": "ref"}
                stats["ref"] += 1
                continue
            types = [type_of(h, made, objs) for s in slots for h in slot_type.get(s, [])]
            if not types:
                seen = Counter()
                for sl in slots:
                    seen.update(slot_set.get(sl, {}))
                if seen:
                    (tname, dv), _ = seen.most_common(1)[0]
                    t = {"bool": "bool", "int": "int", "str": "string"}[tname]
                    res.setdefault(key, {})[fid] = {"slot": slots, "type": t, "default": dv,
                                                    "from": "slot default"}
                    stats[t] += 1
                    stats["(typed from slot default)"] += 1
                    continue
                if f["kind"] == "name" or REF_NAME_RE.search(f.get("name") or ""):
                    # rule-based: zone/channel pairs, members, key selects, list-item
                    # names and block pointers index into other lists
                    res.setdefault(key, {})[fid] = {"slot": slots, "type": "ref", "from": "name rule"}
                    stats["ref"] += 1
                    stats["(ref by name rule)"] += 1
                    continue
                untyped.setdefault(key, []).append(f["id"])
                stats["slot, type not recovered"] += 1
                continue
            best = next((t for t in types if t["type"] in ("list", "range")), types[0])
            res.setdefault(key, {})[fid] = {"slot": slots, **best}
            stats[best["type"]] += 1
    doc = {
        "_comment": ("Allowed values per field, from the programmer's own option lists and ranges "
                     "(tools/patport_value_emu.py + tools/build_field_values.py). Keys: block, then "
                     "field id from block_fields.json."),
        "_source": raw.get("_source", os.path.basename(args[0])),
        "stats": dict(stats),
        "fields": res,
        "unlinked": unlinked,
        "untyped": untyped,
        "unlinked_classes": dict(Counter(c for b in unlinked.values() for c in b.values())),
    }
    json.dump(doc, open(out, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    print(f"[+] {dict(stats)} -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
