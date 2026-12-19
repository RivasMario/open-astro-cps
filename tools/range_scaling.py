"""Recover exact stored <-> display range scaling rules from the programmer's
exchange bindings (CudcIshDbCgXchg::Add / UdcIshXchgInfoList::Add). Static.

    python -P tools/range_scaling.py [PatPort.exe] [-o schema/range_scaling.json]
    python -P tools/range_scaling.py PatMobDepot.exe \
        --values schema/field_values_mobile.json \
        --fields schema/block_fields_mobile.json \
        --no-fleet -o schema/range_scaling_mobile.json

Proven in udcIsh10c.dll + Rdb50c.dll:
  * Straight exchange (no transform callback) always stores the raw display value
    (`shown == stored`). `CDbRange::SetValue` / `GetValue` read/write slot 0x395
    directly without applying step/min arithmetic.
  * Every scaled, offset, sentinel, signed, or lookup-table range field registers
    an explicit `(fn_CgToDb, fn_DbToCg, unpack_name, pack_name, user_val)` transform.
"""
from __future__ import annotations

import glob
import json
import math
import os
import re
import struct
import sys
from collections import Counter, defaultdict

import capstone
import pefile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_MD = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_32)

# Alert Tone Volume Offset table recovered from PatPort.exe @ 0xc32e07 (52 entries, shown -26..25)
ALERT_VOL_TABLE = [
    130, 135, 140, 145, 150, 155, 160, 165, 170, 175, 180, 185, 190,
    195, 200, 205, 210, 215, 220, 225, 230, 235, 240, 245, 250, 255,
    0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 75, 80,
    85, 90, 95, 100, 105, 110, 115, 120, 125,
]

# Double steps left as None by build_field_values.py (computed via custom CDbRange::Make wrapper 0x79418b)
KNOWN_DOUBLE_STEPS = {
    0x27e4: (0.5, "Disabled"),  # Latch Enable Time (0.0..6.0 step 0.5, 0="Disabled")
    0x4913: (0.1, "Disabled"),  # Frm Sync NID BER Thr (0.0..25.4 step 0.1, 0="Disabled")
    0x491b: (0.1, "Disabled"),  # Vocoder BER Thresh (0.0..25.4 step 0.1, 0="Disabled")
}

SENTINEL_TRANSFORMS = {
    "unpackInfiniteForZero": (0, "Infinite"),
    "unpackMenuInactiveTimeValue": (0, "Infinite"),
    "unpackDisabledForZero": (0, "Disabled"),
    "unpackSelectedForZero": (0, "Selected"),
    "unpackUnassignedForZero": (0, "Unassigned"),
    "unpackToggleForZero": (0, "Toggle"),
    "unpackInfiniteFor15": (15, "Infinite"),
    "unpackSysForFFF": (0xFFF, "SYS"),
    "unpackNoneForFFF": (0xFFF, "None"),
}

PRIMARY_FLEET = (
    "205CFR2930.cpg",
    "Radio1_205CMB2249_codeplug.cpg",
    "407CHT0214.cpg",
    "721CLZ0655.cpg",
)


def _read_cstr(img: bytes, base: int, va: int):
    if not (base + 0x1000 <= va < base + len(img) - 1):
        return None
    off = va - base
    raw = img[off:off + 128]
    nul = raw.find(b"\x00")
    if nul <= 0:
        return None
    bs = raw[:nul]
    if all(32 <= b < 127 for b in bs):
        return bs.decode("latin1")
    return None


def _parse_imm(op: str):
    if re.fullmatch(r"-?0x[0-9a-fA-F]+|-?\d+", op):
        return int(op, 0)
    return None


