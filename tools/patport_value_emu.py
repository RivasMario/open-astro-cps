"""Recover each field's allowed VALUES (option lists, numeric ranges) from the programmer.

Three id spaces meet here (all verified 2026-12-15 against PatPort R20):

  * layout field id  -- AddField key, the one in schema/block_fields.json;
  * UI slot id       -- the radio-database (RDK) slot the editor binds to;
  * option list      -- CDbListInfo::Make(Am_Value_List labels/values, int, name)
                        or numeric range CDbRange::Make(min, max, step, ...).

`CudcIshDbCgXchg::Add(field_id, slot_id, layout, block, ...)` (udcIsh10c) links
the first two; it is read statically (both are immediates at every call site).
The type definitions are built by large init functions as nested expressions on
the Amulet object toolkit (pip50c), so they are EMULATED here with a tiny fake
of that toolkit: lists, values, objects, Create / Set / Add_Part are recorded,
everything else is stubbed. The recorded object graph then gives slot -> type.

    python -P tools/patport_value_emu.py [PatPort.exe] --dlls <dir with pip50c/Rdb50c/udcIsh10c...> \
        [-o schema/field_values.json]
Requires: pefile, capstone, unicorn, numpy.
"""
from __future__ import annotations

import json
import os
import re
import struct
import sys
from collections import defaultdict

import capstone
import numpy as np
import pefile
from unicorn import (UC_PROT_READ, UC_PROT_WRITE, Uc, UcError, UC_ARCH_X86, UC_MODE_32, UC_HOOK_CODE, UC_HOOK_INTR,
                     UC_HOOK_MEM_READ_UNMAPPED, UC_HOOK_MEM_WRITE_UNMAPPED)
from unicorn import x86_const as X

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_MD = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_32)
_REGS = {r: getattr(X, f"UC_X86_REG_{r.upper()}") for r in ("eax", "ebx", "ecx", "edx", "esi", "edi", "ebp")}

STK, THIS, RET = 0x60000000, 0x61000000, 0x62000000
HEAP, HEAP_SZ = 0x70000000, 0x08000000
STUB, VTBL = 0x6F000000, 0x6F001000
VMARK = 0x0000A11A       # Am_Value.type marker for values created by the fake toolkit
TOK = 0x50000000          # fake toolkit handles live here: TOK + n, never dereferenced by us
STEP_LIMIT = 30_000_000
XCHG_ADD = "?Add@CudcIshDbCgXchg@@QAEXIGPBVCcgIshCpLayout@@G"


def pop_sizes(dll_dir):
    """Export name -> bytes the callee pops (`ret N`), read from the shipped DLLs.
    thiscall/stdcall imports clean their own arguments; chained calls such as
    obj.Add_Part(..).Add_Part(..) only line up if the stubs do the same."""
    out = {}
    if not dll_dir or not os.path.isdir(dll_dir):
        return out
    for fn in os.listdir(dll_dir):
        if not fn.lower().endswith(".dll"):
            continue
        try:
            pe = pefile.PE(os.path.join(dll_dir, fn), fast_load=True)
            pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_EXPORT"]])
        except Exception:
            continue
        if not hasattr(pe, "DIRECTORY_ENTRY_EXPORT"):
            continue
        img = pe.get_memory_mapped_image()
        for e in pe.DIRECTORY_ENTRY_EXPORT.symbols:
            if not e.name:
                continue
            code = img[e.address:e.address + 0x4000]
            for x in _MD.disasm(code, e.address):
                if x.mnemonic == "ret":
                    out[e.name.decode()] = int(x.op_str, 0) if x.op_str else 0
                    break
                if x.mnemonic == "jmp" and x.op_str.startswith("dword ptr ["):
                    break                              # forwarder thunk: unknown, leave 0
    return out


class Toolkit:
    """Handle-based fake of the Amulet pieces the init code uses."""

    def __init__(self):
        self.n = 0
        self.kind = {}                  # handle -> "list" | "obj" | "val" | "listinfo" | "range"
        self.lists = defaultdict(list)  # list handle -> [values]
        self.cursor = {}                # list handle -> iteration index
        self.partof = {}                # handle -> (object handle, slot) it was fetched from
        self.refs = {}                  # reference slot -> {"from_slot", "target_slot"}
        self.vals = {}                  # value handle -> python value
        self.objs = {}                  # obj handle -> {"proto": name, "name": str, "slots": {}, "parts": {}}
        self.made = {}                  # listinfo/range handle -> record

    def new(self, kind):
        self.n += 1
        h = TOK + self.n * 16
        self.kind[h] = kind
        if kind == "obj":
            self.objs[h] = {"proto": None, "name": None, "slots": {}, "parts": {}}
        return h


