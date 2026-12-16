"""Recover field dependency rules (enable / visible / value formulas) from the
programmer's constraint formulas. Static.

    python -P tools/field_rules.py [PatPort.exe] --raw scratch/fv_raw.json [-o schema/field_rules.json]

The UI toolkit attaches a formula to an object slot:
    static Am_Formula G(fn, "conAstroRemMonRadTraceIsEnabled");   // a global
    obj.Set(slot, (Am_Constraint*)G);                               // attach
and `fn(Am_Constraint_Context& cc, Am_Object& self)` reads other slots with
`self.Get(cc, slot)` / `Get_Part(slot)`. Changing a read slot re-evaluates the
formula, so: target slot depends on read slots. Slots map to codeplug fields via
the CudcIshDbCgXchg links (raw["links"]).
"""
from __future__ import annotations

import bisect
import json
import os
import re
import sys
from collections import Counter, defaultdict

import pefile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tools"))
import patport_value_emu as ve          # noqa: E402
from ui_layout import call_args, g      # noqa: E402

FORMULA_CTOR = "??0Am_Formula@@QAE@P6A"
TO_CONSTRAINT = "??BAm_Formula@@QAEPAVAm_Constraint@@XZ"
SET_CONSTRAINT = "?Set@Am_Object@@QAEAAV1@GPAVAm_Constraint@@@Z"
READS = ("?Get@Am_Object@@QBEABVAm_Value@@AAVAm_Constraint_Context@@G@Z",
         "?Get_Part@Am_Object@@QBE?AV1@G@Z", "?Get_Object@Am_Object@@QBE?AV1@G@Z",
         "?Get_Sibling@Am_Object@@QBE?AV1@G@Z")


def ecx_imm_before(pe, va, back=16):
    """`mov ecx, imm32` shortly before va (the global formula object)."""
    base = pe.OPTIONAL_HEADER.ImageBase
    for st in range(va - back, va):
        x = list(ve._MD.disasm(pe.get_data(st - base, va + 6 - st), st))
        k = next((j for j, i in enumerate(x) if i.address == va), None)
        if k is not None:
            for i in reversed(x[:k]):
                if i.mnemonic == "mov" and i.op_str.startswith("ecx, 0x"):
                    return int(i.op_str.split(", ")[1], 16)
            return None
    return None


def cstr(pe, va):
    try:
        return pe.get_data(va - pe.OPTIONAL_HEADER.ImageBase, 160).split(b"\0")[0].decode("latin1")
    except Exception:
        return None


def extract(pe):
    starts = ve.function_starts(pe)
    # 1. formula globals: address -> (fn, name)
    formulas = {}
    names = set()
    pe.parse_data_directories()
    for d in pe.DIRECTORY_ENTRY_IMPORT:
        for i in d.imports:
            if i.name and i.name.decode().startswith(FORMULA_CTOR):
                names.add(i.name.decode())
    for n in names:
        for va in ve.sites_of(pe, n):
            glob = ecx_imm_before(pe, va)
            a = call_args(pe, va, 30)
            fn, nm = g(a, 0), g(a, 1)
            if glob and fn:
                formulas[glob] = {"fn": fn, "name": cstr(pe, nm) if nm else None}
    # 2. attachments: global -> [target slot]
    # Pattern: G.operator Am_Constraint*(); push target_slot; obj.Get_Object(owner_slot)
    #          -> .Set(target_slot, constraint). owner_slot is the field's UI slot,
    #          target_slot the property (0x321 enabled, 0x320 valid, 0x395 label ...).
    sets = sorted(ve.sites_of(pe, SET_CONSTRAINT))
    getters = sorted(v for n in READS[1:] for v in ve.sites_of(pe, n))
    attach = defaultdict(set)
    owners = defaultdict(set)
    for va in ve.sites_of(pe, TO_CONSTRAINT):
        glob = ecx_imm_before(pe, va)
        j = bisect.bisect_left(sets, va)
        if glob in formulas and j < len(sets) and sets[j] - va < 96:
            # property slot: the push right after `push eax` (the constraint)
            base = pe.OPTIONAL_HEADER.ImageBase
            nxt = list(ve._MD.disasm(pe.get_data(va + 5 - base, 16), va + 5))[:2]
            if len(nxt) == 2 and nxt[0].op_str == "eax" and nxt[1].mnemonic == "push" \
                    and re.fullmatch(r"0x[0-9a-f]+|\d+", nxt[1].op_str):
                attach[glob].add(int(nxt[1].op_str, 0) & 0xFFFF)
            for gv in getters[bisect.bisect_left(getters, va):bisect.bisect_left(getters, sets[j])]:
                o = g(call_args(pe, gv, 40), 1)
                if o is not None:
                    owners[glob].add(o & 0xFFFF)
    # 3. slots each formula function reads
    reads_sites = sorted(v for n in READS for v in ve.sites_of(pe, n))
    for glob, f in formulas.items():
        fn = f["fn"]
        k = bisect.bisect_right(starts, fn)
        end = starts[k] if k < len(starts) else fn + 0x800
        rd = set()
        for s in reads_sites[bisect.bisect_left(reads_sites, fn):bisect.bisect_left(reads_sites, end)]:
            v = g(call_args(pe, s, 40), 1)
            if v is not None:
                rd.add(v & 0xFFFF)
        f["reads"] = sorted(rd)
        f["sets"] = sorted(attach.get(glob, ()))
        f["owners"] = sorted(owners.get(glob, ()))
    return formulas