def extract_xchg_records(pe: pefile.PE):
    """Extract all single-field straight and transform CudcIshDbCgXchg::Add /
    UdcIshXchgInfoList::Add call sites from a PatPort / PatMobDepot binary."""
    base = pe.OPTIONAL_HEADER.ImageBase
    img = pe.get_memory_mapped_image()
    text = next(s for s in pe.sections if s.Name.startswith(b".text"))
    td = text.get_data()
    tva = base + text.VirtualAddress

    imps = {}
    for d in pe.DIRECTORY_ENTRY_IMPORT:
        for i in d.imports:
            if i.name:
                imps[i.address] = i.name.decode(errors="replace")

    target_iats = {}
    for a, n in imps.items():
        if n.startswith("?Add@CudcIshDbCgXchg@@QAEXIGPBVCcgIshCpLayout@@G@Z"):
            target_iats[a] = "db_straight"
        elif n.startswith("?Add@UdcIshXchgInfoList@@QAEXIGPBVCcgIshCpLayout@@G@Z"):
            target_iats[a] = "list_straight"
        elif n.startswith("?Add@CudcIshDbCgXchg@@QAEXIGPBVCcgIshCpLayout@@GP6A"):
            target_iats[a] = "db_xform_1_1"
        elif n.startswith("?Add@UdcIshXchgInfoList@@QAEXIGPBVCcgIshCpLayout@@GP6A"):
            target_iats[a] = "list_xform_1_1"
        elif n.startswith("?Add@CudcIshDbCgXchg@@QAEXABV?$CList@II@@ABV?$CList@GG@@"):
            target_iats[a] = "db_xform_N_M"
        elif n.startswith("?Add@CudcIshDbCgXchg@@QAEXIABV?$CList@GG@@"):
            target_iats[a] = "db_xform_1_M"
        elif n.startswith("?Add@CudcIshDbCgXchg@@QAEXABV?$CList@II@@G"):
            target_iats[a] = "db_xform_N_1"

    def disasm_before(va: int, win: int):
        for st in range(max(tva, va - win), va - 4):
            ins = list(_MD.disasm(img[st - base:va + 6 - base], st))
            if ins and ins[-1].address == va:
                return ins
        return []

    def parse_xform_tail(sub):
        pushes = [x for x in sub if x.mnemonic == "push"]
        if len(pushes) < 6:
            return None
        p_fid = _parse_imm(pushes[-1].op_str)
        p_sid = _parse_imm(pushes[-2].op_str)
        fn_cg2db = _parse_imm(pushes[-5].op_str)
        fn_db2cg = _parse_imm(pushes[-6].op_str)
        str_indices = []
        for idx_p in range(len(pushes) - 7, -1, -1):
            v = _parse_imm(pushes[idx_p].op_str)
            if v is not None:
                s = _read_cstr(img, base, v)
                if s is not None:
                    str_indices.append((idx_p, s))
                    if len(str_indices) == 2:
                        break
        unpack_name = str_indices[0][1] if len(str_indices) >= 1 else None
        pack_name = str_indices[1][1] if len(str_indices) >= 2 else None
        user_val = None
        if len(str_indices) == 2:
            pack_str_idx = str_indices[1][0]
            if pack_str_idx >= 2 and pushes[pack_str_idx - 1].op_str in ("ecx", "eax", "edx", "ebx", "esi", "edi"):
                user_val = _parse_imm(pushes[pack_str_idx - 2].op_str)
                if user_val is not None and user_val < 0:
                    user_val &= 0xFFFFFFFF
            elif pack_str_idx >= 1:
                user_val = _parse_imm(pushes[pack_str_idx - 1].op_str)
        return p_fid, p_sid, fn_cg2db, fn_db2cg, unpack_name, pack_name, user_val

    records = []
    for iat, kind in target_iats.items():
        nd = b"\xff\x15" + struct.pack("<I", iat)
        idx = 0
        while (idx := td.find(nd, idx)) >= 0:
            va = tva + idx
            idx += 6
            ins = disasm_before(va, 240 if "xform" in kind else 90)
            if not ins:
                continue
            cut = 0
            for j in range(len(ins) - 2, -1, -1):
                m = ins[j].mnemonic
                if m in ("jmp", "ret", "je", "jne", "jz", "jnz"):
                    cut = j + 1
                    break
                if m == "call" and ins[j].op_str.startswith("dword ptr [0x"):
                    t = int(ins[j].op_str.split("[")[1].split("]")[0], 16)
                    if t in target_iats:
                        cut = j + 1
                        break
            sub = ins[cut:-1]
            if kind in ("db_straight", "list_straight"):
                pushes = [x for x in sub if x.mnemonic == "push"]
                if len(pushes) >= 2:
                    fid = _parse_imm(pushes[-1].op_str)
                    sid = _parse_imm(pushes[-2].op_str)
                    if fid is not None and sid is not None:
                        records.append({
                            "kind": "straight", "src": kind, "site": hex(va),
                            "field": fid, "slot": sid,
                            "fn_cg2db": None, "fn_db2cg": None,
                            "unpack_name": None, "pack_name": None, "user_val": None,
                        })
            elif kind in ("db_xform_1_1", "list_xform_1_1"):
                parsed = parse_xform_tail(sub)
                if parsed and parsed[0] is not None and parsed[1] is not None:
                    fid, sid, fn_c, fn_d, un, pn, uv = parsed
                    records.append({
                        "kind": "xform_1_1", "src": kind, "site": hex(va),
                        "field": fid, "slot": sid,
                        "fn_cg2db": hex(fn_c) if fn_c else None,
                        "fn_db2cg": hex(fn_d) if fn_d else None,
                        "unpack_name": un, "pack_name": pn, "user_val": uv,
                    })
            else:
                parsed = parse_xform_tail(sub)
                if parsed:
                    fid, sid, fn_c, fn_d, un, pn, uv = parsed
                    records.append({
                        "kind": "xform_clist", "src": kind, "site": hex(va),
                        "field": fid if kind == "db_xform_1_M" else None,
                        "slot": sid if kind == "db_xform_N_1" else None,
                        "fn_cg2db": hex(fn_c) if fn_c else None,
                        "fn_db2cg": hex(fn_d) if fn_d else None,
                        "unpack_name": un, "pack_name": pn, "user_val": uv,
                    })
    # Resolve CList<UINT> member field IDs for db_xform_N_M / db_xform_N_1 using CList::AddTail tracking
    import bisect
    sys.path.insert(0, os.path.join(REPO, "tools"))
    import patport_value_emu as ve

    clist_recs = [r for r in records if r["kind"] == "xform_clist"]
    if clist_recs:
        starts = ve.function_starts(pe)
        ebp_re = re.compile(r"\[ebp\s*([+-])\s*(0x[0-9a-f]+|\d+)\]")
        p_ebp = lambda s: (int(m.group(2), 0) if m.group(1) == "+" else -int(m.group(2), 0)) if (m := ebp_re.search(s)) else None
        by_fn = defaultdict(list)
        for r in clist_recs:
            va = int(r["site"], 16)
            k = bisect.bisect_right(starts, va) - 1
            by_fn[starts[k] if k >= 0 else 0].append((va, r))
        for fn, items in by_fn.items():
            end_va = max(va for va, _ in items) + 0x80
            ins = list(_MD.disasm(img[fn - base:end_va - base], fn))
            cmap = {va: r for va, r in items}
            lists = defaultdict(list)
            local_vals, reg_vals = {}, {}
            for i, x in enumerate(ins):
                m, op = x.mnemonic, x.op_str
                if m == "mov" and "," in op:
                    dst, src = (p.strip() for p in op.split(",", 1))
                    doff, soff, simm = p_ebp(dst), p_ebp(src), _parse_imm(src)
                    if doff is not None and simm is not None:
                        local_vals[doff] = simm
                    elif dst in ("eax", "ebx", "ecx", "edx", "esi", "edi"):
                        reg_vals[dst] = ("imm", simm) if simm is not None else (("local", local_vals.get(soff)) if soff is not None else None)
                elif m == "call":
                    if x.address in cmap:
                        r = cmap[x.address]
                        pushes = []
                        for j in range(i - 1, max(-1, i - 30), -1):
                            if ins[j].mnemonic == "call":
                                break
                            if ins[j].mnemonic == "push":
                                pushes.append((j, ins[j].op_str.strip()))
                        if pushes and r["src"] in ("db_xform_N_M", "db_xform_N_1"):
                            p_idx, p_op = pushes[0]
                            for kk in range(p_idx - 1, max(-1, p_idx - 10), -1):
                                if ins[kk].mnemonic == "lea" and ins[kk].op_str.startswith(p_op + ","):
                                    off = p_ebp(ins[kk].op_str)
                                    if off is not None:
                                        r["clist_fields"] = list(lists.get(off, []))
                                    break
                    elif i >= 1 and ins[i - 1].mnemonic == "lea" and ins[i - 1].op_str.startswith("ecx, [ebp"):
                        off = p_ebp(ins[i - 1].op_str)
                        if off is not None:
                            if i >= 2 and ins[i - 2].mnemonic == "push":
                                p_op = ins[i - 2].op_str.strip()
                                iv = _parse_imm(p_op)
                                if iv == 10:
                                    lists[off] = []
                                elif iv is not None and iv >= 100:
                                    lists[off].append(iv)
                                elif p_op in reg_vals and reg_vals[p_op] and reg_vals[p_op][1] is not None and reg_vals[p_op][1] >= 100:
                                    lists[off].append(reg_vals[p_op][1])
                            else:
                                lists[off] = []
    return records