class ValueEmu:
    def __init__(self, pe, pops=None):
        self.pe = pe
        self.pops = pops or {}
        self.base = pe.OPTIONAL_HEADER.ImageBase
        self.imports = {}
        for d in pe.DIRECTORY_ENTRY_IMPORT:
            for i in d.imports:
                self.imports[i.address] = i.name.decode(errors="replace") if i.name else f"ord{i.ordinal}"
        self.globals = {i.address: n for i, n in ((i, i.name.decode()) for d in pe.DIRECTORY_ENTRY_IMPORT
                                                    for i in d.imports if i.name) if n.endswith("@@3VAm_Object@@A")}
        size = (pe.OPTIONAL_HEADER.SizeOfImage + 0xFFF) & ~0xFFF
        self.image = pe.get_memory_mapped_image()
        self.size = size
        self.tk = Toolkit()
        self.proto = {}   # global prototype object handle -> its exported name (rdkBoolObj, rdkRange, ...)

    # -- memory helpers --------------------------------------------------
    def _fresh(self):
        mu = Uc(UC_ARCH_X86, UC_MODE_32)
        mu.mem_map(self.base, self.size)
        mu.mem_write(self.base, self.image)
        mu.mem_map(STK - 0x100000, 0x100000)
        mu.mem_map(THIS, 0x10000)
        # Null page, readable and writable but not executable: run-time globals
        # (radio/app context) are null here, and `[null + 0x4a4]` should read 0
        # and carry on rather than end the whole function.
        mu.mem_map(0, 0x10000, UC_PROT_READ | UC_PROT_WRITE)
        mu.mem_map(RET, 0x1000)
        mu.mem_map(HEAP, HEAP_SZ)
        mu.mem_map(STUB, 0x2000)
        mu.mem_write(VTBL, struct.pack("<I", STUB) * 0x400)
        mu.mem_write(THIS, struct.pack("<I", VTBL))
        # IAT slots of exported prototype objects (data imports) -> a toolkit object each
        for slot, name in self.globals.items():
            h = next((k for k, v in self.proto.items() if v == name), None)
            if h is None:
                h = self.tk.new("obj")
                self.tk.objs[h]["name"] = name
                self.proto[h] = name
            p = self._alloc_raw(mu, 16)
            mu.mem_write(p, struct.pack("<I", h))      # the Am_Object's one data word
            mu.mem_write(slot, struct.pack("<I", p))   # IAT holds the address of the global
        return mu

    def _alloc_raw(self, mu, n=0x100):
        # small chunks: the big init functions make ~10^5 stubbed calls, and 4 KB
        # pages per call exhausted the heap mid-function
        p = self.brk
        self.brk += (n + 0xFF) & ~0xFF
        if self.brk >= HEAP + HEAP_SZ:
            self.brk = HEAP + 0x100000                 # wrap; old chunks are dead by now
        mu.mem_write(p, struct.pack("<I", VTBL))
        return p

    def _ensure(self, mu, a, n):
        for page in range(a & ~0xFFF, (a + n + 0xFFF) & ~0xFFF, 0x1000):
            try:
                mu.mem_read(page, 1)
            except UcError:
                mu.mem_map(page, 0x1000)

    def d(self, mu, a):
        try:
            return struct.unpack("<I", bytes(mu.mem_read(a, 4)))[0]
        except UcError:
            if a < 0x10000:
                return 0
            self._ensure(mu, a, 4)
            return 0

    def w(self, mu, a, b):
        if a < 0x10000:
            return
        try:
            mu.mem_write(a, b)
        except UcError:
            self._ensure(mu, a, len(b))
            mu.mem_write(a, b)

    def cstr(self, mu, a):
        try:
            b = bytes(mu.mem_read(a, 200))
        except UcError:
            return None
        return b.split(b"\0")[0].decode("latin1")

    # -- run one init function ------------------------------------------
    def run(self, entry):
        self.brk = HEAP
        self.n_parts = 0
        mu = self._fresh()
        tk = self.tk
        log = []

        def ret(uc, val, is_call, addr, size):
            if is_call:
                uc.reg_write(X.UC_X86_REG_EAX, val)
                uc.reg_write(X.UC_X86_REG_EIP, addr + size)
            else:
                esp = uc.reg_read(X.UC_X86_REG_ESP)
                ra = self.d(uc, esp)
                uc.reg_write(X.UC_X86_REG_ESP, esp + 4)
                uc.reg_write(X.UC_X86_REG_EAX, val)
                uc.reg_write(X.UC_X86_REG_EIP, ra)

        def handle(uc, name, argp, ecx):
            a = lambda k: self.d(uc, argp + 4 * k)
            h_of = lambda p: self.d(uc, p)            # Am_Object: one data word = our handle
            lh_of = lambda p: self.d(uc, p + 4)       # Am_Value_List: [vptr][data]
            def vh_of(p):                             # Am_Value: [type][value]
                t, v = self.d(uc, p), self.d(uc, p + 4)
                return v if t == VMARK else None
            # Am_Value_List
            if name == "??0Am_Value_List@@QAE@XZ":
                self.w(uc, ecx, struct.pack("<II", VTBL, tk.new("list")))
                return ecx
            if name in ("??0Am_Value_List@@QAE@ABV0@@Z", "??4Am_Value_List@@QAEAAV0@ABV0@@Z"):
                src = lh_of(a(0))
                if not src:                            # list built inline: give it a handle now
                    src = tk.new("list")
                    self.w(uc, a(0) + 4, struct.pack("<I", src))
                self.w(uc, ecx, struct.pack("<II", VTBL, src))
                return ecx
            if name in ("??0Am_Object@@QAE@ABV0@@Z", "??4Am_Object@@QAEAAV0@ABV0@@Z"):
                self.w(uc, ecx, struct.pack("<I", h_of(a(0))))
                return ecx
            # list iteration: Start / Next / Last / Get. Without these a stub
            # returns a heap pointer from Last(), and `while (!l.Last())` never ends.
            if name == "?Start@Am_Value_List@@QAEXXZ":
                tk.cursor[lh_of(ecx)] = 0
                return 0
            if name == "?Next@Am_Value_List@@QAEXXZ":
                L = lh_of(ecx)
                tk.cursor[L] = tk.cursor.get(L, 0) + 1
                return 0
            if name == "?Last@Am_Value_List@@QBE_NXZ":
                L = lh_of(ecx)
                return int(tk.cursor.get(L, 0) >= len(tk.lists.get(L, [])))
            if name == "?Empty@Am_Value_List@@QBE_NXZ":
                return int(not tk.lists.get(lh_of(ecx)))
            if name == "?Length@Am_Value_List@@QBEGXZ":
                return len(tk.lists.get(lh_of(ecx), []))
            if name == "?Get@Am_Value_List@@QBEAAVAm_Value@@XZ":
                L = lh_of(ecx)
                items = tk.lists.get(L, [])
                i = tk.cursor.get(L, 0)
                v = items[i] if i < len(items) else None
                p = self._alloc_raw(uc, 16)
                if isinstance(v, (list, tuple)) and v and v[0] == "wrap":   # an object
                    self.w(uc, p, struct.pack("<II", 0x1001, v[1]))
                else:
                    h = tk.new("value")
                    tk.vals[h] = v
                    self.w(uc, p, struct.pack("<II", VMARK, h))
                return p
            if name.startswith("?Add@Am_Value_List@@"):
                L = lh_of(ecx)
                if not L:
                    L = tk.new("list")
                    self.w(uc, ecx + 4, struct.pack("<I", L))
                sig = name.split("@@QAEAAV1@")[1]
                if sig.startswith("PBD"):
                    v = self.cstr(uc, a(0))
                elif sig.startswith(("HE", "JE", "DE")):
                    v = struct.unpack("<i", struct.pack("<I", a(0)))[0]
                elif sig.startswith("_NE"):
                    v = bool(a(0) & 0xFF)
                elif sig.startswith("NE"):
                    v = struct.unpack("<d", bytes(uc.mem_read(argp, 8)))[0]
                elif sig.startswith("ABVAm_Value"):
                    vh = vh_of(a(0))
                    v = tk.vals.get(vh, ("value?", self.d(uc, a(0)), self.d(uc, a(0) + 4)))
                elif sig.startswith("ABVAm_String"):
                    v = tk.vals.get(h_of(a(0)), ("string?", h_of(a(0))))
                else:
                    v = ("wrap", a(0))
                tk.lists[L].append(v)
                return ecx
            # Am_Value
            if name == "??4Am_Value@@QAEAAV0@ABV0@@Z":
                self.w(uc, ecx, struct.pack("<II", self.d(uc, a(0)), self.d(uc, a(0) + 4)))
                return ecx
            if name.startswith("??0Am_Value@@QAE@"):
                sig = name[len("??0Am_Value@@QAE@"):]
                h = tk.new("val")
                if sig.startswith("N@"):
                    tk.vals[h] = struct.unpack("<d", bytes(uc.mem_read(argp, 8)))[0]
                elif sig.startswith(("H@", "J@")):
                    tk.vals[h] = struct.unpack("<i", struct.pack("<I", a(0)))[0]
                elif sig.startswith("PBD"):
                    tk.vals[h] = self.cstr(uc, a(0))
                elif sig.startswith("ABV0"):
                    self.w(uc, ecx, struct.pack("<II", self.d(uc, a(0)), self.d(uc, a(0) + 4)))
                    return ecx
                else:
                    tk.vals[h] = ("value", sig[:12], a(0))
                self.w(uc, ecx, struct.pack("<II", VMARK, h))
                return ecx
            # CDbListInfo::Make(ret*, Am_Value_List, int, const char*)   (static, cdecl)
            if name.startswith("?Make@CDbListInfo@@SA"):
                r, L, k, nm = a(0), a(2), a(3), a(4)      # list by value = [vptr][data]
                h = tk.new("listinfo")
                tk.made[h] = {"kind": "list", "items": list(tk.lists.get(L, [])),
                              "arg": k, "tag": self.cstr(uc, nm) if nm else None}
                self.w(uc, r, struct.pack("<I", h))
                log.append(("listinfo", h))
                return r
            # CDbRange::Make(ret*, Am_Value min, max, step, def?, int, int, const char*, int)
            if name.startswith("?Make@CDbRange@@SA"):
                r = a(0)
                vals = []
                for k in range(4):                    # Am_Value is 8 bytes by value
                    p = argp + 4 + 8 * k
                    vh = vh_of(p)
                    vals.append(tk.vals.get(vh) if vh else ("raw", self.d(uc, p), self.d(uc, p + 4)))
                rest = [a(9 + k) for k in range(4)]
                h = tk.new("range")
                tag = self.cstr(uc, rest[2]) if rest[2] > 0x400000 else None
                tk.made[h] = {"kind": "range", "values": vals, "ints": rest[:2], "tag": tag,
                              "variant": name[:60]}
                self.w(uc, r, struct.pack("<I", h))
                log.append(("range", h))
                return r
            # Am_Object
            # Get_Part / Get_Object / Get_Sibling(ret*, slot): return the known part, or a
            # tagged handle "part `slot` of object X" so a record set built from it
            # still carries the slot it came from (reference targets).
            if name in ("?Get_Part@Am_Object@@QBE?AV1@G@Z", "?Get_Object@Am_Object@@QBE?AV1@G@Z",
                        "?Get_Sibling@Am_Object@@QBE?AV1@G@Z"):
                r, slot = a(0), a(1) & 0xFFFF
                o = h_of(ecx)
                h = tk.objs.get(o, {}).get("parts", {}).get(slot) if o in tk.objs else None
                if not h:
                    h = tk.new("obj")
                    tk.objs[h]["proto"] = None
                    tk.objs[h]["name"] = None
                    tk.partof[h] = (o, slot)
                self.w(uc, r, struct.pack("<I", h))
                return r
            if name == "?Get@Am_Object@@QBEABVAm_Value@@G@Z":
                slot = a(0) & 0xFFFF
                o = h_of(ecx)
                p = self._alloc_raw(uc, 16)
                if slot >= 0x400:
                    h = tk.objs.get(o, {}).get("parts", {}).get(slot) if o in tk.objs else None
                    if not h:
                        h = tk.new("obj")
                        tk.partof[h] = (o, slot)
                    self.w(uc, p, struct.pack("<II", 0x1001, h))
                else:
                    self.w(uc, p, struct.pack("<II", 0, 0))
                return p
            if name == "?GetNumberOfRecords@CDbRecSet@@QBEIXZ":
                return 1
            if name == "?GetRecord@CDbRecSet@@QBE?AVAm_Object@@H@Z":
                r = a(0)
                o = h_of(ecx)
                h = tk.new("obj")
                if o in tk.partof:
                    tk.partof[h] = tk.partof[o]
                self.w(uc, r, struct.pack("<I", h))
                return r
            if name.startswith("?Make@CDbRecRefIndex@@SA"):
                r, to_rs, _, nm = a(0), a(1), a(2), a(3)
                h = tk.new("recref")
                tk.made[h] = {"kind": "recref", "target_slot": tk.partof.get(to_rs, (None, None))[1],
                              "tag": self.cstr(uc, nm) if nm and nm > 0x400000 else None}
                self.w(uc, r, struct.pack("<I", h))
                log.append(("recref", h))
                return r
            if name.startswith("?dbRdkSetUpReferenceFromRecordToAnotherRecord@@"):
                frm, to, slot = h_of(a(0)), h_of(a(1)), a(2) & 0xFFFF
                ts = tk.partof.get(to, (None, None))[1]
                if ts is not None or slot not in tk.refs:
                    tk.refs[slot] = {"from_slot": tk.partof.get(frm, (None, None))[1], "target_slot": ts}
                return 0
            if name.startswith(("?dbRdkSetUpListRecRefSyncInNonRec@@", "?dbRdkSetUpListRecRefSyncInRecords@@")):
                frm, to, slot = h_of(a(0)), h_of(a(1)), a(2) & 0xFFFF
                ts = tk.partof.get(to, (None, None))[1]
                if ts is not None or slot not in tk.refs:
                    tk.refs[slot] = {"from_slot": tk.partof.get(frm, (None, None))[1], "target_slot": ts}
                return 0
            if name.startswith("?dbRdkSetUpListRecRefSyncInChildRecords@@"):
                frm, child_slot, to, slot = h_of(a(0)), a(1) & 0xFFFF, h_of(a(2)), a(3) & 0xFFFF
                ts = tk.partof.get(to, (None, None))[1]
                if ts is not None or slot not in tk.refs:
                    tk.refs[slot] = {"from_slot": child_slot, "target_slot": ts}
                return 0
            if name == "?Create@Am_Object@@QAE?AV1@PBD@Z":
                r, nm = a(0), a(1)
                h = tk.new("obj")
                tk.objs[h]["proto"] = h_of(ecx)
                tk.objs[h]["name"] = self.cstr(uc, nm) if nm else None
                self.w(uc, r, struct.pack("<I", h))
                return r
            if name.startswith("?Set@Am_Object@@QAEAAV1@G"):
                o = h_of(ecx)
                slot = a(0) & 0xFFFF
                sig = name[len("?Set@Am_Object@@QAEAAV1@G"):]
                if sig.startswith("ABVAm_Value"):
                    vh = vh_of(a(1))
                    v = tk.vals.get(vh, vh) if vh else ("raw", self.d(uc, a(1)), self.d(uc, a(1) + 4))
                elif sig.startswith("PBD"):
                    v = self.cstr(uc, a(1))
                elif sig.startswith("_N"):
                    v = bool(a(1) & 0xFF)
                else:
                    v = a(1)
                if o in tk.objs:
                    tk.objs[o]["slots"][slot] = v
                return ecx
            if name == "?Add_Part@Am_Object@@QAEAAV1@GV1@_N@Z":
                self.n_parts += 1
                o, slot, part = h_of(ecx), a(0) & 0xFFFF, a(1)   # part: Am_Object by value = its handle
                if o in tk.objs:
                    tk.objs[o]["parts"][slot] = part
                return ecx
            if name in ("??0Am_Object@@QAE@ABVAm_Value@@@Z", "??0CDbRange@@QAE@PAVAm_Wrapper@@@Z",
                        "??0CDbListInfo@@QAE@PAVAm_Wrapper@@@Z", "??0CDbRange@@QAE@ABVAm_Value@@@Z",
                        "??0CDbRecSet@@QAE@PAVAm_Wrapper@@@Z", "??4CDbRecSet@@QAEAAV0@PAVAm_Wrapper@@@Z",
                        "??0CDbRecSet@@QAE@ABVAm_Value@@@Z", "??4CDbRecSet@@QAEAAV0@ABVAm_Value@@@Z",
                        "??0CDbRecRefIndex@@QAE@PAVAm_Wrapper@@@Z", "??4CDbRecRefIndex@@QAEAAV0@PAVAm_Wrapper@@@Z",
                        "??0CDbRecRefIndex@@QAE@ABVAm_Value@@@Z", "??4CDbRecRefIndex@@QAEAAV0@ABVAm_Value@@@Z",
                        "??0CDbListInfo@@QAE@ABVAm_Value@@@Z"):
                src = a(0)
                h = self.d(uc, src + 4) if name.endswith("ABVAm_Value@@@Z") else src   # Am_Value: [type][value]
                self.w(uc, ecx, struct.pack("<I", h))
                return ecx
            if name in ("??0CDbRecSet@@QAE@ABV0@@Z", "??4CDbRecSet@@QAEAAV0@ABV0@@Z",
                        "??0CDbRecRefIndex@@QAE@ABV0@@Z", "??4CDbRecRefIndex@@QAEAAV0@ABV0@@Z"):
                self.w(uc, ecx, struct.pack("<I", h_of(a(0))))
                return ecx
            if name == "??BAm_Value_List@@QBEPAVAm_Wrapper@@XZ":
                return lh_of(ecx)
            if name in ("??BAm_Object@@QBEPAVAm_Wrapper@@XZ", "??BCDbRange@@QBEPAVAm_Wrapper@@XZ",
                        "??BCDbListInfo@@QBEPAVAm_Wrapper@@XZ", "??BCDbRecSet@@QBEPAVAm_Wrapper@@XZ",
                        "??BCDbRecRefIndex@@QBEPAVAm_Wrapper@@XZ"):
                return h_of(ecx)
            if name.startswith(("?Set_Inherit_Rule@Am_Object", "?Set_Part@Am_Object")):
                return ecx
            if name.startswith("??1"):
                return 0
            return None

        def hook(uc, addr, size, _):
            if addr == STUB:
                esp = uc.reg_read(X.UC_X86_REG_ESP)
                ra = self.d(uc, esp)
                uc.reg_write(X.UC_X86_REG_ESP, esp + 4)
                uc.reg_write(X.UC_X86_REG_EAX, self._alloc_raw(uc))
                uc.reg_write(X.UC_X86_REG_EIP, ra)
                return
            b = bytes(uc.mem_read(addr, 2))
            if b[0] == 0x64:
                x = next(_MD.disasm(bytes(uc.mem_read(addr, size)), addr))
                dst = x.op_str.split(",")[0].strip()
                if x.mnemonic == "mov" and "fs:" not in dst and dst in _REGS:
                    uc.reg_write(_REGS[dst], 0)
                uc.reg_write(X.UC_X86_REG_EIP, addr + size)
                return
            if b not in (b"\xff\x15", b"\xff\x25"):
                return
            slot = self.d(uc, addr + 2)
            name = self.imports.get(slot)
            if name is None:
                return
            is_call = b == b"\xff\x15"
            esp = uc.reg_read(X.UC_X86_REG_ESP)
            argp = esp if is_call else esp + 4
            r = handle(uc, name, argp, uc.reg_read(X.UC_X86_REG_ECX))
            ret(uc, self._alloc_raw(uc) if r is None else r, is_call, addr, size)
            n = self.pops.get(name, 0)
            if n:
                uc.reg_write(X.UC_X86_REG_ESP, uc.reg_read(X.UC_X86_REG_ESP) + n)

        demand = []

        def on_unmapped(uc, access, addr, size, value, _):
            if len(demand) >= 2048 or addr < 0x10000:
                return False
            page = addr & ~0xFFF
            uc.mem_map(page, 0x1000)
            demand.append(page)
            return True

        def on_intr(uc, intno, _):
            eip = uc.reg_read(X.UC_X86_REG_EIP)
            if intno != 0:
                uc.emu_stop()
                return
            x = next(_MD.disasm(bytes(uc.mem_read(eip, 16)), eip))
            uc.reg_write(X.UC_X86_REG_EDX, 0)
            uc.reg_write(X.UC_X86_REG_EIP, eip + x.size)

        mu.hook_add(UC_HOOK_CODE, hook)
        mu.hook_add(UC_HOOK_MEM_READ_UNMAPPED | UC_HOOK_MEM_WRITE_UNMAPPED, on_unmapped)
        mu.hook_add(UC_HOOK_INTR, on_intr)
        esp = STK - 0x1000
        for v in (0, 0, 0, 0, RET):
            esp -= 4
            mu.mem_write(esp, struct.pack("<I", v))
        mu.reg_write(X.UC_X86_REG_ESP, esp)
        mu.reg_write(X.UC_X86_REG_ECX, THIS)
        err = None
        try:
            mu.emu_start(entry, RET, count=STEP_LIMIT)
        except UcError as e:
            err = f"{e} @ {mu.reg_read(X.UC_X86_REG_EIP):#x}"
        return log, err


