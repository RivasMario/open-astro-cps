"""Recover per-block FIELD LAYOUTS by emulating PatPort.exe's block builders.

Properly emulates cgIsh10c.dll layout structs and predicates so we recover:
  * Real CcgIshBlkLayout / CcgIshILSBlkLayout metadata (is_ils, is_dist_ils,
    is_hdr_blk, num_cfg_bytes, hdr_blk_id, max_lleq, max_data_sz, pad_blk,
    is_multi_inst, dist_ils_blk_id, var_sz_status, calc_max_leq_va).
    GetNumCfgBytes() returns the true 0/6/8/12 prefix length (fixing the 12-byte
    left-shift on all ILS Header Blocks and 6/8-byte shift on ILS lists).
  * Real CgIshListAttribStruct fields (leq_id, list_format, max_entry_qty,
    entry_sz_bits, leq_blk_id, calc_unpack_leq_va).
  * Real CcgIshUnionFieldLayout + CgIshUnionAttribStruct + CcgIshUnionLayoutOpt.
    GetUnionMap() returns an initialized empty CMap (m_nHashTableSize=17) so
    multi-branch unions no longer fault on division by zero (#DE).
  * Real CcgIshFieldLayout fields including is_fixed_addr, bit_off_prev,
    prev_id, num_chars (also kept as `a5` on `str` fields for compatibility),
    and `top` (layout == root_layout from blk_layouts[0]).

Run:
    python -P tools/patport_field_emu.py [PatPort.exe] [-o schema/block_fields.json] [--only 0x0049]
    python -P tools/patport_field_emu.py PatMobDepot.exe --map schema/block_type_map_mobile.json \\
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

import capstone
import pefile
from unicorn import (
    UcError,
    UC_HOOK_CODE,
    UC_HOOK_INTR,
    UC_HOOK_MEM_READ_UNMAPPED,
    UC_HOOK_MEM_WRITE_UNMAPPED,
)
from unicorn import x86_const as X
from unicorn.x86_const import UC_X86_REG_EAX, UC_X86_REG_ECX, UC_X86_REG_EIP, UC_X86_REG_ESP

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location(
    "patport_block_map", os.path.join(REPO, "tools", "patport_block_map.py"))
bm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bm)

_MD = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_32)
_REGS = {r: getattr(X, f"UC_X86_REG_{r.upper()}") for r in
         ("eax", "ebx", "ecx", "edx", "esi", "edi", "ebp")}

HEAP, HEAP_SZ = 0x70000000, 0x08000000
STUB, VTBL = 0x6F000000, 0x6F001000
STEP_LIMIT = 20_000_000

FIELD_CTORS = {
    "??0CcgIshNumFieldLayout@@QAE@IIIE_NIPBVCcgIshDataLayout@@@Z":
        ("num", ("id", "byte_off", "nbits", "msb", "is_fixed_addr", "bit_off_prev", "layout")),
    "??0CcgIshStrFieldLayout@@QAE@IIEW4CharType@CcgIshCharFieldLayout@@I_NIPBVCcgIshDataLayout@@@Z":
        ("str", ("id", "byte_off", "msb", "char_type", "num_chars", "is_fixed_addr", "bit_off_prev", "layout")),
    "??0CcgIshNameFieldLayout@@QAE@IIIE_NIPBVCcgIshDataLayout@@G@Z":
        ("name", ("id", "byte_off", "nbits", "msb", "is_fixed_addr", "bit_off_prev", "layout", "ref_blk")),
    "??0CcgIshListFieldLayout@@QAE@IIEAAUCgIshListAttribStruct@@_NIPBVCcgIshDataLayout@@PAV2@@Z":
        ("list", ("id", "byte_off", "msb", "attrib", "is_fixed_addr", "bit_off_prev", "layout", "entry_layout")),
    "??0CcgIshUnionFieldLayout@@QAE@IIEAAUCgIshUnionAttribStruct@@_NIPBVCcgIshDataLayout@@G@Z":
        ("union", ("id", "byte_off", "msb", "attrib", "is_fixed_addr", "bit_off_prev", "layout", "discr_blk")),
    "??0CcgIshCharFieldLayout@@QAE@IIEW4CharType@0@_NIPBVCcgIshDataLayout@@@Z":
        ("char", ("id", "byte_off", "msb", "char_type", "is_fixed_addr", "bit_off_prev", "layout")),
}
BYTE_ARGS = {"msb", "is_fixed_addr", "char_type"}
WORD_ARGS = {"ref_blk", "discr_blk"}

LIST_FORMAT_NAMES = {
    0: "FIXED_SZ_ABSENT_LEQ",
    1: "VAR_SZ_CONTIG_SAME_LAYOUT_LEQ",
    2: "VAR_SZ_SAME_BLK_LEQ",
    3: "VAR_SZ_SPLIT_BLK_LEQ",
    4: "VAR_SZ_CALC_LEQ_4",
    5: "VAR_SZ_CALC_LEQ_5",
    6: "VAR_SZ_ILS_LEQ",
}

UNION_FORMAT_NAMES = {
    8: "FIXED_PADDED_SAME_BLK",
    9: "FIXED_PADDED_SPLIT_BLK",
    10: "VAR_UNPADDED_SAME_BLK",
    11: "VAR_PADDED_SAME_BLK",
    12: "VAR_UNPADDED_SPLIT_BLK",
    13: "VAR_PADDED_SPLIT_BLK",
}


class FieldEmu:
    def __init__(self, pe):
        self.pe = pe
        self.base = pe.OPTIONAL_HEADER.ImageBase
        self.imports = {}
        for d in pe.DIRECTORY_ENTRY_IMPORT:
            for i in d.imports:
                if i.name:
                    self.imports[i.address] = i.name.decode(errors="replace")
                else:
                    self.imports.setdefault(i.address, f"ord{i.ordinal}")
        self.disp = bm._Emu(pe)
        mu = self.mu = self.disp.mu
        mu.mem_map(HEAP, HEAP_SZ)
        mu.mem_map(STUB, 0x2000)
        mu.mem_write(VTBL, struct.pack("<I", STUB) * 0x400)
        self.image = bytes(mu.mem_read(self.base, (pe.OPTIONAL_HEADER.SizeOfImage + 0xFFF) & ~0xFFF))
        self.last_faults = 0

    def _alloc(self, n=0x400):
        p = self.brk
        sz = (n + 0xFFF) & ~0xFFF
        self.brk += sz
        if self.brk >= HEAP + HEAP_SZ:
            raise RuntimeError("heap exhausted")
        self.mu.mem_write(p, struct.pack("<I", VTBL) + b"\0" * (sz - 4))
        return p

    def _u32s(self, addr, n):
        return struct.unpack(f"<{n}I", bytes(self.mu.mem_read(addr, 4 * n)))

    def _read_cstr(self, ptr):
        if not ptr or ptr < 0x10000:
            return None
        try:
            raw = bytes(self.mu.mem_read(ptr, 128))
            end = raw.find(b"\0")
            if end != -1:
                raw = raw[:end]
            if raw and all(32 <= b < 127 for b in raw):
                return raw.decode("ascii")
        except UcError:
            pass
        return None

    def run(self, typ):
        mu, d = self.mu, self.disp
        mu.mem_write(self.base, self.image)
        mu.mem_unmap(HEAP, HEAP_SZ)
        mu.mem_map(HEAP, HEAP_SZ)
        mu.mem_write(STUB, b"\0" * 0x1000)
        mu.mem_write(VTBL, struct.pack("<I", STUB) * 0x400)
        mu.mem_write(d.ret, b"\0" * 0x1000)
        mu.mem_write(d.this, struct.pack("<I", VTBL) + b"\0" * 0xFFFC)
        mu.mem_write(d.stk - 0x100000, b"\0" * 0x100000)
        for r in _REGS.values():
            mu.reg_write(r, 0)
        mu.reg_write(X.UC_X86_REG_EFLAGS, 0x202)
        self.brk = HEAP

        fields = []
        adds = []
        blks = {}           # blk_obj_ptr -> dict
        dls = {}            # dl_obj_ptr -> dict
        dl_last_fid = {}    # dl_obj_ptr -> last field ID added
        field_meta = {}     # field_obj_ptr -> {len_bits, is_fixed_sz}
        union_opts = {}     # opt_obj_ptr -> dict
        union_maps = {}     # union_field_obj_ptr -> list of {key, opt_ptr}
        state = {"faults": 0}

        def finish_stub(uc, addr, size, is_call, val, pop_bytes=0):
            if is_call:
                esp = uc.reg_read(UC_X86_REG_ESP)
                uc.reg_write(UC_X86_REG_ESP, esp + pop_bytes)
                uc.reg_write(UC_X86_REG_EAX, val & 0xFFFFFFFF)
                uc.reg_write(UC_X86_REG_EIP, addr + size)
            else:
                esp = uc.reg_read(UC_X86_REG_ESP)
                ra = struct.unpack("<I", bytes(uc.mem_read(esp, 4)))[0]
                uc.reg_write(UC_X86_REG_ESP, esp + 4 + pop_bytes)
                uc.reg_write(UC_X86_REG_EAX, val & 0xFFFFFFFF)
                uc.reg_write(UC_X86_REG_EIP, ra)

        def hook(uc, addr, size, _):
            if addr == STUB:
                finish_stub(uc, addr, size, False, self._alloc(), 0)
                return
            b = bytes(uc.mem_read(addr, 2))
            if b[0] == 0x64:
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
            ecx = uc.reg_read(UC_X86_REG_ECX)
            is_call = (b == b"\xff\x15")
            argp = esp if is_call else esp + 4

            ret = None
            pop = 0

            # --- MFC42 CString / runtime ordinals ---
            if name == "ord535":  # CString(const CString&)
                (src,) = self._u32s(argp, 1)
                try:
                    val = struct.unpack("<I", bytes(uc.mem_read(src, 4)))[0]
                    uc.mem_write(ecx, struct.pack("<I", val))
                except UcError:
                    pass
                ret, pop = ecx, 4
            elif name == "ord537":  # CString(LPCSTR)
                (sptr,) = self._u32s(argp, 1)
                uc.mem_write(ecx, struct.pack("<I", sptr))
                ret, pop = ecx, 4
            elif name == "ord540":  # CString()
                uc.mem_write(ecx, struct.pack("<I", 0))
                ret, pop = ecx, 0
            elif name == "ord800":  # ~CString()
                ret, pop = 0, 0
            elif name == "ord858":  # CString::operator=(const CString&)
                (src,) = self._u32s(argp, 1)
                try:
                    val = struct.unpack("<I", bytes(uc.mem_read(src, 4)))[0]
                    uc.mem_write(ecx, struct.pack("<I", val))
                except UcError:
                    pass
                ret, pop = ecx, 4
            elif name == "ord860":  # CString::operator=(LPCSTR)
                (sptr,) = self._u32s(argp, 1)
                uc.mem_write(ecx, struct.pack("<I", sptr))
                ret, pop = ecx, 4
            elif name == "ord1200":  # AfxMessageBox(LPCSTR, UINT, UINT)
                ret, pop = 1, 0xC
            elif name == "ord2818":  # CString::Format (cdecl)
                ret, pop = 0, 0
            elif name == "ord823":  # operator new (cdecl)
                (sz,) = self._u32s(argp, 1)
                ret, pop = self._alloc(max(0x100, sz if sz < 0x100000 else 0x400)), 0
            elif name == "ord4160":  # CString::LoadStringA(UINT)
                ret, pop = 1, 4
            elif name == "ord2107":  # CPlex::Create(CPlex*&, UINT nMax, UINT cbElement)
                phead_ptr, nmax, cbel = self._u32s(argp, 3)
                sz = 4 + min(nmax * cbel, 0x100000)
                blk = self._alloc(max(0x100, sz))
                try:
                    old_head = struct.unpack("<I", bytes(uc.mem_read(phead_ptr, 4)))[0]
                    uc.mem_write(blk, struct.pack("<I", old_head))
                    uc.mem_write(phead_ptr, struct.pack("<I", blk))
                except UcError:
                    pass
                ret, pop = blk, 0xC
            elif name == "memset":
                dst, val, cnt = self._u32s(argp, 3)
                if dst and 0 < cnt <= 0x100000:
                    try:
                        uc.mem_write(dst, bytes([val & 0xFF]) * cnt)
                    except UcError:
                        pass
                ret, pop = dst, 0
            elif name == "?cgIshUpdateAsPerByteSpread@@YAXAAIAAEI@Z":
                p_boff, p_msb, nbits = self._u32s(argp, 3)
                try:
                    boff = struct.unpack("<I", bytes(uc.mem_read(p_boff, 4)))[0]
                    msb = bytes(uc.mem_read(p_msb, 1))[0]
                    total = boff * 8 + (7 - msb) + nbits
                    uc.mem_write(p_boff, struct.pack("<I", total >> 3))
                    uc.mem_write(p_msb, bytes([7 - (total & 7)]))
                except UcError:
                    pass
                ret, pop = 0, 0
            elif name == "?GetUnionMap@CcgIshUnionFieldLayout@@QBEPBV?$CMap@IIPAVCcgIshUnionLayoutOpt@@AAPAV1@@@XZ":
                # Empty CMap with m_pHashTable=0, m_nHashTableSize=17 so Lookup never divides by 0
                mp = self._alloc(0x40)
                uc.mem_write(mp + 4, struct.pack("<II", 0, 17))
                ret, pop = mp, 0

            # --- CgIshListAttribStruct ---
            elif name == "??0CgIshListAttribStruct@@QAE@XZ":
                uc.mem_write(ecx, struct.pack("<I", VTBL))
                uc.mem_write(ecx + 0x1C, struct.pack("<I", 0))
                ret, pop = ecx, 0
            elif name == "??0CgIshListAttribStruct@@QAE@ABU0@@Z":
                (src,) = self._u32s(argp, 1)
                data = bytes(uc.mem_read(src, 0x20))
                uc.mem_write(ecx, struct.pack("<I", VTBL) + data[4:])
                ret, pop = ecx, 4
            elif name == "??0CgIshListAttribStruct@@QAE@IW4ListFormat@@IIIGP6AIPBVCcgIshUp@@PBVCcgIshBlkLayout@@IG@Z@Z":
                a1, a2, a3, a4, a5, a6, a7 = self._u32s(argp, 7)
                uc.mem_write(ecx, struct.pack("<IIIIIIHHI", VTBL, a1, a2, a3, a4, a5, a6 & 0xFFFF, 0, a7))
                ret, pop = ecx, 0x1C
            elif name == "??1CgIshListAttribStruct@@UAE@XZ":
                ret, pop = 0, 0

            # --- CgIshBlkLayoutAttrib ---
            elif name == "??0CgIshBlkLayoutAttrib@@QAE@GGHH@Z":
                ish_type, ish_id, is_multi, pad_blk = self._u32s(argp, 4)
                uc.mem_write(ecx, struct.pack("<HHII", ish_type & 0xFFFF, ish_id & 0xFFFF, pad_blk, is_multi))
                ret, pop = ecx, 0x10
            elif name == "??1CgIshBlkLayoutAttrib@@QAE@XZ":
                ret, pop = 0, 0

            # --- CcgIshBlkLayout ---
            elif name == "??0CcgIshBlkLayout@@QAE@GUCgIshBlkLayoutAttrib@@VCString@@HPAVCcgIshDataLayout@@GH@Z":
                vals = self._u32s(argp, 9)
                blk_id = vals[0] & 0xFFFF
                ish_type = vals[1] & 0xFFFF
                ish_id = (vals[1] >> 16) & 0xFFFF
                pad_blk = vals[2]
                is_multi = vals[3]
                blk_name = self._read_cstr(vals[4])
                is_ils = vals[5]
                dl_ptr = vals[6]
                max_data_sz = vals[7] & 0xFFFF
                is_hdr_blk = vals[8]
                num_cfg = 12 if is_hdr_blk else 0
                if is_hdr_blk:
                    dl_last_fid[dl_ptr] = 0x6F6D
                blks[ecx] = {
                    "kind": "std",
                    "blk_id": blk_id,
                    "ish_type": ish_type,
                    "ish_id": ish_id,
                    "pad_blk": pad_blk,
                    "is_multi_inst": is_multi,
                    "blk_name": blk_name,
                    "is_ils": is_ils,
                    "is_dist_ils": 0,
                    "is_hdr_blk": is_hdr_blk,
                    "num_cfg_bytes": num_cfg,
                    "dl_ptr": dl_ptr,
                    "max_data_sz": max_data_sz,
                }
                uc.mem_write(ecx, struct.pack("<I", VTBL))
                uc.mem_write(ecx + 0x04, struct.pack("<HHH", blk_id, ish_type, ish_id))
                uc.mem_write(ecx + 0x0C, struct.pack("<IIII", 0 if is_ils else pad_blk, is_multi, is_ils, is_hdr_blk))
                uc.mem_write(ecx + 0x20, struct.pack("<BB", num_cfg, 5 if is_hdr_blk else 0))
                uc.mem_write(ecx + 0x2C, struct.pack("<I", dl_ptr))
                uc.mem_write(ecx + 0x32, struct.pack("<H", (max_data_sz + num_cfg) & 0xFFFF))
                ret, pop = ecx, 0x24

            # --- CcgIshILSBlkLayout ---
            elif name == "??0CcgIshILSBlkLayout@@QAE@GUCgIshBlkLayoutAttrib@@VCString@@PAVCcgIshDataLayout@@GHGGP6AGIPBVCcgIshBlkLayout@@GH@Z@Z":
                vals = self._u32s(argp, 11)
                blk_id = vals[0] & 0xFFFF
                ish_type = vals[1] & 0xFFFF
                ish_id = (vals[1] >> 16) & 0xFFFF
                pad_blk = vals[2]
                is_multi = vals[3]
                blk_name = self._read_cstr(vals[4])
                dl_ptr = vals[5]
                max_data_sz = vals[6] & 0xFFFF
                is_dist_ils = vals[7]
                max_lleq = vals[8] & 0xFFFF
                hdr_blk_id = vals[9] & 0xFFFF
                calc_max_leq_va = vals[10]
                num_cfg = 6 if is_dist_ils else 8
                dl_last_fid[dl_ptr] = 0x6F6A
                blks[ecx] = {
                    "kind": "ils",
                    "blk_id": blk_id,
                    "ish_type": ish_type,
                    "ish_id": ish_id,
                    "pad_blk": pad_blk,
                    "is_multi_inst": is_multi,
                    "blk_name": blk_name,
                    "is_ils": 1,
                    "is_dist_ils": is_dist_ils,
                    "is_hdr_blk": 0,
                    "num_cfg_bytes": num_cfg,
                    "dl_ptr": dl_ptr,
                    "max_data_sz": max_data_sz,
                    "max_lleq": max_lleq,
                    "hdr_blk_id": hdr_blk_id,
                    "calc_max_leq_va": calc_max_leq_va,
                }
                uc.mem_write(ecx, struct.pack("<I", VTBL))
                uc.mem_write(ecx + 0x04, struct.pack("<HHH", blk_id, ish_type, ish_id))
                uc.mem_write(ecx + 0x0C, struct.pack("<IIII", 0, is_multi, 1, 0))
                uc.mem_write(ecx + 0x20, struct.pack("<BB", num_cfg, 2 if is_dist_ils else 4))
                uc.mem_write(ecx + 0x2C, struct.pack("<I", dl_ptr))
                uc.mem_write(ecx + 0x32, struct.pack("<H", (max_data_sz + num_cfg) & 0xFFFF))
                uc.mem_write(ecx + 0x50, struct.pack("<IIHH", calc_max_leq_va, is_dist_ils, hdr_blk_id, max_lleq))
                ret, pop = ecx, 0x2C

            elif name == "?GetNumCfgBytes@CcgIshBlkLayout@@QBEEXZ":
                ret = blks[ecx]["num_cfg_bytes"] if ecx in blks else 0
                pop = 0
            elif name == "?GetDataLayout@CcgIshBlkLayout@@QBEPBVCcgIshDataLayout@@XZ":
                ret = blks[ecx]["dl_ptr"] if ecx in blks else self._alloc()
                pop = 0
            elif name == "?IsILSBlk@CcgIshBlkLayout@@QBEHXZ":
                ret = blks[ecx]["is_ils"] if ecx in blks else 0
                pop = 0
            elif name == "?IsMultiInstanceBlk@CcgIshBlkLayout@@QBEHXZ":
                ret = blks[ecx]["is_multi_inst"] if ecx in blks else 0
                pop = 0
            elif name in ("?IsDistILS@CcgIshILSBlkLayout@@UBEHXZ", "?IsDistILS@CcgIshBlkLayout@@UBEHXZ"):
                ret = blks[ecx]["is_dist_ils"] if ecx in blks else 0
                pop = 0
            elif name == "?GetIshID@CcgIshBlkLayout@@QBEGXZ":
                ret = blks[ecx]["ish_id"] if ecx in blks else 0
                pop = 0
            elif name == "?GetIshType@CcgIshBlkLayout@@QBEGXZ":
                ret = blks[ecx]["ish_type"] if ecx in blks else 0
                pop = 0
            elif name == "?GetMaxDataSzInBytes@CcgIshBlkLayout@@QBEGXZ":
                ret = (blks[ecx]["max_data_sz"] + blks[ecx]["num_cfg_bytes"]) if ecx in blks else 0
                pop = 0
            elif name == "?SetDistILSBlkID@CcgIshBlkLayout@@QAEXG@Z":
                (v,) = self._u32s(argp, 1)
                if ecx in blks:
                    blks[ecx]["dist_ils_blk_id"] = v & 0xFFFF
                ret, pop = 0, 4
            elif name == "?SetVariableSzStatus@CcgIshBlkLayout@@QAEXH@Z":
                (v,) = self._u32s(argp, 1)
                if ecx in blks:
                    blks[ecx]["var_sz_status"] = v
                ret, pop = 0, 4
            elif name in ("?SetPartitionNum@CcgIshBlkLayout@@QAEXG@Z", "?SetAccessRights@CcgIshBlkLayout@@QAEXW4AccessRights@@@Z"):
                (v,) = self._u32s(argp, 1)
                if ecx in blks:
                    key = "partition_num" if "Partition" in name else "access_rights"
                    blks[ecx][key] = v & 0xFFFF
                ret, pop = 0, 4
            elif name == "?AddFieldToVerificationMap@CcgIshBlkLayout@@QAEXIPBVCcgIshFieldLayout@@@Z":
                ret, pop = 0, 8

            # --- CcgIshDataLayout ---
            elif name == "??0CcgIshDataLayout@@QAE@W4LayoutType@@IEI_N@Z":
                ltype, sbyte, smsb, nf, is_fixed = self._u32s(argp, 5)
                dls[ecx] = {
                    "layout_type": ltype,
                    "start_byte": sbyte,
                    "start_msb": smsb & 0xFF,
                    "num_fields": nf,
                    "is_fixed_sz": is_fixed & 0xFF,
                }
                uc.mem_write(ecx, struct.pack("<I", VTBL))
                ret, pop = ecx, 0x14
            elif name == "?AddField@CcgIshDataLayout@@QAEXIIPAVCcgIshFieldLayout@@H@Z":
                fid, prev_fid, obj, ordinal = self._u32s(argp, 4)
                adds.append({"id": fid, "prev_id": prev_fid, "obj": obj, "ordinal": ordinal, "dl": ecx})
                dl_last_fid[ecx] = fid
                ret, pop = 0, 0x10
            elif name == "?GetIDOfLastFieldInLayout@CcgIshDataLayout@@QBEIXZ":
                ret = dl_last_fid.get(ecx, 0)
                pop = 0

            # --- Static list/union predicates ---
            elif name == "?GetLeqFldID@CcgIshILSBlkLayout@@SAIXZ":
                ret, pop = 0x6F6A, 0
            elif name == "?IsVarSzFormat@CcgIshListFieldLayout@@SA_NW4ListFormat@@@Z":
                (fmt,) = self._u32s(argp, 1)
                ret, pop = (1 if 1 <= fmt <= 6 else 0), 0
            elif name == "?IsFixedSzFormat@CcgIshListFieldLayout@@SA_NW4ListFormat@@@Z":
                (fmt,) = self._u32s(argp, 1)
                ret, pop = (1 if fmt == 0 else 0), 0
            elif name == "?cgIshValidateSglListParms@@YAXIABUCgIshListAttribStruct@@GAA_N@Z":
                fid, attr_ptr, blk_id, out_bool_ptr = self._u32s(argp, 4)
                try:
                    fmt = struct.unpack("<I", bytes(uc.mem_read(attr_ptr + 8, 4)))[0]
                    uc.mem_write(out_bool_ptr, bytes([1 if fmt in (1, 2, 3) else 0]))
                except UcError:
                    pass
                ret, pop = 0, 0
            elif name == "?IsSplitFormat@CcgIshUnionFieldLayout@@SA_NW4UnionFormat@@@Z":
                (fmt,) = self._u32s(argp, 1)
                ret, pop = (1 if fmt in (9, 12, 13) else 0), 0
            elif name == "?IsVarSzFormat@CcgIshUnionFieldLayout@@SA_NW4UnionFormat@@@Z":
                (fmt,) = self._u32s(argp, 1)
                ret, pop = (1 if fmt in (10, 11, 12, 13) else 0), 0
            elif name == "?cgIshValidateUnionParms@@YAXIABUCgIshUnionAttribStruct@@G@Z":
                ret, pop = 0, 0

            # --- Union attrib / layout opt ---
            elif name == "??0CgIshUnionAttribStruct@@QAE@XZ":
                uc.mem_write(ecx, struct.pack("<I", VTBL) + b"\0" * 0x34)
                ret, pop = ecx, 0
            elif name == "??1CgIshUnionAttribStruct@@UAE@XZ":
                ret, pop = 0, 0
            elif name == "??0CcgIshUnionLayoutOpt@@QAE@PAVCcgIshDataLayout@@IEIII@Z":
                dl_p, sbyte, smsb, opt_id, padded_bits, a6 = self._u32s(argp, 6)
                union_opts[ecx] = {
                    "dl_ptr": dl_p,
                    "start_byte": sbyte,
                    "start_msb": smsb & 0xFF,
                    "opt_id": opt_id,
                    "padded_bits": padded_bits,
                    "arg6": a6,
                }
                uc.mem_write(ecx, struct.pack("<IIII", VTBL, opt_id, padded_bits, dl_p))
                ret, pop = ecx, 0x18
            elif name == "?AddToUnionMap@CcgIshUnionFieldLayout@@QAE_NIPAVCcgIshUnionLayoutOpt@@@Z":
                key, opt_ptr = self._u32s(argp, 2)
                union_maps.setdefault(ecx, []).append({"key": key, "opt_ptr": opt_ptr})
                ret, pop = 1, 8

            # --- FieldLayout virtual getters ---
            elif name == "?GetLengthInBits@CcgIshFieldLayout@@UBEIXZ":
                ret = field_meta.get(ecx, {}).get("len_bits", 0)
                pop = 0
            elif name in (
                "?IsFixedSz@CcgIshFieldLayout@@UBE_NXZ",
                "?IsFixedSz@CcgIshListFieldLayout@@UBE_NXZ",
                "?IsFixedSz@CcgIshUnionFieldLayout@@UBE_NXZ",
            ):
                ret = field_meta.get(ecx, {}).get("is_fixed_sz", 1)
                pop = 0

            # --- FieldLayout ctors ---
            elif name in FIELD_CTORS:
                kind, arg_names = FIELD_CTORS[name]
                vals = self._u32s(argp, len(arg_names))
                row = {"kind": kind, "obj": ecx}
                for k, v in zip(arg_names, vals):
                    if k in BYTE_ARGS:
                        row[k] = v & 0xFF
                    elif k in WORD_ARGS:
                        row[k] = v & 0xFFFF
                    else:
                        row[k] = v
                len_bits = 0
                is_fixed_sz = 1
                if kind in ("num", "name"):
                    len_bits = row["nbits"]
                elif kind == "str":
                    row["a5"] = row["num_chars"]
                    len_bits = row["num_chars"] * row["char_type"]
                elif kind == "char":
                    len_bits = row["char_type"]
                elif kind == "list":
                    ap = row["attrib"]
                    try:
                        raw = bytes(uc.mem_read(ap, 0x20))
                        _vt, leq_id, lfmt, max_qty, f10, esz_bits, leq_blk, _pad2, calc_fn = struct.unpack(
                            "<IIIIIIHHI", raw
                        )
                        row["list_attrib"] = {
                            "leq_id": leq_id,
                            "list_format": lfmt,
                            "list_format_name": LIST_FORMAT_NAMES.get(lfmt, f"UNKNOWN_{lfmt}"),
                            "max_entry_qty": max_qty,
                            "field_10": f10,
                            "entry_sz_bits": esz_bits,
                            "leq_blk_id": leq_blk,
                            "calc_unpack_leq_va": calc_fn,
                        }
                        is_fixed_sz = 1 if lfmt == 0 else 0
                        if is_fixed_sz:
                            len_bits = esz_bits * max_qty
                    except UcError:
                        row["list_attrib"] = None
                    del row["attrib"]
                elif kind == "union":
                    ap = row["attrib"]
                    try:
                        raw = bytes(uc.mem_read(ap, 0x38))
                        _vt, ufmt, max_bits, calc_fn = struct.unpack_from("<IIII", raw, 0)
                        p_ids, n_ids = struct.unpack_from("<II", raw, 0x14)
                        p_blks, n_blks = struct.unpack_from("<II", raw, 0x28)
                        discr_ids = (
                            list(struct.unpack(f"<{n_ids}I", bytes(uc.mem_read(p_ids, 4 * n_ids))))
                            if (p_ids and 0 < n_ids <= 32)
                            else []
                        )
                        discr_blks = (
                            list(struct.unpack(f"<{n_blks}H", bytes(uc.mem_read(p_blks, 2 * n_blks))))
                            if (p_blks and 0 < n_blks <= 32)
                            else []
                        )
                        row["union_attrib"] = {
                            "union_format": ufmt,
                            "union_format_name": UNION_FORMAT_NAMES.get(ufmt, f"UNKNOWN_{ufmt}"),
                            "max_sz_bits": max_bits,
                            "calc_discr_va": calc_fn,
                            "discr_field_ids": discr_ids,
                            "discr_blk_ids": discr_blks,
                        }
                        is_fixed_sz = 0 if ufmt in (10, 11, 12, 13) else 1
                        if is_fixed_sz:
                            len_bits = max_bits
                    except UcError:
                        row["union_attrib"] = None
                    del row["attrib"]
                field_meta[ecx] = {"len_bits": len_bits, "is_fixed_sz": is_fixed_sz}
                fields.append(row)
                ret, pop = ecx, 4 * len(arg_names)

            else:
                ret = self._alloc()
                pop = 0

            finish_stub(uc, addr, size, is_call, ret, pop)

        esp = d.stk - 0x1000
        for v in (0, 0, typ, d.ret):
            esp -= 4
            mu.mem_write(esp, struct.pack("<I", v))
        mu.reg_write(UC_X86_REG_ESP, esp)
        mu.reg_write(UC_X86_REG_ECX, d.this)
        demand = []

        def on_unmapped(uc, access, addr, size, value, _):
            if len(demand) >= 512:
                return False
            page = addr & ~0xFFF
            uc.mem_map(page, 0x1000)
            demand.append(page)
            state["faults"] += 1
            return True

        def on_intr(uc, intno, _):
            eip = uc.reg_read(UC_X86_REG_EIP)
            if intno != 0:
                uc.emu_stop()
                return
            x = next(_MD.disasm(bytes(uc.mem_read(eip, 16)), eip))
            uc.reg_write(X.UC_X86_REG_EDX, 0)
            uc.reg_write(UC_X86_REG_EIP, eip + x.size)
            state["faults"] += 1

        hooks = [
            mu.hook_add(UC_HOOK_CODE, hook),
            mu.hook_add(UC_HOOK_MEM_READ_UNMAPPED | UC_HOOK_MEM_WRITE_UNMAPPED, on_unmapped),
            mu.hook_add(UC_HOOK_INTR, on_intr),
        ]
        err = None
        try:
            mu.emu_start(bm.DISPATCH, d.ret, count=STEP_LIMIT)
        except UcError as e:
            err = f"{e} @ {mu.reg_read(UC_X86_REG_EIP):#x}"
        for h in hooks:
            mu.hook_del(h)
        for page in demand:
            mu.mem_unmap(page, 0x1000)
        self.last_faults = state["faults"]

        by_obj = {f["obj"]: f for f in fields}
        layouts = {}
        out_fields = []
        for a in adds:
            f = by_obj.get(a["obj"], {})
            dl_idx = layouts.setdefault(a["dl"], len(layouts))
            row = {
                "id": a["id"],
                "prev_id": a["prev_id"],
                "layout": dl_idx,
                "ordinal": a["ordinal"],
                **{k: v for k, v in f.items() if k not in ("obj", "layout", "id")},
            }
            if f and f.get("id") != a["id"]:
                row["ctor_id"] = f.get("id")
            if f.get("kind") == "union":
                um = union_maps.get(a["obj"], [])
                opts_out = []
                for entry in um:
                    opt = union_opts.get(entry["opt_ptr"], {})
                    opt_dl = layouts.setdefault(opt["dl_ptr"], len(layouts)) if opt.get("dl_ptr") else None
                    opts_out.append({
                        "key": entry["key"],
                        "layout": opt_dl,
                        "start_byte": opt.get("start_byte"),
                        "start_msb": opt.get("start_msb"),
                        "opt_id": opt.get("opt_id"),
                        "padded_bits": opt.get("padded_bits"),
                        "arg6": opt.get("arg6"),
                    })
                row["union_options"] = opts_out
            out_fields.append(row)

        for r in out_fields:
            if "entry_layout" in r:
                r["entry_layout"] = layouts.get(r["entry_layout"])

        dl_meta = {}
        for ptr, idx in layouts.items():
            if ptr in dls:
                dl_meta[str(idx)] = dls[ptr]

        blk_list = []
        for _ptr, b in blks.items():
            b2 = dict(b)
            b2["root_layout"] = layouts.get(b2.pop("dl_ptr"))
            blk_list.append(b2)

        root_layout = blk_list[0]["root_layout"] if blk_list else None
        if root_layout is None:
            nested = {r["entry_layout"] for r in out_fields if r.get("entry_layout") is not None}
            for r in out_fields:
                for uo in r.get("union_options", []):
                    if uo.get("layout") is not None:
                        nested.add(uo["layout"])
            for r in out_fields:
                r["top"] = r["layout"] not in nested
        else:
            for r in out_fields:
                r["top"] = r["layout"] == root_layout

        return {
            "blk_layouts": blk_list,
            "data_layouts": dl_meta,
            "fields": out_fields,
            "faults": state["faults"],
            "error": err,
        }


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
        only = {int(x, 0) for x in argv[argv.index("--only") + 1].split(",")}
    bmap = os.path.join(REPO, "schema", "block_type_map.json")
    if "--map" in argv:
        bmap = argv[argv.index("--map") + 1]
    with open(bmap, encoding="utf-8") as f:
        blocks = json.load(f)["blocks"]
    bm.DISPATCH = bm.find_dispatch(pe)
    print(f"[+] dispatcher {bm.DISPATCH:#x}", flush=True)
    res, problems = {}, []
    for e in blocks:
        if only is not None and e["item_id"] not in only:
            continue
        key = f"0x{e['item_id']:04x}"
        if key in res and res[key]["type"] == e["type"]:
            continue
        # Fresh Unicorn instance per block to prevent cross-block state leakage.
        emu = FieldEmu(pe)
        info = emu.run(e["type"])
        rows, err = info["fields"], info["error"]
        if key in res:
            key = f"{key}/type{e['type']}"
        entry = {
            "type": e["type"],
            "partition": e["partition"],
            "blk_layouts": info["blk_layouts"],
            "data_layouts": info["data_layouts"],
            "fields": rows,
        }
        if info["faults"]:
            entry["recovered_faults"] = info["faults"]
        if not rows and not err:
            entry["note"] = "builder defines no fields for this item (opaque/raw block)"
        if err:
            entry["error"] = err
            problems.append(f"{key}: {err} ({len(rows)} fields before stop)")
        res[key] = entry
        bkind = info["blk_layouts"][0]["kind"] if info["blk_layouts"] else "?"
        cfg = info["blk_layouts"][0]["num_cfg_bytes"] if info["blk_layouts"] else -1
        print(f"{key} type={e['type']:4d} blk={bkind:3s} cfg={cfg:2d} fields={len(rows):4d} {err or ''}", flush=True)
    doc = {
        "_comment": (
            "Per-object field layouts recovered by emulating the programmer's block "
            "builders (tools/patport_field_emu.py) with real cgIsh10c.dll ILS/header "
            "cfg-byte counts (0/6/8/12), CgIshListAttribStruct, and union CMap options. "
            "byte_off/msb are CcgIshFieldLayout ctor args (0-based inside list/union "
            "sub-layouts, absolute including cfg prefix in root layouts); id is the "
            "AddField lookup key, ordinal its AddField order."
        ),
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