KIND_RE = [("enabled", re.compile(r"enabl|disabl|activ|gray|grey", re.I)),
           ("visible", re.compile(r"visib|hidden|hide|show", re.I)),
           ("range", re.compile(r"range|min|max|limit", re.I)),
           ("list", re.compile(r"list|choice|option", re.I)),
           ("value", re.compile(r"value|default|calc|comput", re.I))]


def kind_of(name):
    for k, rx in KIND_RE:
        if name and rx.search(name):
            return k
    return "other"


# Property slots a formula drives on the field's UI object, named from the formulas
# that target them: 0x321 "...IsEnabled" (504), 0x320 "...Valid/Validate" (99),
# 0x322 "...IsEditable", 0xfa3 "...Applicability/AppConstraint", 0x395 / 0x394
# "...Value / Lookup...Value / Copy..." (the field's value). Others left as hex.
PROPERTY = {0x321: "enabled", 0x320: "valid", 0x322: "editable", 0xfa3: "applicable",
            0x395: "value", 0x394: "value (0x394)"}


def main(argv):
    if len(argv) < 2 or argv[1].startswith("-"):
        from re_paths import get_binary
        argv = [argv[0], str(get_binary("patport"))] + argv[1:]
    exe = argv[1]
    raw = json.load(open(argv[argv.index("--raw") + 1] if "--raw" in argv
                         else os.path.join(REPO, "scratch", "fv_raw.json"), encoding="utf-8"))
    out = argv[argv.index("-o") + 1] if "-o" in argv else os.path.join(REPO, "schema", "field_rules.json")
    pe = pefile.PE(exe)
    formulas = extract(pe)
    fields_of = defaultdict(set)              # slot -> field ids
    for fid, slots in raw["links"].items():
        for s in slots:
            fields_of[s].add(int(fid))
    rules, stats = [], Counter()
    for glob, f in sorted(formulas.items()):
        tf = sorted({x for s in f["owners"] for x in fields_of.get(s, ())})
        rf = sorted({x for s in f["reads"] for x in fields_of.get(s, ())})
        stats["formulas"] += 1
        stats["attached"] += bool(f["sets"])
        stats["attached to a field"] += bool(tf)
        if tf and rf:
            stats["field -> field"] += 1
        rules.append({"name": f["name"], "kind": kind_of(f["name"]), "fn": hex(f["fn"]),
                      "property": [PROPERTY.get(p, hex(p)) for p in f["sets"]],
                      "property_slots": f["sets"], "owner_slots": f["owners"],
                      "reads_slots": f["reads"],
                      "target_fields": tf, "depends_on_fields": rf})
    stats.update(Counter("property:" + p for r in rules if r["target_fields"] for p in r["property"]))
    doc = {"_comment": "Constraint formulas: target slot/field re-evaluated from the slots/fields it reads "
                       "(tools/field_rules.py). kind is from the formula's own name.",
           "_source": os.path.basename(exe), "stats": dict(stats), "rules": rules}
    json.dump(doc, open(out, "w", encoding="utf-8"), indent=1)
    print(f"[+] {dict(stats)} -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