# -- static parts ------------------------------------------------------------

def _text(pe):
    base = pe.OPTIONAL_HEADER.ImageBase
    t = next(s for s in pe.sections if s.Name.startswith(b".text"))
    return t.get_data(), base + t.VirtualAddress


def _call_targets(pe):
    data, tva = _text(pe)
    arr = np.frombuffer(data, dtype=np.uint8)
    pos = np.nonzero(arr == 0xE8)[0]
    pos = pos[pos + 5 <= len(data)]
    raw = np.frombuffer(data, dtype=np.uint8)
    rel = (raw[pos + 1].astype(np.int64) | raw[pos + 2].astype(np.int64) << 8 |
           raw[pos + 3].astype(np.int64) << 16 | raw[pos + 4].astype(np.int64) << 24)
    rel = np.where(rel >= 1 << 31, rel - (1 << 32), rel)
    tg = (tva + pos + 5 + rel) & 0xFFFFFFFF
    return tva + pos, tg


def _thunks(pe):
    data, tva = _text(pe)
    imp = {i.address: i.name.decode() for d in pe.DIRECTORY_ENTRY_IMPORT for i in d.imports if i.name}
    out, i = {}, 0
    while (i := data.find(b"\xff\x25", i)) >= 0:
        s = int.from_bytes(data[i + 2:i + 6], "little")
        if s in imp:
            out[tva + i] = imp[s]
        i += 2
    return out, imp