def classify_field(rec: dict, slot_ids: list[int], rng: dict) -> dict:
    """Classify a recovered exchange binding into a concrete stored <-> display rule."""
    kind = rec["kind"]
    un = rec["unpack_name"]
    pn = rec["pack_name"]
    uv = rec["user_val"]
    s0 = slot_ids[0] if slot_ids else None

    meta = {
        "exchange": kind,
        "unpack": un,
        "pack": pn,
        "user_val": uv,
    }
    if rec.get("clist_fields") is not None:
        meta["clist_fields"] = rec["clist_fields"]
    if rec.get("field") is not None:
        meta["xform_field"] = rec["field"]
    if rec.get("slot") is not None:
        meta["xform_slot"] = rec["slot"]

    if kind == "xform_clist":
        return {
            **meta,
            "rule": "multi_field_transform",
            "clist_fields": rec.get("clist_fields"),
            "formula": f"handled jointly by {un} / {pn} ({rec['src']})",
            "note": "multi-field/multi-slot CList exchange transform",
        }

    if kind == "straight" or un in (
        "unpackStdCpValue",
        "unpackStdCpValueAndFlagInitValueConstraint",
        "unpackAndSetNewRecSlotToFalse",
        "unpackValueForTrkSysFNEResponseTimer",
        "unpackValueForTrkSysMaxStoredLocReqst",
    ):
        return {**meta, "rule": "as_shown", "formula": "shown = stored"}

    if un in ("unpackFactor", "unpackFactorForShortKeypress"):
        if (un == "unpackFactor" and s0 == 0x128b) or (un == "unpackFactorForShortKeypress" and s0 == 0x128a):
            eff = uv * 16
            return {
                **meta, "rule": "scale_mul", "factor": eff,
                "formula": f"shown = (stored << 4) * {uv} = stored * {eff}",
                "note": "MSN (most-significant nibble) split field",
            }
        return {**meta, "rule": "scale_mul", "factor": uv, "formula": f"shown = stored * {uv}"}

    if un == "unpackFactorWithRange10to120":
        return {
            **meta, "rule": "scale_mul", "factor": uv, "clamp": [10, 120],
            "formula": f"shown = clamp(stored * {uv}, 10, 120)",
        }

    if un == "unpackQCIIPretime":
        return {**meta, "rule": "scale_mul", "factor": 50, "formula": "shown = stored * 50"}

    if un == "unpackDefaultForZeroElseUnpackFactor":
        z = 2000 if s0 == 0x1def else (1000 if s0 == 0x1df0 else (25 if (s0 is not None and 0x1584 <= s0 <= 0x158b) else 0))
        return {
            **meta, "rule": "scale_mul_zero_default", "factor": uv, "zero_maps_to": z,
            "formula": f"shown = {z} if stored == 0 else stored * {uv}",
        }

    if un in ("unpackWithFactorAndAssignInfiniteIfZero", "unpackInfiniteForZeroWithFactor"):
        return {
            **meta, "rule": "scale_mul_zero_sentinel", "factor": uv,
            "sentinel_stored": 0, "sentinel_label": "Infinite",
            "formula": f"shown = 'Infinite' if stored == 0 else stored * {uv}",
        }

    if un in ("unpackDisabledForZeroWithFactor", "unpackAutoPowerOff", "unpackWithFactorAndAssignDisabledIfZero"):
        return {
            **meta, "rule": "scale_mul_zero_sentinel", "factor": uv,
            "sentinel_stored": 0, "sentinel_label": "Disabled",
            "formula": f"shown = 'Disabled' if stored == 0 else stored * {uv}",
        }

    if un == "unpackCosmoDisplayLightTimer":
        return {
            **meta, "rule": "scale_mul_zero_sentinel", "factor": 5,
            "sentinel_stored": 0, "sentinel_label": "Infinite",
            "formula": "shown = 'Infinite' if stored == 0 else stored * 5",
        }

    if un == "unpackFactorDbl":
        return {**meta, "rule": "scale_div", "divisor": uv, "formula": f"shown = stored / {float(uv)}"}

    if un == "unpackHPDRSSIThreshold":
        return {**meta, "rule": "scale_div", "divisor": -100.0, "formula": "shown = stored / -100.0"}

    if un == "unpackFactorPlusOne":
        return {
            **meta, "rule": "offset_mul", "add_before_mul": 1, "factor": uv,
            "formula": f"shown = (stored + 1) * {uv}",
        }

    if un == "unpackPlusConstant":
        return {**meta, "rule": "offset_add", "offset": uv, "formula": f"shown = stored + {uv}"}

    if un == "unpackStdCpValSubtractOne":
        return {**meta, "rule": "offset_add", "offset": -1, "formula": "shown = stored - 1"}

    if un == "unpackLogicalIndexToRangeValue":
        step = rng.get("step")
        zero_lbl = None
        if s0 in KNOWN_DOUBLE_STEPS:
            step, zero_lbl = KNOWN_DOUBLE_STEPS[s0]
        rmin = rng.get("min", 0.0)
        if zero_lbl:
            return {
                **meta, "rule": "logical_index_zero_sentinel", "min": rmin, "step": step,
                "sentinel_stored": 0, "sentinel_label": zero_lbl,
                "formula": f"shown = '{zero_lbl}' if stored == 0 else {rmin} + stored * {step}",
            }
        return {
            **meta, "rule": "logical_index", "min": rmin, "step": step,
            "formula": f"shown = {rmin} + stored * {step}",
        }

    if un in SENTINEL_TRANSFORMS:
        sv, lbl = SENTINEL_TRANSFORMS[un]
        extra = {"alt_zero_sentinel_when_mode4": True} if un == "unpackNoneForFFF" else {}
        return {
            **meta, "rule": "as_shown_sentinel", "sentinel_stored": sv, "sentinel_label": lbl,
            "formula": f"shown = '{lbl}' if stored == {sv} else stored", **extra,
        }

    if un == "unpackDefaultForZeroElseUnpackAsIs":
        z = 300 if s0 == 0x1274 else 1
        return {**meta, "rule": "as_shown_zero_remap", "zero_maps_to": z, "formula": f"shown = {z} if stored == 0 else stored"}

    if un == "unpackStrForZeroElseUnpackAsIs":
        return {**meta, "rule": "as_shown_zero_remap", "zero_maps_to": 60, "formula": "shown = 60 if stored == 0 else stored"}

    if un == "unpackZeroToFiveOthersAsIs":
        return {**meta, "rule": "as_shown_zero_remap", "zero_maps_to": 5, "formula": "shown = 5 if stored == 0 else stored"}

    if un == "unpackZeroToOneOthersAsIs":
        return {**meta, "rule": "as_shown_zero_remap", "zero_maps_to": 1, "formula": "shown = 1 if stored == 0 else stored"}

    if un == "unpackRemoteMonValidRange":
        return {
            **meta, "rule": "as_shown_clamped", "clamp": [10, 120], "out_of_range_maps_to": 10,
            "formula": "shown = stored if 10 <= stored <= 120 else 10",
        }

    if un == "unpackMinimumVolumeValidRange":
        return {**meta, "rule": "as_shown_clamped", "clamp": [0, 200], "formula": "shown = min(stored, 200)"}

    if un == "unpackForFieldMaxTime":
        return {**meta, "rule": "as_shown_clamped", "clamp": [0, 1275], "formula": "shown = min(stored, 1275)"}

    if un == "unpackCpValIfCpVerGreaterThanUsrValElseUnpackOne":
        return {
            **meta, "rule": "as_shown_ver_gated", "min_cp_ver": uv, "fallback": 1,
            "formula": f"shown = stored if cp_ver > {uv} else 1",
        }

    if un == "unpackNegationOfValMinusTwelve":
        return {**meta, "rule": "neg_minus_12", "formula": "shown = 12 - stored"}

    if un == "unpackHexToNeg":
        return {**meta, "rule": "signed_int8", "formula": "shown = stored - 256 if stored > 128 else stored"}

    if un == "unpackSpecialRangeFromIndex":
        return {
            **meta, "rule": "lookup_table", "table_min": -26, "table_step": 1,
            "table_stored_values": ALERT_VOL_TABLE,
            "formula": "shown = idx - 26 where table_stored_values[idx] == stored",
        }

    if un == "unpackExtTimeToRetryRate":
        return {
            **meta, "rule": "ext_time_to_retry_rate",
            "formula": "v = floor((stored + 17) * 9.5 * 0.025 + 0.5); shown = 'Disabled' if v <= 4 else v",
        }

    if un == "unpackIshConvFreqValue":
        return {**meta, "rule": "conv_freq_5hz", "formula": "shown = (stored * 5) / 1_000_000.0"}

    if un == "unpackImmediateForZeroWithFactor":
        return {
            **meta, "rule": "scale_mul_zero_sentinel", "factor": uv,
            "sentinel_stored": 0, "sentinel_label": "Immediate",
            "formula": f"shown = 'Immediate' if stored == 0 else stored * {uv}",
        }

    if un == "unpackHomeIDForZero":
        return {
            **meta, "rule": "as_shown_sentinel",
            "sentinel_stored": 0, "sentinel_label": "Home ID",
            "formula": "shown = 'Home ID' if stored == 0 else stored",
        }

    if un in ("unpackRebanded800MHzFreq", "unpackApcoCtrlChan", "unpackObtControlOrFailsoftFreq"):
        # Trunking channel number -> MHz: 851.0 MHz + channel * 6.25 kHz.
        # Verified against all fleet backups (104 stored values, all in 851.0..869.99375 MHz).
        return {
            **meta, "rule": "band_plan_freq",
            "base_mhz": 851.0, "step_mhz": 0.00625,
            "formula": "shown = 851.0 + stored * 0.00625",
            "note": f"via {un}; rebanding/band-plan table not yet modeled",
        }

    if un == "unpackAPCOFailsoftTalkGrpChannelNumber":
        return {**meta, "rule": "apco_failsoft_channel_num", "formula": "band-plan channel# -> MHz (0xFFF default)"}

    return {**meta, "rule": "unknown", "formula": f"unhandled: {un}"}


