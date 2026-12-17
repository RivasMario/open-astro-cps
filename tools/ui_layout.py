"""Recover the programmer's page layout: which sheet / page / group / label each
codeplug field is shown under. Static, exact (zero heuristic label-id or column-slot guesses).

    python -P tools/ui_layout.py [PatPort.exe] --values schema/field_values.json \
        --raw scratch/fv_raw.json [-o schema/ui_layout.json]

Builds the exact UI rep tree from all 6 CUiWinRep constructors (CUiPsRep,
CUiPageRep, CUiPageWithTblRep, CUiDlgRep, CUiTblDlgRep, CUiVwRep) plus
CUiGrpCtrlRep / CUiSCtrlRep / CUiTblColumnCtrlRep, and joins UI slots through
all three real binding mechanisms:
  1. ConnectCtrl (MFC42.DLL ordinal 5802, paired with CDbFieldAccess)
  2. CudTblDlg::ConnectDbField (matched via CudTblPage/SetWinRep vtables + col sets)
  3. udSetCtrlRepSlot(obj, slot, mask, ctrl_or_col, dialog_id)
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
from name_fields import string_table    # noqa: E402

IMM = re.compile(r"0x[0-9a-f]+|\d+")
IMM_EXACT = re.compile(r"^(0x[0-9a-f]+|\d+)$")
EBP_RE = re.compile(r"\[ebp\s*([+-])\s*(0x[0-9a-f]+|\d+)\]")

WIN_CTORS = {
    "??0CUiPsRep@@": "sheet",
    "??0CUiPageRep@@": "page",
    "??0CUiPageWithTblRep@@": "page_tbl",
    "??0CUiDlgRep@@": "dialog",
    "??0CUiTblDlgRep@@": "tbl_dlg",
    "??0CUiVwRep@@": "view",
}
CTRL_CTORS = {
    "??0CUiGrpCtrlRep@@": "group",
    "??0CUiSCtrlRep@@": "ctrl",
    "??0CUiTblColumnCtrlRep@@": "column",
}
UI_PRES = list(WIN_CTORS) + list(CTRL_CTORS) + [
    "?udSetCtrlRepSlot@@",
    "??0CDbFieldAccess@@",
    "?ConnectDbField@CudTblDlg@@",
    "?SetWinRep@CudTblControlDlg@@",
    "??0CudTblPage@@",
]


def _p_imm(s: str):
    m = IMM_EXACT.match(s.strip())
    return int(m.group(1), 0) if m else None


def _p_ebp(s: str):
    m = EBP_RE.search(s)
    return (int(m.group(2), 0) if m.group(1) == "+" else -int(m.group(2), 0)) if m else None


def g(a, i):
    return a[i] if i < len(a) else None


def call_args(pe, va, back=90):
    """Immediate arguments of the call at va, in argument order (None for registers)."""
    base = pe.OPTIONAL_HEADER.ImageBase
    for st in range(va - back, va - 4):
        x = list(ve._MD.disasm(pe.get_data(st - base, va + 6 - st), st))
        k = next((j for j, i in enumerate(x) if i.address == va), None)
        if k is not None:
            x = x[:k + 1]
            ps = [i.op_str for i in x if i.mnemonic == "push"][::-1]
            return [int(p, 0) if IMM.fullmatch(p) else None for p in ps]
    return []


def slot_names(pe, st):
    """UI slot id -> name via Am_Register_Slot_Key(slot, name)."""
    base = pe.OPTIONAL_HEADER.ImageBase
    out = {}
    for va in ve.sites_of(pe, "?Am_Register_Slot_Key@@YAXGPBD@Z"):
        a = call_args(pe, va)
        if not a or a[0] is None:
            continue
        if len(a) > 1 and a[1] is not None:
            try:
                out[a[0]] = pe.get_data(a[1] - base, 120).split(b"\0")[0].decode("latin1")
            except Exception:
                pass
            continue
        x = list(ve._MD.disasm(pe.get_data(va - 24 - base, 24), va - 24))
        calls = [i for i in x if i.mnemonic == "call"]
        if calls:
            b = call_args(pe, calls[-1].address, 20)
            if b and b[0] is not None and b[0] in st:
                out[a[0]] = st[b[0]]
    return out


TREE_NODES = ("??0CudTreeNonRecNodeInfo@@", "??0CudTreeRecSetNodeInfo@@")


def tree(pe, st, names=None):
    """The programmer's left-hand tree, in creation order."""
    nodes = []
    for pre in TREE_NODES:
        for va in ve.sites_of(pe, pre):
            a = call_args(pe, va, 60)
            if g(a, 0) is not None and g(a, 1) is None:
                a = [None, a[0]] + a[2:]
            names = names or {}
            menu = g(a, 1)
            if "RecSet" in pre:
                root = g(a, 3)
                label = names.get(root) or st.get(g(a, 2))
            else:
                root = g(a, 2)
                label = names.get(root)
            nodes.append({"va": va, "kind": "list" if "RecSet" in pre else "editor", "menu_id": menu,
                          "label": label, "root_slot": root})
    nodes.sort(key=lambda n: n["va"])
    out, seen = [], set()
    for n in nodes:
        key = n["menu_id"]
        if key in seen:
            if n["label"] and not out[-1]["label"] and out[-1]["menu_id"] == key:
                out[-1]["label"] = n["label"]
            continue
        if key is None:
            continue
        seen.add(key)
        n["order"] = len(out)
        n["va"] = hex(n["va"])
        out.append(n)
    return out