def sites_of(pe, prefix):
    """All call sites (direct IAT or via thunk) of imports whose name starts with prefix."""
    data, tva = _text(pe)
    thunks, imp = _thunks(pe)
    out = []
    for a, n in imp.items():
        if n.startswith(prefix):
            nd, i = b"\xff\x15" + struct.pack("<I", a), 0
            while (i := data.find(nd, i)) >= 0:
                out.append(tva + i)
                i += 6
    want = {a for a, n in thunks.items() if n.startswith(prefix)}
    src, tg = _call_targets(pe)
    out += [int(s) for s, t in zip(src, tg) if int(t) in want]
    return sorted(out)


def function_starts(pe):
    """Direct-call targets that open with `push ebp; mov ebp, esp`. The prologue
    check drops stray E8 bytes inside other instructions, which otherwise look
    like call targets and split real functions in the middle."""
    _, tg = _call_targets(pe)
    data, tva = _text(pe)
    out = set()
    for t in {int(t) for t in tg if tva <= t < tva + len(data) - 3}:
        if data[t - tva:t - tva + 3] == b"\x55\x8b\xec":
            out.add(t)
    return sorted(out)


def xchg_links(pe):
    """field id -> [slot ids] from CudcIshDbCgXchg::Add, UdcIshXchgInfoList::Add,
    CList<UINT>/CList<USHORT> overloads, and UdcIshXchgListTransform."""
    import bisect
    from collections import Counter

    base = pe.OPTIONAL_HEADER.ImageBase
    links = defaultdict(set)
    imm_re = re.compile(r"^(0x[0-9a-f]+|\d+)$")
    ebp_re = re.compile(r"\[ebp\s*([+-])\s*(0x[0-9a-f]+|\d+)\]")

    def p_imm(s):
        m = imm_re.match(s.strip())
        return int(m.group(1), 0) if m else None

    def p_ebp(s):
        m = ebp_re.search(s)
        if not m:
            return None
        v = int(m.group(2), 0)
        return v if m.group(1) == "+" else -v

    # 1. Scalar (field_id, slot_id) overloads on both CudcIshDbCgXchg and UdcIshXchgInfoList
    for pre in (XCHG_ADD, "?Add@UdcIshXchgInfoList@@QAEXIGPBVCcgIshCpLayout@@G"):
        for va in sites_of(pe, pre):
            ins = []
            for st in range(va - 80, va - 4):
                x = list(_MD.disasm(pe.get_data(st - base, va + 6 - st), st))
                if x and x[-1].address == va:
                    ins = x
                    break
            pushes = [x.op_str for x in ins[:-1] if x.mnemonic == "push"]
            imm = [p_imm(p) for p in pushes[-2:]]
            if len(imm) == 2 and None not in imm:
                links[imm[1]].add(imm[0])        # last push = first arg = field id

    # 2. CList<UINT>/CList<USHORT> overloads + UdcIshXchgListTransform
    data, tva = _text(pe)
    thunks, imp = _thunks(pe)
    by_name = defaultdict(list)
    prefixes = ("?Add@CudcIshDbCgXchg@@", "?Add@UdcIshXchgInfoList@@", "??0UdcIshXchgListTransform@@")
    for a, n in imp.items():
        if "CList" in n and any(n.startswith(p) for p in prefixes):
            nd, i = b"\xff\x15" + struct.pack("<I", a), 0
            while (i := data.find(nd, i)) >= 0:
                by_name[n].append(tva + i)
                i += 6
    thunk_to_name = {a: n for a, n in thunks.items() if "CList" in n and any(n.startswith(p) for p in prefixes)}
    src_a, tg_a = _call_targets(pe)
    for s, t in zip(src_a, tg_a):
        ti = int(t)
        if ti in thunk_to_name:
            by_name[thunk_to_name[ti]].append(int(s))

    starts = function_starts(pe)
    fn_clist = defaultdict(list)
    for n, vas in by_name.items():
        for va in sorted(set(vas)):
            k = bisect.bisect_right(starts, va) - 1
            fn_clist[starts[k] if k >= 0 else 0].append((va, n))

    fn_ins = {}
    method_sigs = Counter()
    for fn, items in fn_clist.items():
        end_va = max(va for va, _ in items) + 0x80
        ins = list(_MD.disasm(pe.get_data(fn - base, end_va - fn), fn))
        fn_ins[fn] = ins
        call_map = {va: n for va, n in items}
        lvars = set()
        for i, x in enumerate(ins):
            if x.address not in call_map:
                continue
            cname = call_map[x.address]
            pushes = []
            for j in range(i - 1, max(-1, i - 30), -1):
                if ins[j].mnemonic == "call":
                    break
                if ins[j].mnemonic == "push":
                    pushes.append((j, ins[j].op_str.strip()))

            def lea_off(p_idx, p_op):
                for kk in range(p_idx - 1, max(-1, p_idx - 10), -1):
                    if ins[kk].mnemonic == "lea" and ins[kk].op_str.startswith(p_op + ","):
                        return p_ebp(ins[kk].op_str)
                return None

            idxs = (1, 2) if "UdcIshXchgListTransform" in cname else (
                (0, 1) if "QAEXABV?$CList@II@@ABV?$CList@GG@@" in cname else (
                    (0,) if "QAEXABV?$CList@II@@G" in cname else (1,)
                )
            )
            for idx in idxs:
                if idx < len(pushes):
                    o = lea_off(*pushes[idx])
                    if o is not None:
                        lvars.add(o)
        for i in range(1, len(ins)):
            if ins[i].mnemonic == "call" and ins[i - 1].mnemonic == "lea" and ins[i - 1].op_str.startswith("ecx, [ebp"):
                if p_ebp(ins[i - 1].op_str) in lvars:
                    pm = ins[i - 2].mnemonic if i >= 2 else ""
                    po = ins[i - 2].op_str if i >= 2 else ""
                    method_sigs[(ins[i].op_str, pm, "0xa" if po == "0xa" else ("IMM" if p_imm(po) is not None else po))] += 1

    ctors = {t for (t, pm, po) in method_sigs if pm == "push" and po == "0xa"}
    addtails = {t for (t, pm, po) in method_sigs if pm == "push" and po != "0xa"} - ctors
    dtors = {t for (t, pm, _) in method_sigs if pm != "push"} - ctors - addtails

    for fn, items in sorted(fn_clist.items()):
        ins = fn_ins[fn]
        lists = defaultdict(list)
        local_vals, reg_vals = {}, {}
        call_map = {va: n for va, n in items}
        for i, x in enumerate(ins):
            m, op = x.mnemonic, x.op_str
            if m == "mov":
                parts = [p.strip() for p in op.split(",")]
                if len(parts) == 2:
                    dst, src = parts
                    doff, soff, simm = p_ebp(dst), p_ebp(src), p_imm(src)
                    if doff is not None and simm is not None:
                        local_vals[doff] = simm
                    elif dst in ("eax", "ebx", "ecx", "edx", "esi", "edi"):
                        if simm is not None:
                            reg_vals[dst] = ("imm", simm)
                        elif soff is not None:
                            reg_vals[dst] = ("local", soff, local_vals.get(soff))
                        else:
                            reg_vals.pop(dst, None)
            elif m == "call":
                if i >= 1 and ins[i - 1].mnemonic == "lea" and ins[i - 1].op_str.startswith("ecx, [ebp"):
                    off = p_ebp(ins[i - 1].op_str)
                    if off is not None:
                        if op in ctors or op in dtors:
                            lists[off] = []
                        elif op in addtails and i >= 2 and ins[i - 2].mnemonic == "push":
                            p_op = ins[i - 2].op_str.strip()
                            iv = p_imm(p_op)
                            if iv is not None:
                                lists[off].append(iv)
                            elif p_op in reg_vals:
                                rv = reg_vals[p_op]
                                if rv[0] == "imm":
                                    lists[off].append(rv[1])
                                elif rv[0] == "local" and rv[2] is not None:
                                    lists[off].append(rv[2])
                if x.address in call_map:
                    cname = call_map[x.address]
                    pushes = []
                    for j in range(i - 1, max(-1, i - 30), -1):
                        if ins[j].mnemonic == "call":
                            break
                        if ins[j].mnemonic == "push":
                            pushes.append((j, ins[j].op_str.strip()))

                    def res_arg(p_idx, p_op):
                        iv = p_imm(p_op)
                        if iv is not None:
                            return ("imm", iv)
                        for kk in range(p_idx - 1, max(-1, p_idx - 10), -1):
                            if ins[kk].mnemonic == "lea" and ins[kk].op_str.startswith(p_op + ","):
                                o = p_ebp(ins[kk].op_str)
                                if o is not None:
                                    return ("list", list(lists.get(o, [])))
                        return ("unk", None)

                    fids, slots = [], []
                    if "UdcIshXchgListTransform" in cname and len(pushes) >= 3:
                        a1, a2 = res_arg(*pushes[1]), res_arg(*pushes[2])
                        fids = a1[1] if a1[0] == "list" else []
                        slots = a2[1] if a2[0] == "list" else []
                    elif len(pushes) >= 2:
                        a0, a1 = res_arg(*pushes[0]), res_arg(*pushes[1])
                        if "QAEXABV?$CList@II@@ABV?$CList@GG@@" in cname:
                            fids = a0[1] if a0[0] == "list" else []
                            slots = a1[1] if a1[0] == "list" else []
                        elif "QAEXABV?$CList@II@@G" in cname:
                            fids = a0[1] if a0[0] == "list" else []
                            slots = [a1[1]] if a1[0] == "imm" else []
                        elif "QAEXIABV?$CList@GG@@" in cname:
                            fids = [a0[1]] if a0[0] == "imm" else []
                            slots = a1[1] if a1[0] == "list" else []
                    for f in fids:
                        for s in slots:
                            links[f].add(s & 0xFFFF)
    return links


