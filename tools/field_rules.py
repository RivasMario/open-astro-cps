"""Recover field dependency rules (enable / visible / value / range-bound formulas)
from the programmer's constraint formulas. Static dataflow over x86 init functions.

    python -P tools/field_rules.py [PatPort.exe] --raw scratch/fv_raw.json \
        --layout schema/ui_layout.json [-o schema/field_rules.json]

The UI toolkit attaches a formula to an object slot:
    static Am_Formula G(fn, "conAstroRemMonRadTraceIsEnabled");   // a global
    obj.Set(slot, (Am_Constraint*)G);                             // attach
or passes it by reference to `CDbRange::Make(..., Am_Formula&, ...)`, or calls it
as a helper sub-formula via `Am_Formula::operator()`.

This extractor tracks:
  1. Exact `mov ecx, imm32` (`B9 imm32`) before `operator Am_Constraint*()` / `operator()`.
  2. Push-stack nested `Get_Part(A).Get_Part(B)` and chained `.Set().Set()`.
  3. Local `Am_Object` variables (`[ebp - X]`), compiler temps, and `Am_Object::Get(slot >= 0x400)`.
  4. Per-option dropdown constraints (`CDbListInfo::GetList()` / `Get(0x393)` -> `Am_Value_List::Get()`).
  5. 1-hop inter-procedural propagation for helper functions taking `Am_Object*` at `[ebp + 8]`.
  6. Direct high-slot attachment (`rec.Set(slot >= 0x1000, f)`).
  7. `CDbRange::Make(..., Am_Formula&, ...)` range-bound formulas.
  8. Formula-to-formula `Am_Formula::operator()` call graph (helper classification + transitive reads).
  9. Complete xchg links (`CudcIshDbCgXchg::Add` + `UdcIshXchgInfoList::Add` + `CList` overloads).
"""
from __future__ import annotations

import bisect
import json
import os
import re
import struct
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
FORMULA_CALL = "??RAm_Formula@@QBE?BVAm_Value@@AAVAm_Constraint_Context@@AAVAm_Object@@@Z"
CDbRange_MAKE_F = "?Make@CDbRange@@SA?AV1@VAm_Value@@00AAVAm_Formula@@"
READS = (
    "?Get@Am_Object@@QBEABVAm_Value@@AAVAm_Constraint_Context@@G@Z",
    "?Get_Part@Am_Object@@QBE?AV1@G@Z",
    "?Get_Object@Am_Object@@QBE?AV1@G@Z",
    "?Get_Sibling@Am_Object@@QBE?AV1@G@Z",
)

IMM_RE = re.compile(r"^-?(?:0x[0-9a-f]+|\d+)$")
EBP_OFF_RE = re.compile(r"\[ebp\s*-\s*(0x[0-9a-f]+|\d+)\]")
EBP_POS_RE = re.compile(r"\[ebp\s*\+\s*(0x[0-9a-f]+|\d+)\]")


def _parse_imm(s: str):
    if IMM_RE.fullmatch(s):
        return int(s, 0)
    return None


def _parse_ebp(s: str):
    m = EBP_OFF_RE.search(s)
    if m:
        return -int(m.group(1), 0)
    m = EBP_POS_RE.search(s)
    if m:
        return int(m.group(1), 0)
    return None


def _sym_of(ins, call_sym, imp):
    if ins.mnemonic in ("call", "jmp"):
        op = ins.op_str
        if op.startswith("0x"):
            return call_sym.get(int(op, 16), "")
        if op.startswith("dword ptr [0x"):
            return imp.get(int(op[len("dword ptr ["):-1], 16), "")
    return ""


def ecx_imm_before(pe, va, back=20):
    """Exact `mov ecx, imm32` (`B9 imm32`) immediately before va, falling back to
    reverse-sweep disassembly (starting near va to avoid early-sync misreads)."""
    base = pe.OPTIONAL_HEADER.ImageBase
    b5 = pe.get_data(va - 5 - base, 5)
    if len(b5) == 5 and b5[0] == 0xB9:
        return struct.unpack("<I", b5[1:5])[0]
    for st in range(va - 5, va - back - 1, -1):
        x = list(ve._MD.disasm(pe.get_data(st - base, va + 6 - st), st))
        k = next((j for j, i in enumerate(x) if i.address == va), None)
        if k is not None:
            for i in reversed(x[:k]):
                if i.mnemonic == "mov" and i.op_str.startswith("ecx, 0x"):
                    return int(i.op_str.split(", ")[1], 16)
    return None


def cstr(pe, va):
    try:
        raw = pe.get_data(va - pe.OPTIONAL_HEADER.ImageBase, 160)
        nul = raw.find(b"\0")
        if nul > 0:
            return raw[:nul].decode("latin1")
    except Exception:
        pass
    return None


