"""Recover per-block FIELD LAYOUTS by emulating PatPort.exe's block builders.

Supersedes the static sweep in `patport_field_layouts.py`, which was wrong in two
ways (both verified against the binaries, 2026-12-14):

  1. The generic builder 0xc47ac2 is a big `switch (item_id)`. A linear sweep
     from its entry only follows the fall-through case, so all 38 blocks that use
     it were given block 0x0064's 101 fields.
  2. `AddField(id, alias, field*, ordinal)` (cgIsh10c export 0x6640) only files
     the field object into three MFC `CMap`s keyed by `id`; its `shr id,4` is
     the stock `HashKey<UINT>` bucket, not a bit formula. Layout lives in the
     field-layout CONSTRUCTOR args, stored on the base `CcgIshFieldLayout`:
         +0x18 byte offset  (GetByteOffset)
         +0x20 MSB start    (GetMsbStart)
     The byte offset is a running cursor that PatPort advances per field, so it
     only exists at run time -- hence emulation.

Method: map the image, run the block dispatcher for one type (as
`patport_block_map._Emu` does) and let it fall into the builder. Every call or
jmp through the IAT is stubbed: field-layout ctors and AddField are recorded
(args read off the stack), everything else returns a fresh zeroed heap chunk
whose first dword points at a vtable of stub entries, so virtual calls and
`new` succeed. Stack drift from not popping stdcall args is harmless: the
builders use an EBP frame and restore ESP in their epilogue.

Run:
    python -P tools/patport_field_emu.py [PatPort.exe] [-o schema/block_fields.json] [--only 0x0049]
    python -P tools/patport_field_emu.py PatMobDepot.exe --map schema/block_type_map_mobile.json \
        -o schema/block_fields_mobile.json
The dispatcher address is detected from the binary (patport_block_map.find_dispatch).
Requires: pefile, capstone, unicorn.
"""
from __future__ import annotations

import importlib.util
import json
import os
import struct
import sys

import pefile
from unicorn import (Uc, UcError, UC_ARCH_X86, UC_MODE_32, UC_HOOK_CODE, UC_HOOK_INTR,
                     UC_HOOK_MEM_READ_UNMAPPED, UC_HOOK_MEM_WRITE_UNMAPPED)
from unicorn import x86_const as X
from unicorn.x86_const import UC_X86_REG_EAX, UC_X86_REG_ECX, UC_X86_REG_EIP, UC_X86_REG_ESP
import capstone

_MD = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_32)
_REGS = {r: getattr(X, f"UC_X86_REG_{r.upper()}") for r in
         ("eax", "ebx", "ecx", "edx", "esi", "edi", "ebp")}

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location(
    "patport_block_map", os.path.join(REPO, "tools", "patport_block_map.py"))
bm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bm)

# kind -> names of the ctor's stack args, in declaration order (thiscall, ECX=this).
CTOR_ARGS = {
    "??0CcgIshNumFieldLayout@@QAE@IIIE_NIPBVCcgIshDataLayout@@@Z":
        ("num", ("id", "byte_off", "nbits", "msb", "a5", "a6", "layout")),
    "??0CcgIshStrFieldLayout@@QAE@IIEW4CharType@CcgIshCharFieldLayout@@I_NIPBVCcgIshDataLayout@@@Z":
        ("str", ("id", "byte_off", "msb", "char_type", "a5", "a6", "a7", "layout")),
    "??0CcgIshNameFieldLayout@@QAE@IIIE_NIPBVCcgIshDataLayout@@G@Z":
        ("name", ("id", "byte_off", "nbits", "msb", "a5", "a6", "layout", "ref_blk")),
    "??0CcgIshListFieldLayout@@QAE@IIEAAUCgIshListAttribStruct@@_NIPBVCcgIshDataLayout@@PAV2@@Z":
        ("list", ("id", "byte_off", "msb", "attrib", "a5", "a6", "layout", "entry_layout")),
    "??0CcgIshUnionFieldLayout@@QAE@IIEAAUCgIshUnionAttribStruct@@_NIPBVCcgIshDataLayout@@G@Z":
        ("union", ("id", "byte_off", "msb", "attrib", "a5", "a6", "layout", "discr_blk")),
    "??0CcgIshCharFieldLayout@@QAE@IIEW4CharType@0@_NIPBVCcgIshDataLayout@@@Z":
        ("char", ("id", "byte_off", "msb", "char_type", "a5", "a6", "layout")),
}
ADD_FIELD = "?AddField@CcgIshDataLayout@@QAEXIIPAVCcgIshFieldLayout@@H@Z"
BYTE_ARGS = {"msb", "a5", "char_type"}   # pushed as dwords, only low byte meaningful