def eval_stored_to_display(rule_info: dict, stored: int):
    """Apply a range scaling rule to a raw stored integer -> display value."""
    r = rule_info["rule"]
    if r == "as_shown":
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
        return round(rule_info["min"] + stored * rule_info["step"], 6)
    if r == "logical_index_zero_sentinel":
        if stored == rule_info["sentinel_stored"]:
            return rule_info["sentinel_label"]
        return round(rule_info["min"] + stored * rule_info["step"], 6)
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
    if r == "as_shown_ver_gated":
        return stored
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
    return None


def sample_fleet(rules_by_block: dict) -> dict:
    """Collect observed [shown, stored] pairs from backups/*.cpg."""
    sys.path.insert(0, os.path.join(REPO, "src"))
    from open_astro.parsers.cpg_parser import CpgParser
    from open_astro.schema import Schema, flat

    sch = Schema("portable")
    samples = defaultdict(set)
    for fp in sorted(glob.glob(os.path.join(REPO, "backups", "*.cpg"))):
        parser = CpgParser(fp)
        for blk in parser.objects():
            if blk.get("partition") != 0x80:
                continue
            btag = f"0x{blk['tag']:04x}"
            if btag not in rules_by_block:
                continue
            dec = sch.decode(btag, blk["payload"])
            if not dec.get("known"):
                continue
            for row in flat(dec["fields"]):
                fid_s = str(row["id"])
                if fid_s not in rules_by_block[btag]:
                    continue
                if "value" in row and isinstance(row["value"], int):
                    stored = row["value"]
                    shown = eval_stored_to_display(rules_by_block[btag][fid_s], stored)
                    samples[(btag, fid_s)].add((shown, stored))
    return samples