def extract_complete_xchg_links(pe, starts, call_sym, imp):
    """Extract field_id -> set(slot_id) from BOTH scalar Add(I, G) (CudcIshDbCgXchg
    and UdcIshXchgInfoList) AND all CList<UINT> / CList<USHORT> overloads."""
    base = pe.OPTIONAL_HEADER.ImageBase
    merged = defaultdict(set)

    # 1. Scalar (I, G) overloads of both CudcIshDbCgXchg::Add and UdcIshXchgInfoList::Add
    for pre in (
        "?Add@CudcIshDbCgXchg@@QAEXIGPBVCcgIshCpLayout@@G",
        "?Add@UdcIshXchgInfoList@@QAEXIGPBVCcgIshCpLayout@@G",
    ):
        for va in ve.sites_of(pe, pre):
            a = call_args(pe, va, 80)
            if len(a) >= 2 and a[0] is not None and a[1] is not None:
                merged[a[0]].add(a[1] & 0xFFFF)

    # 2. CList<UINT> / CList<USHORT> overloads (N:M, N:1, 1:M)
    clist_specs = (
        "?Add@CudcIshDbCgXchg@@QAEXABV?$CList@II@@ABV?$CList@GG@@",
        "?Add@CudcIshDbCgXchg@@QAEXABV?$CList@II@@G",
        "?Add@CudcIshDbCgXchg@@QAEXIABV?$CList@GG@@",
        "?Add@UdcIshXchgInfoList@@QAEXABV?$CList@II@@ABV?$CList@GG@@",
        "?Add@UdcIshXchgInfoList@@QAEXABV?$CList@II@@G",
        "?Add@UdcIshXchgInfoList@@QAEXIABV?$CList@GG@@",
    )
    fn_sites = defaultdict(set)
    for pre in clist_specs:
        for va in ve.sites_of(pe, pre):
            k = bisect.bisect_right(starts, va) - 1
            if k >= 0:
                fn_sites[starts[k]].add(va)

    for fn, call_addrs in fn_sites.items():
        k = bisect.bisect_right(starts, fn)
        fn_end = starts[k] if k < len(starts) else fn + 0x4000
        insns = list(ve._MD.disasm(pe.get_data(fn - base, min(fn_end - fn, 0x8000)), fn))
        var_imm = {}
        clist_vals = defaultdict(list)

        for i, ins in enumerate(insns):
            if ins.mnemonic == "mov":
                parts = ins.op_str.split(", ", 1)
                if len(parts) == 2:
                    off = _parse_ebp(parts[0])
                    iv = _parse_imm(parts[1])
                    if off is not None and iv is not None:
                        var_imm[off] = iv
            elif ins.mnemonic == "call":
                va = ins.address
                sym = _sym_of(ins, call_sym, imp)
                if va in call_addrs:
                    pargs = []
                    for j in range(i - 1, max(-1, i - 16), -1):
                        ji = insns[j]
                        if ji.mnemonic == "push":
                            iv = _parse_imm(ji.op_str)
                            if iv is not None:
                                pargs.append(("imm", iv))
                            elif ji.op_str in ("eax", "ebx", "ecx", "edx", "esi", "edi"):
                                found_off = None
                                for m in range(j - 1, max(-1, j - 6), -1):
                                    if insns[m].mnemonic == "lea" and insns[m].op_str.startswith(ji.op_str + ", "):
                                        found_off = _parse_ebp(insns[m].op_str)
                                        break
                                pargs.append(("var", found_off))
                            else:
                                pargs.append(("other", ji.op_str))
                            if len(pargs) >= 2:
                                break
                    if len(pargs) >= 2:
                        a0, a1 = pargs[0], pargs[1]
                        fids = [a0[1]] if a0[0] == "imm" else (list(clist_vals.get(a0[1], [])) if a0[0] == "var" and a0[1] is not None else [])
                        sids = [a1[1] & 0xFFFF] if a1[0] == "imm" else ([x & 0xFFFF for x in clist_vals.get(a1[1], [])] if a1[0] == "var" and a1[1] is not None else [])
                        for fid in fids:
                            for sid in sids:
                                merged[fid].add(sid)
                elif not sym:
                    list_off = None
                    pushed_val = None
                    n_pushes = 0
                    for j in range(i - 1, max(-1, i - 8), -1):
                        ji = insns[j]
                        if ji.mnemonic == "call":
                            break
                        if ji.mnemonic == "lea" and ji.op_str.startswith("ecx, "):
                            list_off = _parse_ebp(ji.op_str)
                        elif ji.mnemonic == "push":
                            n_pushes += 1
                            if n_pushes == 1:
                                iv = _parse_imm(ji.op_str)
                                if iv is not None:
                                    pushed_val = iv
                                elif ji.op_str in ("eax", "ebx", "ecx", "edx", "esi", "edi"):
                                    for m in range(j - 1, max(-1, j - 6), -1):
                                        if insns[m].mnemonic in ("mov", "lea") and insns[m].op_str.startswith(ji.op_str + ", "):
                                            voff = _parse_ebp(insns[m].op_str)
                                            if voff is not None and voff in var_imm:
                                                pushed_val = var_imm[voff]
                                            else:
                                                iv2 = _parse_imm(insns[m].op_str.split(", ", 1)[1])
                                                if iv2 is not None:
                                                    pushed_val = iv2
                                            break
                    if list_off is not None:
                        if n_pushes == 1 and pushed_val is not None:
                            if pushed_val >= 100:          # skip MFC CList(nBlockSize=10) ctor arg
                                clist_vals[list_off].append(pushed_val)
                        elif n_pushes == 0:
                            clist_vals[list_off].clear()   # RemoveAll() / dtor
    return merged


