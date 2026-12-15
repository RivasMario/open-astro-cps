"""Extract per-block FIELD LAYOUTS from PatPort.exe's block builders.

Companion to `patport_block_map.py`, which stops at the builder. This one runs
*into* the builder and records every imported field-layout call with its pushed
arguments, producing an authoritative offset/size schema per item id:

    CcgIshNumFieldLayout(this, offset, size, kind)  -> numeric field
    CcgIshStrFieldLayout / Name / List / Union / Char -> the other five

Method (decomp-kit TECHNIQUES, "proven in game" section, applied to a schema
target): emulating beats pattern-matching because the arguments are computed the
same way the binary computes them, so no per-builder disassembly differs. The
emulator is the block map's `_Emu`, reused rather than reimplemented.

Caveats that matter:
  * requires PatPort.exe R20.01.00 (addresses are build-specific, see the block
    map's constants);
  * a builder that takes count/index arguments from its caller needs those
    supplied, so runs are recorded with the args used, not as absolute truth;
  * every emitted row keeps its source call site so a claim can be re-checked.

Run (python -P keeps user site-packages):
    python -P tools/patport_field_layouts.py <PatPort.exe> [-o out.json]
Requires: pefile, capstone, unicorn.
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
from unicorn import UC_HOOK_CODE, UC_MODE_32, UcError
from unicorn.x86_const import (UC_X86_REG_EAX, UC_X86_REG_ECX, UC_X86_REG_EIP,
                               UC_X86_REG_ESP, UC_X86_REG_FS_BASE)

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


SEH = 0x63000000


def _emu_with_fields(pe):
    """Builder emulator, with the ``fs:[0]`` SEH prologue stubbed.

    Unicorn 2.1.4 silently ignores UC_X86_REG_FS_BASE, so every builder died on
    its /GS+SEH prologue's ``mov eax, fs:[0]`` before reaching a single call.
    ``milestone`` supplies the two values the prologue and epilogue want.
    """
    emu = bm._Emu(pe)
    # A builder runs far deeper than the block map's single call, and its frame
    # is ~0x1da0 bytes; the block map's 1 MB stack bottoms out. Map 4 MB of our
    # own and start near its top instead of using `_Emu.stk`.
    # NOTE: must come after _Emu.__init__, which assigns its own `stk`.
    emu.stk = 0x50000000
    emu.mu.mem_map(emu.stk - 0x400000, 0x400000)
    emu.mu.mem_map(SEH - 0x1000, 0x2000)
    emu.mu.mem_write(SEH, struct.pack("<I", 0xFFFFFFFF))
    emu.milestone = 0x62200000          # stand-in for the SEH record
    emu.mu.mem_map(0x62200000, 0x1000)
    # A fabricated vtable whose every slot is a bare `ret`, so an object built by
    # a stubbed constructor survives the virtual calls that follow it.
    emu.vtbl = 0x62300000
    emu.mu.mem_map(0x64000000, 0x100000)      # ctor object pool
    emu.mu.mem_map(emu.vtbl, 0x1000)
    emu.mu.mem_write(emu.vtbl, struct.pack("<I", 0x62301000) * 256)
    emu.mu.mem_map(0x62301000, 0x1000)
    emu.mu.mem_write(0x62301000, b"\xc3")
    slots = _resolve_ctor_slots(pe)
    return emu, slots


def _fs_hook():
    """Complete the two ``fs:[0]`` SEH instructions in place, one at a time.

    ``mov eax, fs:[0]`` becomes "eax := our marker"; ``mov fs:[0], esp`` just
    falls through. Both keep the original instruction length.
    """
    def stack_extra(x):
        # thiscall: caller pops nothing; cdecl: caller pops. Ctors are thiscall.
        return 0

    def hook(uc, addr, sz, _):
        x = next(MD.disasm(bytes(uc.mem_read(addr, sz)), addr), None)
        if x is None:
            return
        op = x.op_str.replace(" ", "")
        if x.mnemonic != "mov" or "fs:[0" not in op:
            return
        if op.startswith("eax,"):
            uc.reg_write(UC_X86_REG_EAX, 0xFFFFFFFF)
        uc.reg_write(UC_X86_REG_EIP, addr + sz)
    return hook


def fields_for(emu, slots, builder):
    """Run `builder`, recording every field ctor and AddField call.

    One code hook is used throughout (two UC_HOOK_CODE hooks on one engine
    interfered on Unicorn 2.1.4). The hook must be careful: UC_HOOK_CODE fires
    *before* the instruction, so EIP is only advanced where an instruction is
    replaced. Everything else must be left to execute for real, because the
    builder stores the objects it creates into its own frame.
    """
    mu, found = emu.mu, []
    esp = emu.stk - 0x8000          # headroom above for locals above ebp
    # Real call frame, low address first: [ret][this][a0][a1][a2]...
    # `ret` sits at the entry ESP, exactly as a `call` would leave it, which is
    # also what __chkstk needs to find.
    for v in (0x40, 2, 0, 0, emu.this, emu.ret):
        esp -= 4
        mu.mem_write(esp, struct.pack("<I", v))
    mu.reg_write(UC_X86_REG_ESP, esp)
    mu.reg_write(UC_X86_REG_ECX, emu.this)
    # `this` keeps whatever _Emu left; the builder reads [ecx] for vcalls.

    def stack_extra(x):
        # thiscall: caller pops nothing; cdecl: caller pops. Ctors are thiscall.
        return 0

    def hook(uc, addr, sz, _):
        x = next(MD.disasm(bytes(uc.mem_read(addr, sz)), addr), None)
        if x is None:
            return
        op = x.op_str.replace(" ", "")
        if x.mnemonic == "mov" and "fs:[0" in op:      # SEH prologue/epilogue
            if op.startswith("eax,"):
                uc.reg_write(UC_X86_REG_EAX, 0xFFFFFFFF)
            uc.reg_write(UC_X86_REG_EIP, addr + sz)
            return
        if x.mnemonic == "ret":
            uc.emu_stop()
            return
        if x.mnemonic != "call":
            return
        m = re.fullmatch(r"dword ptr \[(0x[0-9a-f]+)\]", x.op_str)
        slot = int(m.group(1), 16) if m else None
        if slot is None or slot not in slots:
            return                     # indirect/plain call: let it run
        kind = slots[slot]
        if kind == "@addfield":
            sp = uc.reg_read(UC_X86_REG_ESP)
            # thiscall with layout in ECX; stack = [ret][offset][length][field][flags]
            offset = struct.unpack("<I", bytes(uc.mem_read(sp + 4, 4)))[0]
            length = struct.unpack("<I", bytes(uc.mem_read(sp + 8, 4)))[0]
            found.append({"add": True, "offset": offset, "length": length,
                          "layout": uc.reg_read(UC_X86_REG_ECX), "site": f"0x{addr:x}"})
            uc.reg_write(UC_X86_REG_EIP, addr + sz)   # stub: effect recorded
            return
        # a field ctor: stub the body (it needs objects the caller has not
        # built), hand back the object, and let the site store it. The store
        # target is whichever of eax/ecx the codegen picked, so fill both.
        found.append({"ctor": kind, "site": f"0x{addr:x}"})
        obj = 0x64000000 + (len(found) + 1) * 0x40
        uc.mem_write(obj, struct.pack("<I", emu.vtbl))
        uc.reg_write(UC_X86_REG_EAX, obj)
        uc.reg_write(UC_X86_REG_ECX, obj)
        uc.reg_write(UC_X86_REG_EIP, addr + sz)

    h = mu.hook_add(UC_HOOK_CODE, hook)
    try:
        mu.emu_start(builder, emu.ret, count=MAX_INSNS)
    except UcError as e:
        return found, str(e)
    finally:
        mu.hook_del(h)
    return found, None


def _rows_for_block(pe, emu, slots, item_id, builder):
    if builder is None:
        return [], "no builder"
    raw, err = fields_for(emu, slots, builder)
    adds = [r for r in raw if r.get("add")]
    rows = []
    for i, r in enumerate(adds):
        rows.append({"item_id": item_id, "kind": "?",
                     "offset": r["offset"], "length": r["length"], "site": r["site"]})
    if not rows and any("ctor" in r for r in raw):
        err = (err + "; " if err else "") + "ctor ran but no AddField seen"
    return rows, err


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    pe = pefile.PE(argv[1])
    out = argv[3] if len(argv) > 3 and argv[2] == "-o" else os.path.join(
        REPO, "schema", "block_field_layouts.json")

    map_path = os.path.join(REPO, "schema", "block_type_map.json")
    with open(map_path, encoding="utf-8") as f:
        blocks = json.load(f)["blocks"]

    emu, slots = _emu_with_fields(pe)
    if not slots:
        print("[-] no field-layout ctors imported; wrong build?", file=sys.stderr)
        return 1

    by_item, problems = {}, []
    for entry in blocks:
        typ, iid = entry["type"], entry["item_id"]
        r = emu.builder_for(typ)
        b = r.get("builder")
        rows, err = _rows_for_block(pe, emu, slots, iid, b)
        if rows:
            by_item[iid] = rows
        elif err:
            problems.append(f"0x{iid:04x}: {err}")

    kinds = Counter(r["kind"] for rows in by_item.values() for r in rows)
    doc = {
        "_comment": ("Per-object field layouts from PatPort.exe block builders "
                     "(imported CcgIsh*FieldLayout calls, emulated). Offsets are "
                     "byte offsets, lengths in bytes; 'slot' is a name/ref index. "
                     "Regenerate with tools/patport_field_layouts.py."),
        "_source": os.path.basename(argv[1]),
        "_stats": {"blocks_with_layout": len(by_item),
                   "fields": sum(len(v) for v in by_item.values()),
                   "by_kind": dict(kinds)},
        "blocks": {f"0x{k:04x}": v for k, v in sorted(by_item.items())},
        "problems": problems,
    }
    with open(out, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=2)
    print(f"[+] {len(by_item)} blocks with layouts, {doc['_stats']['fields']} fields "
          f"({dict(kinds)}) -> {out}")
    if problems:
        print(f"[!] {len(problems)} builder(s) did not run clean")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
