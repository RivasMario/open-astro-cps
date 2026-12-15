"""Extract per-block FIELD LAYOUTS from PatPort.exe's block builders.

Companion to `patport_block_map.py`, which stops at the builder. This one walks
each builder body and records every `CcgIshDataLayout::AddField` call, giving the
offset of every field in every object:

    AddField(layout, offset, length, field, flags)   -> one object field

Method is static, not emulated. An emulator was written first and abandoned: the
builders are MFC code that needs a live object graph, and it died on the /GS+SEH
prologue, on `__chkstk` moving ESP, and on an object slot that reads back as a
size rather than a pointer. Disassembling from each builder's entry needs none of
that, and the compiler puts the offset in as an immediate anyway.

Caveats:
  * requires PatPort.exe R20.01.00 (addresses are build-specific, see the block
    map's constants);
  * the pushed constant is a field ID, not an offset. `CcgIshDataLayout::AddField`
    (cgIsh10c.dll export 0x6640) does `shr id,4` then a hash lookup, and keeps the
    length on the field object at +0xc. The ID is a global counter in 16-bit
    groups, so a real bit position is `(id - ID_BASE) * 8`; `bit` below is that.
  * `length` is the compiler's length expression, often a register, so it is
    text -- the width is not in this file;
  * every row keeps its call site so a claim can be re-checked;
  * a builder whose body contains a jump table decodes only to the first ret;
  * the offsets are into the builder's in-memory struct (they run past the wire
    record length), not wire offsets -- mapping them onto wire bytes is the next
    step and is not done here.

Run (python -P keeps user site-packages):
    python -P tools/patport_field_layouts.py <PatPort.exe> [-o out.json]
Requires: pefile, capstone.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import struct
import sys
from collections import Counter

import capstone
import pefile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location(
    "patport_block_map", os.path.join(REPO, "tools", "patport_block_map.py"))
bm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bm)

MD = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_32)

# Real R20.01.00 decorations (thiscall ctors, ECX = this). Kind is taken from
# the ctor that produces a field object; offset and length come from the
# authoritative `AddField(layout, offset, length, field, flags)` call, not from
# the ctor, whose argument order varies by kind.
CTORS = {
    "??0CcgIshNumFieldLayout@@QAE@IIIE_NIPBVCcgIshDataLayout@@@Z": "num",
    "??0CcgIshStrFieldLayout@@QAE@IIEW4CharType@CcgIshCharFieldLayout@@I_NIPBVCcgIshDataLayout@@@Z": "str",
    "??0CcgIshNameFieldLayout@@QAE@IIIE_NIPBVCcgIshDataLayout@@G@Z": "name",
    "??0CcgIshListFieldLayout@@QAE@IIEAAUCgIshListAttribStruct@@_NIPBVCcgIshDataLayout@@PAV2@@Z": "list",
    "??0CcgIshUnionFieldLayout@@QAE@IIEAAUCgIshUnionAttribStruct@@_NIPBVCcgIshDataLayout@@G@Z": "union",
    "??0CcgIshCharFieldLayout@@QAE@IIEW4CharType@0@_NIPBVCcgIshDataLayout@@@Z": "char",
}
ADD_FIELD = "?AddField@CcgIshDataLayout@@QAEXIIPAVCcgIshFieldLayout@@H@Z"

MAX_INSNS = 20000


def _resolve_ctor_slots(pe):
    """mangled name -> IAT slot. Only the ctors this build actually imports."""
    slots = {}
    for d in pe.DIRECTORY_ENTRY_IMPORT:
        for imp in d.imports:
            if not imp.name:
                continue
            name = imp.name.decode(errors="replace")
            if name in CTORS:
                slots[imp.address] = CTORS[name]
            elif name == ADD_FIELD:
                slots[imp.address] = "@addfield"
    return slots


# The builders are ~2,580 `AddField(layout, offset, length, field, flags)` calls
# compiled with the offset as an immediate and the length computed. Emulating
# them fights the MFC object graph (see the note at the bottom of this file);
# disassembling from each builder's entry does not, because the decode stays in
# step. Method is decomp-kit TECHNIQUES: prefer the mechanical read over
# instrumenting a running target.
ID_BASE = 3176              # lowest global field id; (id - ID_BASE) * 8 = bit
BUILDERS_END = 0x30000      # generous ceiling; the sweep stops at the first ret
WINDOW = 12                 # instructions of lookback for the pushed offset


def _addfield_slot(pe):
    for d in pe.DIRECTORY_ENTRY_IMPORT:
        for imp in d.imports:
            if imp.name and imp.name.decode(errors="replace") == ADD_FIELD:
                return imp.address
    raise SystemExit("[-] AddField import not found; wrong build?")


def fields_for_builder(pe, builder):
    """(offset, length_text, site) for every AddField in one builder.

    Disassembly runs from the builder's entry and stops at the first ret, so the
    instruction stream stays synchronised -- a fixed-size window around a call
    address desyncs roughly half the time. `length` is whatever expression the
    compiler emitted (often a register); only the offset is a constant.
    """
    base = pe.OPTIONAL_HEADER.ImageBase
    slot = _addfield_slot(pe)
    target = f"dword ptr [{slot:#x}]"
    win, rows = [], []
    for x in MD.disasm(pe.get_data(builder - base, BUILDERS_END), builder):
        win.append(x)
        if len(win) > WINDOW:
            win.pop(0)
        if x.op_str == target:
            # Stack, nearest last: [ret][flags][offset][length][layout]
            # -> the offset is the 2nd push back, the length the 1st.
            pushes = [y for y in win[:-1] if y.mnemonic == "push"]
            off = pushes[-1].op_str if pushes else ""
            off_val = int(off, 16) if re.fullmatch(r"0x[0-9a-f]+", off) else None
            length = pushes[-2].op_str if len(pushes) >= 2 else ""
            rows.append((off_val, length, f"0x{x.address:x}"))
        if x.mnemonic.startswith("ret"):
            break
    return rows


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    pe = pefile.PE(argv[1])
    out = argv[3] if len(argv) > 3 and argv[2] == "-o" else os.path.join(
        REPO, "schema", "block_field_layouts.json")

    _spec = importlib.util.spec_from_file_location(
        "patport_block_map", os.path.join(REPO, "tools", "patport_block_map.py"))
    bm = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(bm)

    with open(os.path.join(REPO, "schema", "block_type_map.json"), encoding="utf-8") as f:
        blocks = json.load(f)["blocks"]

    emu = bm._Emu(pe)                 # only used for builder resolution
    by_item, problems = {}, []
    for entry in blocks:
        r = emu.builder_for(entry["type"])
        b = r.get("builder")
        if b is None:
            problems.append(f"0x{entry['item_id']:04x}: no builder")
            continue
        rows = [{"item_id": entry["item_id"], "id": fid, "bit": (fid - ID_BASE) * 8,
                 "length": ln, "site": site}
                for fid, ln, site in fields_for_builder(pe, b) if fid is not None]
        if rows:
            by_item[entry["item_id"]] = rows
        else:
            problems.append(f"0x{entry['item_id']:04x}: no AddField decoded")

    offsets = [r["id"] for rows in by_item.values() for r in rows]
    doc = {
        "_comment": ("Per-object fields from PatPort.exe block builders' AddField "
                     "calls. `id` is the global field id the compiler pushes; `bit` "
                     "is (id - 3176) * 8, its position in the layout bitstream. "
                     "length is the compiler's expression text. Regenerate with "
                     "tools/patport_field_layouts.py."),
        "_source": os.path.basename(argv[1]),
        "_stats": {"blocks_with_layout": len(by_item),
                   "fields": len(offsets),
                   "bit_min": min(r["bit"] for rows in by_item.values() for r in rows) if offsets else 0,
                   "bit_max": max(r["bit"] for rows in by_item.values() for r in rows) if offsets else 0},
        "blocks": {f"0x{k:04x}": v for k, v in sorted(by_item.items())},
        "problems": problems,
    }
    with open(out, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=2)
    print(f"[+] {len(by_item)} blocks, {len(offsets)} fields "
          f"(bits {doc['_stats']['bit_min']}-{doc['_stats']['bit_max']}) -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