REF_SETUP = "?dbRdkSetUpReferenceFromRecordToAnotherRecord@@"
REF_SYNC_SETUPS = (
    ("?dbRdkSetUpReferenceFromRecordToAnotherRecord@@", 3),
    ("?dbRdkSetUpListRecRefSyncInNonRec@@", 3),
    ("?dbRdkSetUpListRecRefSyncInRecords@@", 3),
    ("?dbRdkSetUpListRecRefSyncInChildRecords@@", 4),
)


def ref_slots(pe):
    """Slots set up by dbRdkSetUpReferenceFromRecordToAnotherRecord or
    dbRdkSetUpListRecRefSync{InNonRec,InRecords,InChildRecords}."""
    base = pe.OPTIONAL_HEADER.ImageBase
    out = set()
    for pre, arg_pos in REF_SYNC_SETUPS:
        for va in sites_of(pe, pre):
            ins = []
            for st in range(va - 90, va - 4):
                x = list(_MD.disasm(pe.get_data(st - base, va + 6 - st), st))
                if x and x[-1].address == va:
                    ins = x
                    break
            pushes = [x.op_str for x in ins if x.mnemonic == "push"]
            if len(pushes) >= arg_pos and re.fullmatch(r"0x[0-9a-f]+|\d+", pushes[-arg_pos]):
                out.add(int(pushes[-arg_pos], 0) & 0xFFFF)
    return sorted(out)