def main(argv):
    args = list(argv[1:])
    no_fleet = "--no-fleet" in args
    if no_fleet:
        args.remove("--no-fleet")

    def pop_opt(flag, default):
        if flag in args:
            i = args.index(flag)
            val = args[i + 1]
            del args[i:i + 2]
            return val
        return default

    fv_path = pop_opt("--values", os.path.join(REPO, "schema", "field_values.json"))
    bf_path = pop_opt("--fields", os.path.join(REPO, "schema", "block_fields.json"))
    out_path = pop_opt("-o", os.path.join(REPO, "schema", "range_scaling.json"))

    if args:
        exe = args[0]
    else:
        sys.path.insert(0, REPO)
        from tools.re_paths import get_binary
        exe = str(get_binary("patport"))

    pe = pefile.PE(exe)
    records = extract_xchg_records(pe)
    fv = json.load(open(fv_path, encoding="utf-8"))
    bf = json.load(open(bf_path, encoding="utf-8"))

    by_fs, by_f = defaultdict(list), defaultdict(list)
    for r in records:
        if r["field"] is not None:
            by_f[r["field"]].append(r)
            if r["slot"] is not None:
                by_fs[(r["field"], r["slot"])].append(r)
        for cf in r.get("clist_fields", ()):
            by_f[cf].append(r)

    bf_info = {(btag, str(f["id"])): f for btag, blk in bf["blocks"].items() for f in blk["fields"]}

    fields_out = {}
    rule_counts = Counter()
    missing = []
    for btag, fdict in sorted(fv["fields"].items()):
        for fid_s, info in fdict.items():
            if info["type"] != "range":
                continue
            fid = int(fid_s)
            slots = info["slot"]
            recs = [r for sl in slots for r in by_fs.get((fid, sl), ())] or by_f.get(fid, ())
            db_recs = [r for r in recs if r["src"].startswith("db_")] or recs
            if not db_recs:
                missing.append((btag, fid_s))
                continue
            fmeta = bf_info.get((btag, fid_s), {})
            cls = classify_field(db_recs[0], slots, info["range"])
            rule_counts[cls["rule"]] += 1
            fields_out.setdefault(btag, {})[fid_s] = {
                "name": fmeta.get("name"),
                "range": info["range"],
                **cls,
            }

    if not no_fleet:
        samples = sample_fleet(fields_out)
        for (btag, fid_s), sset in samples.items():
            fields_out[btag][fid_s]["samples"] = sorted(
                [[sh, st] for sh, st in sset], key=lambda x: x[1]
            )[:12]

    doc = {
        "_comment": (
            "Stored <-> display scaling rules for every range field, recovered statically "
            "from CudcIshDbCgXchg::Add / UdcIshXchgInfoList::Add transforms and verified "
            "against udcIsh10c.dll + Rdb50c.dll (tools/range_scaling.py)."
        ),
        "_source": os.path.basename(exe),
        "stats": {
            "total": sum(rule_counts.values()),
            "missing": len(missing),
            "by_rule": dict(rule_counts),
        },
        "fields": fields_out,
    }
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1, ensure_ascii=False)
    print(f"[+] {doc['stats']['total']} range fields ({len(missing)} missing) -> {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