def extract(pe):
    base = pe.OPTIONAL_HEADER.ImageBase
    starts = ve.function_starts(pe)
    thunks, imp = ve._thunks(pe)
    call_sym = {**thunks, **imp}

    # 1. Discover all global Am_Formula objects
    formulas = {}
    for n in [nm for nm in set(imp.values()) if nm.startswith(FORMULA_CTOR)]:
        for va in ve.sites_of(pe, n):
            glob = ecx_imm_before(pe, va)
            a = call_args(pe, va, 30)
            fn, nm = g(a, 0), g(a, 1)
            if glob and fn:
                formulas[glob] = {"fn": fn, "name": cstr(pe, nm) if nm else None}

    call_src, call_tg = ve._call_targets(pe)
    direct_calls_map = {int(s): int(t) for s, t in zip(call_src, call_tg)}

    # 2. Functions containing TO_CONSTRAINT / SET_CONSTRAINT + their 1-hop callers
    to_con_sites = set(ve.sites_of(pe, TO_CONSTRAINT))
    set_con_sites = set(ve.sites_of(pe, SET_CONSTRAINT))
    attach_fns = set()
    for va in to_con_sites | set_con_sites:
        k = bisect.bisect_right(starts, va) - 1
        if k >= 0:
            attach_fns.add(starts[k])

    attach_fn_callers = defaultdict(list)
    for cva, tgt in direct_calls_map.items():
        if tgt in attach_fns:
            k = bisect.bisect_right(starts, cva) - 1
            if k >= 0:
                attach_fn_callers[tgt].append(starts[k])
    fns_to_analyze = set(attach_fns) | {cfn for lst in attach_fn_callers.values() for cfn in lst}

    attachments = defaultdict(list)
    helper_arg_slots = defaultdict(set)
    param_recs = defaultdict(list)

    for fn in sorted(fns_to_analyze):
        k = bisect.bisect_right(starts, fn)
        fn_end = starts[k] if k < len(starts) else fn + 0x4000
        insns = list(ve._MD.disasm(pe.get_data(fn - base, min(fn_end - fn, 0x14000)), fn))

        obj_info = {8: {"slot": None, "path": ["param0"], "kind": "param0", "is_option": False, "_var_off": 8}}
        ptr_to = {}
        list_owner = {}
        reg_obj = {}
        pending_cons = []
        pending_gets = []
        var_attached_recs = defaultdict(list)

        def resolve_var_info(off):
            seen = set()
            while off in ptr_to and off not in seen:
                seen.add(off)
                off = ptr_to[off]
            return obj_info.get(off), off

        def get_ecx_info(idx):
            for j in range(idx - 1, max(-1, idx - 12), -1):
                ji = insns[j]
                if ji.mnemonic == "call":
                    if j + 1 < idx and insns[j + 1].mnemonic == "mov" and insns[j + 1].op_str == "ecx, eax":
                        return reg_obj.get("eax"), None
                    break
                if ji.mnemonic == "lea" and ji.op_str.startswith("ecx, "):
                    off = _parse_ebp(ji.op_str)
                    if off is not None:
                        return resolve_var_info(off)
                if ji.mnemonic == "mov" and ji.op_str.startswith("ecx, "):
                    src = ji.op_str.split(", ", 1)[1]
                    if src == "eax":
                        return reg_obj.get("eax"), None
                    off = _parse_ebp(src)
                    if off is not None:
                        return resolve_var_info(off)
                    iv = _parse_imm(src)
                    if iv is not None:
                        return {"slot": None, "path": [f"glob:{iv:#x}"], "kind": "global", "is_option": False}, None
            return reg_obj.get("ecx"), None

        for i, ins in enumerate(insns):
            mn, op = ins.mnemonic, ins.op_str

            # MSVC `push <slot_imm>; lea reg, [ebp - ret_off]; push reg` for nested Get_Part/Get_Object
            if mn == "push" and i >= 2 and op in ("eax", "ebx", "ecx", "edx", "esi", "edi"):
                p1, p2 = insns[i - 1], insns[i - 2]
                if p1.mnemonic == "lea" and p1.op_str.startswith(op + ", ") and p2.mnemonic == "push":
                    ret_off = _parse_ebp(p1.op_str)
                    sv = _parse_imm(p2.op_str)
                    if ret_off is not None and ret_off < 0 and sv is not None and 0x100 <= sv <= 0xFFFF:
                        pending_gets.append((sv & 0xFFFF, ret_off))

            if mn == "mov":
                parts = op.split(", ", 1)
                if len(parts) == 2:
                    dst, src = parts
                    doff, soff = _parse_ebp(dst), _parse_ebp(src)
                    if doff is not None and src in ("eax", "ecx", "edx"):
                        ro = reg_obj.get(src)
                        if isinstance(ro, dict) and ro.get("_var_off") is not None:
                            ptr_to[doff] = ro["_var_off"]
                        elif isinstance(ro, dict):
                            obj_info[doff] = ro
                    elif dst in ("eax", "ecx", "edx") and soff is not None:
                        info, _ = resolve_var_info(soff)
                        if info is not None:
                            reg_obj[dst] = info
                    elif dst in ("eax", "ecx", "edx") and src in ("eax", "ecx", "edx") and src in reg_obj:
                        reg_obj[dst] = reg_obj[src]
            elif mn == "lea":
                parts = op.split(", ", 1)
                if len(parts) == 2:
                    dst, src = parts
                    soff = _parse_ebp(src)
                    if dst in ("eax", "ebx", "ecx", "edx", "esi", "edi") and soff is not None:
                        info, roff = resolve_var_info(soff)
                        reg_obj[dst] = info if info is not None else {
                            "slot": None, "path": [], "_var_off": roff, "kind": "var", "is_option": False
                        }

            if mn != "call":
                continue

            va = ins.address
            sym = _sym_of(ins, call_sym, imp)

            # 1-hop inter-procedural caller argument tracking
            if not sym and va in direct_calls_map:
                tgt = direct_calls_map[va]
                if tgt in attach_fns:
                    for j in range(i - 1, max(-1, i - 6), -1):
                        if insns[j].mnemonic == "push":
                            rname = insns[j].op_str
                            if rname in ("eax", "ebx", "ecx", "edx", "esi", "edi"):
                                aoff = None
                                for m in range(j - 1, max(-1, j - 4), -1):
                                    if insns[m].mnemonic in ("lea", "mov") and insns[m].op_str.startswith(rname + ", "):
                                        aoff = _parse_ebp(insns[m].op_str)
                                        break
                                if aoff is not None:
                                    ainfo, _ = resolve_var_info(aoff)
                                    if ainfo and ainfo.get("slot") is not None:
                                        helper_arg_slots[tgt].add(ainfo["slot"])
                            break
                continue

            if not sym:
                continue

            if sym == TO_CONSTRAINT:
                glob = ecx_imm_before(pe, va)
                if glob in formulas:
                    prop = None
                    if i + 2 < len(insns) and insns[i + 1].mnemonic == "push" and insns[i + 1].op_str == "eax":
                        if insns[i + 2].mnemonic == "push":
                            iv = _parse_imm(insns[i + 2].op_str)
                            if iv is not None:
                                prop = iv & 0xFFFF
                    pending_cons.append({"glob": glob, "prop_slot": prop, "tc_va": va})
                continue

            if sym in ("?Get_Part@Am_Object@@QBE?AV1@G@Z", "?Get_Object@Am_Object@@QBE?AV1@G@Z",
                       "?Get_Sibling@Am_Object@@QBE?AV1@G@Z"):
                slot_val, ret_off = pending_gets.pop() if pending_gets else (None, None)
                if slot_val is None and ret_off is None:
                    pcount = 0
                    for j in range(i - 1, max(-1, i - 10), -1):
                        ji = insns[j]
                        if ji.mnemonic == "push":
                            pcount += 1
                            if pcount == 1:
                                rname = ji.op_str
                                for m in range(j - 1, max(-1, j - 4), -1):
                                    if insns[m].mnemonic == "lea" and insns[m].op_str.startswith(rname + ", "):
                                        ret_off = _parse_ebp(insns[m].op_str)
                                        break
                            elif pcount == 2:
                                iv = _parse_imm(ji.op_str)
                                if iv is not None:
                                    slot_val = iv & 0xFFFF
                                break
                parent_info, _ = get_ecx_info(i)
                parent_path = list(parent_info["path"]) if parent_info and parent_info.get("path") else []
                info = {
                    "slot": slot_val,
                    "path": parent_path + ([slot_val] if slot_val is not None else []),
                    "kind": sym.split("@")[0][1:],
                    "is_option": False,
                    "_var_off": ret_off,
                }
                if ret_off is not None:
                    obj_info[ret_off] = info
                    ptr_to.pop(ret_off, None)
                reg_obj["eax"] = info
                continue

            if sym == "?Get@Am_Object@@QBEABVAm_Value@@G@Z":
                get_slot = None
                for j in range(i - 1, max(-1, i - 6), -1):
                    if insns[j].mnemonic == "push":
                        iv = _parse_imm(insns[j].op_str)
                        if iv is not None:
                            get_slot = iv & 0xFFFF
                        break
                this_info, _ = get_ecx_info(i)
                if get_slot is not None and get_slot >= 0x400:
                    parent_path = list(this_info["path"]) if this_info else []
                    reg_obj["eax"] = {"slot": get_slot, "path": parent_path + [get_slot],
                                      "kind": "Get_slot", "is_option": False}
                elif get_slot == 0x393:
                    reg_obj["eax"] = {
                        "slot": this_info["slot"] if this_info else None,
                        "path": list(this_info["path"]) if this_info else [],
                        "kind": "option_list", "is_option": True,
                        "from_param0": bool(this_info and "param0" in this_info.get("path", [])),
                    }
                elif this_info is not None:
                    reg_obj["eax"] = this_info
                continue

            if sym.startswith(("?GetList@CDbListInfo@@", "?GetFilteredList@CDbListInfo@@")):
                this_info, _ = get_ecx_info(i)
                ret_off = None
                for j in range(i - 1, max(-1, i - 6), -1):
                    if insns[j].mnemonic == "push":
                        rname = insns[j].op_str
                        for m in range(j - 1, max(-1, j - 4), -1):
                            if insns[m].mnemonic == "lea" and insns[m].op_str.startswith(rname + ", "):
                                ret_off = _parse_ebp(insns[m].op_str)
                                break
                        break
                info = {
                    "slot": this_info["slot"] if this_info else None,
                    "path": list(this_info["path"]) if this_info else [],
                    "kind": "option_list", "is_option": True,
                    "from_param0": bool(this_info and "param0" in this_info.get("path", [])),
                    "_var_off": ret_off,
                }
                if ret_off is not None:
                    list_owner[ret_off] = info
                    obj_info[ret_off] = info
                reg_obj["eax"] = info
                continue

            if sym in ("??4Am_Value_List@@QAEAAV0@ABVAm_Value@@@Z", "??0Am_Value_List@@QAE@ABVAm_Value@@@Z",
                       "??4Am_Value_List@@QAEAAV0@ABV0@@Z", "??0Am_Value_List@@QAE@ABV0@@Z"):
                _, dst_off = get_ecx_info(i)
                src_info = None
                for j in range(i - 1, max(-1, i - 6), -1):
                    if insns[j].mnemonic == "push":
                        rname = insns[j].op_str
                        if rname == "eax":
                            src_info = reg_obj.get("eax")
                        elif rname in ("ecx", "edx"):
                            for m in range(j - 1, max(-1, j - 4), -1):
                                if insns[m].mnemonic in ("lea", "mov") and insns[m].op_str.startswith(rname + ", "):
                                    soff = _parse_ebp(insns[m].op_str)
                                    if soff is not None:
                                        src_info = list_owner.get(soff) or resolve_var_info(soff)[0]
                                    break
                        break
                if dst_off is not None and src_info is not None:
                    list_owner[dst_off] = src_info
                continue

            if sym == "?Get@Am_Value_List@@QBEAAVAm_Value@@XZ":
                _, lst_off = get_ecx_info(i)
                lo = list_owner.get(lst_off) if lst_off is not None else None
                if lo is not None:
                    reg_obj["eax"] = {
                        "slot": lo["slot"], "path": list(lo["path"]) + ["option_item"],
                        "kind": "OptionItem", "is_option": True,
                        "from_param0": lo.get("from_param0", False),
                    }
                else:
                    reg_obj["eax"] = {"slot": None, "path": ["list_item"], "kind": "ListItem", "is_option": True}
                continue

            if sym == "?GetRecord@CDbRecSet@@QBE?AVAm_Object@@H@Z":
                ret_off = None
                for j in range(i - 1, max(-1, i - 8), -1):
                    if insns[j].mnemonic == "push":
                        rname = insns[j].op_str
                        for m in range(j - 1, max(-1, j - 4), -1):
                            if insns[m].mnemonic == "lea" and insns[m].op_str.startswith(rname + ", "):
                                ret_off = _parse_ebp(insns[m].op_str)
                                break
                        break
                parent_info, _ = get_ecx_info(i)
                info = {
                    "slot": parent_info["slot"] if parent_info else None,
                    "path": (list(parent_info["path"]) if parent_info else []) + ["rec"],
                    "kind": "GetRecord", "is_option": False, "_var_off": ret_off,
                }
                if ret_off is not None:
                    obj_info[ret_off] = info
                    ptr_to.pop(ret_off, None)
                reg_obj["eax"] = info
                continue

            if sym in ("??4Am_Object@@QAEAAV0@ABV0@@Z", "??0Am_Object@@QAE@ABV0@@Z",
                       "??4Am_Object@@QAEAAV0@ABVAm_Value@@@Z", "??0Am_Object@@QAE@ABVAm_Value@@@Z",
                       "??0CDbListInfo@@QAE@PAVAm_Wrapper@@@Z", "??4CDbListInfo@@QAEAAV0@PAVAm_Wrapper@@@Z",
                       "??0CDbListInfo@@QAE@ABVAm_Value@@@Z", "??4CDbListInfo@@QAEAAV0@ABVAm_Value@@@Z",
                       "??0CDbRecSet@@QAE@PAVAm_Wrapper@@@Z", "??4CDbRecSet@@QAEAAV0@PAVAm_Wrapper@@@Z",
                       "??0CDbRecSet@@QAE@ABVAm_Value@@@Z"):
                _, dst_off = get_ecx_info(i)
                src_info = None
                for j in range(i - 1, max(-1, i - 8), -1):
                    if insns[j].mnemonic == "push":
                        rname = insns[j].op_str
                        if rname == "eax":
                            src_info = reg_obj.get("eax")
                        elif rname in ("ecx", "edx"):
                            for m in range(j - 1, max(-1, j - 4), -1):
                                if insns[m].mnemonic in ("lea", "mov") and insns[m].op_str.startswith(rname + ", "):
                                    soff = _parse_ebp(insns[m].op_str)
                                    if soff is not None:
                                        src_info, _ = resolve_var_info(soff)
                                    break
                            if src_info is None:
                                src_info = reg_obj.get(rname)
                        break
                if dst_off is not None and src_info is not None:
                    copied = dict(src_info)
                    copied["_var_off"] = dst_off
                    obj_info[dst_off] = copied
                    ptr_to.pop(dst_off, None)
                    reg_obj["eax"] = copied
                continue

            if sym == "??BAm_Object@@QBEPAVAm_Wrapper@@XZ":
                this_info, _ = get_ecx_info(i)
                if this_info is not None:
                    reg_obj["eax"] = this_info
                continue

            if sym == "?Add_Part@Am_Object@@QAEAAV1@GV1@_N@Z":
                add_slot = None
                for j in range(i - 1, max(-1, i - 6), -1):
                    if insns[j].mnemonic == "push":
                        iv = _parse_imm(insns[j].op_str)
                        if iv is not None:
                            add_slot = iv & 0xFFFF
                        break
                src_off = None
                for j in range(i - 1, max(-1, i - 14), -1):
                    if _sym_of(insns[j], call_sym, imp) == "??0Am_Object@@QAE@ABV0@@Z":
                        for m in range(j - 1, max(-1, j - 6), -1):
                            if insns[m].mnemonic == "lea":
                                src_off = _parse_ebp(insns[m].op_str)
                                break
                        break
                if add_slot is not None and src_off is not None and src_off in var_attached_recs:
                    for rec in var_attached_recs[src_off]:
                        if rec["owner_slot"] is None:
                            rec["owner_slot"] = add_slot
                            rec["via"] = "Add_Part_backprop"
                this_info, _ = get_ecx_info(i)
                if this_info is not None:
                    reg_obj["eax"] = this_info
                continue

            if sym == SET_CONSTRAINT:
                if not pending_cons:
                    continue
                item = pending_cons.pop()
                this_info, this_off = get_ecx_info(i)
                owner_slot = this_info["slot"] if this_info else None
                owner_path = list(this_info["path"]) if this_info else []
                via = this_info["kind"] if this_info else "unknown"
                is_opt = bool(this_info.get("is_option")) if this_info else False
                from_p0 = bool(this_info and (this_info.get("from_param0") or "param0" in owner_path))
                if owner_slot is None and item["prop_slot"] is not None and item["prop_slot"] >= 0x1000:
                    owner_slot = item["prop_slot"]
                    via = "direct_high_prop_slot"
                rec = {
                    "fn": fn, "prop_slot": item["prop_slot"], "owner_slot": owner_slot,
                    "owner_slots_extra": [], "via": via, "is_option": is_opt, "from_param0": from_p0,
                }
                attachments[item["glob"]].append(rec)
                if this_off is not None:
                    var_attached_recs[this_off].append(rec)
                if owner_slot is None and from_p0:
                    param_recs[fn].append(rec)
                if this_info is not None:
                    reg_obj["eax"] = this_info
                continue

            if sym.startswith(("?Set@Am_Object@@QAEAAV1@", "?Set_Single_Constraint_Mode@Am_Object@@QAEAAV1@",
                               "?Set_Inherit_Rule@Am_Object@@QAEAAV1@")):
                this_info, _ = get_ecx_info(i)
                if this_info is not None:
                    reg_obj["eax"] = this_info
                continue

    for callee_fn, recs in param_recs.items():
        cslots = sorted(helper_arg_slots.get(callee_fn, ()))
        if cslots:
            for rec in recs:
                rec["owner_slots_extra"] = cslots

    # 3. CDbRange::Make(..., Am_Formula&, ...)
    range_attachments = defaultdict(list)
    for va in ve.sites_of(pe, CDbRange_MAKE_F):
        k = bisect.bisect_right(starts, va) - 1
        a = call_args(pe, va, 200)
        f_globs = [x for x in a if x in formulas]
        fn_end = starts[k + 1] if k + 1 < len(starts) else va + 240
        fwd = list(ve._MD.disasm(pe.get_data(va - base, min(240, fn_end - va)), va))
        add_slot = None
        for j, x in enumerate(fwd):
            s = _sym_of(x, call_sym, imp)
            if s.startswith("?Add_Part@Am_Object@@") or s.startswith("?Set@Am_Object@@QAEAAV1@GPAVAm_Wrapper"):
                for m in range(j - 1, max(-1, j - 6), -1):
                    if fwd[m].mnemonic == "push":
                        iv = _parse_imm(fwd[m].op_str)
                        if iv is not None and iv >= 0x400:
                            add_slot = iv & 0xFFFF
                            break
                if add_slot is not None:
                    break
        for gl in f_globs:
            range_attachments[gl].append(add_slot)

    # 4. Direct reads & formula-to-formula Am_Formula::operator() call graph
    reads_sites = sorted(v for n in READS for v in ve.sites_of(pe, n))
    op_sites = sorted(ve.sites_of(pe, FORMULA_CALL))
    fn_to_globs = defaultdict(list)
    for gl, f in formulas.items():
        fn_to_globs[f["fn"]].append(gl)

    calls_f = defaultdict(set)
    called_by_f = defaultdict(set)
    for gl, f in formulas.items():
        fn = f["fn"]
        k = bisect.bisect_right(starts, fn)
        end = starts[k] if k < len(starts) else fn + 0x800
        rd = set()
        for s in reads_sites[bisect.bisect_left(reads_sites, fn):bisect.bisect_left(reads_sites, end)]:
            v = g(call_args(pe, s, 40), 1)
            if v is not None:
                rd.add(v & 0xFFFF)
        f["reads"] = sorted(rd)
        for osite in op_sites[bisect.bisect_left(op_sites, fn):bisect.bisect_left(op_sites, end)]:
            callee = ecx_imm_before(pe, osite)
            if callee in formulas:
                calls_f[gl].add(callee)
                called_by_f[callee].add(gl)

    op_outside = defaultdict(int)
    for osite in op_sites:
        callee = ecx_imm_before(pe, osite)
        if callee in formulas:
            k = bisect.bisect_right(starts, osite) - 1
            enclosing = starts[k] if k >= 0 else 0
            if enclosing not in fn_to_globs:
                op_outside[callee] += 1

    # Transitive reads & ancestor reachability
    def transitive_reads(gl):
        seen_f, stack, rds = {gl}, [gl], set(formulas[gl]["reads"])
        while stack:
            cur = stack.pop()
            for ch in calls_f.get(cur, ()):
                if ch not in seen_f:
                    seen_f.add(ch)
                    rds.update(formulas[ch]["reads"])
                    stack.append(ch)
        return sorted(rds)

    def has_attached_ancestor(gl):
        seen, stack = set(), [gl]
        while stack:
            cur = stack.pop()
            for p in called_by_f.get(cur, ()):
                if p not in seen:
                    if attachments.get(p) or range_attachments.get(p):
                        return True
                    seen.add(p)
                    stack.append(p)
        return False

    for gl, f in formulas.items():
        atts = attachments.get(gl, [])
        rngs = [s for s in range_attachments.get(gl, []) if s is not None]
        sets = sorted({a["prop_slot"] for a in atts if a["prop_slot"] is not None})
        owners = set()
        any_non_opt = False
        any_opt = False
        for a in atts:
            if a["owner_slot"] is not None:
                owners.add(a["owner_slot"])
                any_opt = any_opt or a["is_option"]
                any_non_opt = any_non_opt or (not a["is_option"])
            for ex in a.get("owner_slots_extra", ()):
                owners.add(ex)
                any_opt = any_opt or a["is_option"]
                any_non_opt = any_non_opt or (not a["is_option"])
        f["sets"] = sets
        f["owners"] = sorted(owners)
        f["option_only"] = bool(any_opt and not any_non_opt)
        f["range_slots"] = sorted(set(rngs))
        f["is_range_formula"] = bool(range_attachments.get(gl))
        f["transitive_reads"] = transitive_reads(gl)
        f["is_helper_of_attached"] = has_attached_ancestor(gl)
        f["called_outside_formulas"] = op_outside.get(gl, 0) > 0
        f["called_by_any_formula"] = bool(called_by_f.get(gl))

    xchg = extract_complete_xchg_links(pe, starts, call_sym, imp)
    return formulas, xchg