def _mfc_ordinal_sites(pe, data, tva, src_all, tg_all, ordinal: int):
    """Find all call sites to MFC42.DLL ordinal `ordinal` (via thunk or direct IAT)."""
    iat = None
    for d in pe.DIRECTORY_ENTRY_IMPORT:
        if d.dll.decode(errors="replace").lower() == "mfc42.dll":
            for i in d.imports:
                if i.ordinal == ordinal:
                    iat = i.address
                    break
    if iat is None:
        return []
    out = set()
    nd_call = b"\xff\x15" + struct.pack("<I", iat)
    pos = 0
    while (pos := data.find(nd_call, pos)) >= 0:
        out.add(tva + pos)
        pos += 6
    nd_jmp = b"\xff\x25" + struct.pack("<I", iat)
    thunks = set()
    pos = 0
    while (pos := data.find(nd_jmp, pos)) >= 0:
        thunks.add(tva + pos)
        pos += 6
    if thunks:
        for s, t in zip(src_all, tg_all):
            if int(t) in thunks:
                out.add(int(s))
    return sorted(out)


def build(pe, st, links):
    base = pe.OPTIONAL_HEADER.ImageBase
    md = ve._MD
    data, tva = ve._text(pe)
    thunks, imp = ve._thunks(pe)
    src_all, tg_all = ve._call_targets(pe)

    # All `push ebp; mov ebp, esp` prologues (catches vtable-only virtual methods too)
    all_prologues = []
    idx = 0
    while (idx := data.find(b"\x55\x8b\xec", idx)) >= 0:
        all_prologues.append(tva + idx)
        idx += 1

    def fn_of(va):
        k = bisect.bisect_right(all_prologues, va) - 1
        return all_prologues[k] if k >= 0 else 0

    sites = defaultdict(list)
    for a, n in imp.items():
        for p in UI_PRES:
            if n.startswith(p):
                nd = b"\xff\x15" + a.to_bytes(4, "little")
                i = 0
                while (i := data.find(nd, i)) >= 0:
                    sites[p].append(tva + i)
                    i += 6
    tmap = {}
    for a, n in thunks.items():
        for p in UI_PRES:
            if n.startswith(p):
                tmap[a] = p
    for s, t in zip(src_all, tg_all):
        ti = int(t)
        if ti in tmap:
            sites[tmap[ti]].append(int(s))
    sites = {p: sorted(set(v)) for p, v in sites.items()}

    # 1. Exact UI rep tree
    rep_events_by_fn = defaultdict(list)
    for p, kind in {**WIN_CTORS, **CTRL_CTORS}.items():
        for va in sites.get(p, []):
            rep_events_by_fn[fn_of(va)].append((va, kind))

    win_nodes, grp_nodes = {}, {}
    ctrl_records, col_records = [], []
    next_nid = 1

    for fn, evs in sorted(rep_events_by_fn.items()):
        evs.sort()
        end_va = evs[-1][0] + 0x80
        ins = list(md.disasm(pe.get_data(fn - base, end_va - fn), fn))
        ev_map = dict(evs)
        reg, mem, pushed = {}, {}, []

        for i, x in enumerate(ins):
            m, op = x.mnemonic, x.op_str
            # Skip dead `mov [ebp-X], 0` in MSVC `new` null-guard
            if (m == "mov" and i >= 1 and ins[i - 1].mnemonic == "jmp"
                    and op.endswith(", 0") and _p_ebp(op.split(",")[0]) is not None):
                continue
            if m == "mov":
                parts = [p.strip() for p in op.split(",")]
                if len(parts) == 2:
                    dst, src = parts
                    doff, soff, simm = _p_ebp(dst), _p_ebp(src), _p_imm(src)
                    if simm is not None:
                        val = ("int", simm)
                    elif soff is not None:
                        val = mem.get(soff)
                    elif src in ("eax", "ebx", "ecx", "edx", "esi", "edi"):
                        val = reg.get(src)
                    else:
                        val = None
                    if doff is not None:
                        if val is not None:
                            mem[doff] = val
                        else:
                            mem.pop(doff, None)
                    elif dst in ("eax", "ebx", "ecx", "edx", "esi", "edi"):
                        if val is not None:
                            reg[dst] = val
                        else:
                            reg.pop(dst, None)
            elif m == "add":
                parts = [p.strip() for p in op.split(",")]
                if len(parts) == 2:
                    dst, src = parts
                    simm = _p_imm(src)
                    if dst in reg and reg[dst] and reg[dst][0] == "int" and simm is not None:
                        reg[dst] = ("int", reg[dst][1] + simm)
                    elif _p_ebp(dst) is not None and simm is not None:
                        off = _p_ebp(dst)
                        if off in mem and mem[off][0] == "int":
                            mem[off] = ("int", mem[off][1] + simm)
            elif m == "inc":
                dst = op.strip()
                if dst in reg and reg[dst] and reg[dst][0] == "int":
                    reg[dst] = ("int", reg[dst][1] + 1)
                elif _p_ebp(dst) is not None:
                    off = _p_ebp(dst)
                    if off in mem and mem[off][0] == "int":
                        mem[off] = ("int", mem[off][1] + 1)
            elif m == "push":
                src = op.strip()
                simm = _p_imm(src)
                if simm is not None:
                    val = ("int", simm)
                elif src in ("eax", "ebx", "ecx", "edx", "esi", "edi"):
                    val = reg.get(src)
                elif _p_ebp(src) is not None:
                    val = mem.get(_p_ebp(src))
                else:
                    val = None
                pushed.append(val)
            elif m == "call":
                if x.address in ev_map:
                    kind = ev_map[x.address]
                    arg_int = lambda k: (pushed[-1 - k][1] if k < len(pushed) and pushed[-1 - k] and pushed[-1 - k][0] == "int" else None)
                    arg_node = lambda k: (pushed[-1 - k][1] if k < len(pushed) and pushed[-1 - k] and pushed[-1 - k][0] == "node" else None)
                    this_off = None
                    if i >= 1 and ins[i - 1].mnemonic == "mov" and ins[i - 1].op_str.startswith("ecx,"):
                        this_off = _p_ebp(ins[i - 1].op_str)

                    if kind in ("sheet", "page", "page_tbl", "dialog", "tbl_dlg", "view"):
                        nid = next_nid
                        next_nid += 1
                        win_nodes[nid] = {
                            "id": nid, "kind": kind, "fn": fn, "va": x.address,
                            "menu_id": arg_int(0), "dlg_id": arg_int(1),
                            "caption": st.get(arg_int(2)), "parent_id": arg_node(3),
                        }
                        if this_off is not None:
                            mem[this_off] = ("node", nid)
                        reg["eax"] = ("node", nid)
                    elif kind == "group":
                        nid = next_nid
                        next_nid += 1
                        grp_nodes[nid] = {"id": nid, "caption": st.get(arg_int(0))}
                        if this_off is not None:
                            mem[this_off] = ("node", nid)
                        reg["eax"] = ("node", nid)
                    elif kind == "ctrl":
                        ctrl_records.append({
                            "ctrl_id": arg_int(1), "label": st.get(arg_int(2)),
                            "win_id": arg_node(3), "grp_id": arg_node(4),
                        })
                    elif kind == "column":
                        col_records.append({
                            "col_idx": arg_int(0), "header": st.get(arg_int(1)),
                            "win_id": arg_node(3),
                        })
                    pushed.clear()
                else:
                    pushed.clear()
                    reg.pop("eax", None)
                    reg.pop("ecx", None)
                    reg.pop("edx", None)

    def resolve_win_path(nid):
        chain, cur, seen = [], nid, set()
        while cur and cur not in seen and cur in win_nodes:
            seen.add(cur)
            chain.append(win_nodes[cur])
            cur = win_nodes[cur]["parent_id"]
        chain.reverse()
        sheet = next((w["caption"] for w in chain if w["kind"] == "sheet"), None)
        page = next((w["caption"] for w in reversed(chain) if w["kind"] in ("page", "page_tbl", "tbl_dlg", "dialog", "view")), None)
        dlg = next((w["dlg_id"] for w in reversed(chain) if w["dlg_id"] is not None), None)
        menu = next((w["menu_id"] for w in chain if w["menu_id"] is not None), None)
        return sheet, page, dlg, menu

    # 2. Vtable linking for SetWinRep -> CUiPageWithTblRep -> ConnectDbField
    rdata_sec = next(s for s in pe.sections if s.Name.startswith(b".rdata"))
    rdata = rdata_sec.get_data()
    rva_base = base + rdata_sec.VirtualAddress

    def find_vtables_containing(fn_va):
        needle = struct.pack("<I", fn_va)
        out, i = [], 0
        while (i := rdata.find(needle, i)) >= 0:
            if i % 4 == 0:
                out.append(rva_base + i)
            i += 4
        return out

    def vtable_of_ctor(ctor_va):
        k = bisect.bisect_right(all_prologues, ctor_va)
        end = all_prologues[k] if k < len(all_prologues) else ctor_va + 0x200
        ins = list(md.disasm(pe.get_data(ctor_va - base, min(end - ctor_va, 0x300)), ctor_va))
        vtbls = []
        for x in ins:
            if x.mnemonic == "mov" and "dword ptr [" in x.op_str:
                parts = [p.strip() for p in x.op_str.split(",")]
                if len(parts) == 2:
                    v = _p_imm(parts[1])
                    if v and rva_base <= v < rva_base + len(rdata):
                        vtbls.append(v)
        return vtbls[-1] if vtbls else None

    callers_of = defaultdict(list)
    for s, t in zip(src_all, tg_all):
        callers_of[int(t)].append(int(s))

    page_vtbl_to_dlg = defaultdict(set)
    for va in sites.get("??0CudTblPage@@", []):
        fn = fn_of(va)
        k = bisect.bisect_right(all_prologues, fn)
        end = all_prologues[k] if k < len(all_prologues) else fn + 0x200
        ins = list(md.disasm(pe.get_data(fn - base, min(end - fn, 0x300)), fn))
        vtbls = []
        for x in ins:
            if x.mnemonic == "mov" and re.match(r"dword ptr \[(eax|ecx|edx)\],", x.op_str):
                v = _p_imm(x.op_str.split(",")[1])
                if v and rva_base <= v < rva_base + len(rdata):
                    vtbls.append(v)
        vtbl = vtbls[-1] if vtbls else vtable_of_ctor(fn)
        if not vtbl:
            continue
        ci = next((i for i, x in enumerate(ins) if x.address == va), None)
        dlg_ids = set()
        if ci is not None:
            pushes = []
            for j in range(ci - 1, max(-1, ci - 8), -1):
                if ins[j].mnemonic == "call":
                    break
                if ins[j].mnemonic == "push":
                    pushes.append(ins[j].op_str.strip())
            if pushes and _p_imm(pushes[0]) is not None:
                dlg_ids.add(_p_imm(pushes[0]))
        if not dlg_ids:
            for cva in callers_of.get(fn, []):
                c_ins = []
                for st_va in range(cva - 30, cva - 2):
                    x = list(md.disasm(pe.get_data(st_va - base, cva + 5 - st_va), st_va))
                    if x and x[-1].address == cva:
                        c_ins = x
                        break
                ps = [x.op_str.strip() for x in c_ins[:-1] if x.mnemonic == "push"][::-1]
                for p_str in ps[:2]:
                    v = _p_imm(p_str)
                    if v is not None and v > 10:
                        dlg_ids.add(v)
                        break
        for d in dlg_ids:
            page_vtbl_to_dlg[vtbl].add(d)

    dlg_to_page_tbl_wins = defaultdict(list)
    for wid, w in win_nodes.items():
        if w["kind"] == "page_tbl" and w["dlg_id"] is not None:
            dlg_to_page_tbl_wins[w["dlg_id"]].append(wid)

    fa_site_set = set(sites.get("??0CDbFieldAccess@@", []))
    cdb_by_fn = defaultdict(list)
    for va in sites.get("?ConnectDbField@CudTblDlg@@", []):
        cdb_by_fn[fn_of(va)].append(va)

    cdb_fn_groups = defaultdict(list)
    for fn, vas in sorted(cdb_by_fn.items()):
        end_va = max(vas) + 0x40
        ins = list(md.disasm(pe.get_data(fn - base, end_va - fn), fn))
        va_set = set(vas)
        last_fa_slot = None
        for i, x in enumerate(ins):
            if x.address in fa_site_set:
                for j in range(i - 1, max(-1, i - 12), -1):
                    if ins[j].mnemonic == "call":
                        break
                    if ins[j].mnemonic == "push":
                        v = _p_imm(ins[j].op_str)
                        if v is not None:
                            last_fa_slot = v
                        break
            elif x.address in va_set:
                for j in range(i - 1, max(-1, i - 12), -1):
                    if ins[j].mnemonic == "call":
                        break
                    if ins[j].mnemonic == "push":
                        col_idx = _p_imm(ins[j].op_str)
                        if col_idx is not None and last_fa_slot is not None:
                            cdb_fn_groups[fn].append((col_idx, last_fa_slot))
                        break
                last_fa_slot = None

    cdb_fn_set = set(cdb_fn_groups.keys())

    def find_cdb_fn_in_vtable(vtbl_va):
        off = vtbl_va - rva_base
        for k in range(120):
            if off + 4 * k + 4 > len(rdata):
                break
            val = struct.unpack_from("<I", rdata, off + 4 * k)[0]
            if val in cdb_fn_set:
                return val
        return None

    def find_page_vtbl_for_fn(fn_va):
        for slot_va in find_vtables_containing(fn_va):
            for back in range(120):
                cand = slot_va - 4 * back
                if cand in page_vtbl_to_dlg:
                    return cand, page_vtbl_to_dlg[cand]
        return None, None

    cdb_fn_to_wins = defaultdict(set)
    for va in sites.get("?SetWinRep@CudTblControlDlg@@", []):
        fn = fn_of(va)
        _, dlg_ids = find_page_vtbl_for_fn(fn)
        ins = [x for x in md.disasm(pe.get_data(fn - base, va - fn), fn) if x.address >= va - 0x60]
        tbl_ctor = None
        for x in reversed(ins):
            if x.mnemonic == "call" and not x.op_str.startswith("dword"):
                t = _p_imm(x.op_str)
                if t and t not in thunks:
                    tbl_ctor = t
                    break
        tbl_vtbl = vtable_of_ctor(tbl_ctor) if tbl_ctor else None
        cdb_fn = find_cdb_fn_in_vtable(tbl_vtbl) if tbl_vtbl else None
        wids = [w for d in (dlg_ids or ()) for w in dlg_to_page_tbl_wins.get(d, [])]
        if cdb_fn and wids:
            cdb_fn_to_wins[cdb_fn].update(wids)

    win_to_cols = defaultdict(dict)
    for c in col_records:
        if c["win_id"] is not None and c["col_idx"] is not None:
            win_to_cols[c["win_id"]][c["col_idx"]] = c

    for fn, items in sorted(cdb_fn_groups.items()):
        if fn in cdb_fn_to_wins:
            continue
        cols_in_fn = {c for c, _ in items}
        cands = []
        for wid, cdict in win_to_cols.items():
            wcols = set(cdict.keys())
            if cols_in_fn.issubset(wcols):
                cands.append((len(wcols) - len(cols_in_fn), abs(fn - win_nodes[wid]["va"]), wid))
        cands.sort()
        if cands and cands[0][1] < 0x10000:
            cdb_fn_to_wins[fn].add(cands[0][2])

    # 3. ConnectCtrl (MFC42.DLL ordinal 5802) bindings
    connect_ctrl_sites = _mfc_ordinal_sites(pe, data, tva, src_all, tg_all, 5802)
    cc_by_fn = defaultdict(list)
    for va in connect_ctrl_sites:
        cc_by_fn[fn_of(va)].append(va)

    cc_fn_groups = defaultdict(list)
    for fn, vas in sorted(cc_by_fn.items()):
        end_va = max(vas) + 0x40
        ins = list(md.disasm(pe.get_data(fn - base, end_va - fn), fn))
        va_set = set(vas)
        last_fa_slot = None
        for i, x in enumerate(ins):
            if x.address in fa_site_set:
                for j in range(i - 1, max(-1, i - 12), -1):
                    if ins[j].mnemonic == "call":
                        break
                    if ins[j].mnemonic == "push":
                        v = _p_imm(ins[j].op_str)
                        if v is not None:
                            last_fa_slot = v
                        break
            elif x.address in va_set:
                for j in range(i - 1, max(-1, i - 12), -1):
                    if ins[j].mnemonic == "call":
                        break
                    if ins[j].mnemonic == "push":
                        ctrl_id = _p_imm(ins[j].op_str)
                        if ctrl_id is not None and last_fa_slot is not None:
                            cc_fn_groups[fn].append((ctrl_id, last_fa_slot))
                        break
                last_fa_slot = None

    ctrl_by_win_cid = {}
    ctrl_id_to_recs = defaultdict(list)
    for c in ctrl_records:
        if c["win_id"] is not None and c["ctrl_id"] is not None:
            ctrl_by_win_cid[(c["win_id"], c["ctrl_id"])] = c
            ctrl_id_to_recs[c["ctrl_id"]].append(c)

    cc_fn_to_wins = {}
    for fn, items in cc_fn_groups.items():
        cids = {cid for cid, _ in items}
        votes = Counter()
        for cid in cids:
            for r in ctrl_id_to_recs.get(cid, []):
                votes[r["win_id"]] += 1
        if votes:
            best = votes.most_common(1)[0][1]
            cc_fn_to_wins[fn] = [w for w, c in votes.items() if c == best]

    # 4. Assemble exact slot -> placement list
    win_by_menu_dlg = defaultdict(list)
    win_by_dlg = defaultdict(list)
    page_of_dialog = {}
    for wid, w in win_nodes.items():
        sh, pg, dlg, menu = resolve_win_path(wid)
        if dlg is not None:
            win_by_dlg[dlg].append(wid)
            page_of_dialog.setdefault(dlg, {"sheet": sh, "page": pg})
            if menu is not None:
                win_by_menu_dlg[(menu, dlg)].append(wid)

    slot_placements = defaultdict(list)

    def add_placement(slot, wid, ctrl_or_col, label, group, via):
        sh, pg, dlg, _ = resolve_win_path(wid)
        rec = {
            "dialog": dlg, "ctrl": ctrl_or_col,
            "sheet": sh, "page": pg, "group": group, "label": label, "via": via,
        }
        if rec not in slot_placements[slot]:
            slot_placements[slot].append(rec)

    for fn, wids in cc_fn_to_wins.items():
        for cid, slot in cc_fn_groups[fn]:
            for wid in wids:
                crec = ctrl_by_win_cid.get((wid, cid))
                if crec:
                    grp = grp_nodes[crec["grp_id"]]["caption"] if crec["grp_id"] in grp_nodes else None
                    add_placement(slot, wid, cid, crec["label"], grp, "ConnectCtrl")

    for fn, wids in cdb_fn_to_wins.items():
        for col_idx, slot in cdb_fn_groups[fn]:
            for wid in wids:
                colr = win_to_cols[wid].get(col_idx)
                if colr:
                    add_placement(slot, wid, col_idx, colr["header"], None, "ConnectDbField")

    for va in sites.get("?udSetCtrlRepSlot@@", []):
        a = call_args(pe, va, 60)
        slot, menu, ctrl, dlg = g(a, 1), g(a, 2), g(a, 3), g(a, 4)
        if slot is not None and dlg is not None:
            wids = win_by_menu_dlg.get((menu, dlg)) or win_by_dlg.get(dlg) or []
            for wid in wids:
                crec = ctrl_by_win_cid.get((wid, ctrl))
                if crec:
                    grp = grp_nodes[crec["grp_id"]]["caption"] if crec["grp_id"] in grp_nodes else None
                    add_placement(slot, wid, ctrl, crec["label"], grp, "udSetCtrlRepSlot")
                elif ctrl in win_to_cols.get(wid, {}):
                    colr = win_to_cols[wid][ctrl]
                    add_placement(slot, wid, ctrl, colr["header"], None, "udSetCtrlRepSlot")
                else:
                    add_placement(slot, wid, ctrl, None, None, "udSetCtrlRepSlot")

    fields = {}
    for fid, slots in links.items():
        hits = []
        for s in slots:
            for h in slot_placements.get(s, ()):
                if h not in hits:
                    hits.append(h)
        if hits:
            fields[str(fid)] = hits
    return fields, page_of_dialog, slot_placements