def main(argv):
    if len(argv) < 2 or argv[1].startswith("-"):
        sys.path.insert(0, REPO)
        from tools.re_paths import get_binary
        argv = [argv[0], str(get_binary("patport"))] + argv[1:]
    out = argv[argv.index("-o") + 1] if "-o" in argv else os.path.join(REPO, "schema", "field_values.json")
    pe = pefile.PE(argv[1])
    dlls = argv[argv.index("--dlls") + 1] if "--dlls" in argv else None
    pops = pop_sizes(dlls)
    print(f"[+] {len(pops)} callee-pop sizes from {dlls}", flush=True)
    starts = function_starts(pe)
    import bisect
    fns = set()
    ref_pres = tuple(p for p, _ in REF_SYNC_SETUPS) + ("?Make@CDbRecRefIndex@@SA",)
    pres = ref_pres if "--refs-only" in argv else ("?Make@CDbListInfo@@SA", "?Make@CDbRange@@SA", "?Add_Part@Am_Object@@") + ref_pres
    for pre in pres:
        for s in sites_of(pe, pre):
            k = bisect.bisect_right(starts, s) - 1
            if k >= 0:
                fns.add(starts[k])
    print(f"[+] {len(fns)} init functions to emulate", flush=True)
    emu = ValueEmu(pe, pops)
    errs = {}
    for k, f in enumerate(sorted(fns)):
        log, err = emu.run(f)
        if err:
            errs[hex(f)] = err
        print(f"  {f:#x}: {len(log)} lists/ranges {err or ''}", flush=True)
    tk = emu.tk
    json.dump({"made": {hex(h): v for h, v in tk.made.items()},
               "objs": {hex(h): {**o, "proto": emu.proto.get(o["proto"], hex(o["proto"]) if o["proto"] else None),
                                 "parts": {s: hex(p) for s, p in o["parts"].items()},
                                 "slots": {s: (hex(v) if isinstance(v, int) and v >= TOK else v)
                                           for s, v in o["slots"].items()}}
                        for h, o in tk.objs.items() if o["slots"] or o["parts"]},
               "refs": ref_slots(pe), "ref_targets": {str(k): v for k, v in tk.refs.items()}, "links": {f: sorted(s) for f, s in xchg_links(pe).items()},
               "errors": errs}, open(out, "w", encoding="utf-8"), indent=1, default=str)
    print(f"[+] {len(tk.made)} lists/ranges, {len(tk.objs)} objects, {len(errs)} errors -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