KIND_RE = [
    ("enabled", re.compile(r"enabl|disabl|activ|gray|grey", re.I)),
    ("visible", re.compile(r"visib|hidden|hide|show", re.I)),
    ("range", re.compile(r"range|min|max|limit", re.I)),
    ("list", re.compile(r"list|choice|option", re.I)),
    ("value", re.compile(r"value|default|calc|comput", re.I)),
]


def kind_of(name):
    for k, rx in KIND_RE:
        if name and rx.search(name):
            return k
    return "other"


PROPERTY = {
    0x321: "enabled", 0x320: "valid", 0x322: "editable", 0xfa3: "applicable",
    0x395: "value", 0x394: "value (0x394)", 0x3b1: "max_chars",
    0xfa8: "record_count", 0xfb4: "display_subst", 0xfb5: "dep_trigger",
    0xfb6: "max_records", 0xfb9: "range_valid", 0xfc1: "update_ckr",
    0xfc2: "update_key_id",
}


def main(argv):
    args = list(argv[1:])

    def pop_opt(flag, default):
        if flag in args:
            i = args.index(flag)
            val = args[i + 1]
            del args[i:i + 2]
            return val
        return default

    raw_path = pop_opt("--raw", os.path.join(REPO, "scratch", "fv_raw.json"))
    lay_path = pop_opt("--layout", os.path.join(REPO, "schema", "ui_layout.json"))
    out = pop_opt("-o", os.path.join(REPO, "schema", "field_rules.json"))

    if args:
        exe = args[0]
    else:
        from re_paths import get_binary
        exe = str(get_binary("patport"))

    pe = pefile.PE(exe)
    formulas, xchg = extract(pe)

    fields_of = defaultdict(set)
    if raw_path and os.path.exists(raw_path):
        raw = json.load(open(raw_path, encoding="utf-8"))
        for fid, slots in raw.get("links", {}).items():
            for s in slots:
                fields_of[s].add(int(fid))
    for fid, slots in xchg.items():
        for s in slots:
            fields_of[s].add(int(fid))

    snames, tree_roots = {}, {}
    if lay_path and os.path.exists(lay_path):
        ul = json.load(open(lay_path, encoding="utf-8"))
        snames = {int(k): v for k, v in ul.get("slot_names", {}).items()}
        tree_roots = {n["root_slot"]: n["label"] for n in ul.get("tree", []) if n.get("root_slot")}

    rules, stats = [], Counter()
    for glob, f in sorted(formulas.items()):
        tf = sorted({x for s in f["owners"] for x in fields_of.get(s, ())})
        rf = sorted({x for s in f["reads"] for x in fields_of.get(s, ())})
        trf = sorted({x for s in f["transitive_reads"] for x in fields_of.get(s, ())})
        rtf = sorted({x for s in f["range_slots"] for x in fields_of.get(s, ())})

        if tf:
            cat = "field_option" if f["option_only"] else "field"
        elif f["owners"]:
            cat = "record_or_ui" if any(s in snames or s in tree_roots for s in f["owners"]) else "internal_slot"
        elif f["sets"]:
            cat = "dynamic_owner"
        elif f["is_range_formula"]:
            cat = "range_bound"
        elif f["is_helper_of_attached"]:
            cat = "helper_subformula"
        elif f["called_outside_formulas"]:
            cat = "helper_runtime"
        elif f["called_by_any_formula"]:
            cat = "helper_dead"
        else:
            cat = "dead"

        stats["formulas"] += 1
        stats["attached"] += bool(f["sets"])
        stats["attached to a field"] += bool(tf)
        if f["option_only"] and tf:
            stats["attached to option item"] += 1
        if tf and rf:
            stats["field -> field"] += 1
        if tf and trf:
            stats["field -> field (transitive)"] += 1
        stats[f"category:{cat}"] += 1

        entry = {
            "name": f["name"],
            "kind": kind_of(f["name"]),
            "category": cat,
            "fn": hex(f["fn"]),
            "property": [PROPERTY.get(p, hex(p)) for p in f["sets"]],
            "property_slots": f["sets"],
            "owner_slots": f["owners"],
            "reads_slots": f["reads"],
            "transitive_reads_slots": f["transitive_reads"],
            "target_fields": tf,
            "depends_on_fields": rf,
            "transitive_depends_on_fields": trf,
        }
        if f["option_only"] and tf:
            entry["option_item"] = True
        if f["is_range_formula"]:
            entry["range_target_slots"] = f["range_slots"]
            entry["range_target_fields"] = rtf
        rules.append(entry)

    stats.update(Counter("property:" + p for r in rules if r["target_fields"] for p in r["property"]))
    doc = {
        "_comment": (
            "Constraint formulas: target slot/field re-evaluated from the slots/fields it reads "
            "(tools/field_rules.py). Includes direct & per-option attachments, CDbRange::Make "
            "range-bound formulas, and transitive dependencies via Am_Formula::operator()."
        ),
        "_source": os.path.basename(exe),
        "stats": dict(stats),
        "rules": rules,
    }
    json.dump(doc, open(out, "w", encoding="utf-8"), indent=1)
    print(f"[+] {dict(stats)} -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