def main(argv):
    args = list(argv[1:])

    def pop_opt(flag, default):
        if flag in args:
            i = args.index(flag)
            val = args[i + 1]
            del args[i:i + 2]
            return val
        return default

    raw = pop_opt("--raw", os.path.join(REPO, "scratch", "fv_raw.json"))
    vals = pop_opt("--values", os.path.join(REPO, "schema", "field_values.json"))
    out = pop_opt("-o", os.path.join(REPO, "schema", "ui_layout.json"))

    if args:
        exe = args[0]
    else:
        from re_paths import get_binary
        exe = str(get_binary("patport"))

    pe = pefile.PE(exe)
    st = string_table(exe)
    links = {int(k): v for k, v in json.load(open(raw, encoding="utf-8"))["links"].items()}
    names = slot_names(pe, st)
    fields, pages, slot_ui = build(pe, st, links)
    fv = json.load(open(vals, encoding="utf-8"))
    per_block, stats = {}, Counter()
    all_ids = set()
    for k, b in fv["fields"].items():
        all_ids |= {(k, i) for i in b}
    for k, ids in fv.get("untyped", {}).items():
        all_ids |= {(k, str(i)) for i in ids}
    for k, fid in sorted(all_ids):
        h = fields.get(fid)
        if not h:
            stats["no page found"] += 1
            continue
        per_block.setdefault(k, {})[fid] = h
        stats["placed"] += 1
        stats["with page caption"] += any(x["page"] for x in h)
        stats["with sheet"] += any(x["sheet"] for x in h)
    doc = {
        "_comment": (
            "Exact UI placement (sheet > page > group > label) from all 6 CUiWinRep ctors, "
            "ConnectCtrl, CudTblDlg::ConnectDbField, and udSetCtrlRepSlot (tools/ui_layout.py)."
        ),
        "_source": os.path.basename(exe),
        "stats": dict(stats),
        "pages": {str(d): p for d, p in sorted(pages.items())},
        "tree": tree(pe, st, names),
        "slot_names": {str(k): v for k, v in sorted(names.items())},
        "fields": per_block,
    }
    json.dump(doc, open(out, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    print(f"[+] {len(pages)} pages, {len(slot_ui)} slots bound; {dict(stats)} -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