HEAP, HEAP_SZ = 0x70000000, 0x08000000
STUB, VTBL = 0x6F000000, 0x6F001000
STEP_LIMIT = 20_000_000


class FieldEmu:
    def __init__(self, pe):
        self.pe = pe
        self.base = pe.OPTIONAL_HEADER.ImageBase
        self.imports = {i.address: i.name.decode(errors="replace")
                        for d in pe.DIRECTORY_ENTRY_IMPORT for i in d.imports if i.name}
        for d in pe.DIRECTORY_ENTRY_IMPORT:          # ordinal imports too
            for i in d.imports:
                self.imports.setdefault(i.address, f"ord{i.ordinal}")
        self.disp = bm._Emu(pe)                      # reuses mapped image + stack
        mu = self.mu = self.disp.mu
        mu.mem_map(HEAP, HEAP_SZ)
        mu.mem_map(STUB, 0x2000)
        mu.mem_write(VTBL, struct.pack("<I", STUB) * 0x400)
        self.image = bytes(mu.mem_read(self.base, (pe.OPTIONAL_HEADER.SizeOfImage + 0xFFF) & ~0xFFF))

    def _alloc(self, n=0x400):
        p = self.brk
        self.brk += (n + 0xFFF) & ~0xFFF
        if self.brk >= HEAP + HEAP_SZ:
            raise RuntimeError("heap exhausted")
        # zero the whole chunk: pages past the first MB keep the previous block's
        # data otherwise, and the result then depends on extraction order
        self.mu.mem_write(p, struct.pack("<I", VTBL) + b"\0" * (((n + 0xFFF) & ~0xFFF) - 4))
        return p

    def _args(self, esp, n):
        raw = bytes(self.mu.mem_read(esp, 4 * n))
        return struct.unpack(f"<{n}I", raw)

    def run(self, typ):
        mu, d = self.mu, self.disp
        mu.mem_write(self.base, self.image)          # fresh .data per block
        # wipe everything the last block could have touched: the heap up to its
        # high-water mark, the fake vtable/stub page, and the return page
        mu.mem_unmap(HEAP, HEAP_SZ)                  # fresh, zeroed heap (cheap)
        mu.mem_map(HEAP, HEAP_SZ)
        mu.mem_write(STUB, b"\0" * 0x1000)
        mu.mem_write(VTBL, struct.pack("<I", STUB) * 0x400)
        mu.mem_write(d.ret, b"\0" * 0x1000)
        mu.mem_write(d.this, struct.pack("<I", VTBL) + b"\0" * 0xFFFC)
        mu.mem_write(d.stk - 0x100000, b"\0" * 0x100000)  # stack too: no carry-over
        for r in _REGS.values():
            mu.reg_write(r, 0)
        mu.reg_write(X.UC_X86_REG_EFLAGS, 0x202)
        self.brk = HEAP
        fields, adds, state = [], [], {"steps": 0}

        def ret_from_stub(uc, val):
            esp = uc.reg_read(UC_X86_REG_ESP)
            ra = struct.unpack("<I", bytes(uc.mem_read(esp, 4)))[0]
            uc.reg_write(UC_X86_REG_ESP, esp + 4)
            uc.reg_write(UC_X86_REG_EAX, val)
            uc.reg_write(UC_X86_REG_EIP, ra)

        def hook(uc, addr, size, _):
            if addr == STUB:                          # virtual call through fake vtable
                ret_from_stub(uc, self._alloc())
                return
            b = bytes(uc.mem_read(addr, 2))
            if b[0] == 0x64:                          # fs: SEH chain; no TEB mapped
                x = next(_MD.disasm(bytes(uc.mem_read(addr, size)), addr))
                dst = x.op_str.split(",")[0].strip()
                if x.mnemonic == "mov" and "fs:" not in dst and dst in _REGS:
                    uc.reg_write(_REGS[dst], 0)
                uc.reg_write(UC_X86_REG_EIP, addr + size)
                return
            if b not in (b"\xff\x15", b"\xff\x25"):
                return
            slot = struct.unpack("<I", bytes(uc.mem_read(addr + 2, 4)))[0]
            name = self.imports.get(slot)
            if name is None:
                return
            esp = uc.reg_read(UC_X86_REG_ESP)
            is_call = b == b"\xff\x15"
            argp = esp if is_call else esp + 4        # jmp thunk: ret addr already on stack
            ret = self._alloc()
            if name in CTOR_ARGS:
                kind, names = CTOR_ARGS[name]
                vals = self._args(argp, len(names))
                row = {"kind": kind, "obj": uc.reg_read(UC_X86_REG_ECX)}
                for k, v in zip(names, vals):
                    row[k] = v & 0xFF if k in BYTE_ARGS else v
                if "attrib" in row:                   # by-ref struct: snapshot it now
                    try:
                        row["attrib"] = list(self._args(row["attrib"], 8))
                    except UcError:
                        row["attrib"] = None
                fields.append(row)
                ret = row["obj"]
            elif name == ADD_FIELD:
                fid, alias, obj, ordinal = self._args(argp, 4)
                adds.append({"id": fid, "alias": alias, "obj": obj, "ordinal": ordinal,
                             "dl": uc.reg_read(UC_X86_REG_ECX)})
                ret = 0
            if is_call:
                uc.reg_write(UC_X86_REG_EAX, ret)
                uc.reg_write(UC_X86_REG_EIP, addr + size)
            else:
                ret_from_stub(uc, ret)

        esp = d.stk - 0x1000
        for v in (0, 0, typ, d.ret):
            esp -= 4
            mu.mem_write(esp, struct.pack("<I", v))
        mu.reg_write(UC_X86_REG_ESP, esp)
        mu.reg_write(UC_X86_REG_ECX, d.this)
        demand = []                                   # pages mapped on a fault

        def on_unmapped(uc, access, addr, size, value, _):
            # A stubbed allocator/getter left a pointer dangling (CArray data,
            # zeroed object members). Give it zeroed memory and carry on; the
            # recorded field ctor args never come from these pages.
            if len(demand) >= 512:
                return False
            page = addr & ~0xFFF
            uc.mem_map(page, 0x1000)
            demand.append(page)
            state["faults"] = state.get("faults", 0) + 1
            return True

        def on_intr(uc, intno, _):
            # #DE from a CMap whose ctor never ran (hash size 0): skip the div.
            eip = uc.reg_read(UC_X86_REG_EIP)
            if intno != 0:
                uc.emu_stop()
                return
            x = next(_MD.disasm(bytes(uc.mem_read(eip, 16)), eip))
            uc.reg_write(X.UC_X86_REG_EDX, 0)
            uc.reg_write(UC_X86_REG_EIP, eip + x.size)
            state["faults"] = state.get("faults", 0) + 1

        hooks = [mu.hook_add(UC_HOOK_CODE, hook),
                 mu.hook_add(UC_HOOK_MEM_READ_UNMAPPED | UC_HOOK_MEM_WRITE_UNMAPPED, on_unmapped),
                 mu.hook_add(UC_HOOK_INTR, on_intr)]
        err = None
        try:
            mu.emu_start(bm.DISPATCH, d.ret, count=STEP_LIMIT)
        except UcError as e:
            err = f"{e} @ {mu.reg_read(UC_X86_REG_EIP):#x}"
        for h in hooks:
            mu.hook_del(h)
        for page in demand:
            mu.mem_unmap(page, 0x1000)
        self.last_faults = state.get("faults", 0)

        by_obj = {f["obj"]: f for f in fields}
        layouts = {}                                  # DataLayout ptr -> 0 (first) ,1 ,2 ...
        out = []
        for a in adds:
            f = by_obj.get(a["obj"], {})
            row = {"id": a["id"], "layout": layouts.setdefault(a["dl"], len(layouts)),
                   "ordinal": a["ordinal"], **{k: v for k, v in f.items()
                                                                if k not in ("obj", "layout", "id")}}
            if f and f.get("id") != a["id"]:
                row["ctor_id"] = f.get("id")
            out.append(row)
        for r in out:                                  # pointers -> layout indexes
            if "entry_layout" in r:
                r["entry_layout"] = layouts.get(r["entry_layout"])
        nested = {r["entry_layout"] for r in out if r.get("entry_layout") is not None}
        for r in out:
            r["top"] = r["layout"] not in nested
        return out, err


def main(argv):
    if len(argv) < 2 or argv[1].startswith("-"):
        sys.path.insert(0, REPO)
        from tools.re_paths import get_binary
        argv = [argv[0], str(get_binary("patport"))] + argv[1:]
    pe = pefile.PE(argv[1])
    out = os.path.join(REPO, "schema", "block_fields.json")
    only = None
    if "-o" in argv:
        out = argv[argv.index("-o") + 1]
    if "--only" in argv:
        only = int(argv[argv.index("--only") + 1], 0)
    bmap = os.path.join(REPO, "schema", "block_type_map.json")
    if "--map" in argv:
        bmap = argv[argv.index("--map") + 1]
    with open(bmap, encoding="utf-8") as f:
        blocks = json.load(f)["blocks"]
    bm.DISPATCH = bm.find_dispatch(pe)
    print(f"[+] dispatcher {bm.DISPATCH:#x}", flush=True)
    res, problems = {}, []
    for e in blocks:
        if only is not None and e["item_id"] != only:
            continue
        key = f"0x{e['item_id']:04x}"
        if key in res and res[key]["type"] == e["type"]:
            continue                                  # same block registered twice (mobile)
        # A fresh unicorn instance per block: reusing one leaks state between
        # blocks even with memory and registers reset (0x003d gave 4 fields after
        # 0x003c, 6 on its own), so results depended on extraction order.
        emu = FieldEmu(pe)
        rows, err = emu.run(e["type"])
        if key in res:                                # two block types, one item id
            key = f"{key}/type{e['type']}"
        res[key] = {"type": e["type"], "partition": e["partition"], "fields": rows}
        if emu.last_faults:
            res[key]["recovered_faults"] = emu.last_faults
        if not rows and not err:
            res[key]["note"] = "builder defines no fields for this item (opaque/raw block)"
        if err:
            res[key]["error"] = err
            problems.append(f"{key}: {err} ({len(rows)} fields before stop)")
        print(f"{key} type={e['type']:4d} fields={len(rows):4d} {err or ''}", flush=True)
    doc = {
        "_comment": ("Per-object field layouts recovered by emulating the programmer's block "
                     "builders (tools/patport_field_emu.py). byte_off/msb are the "
                     "CcgIshFieldLayout ctor args (stored at +0x18/+0x20), id is the "
                     "AddField lookup key, ordinal its AddField order. nbits = width in bits; "
                     "fields with the same `layout` index share one DataLayout (0 = "
                     "the first one the builder filled; list/union entries get their own)."),
        "_source": os.path.basename(argv[1]),
        "blocks": res,
        "problems": problems,
    }
    with open(out, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1)
    print(f"[+] {len(res)} blocks, {sum(len(v['fields']) for v in res.values())} fields, "
          f"{len(problems)} problems -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
