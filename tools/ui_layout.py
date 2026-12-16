"""Recover the programmer's page layout: which sheet / page / group / label each
codeplug field is shown under. Static: reads immediate arguments of the UI
"rep" constructors, which the programmer builds in code.

    python -P tools/ui_layout.py [PatPort.exe] --values schema/field_values.json \
        --raw scratch/fv_raw.json [-o schema/ui_layout.json]

Constructor arguments (reversed push order = argument order):
  CUiPsRep(?, ?, caption_sid, ?)                      property sheet (an editor window)
  CUiPageRep(?, dialog_id, caption_sid, parent)       page = one dialog resource
  CUiGrpCtrlRep(caption_sid, GRPTYPE, ctrl, win, parent_grp, frame_ctrl)
  CUiSCtrlRep(CTRLTYPE, ctrl, label_sid, win, grp, label_ctrl, ., .)
  CUiTblColumnCtrlRep(col, header_sid, width, win, .) table column
  udSetCtrlRepSlot(obj, slot, mask, ctrl_or_col, dialog_id)  UI slot -> control

field id -> UI slot comes from CudcIshDbCgXchg::Add (field_values.json / raw links).
Captions and labels are the programmer's RT_STRING strings.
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
from name_fields import string_table    # noqa: E402

CTORS = {
    "sheet": "??0CUiPsRep@@",
    "page": "??0CUiPageRep@@",
    "dialog": "??0CUiDlgRep@@",
    "group": "??0CUiGrpCtrlRep@@",
    "ctrl": "??0CUiSCtrlRep@@",
    "column": "??0CUiTblColumnCtrlRep@@",
    "slot": "?udSetCtrlRepSlot@@",
}
IMM = re.compile(r"0x[0-9a-f]+|\d+")


def call_args(pe, va, back=90):
    """Immediate arguments of the call at va, in argument order (None for registers)."""
    base = pe.OPTIONAL_HEADER.ImageBase
    for st in range(va - back, va - 4):
        x = list(ve._MD.disasm(pe.get_data(st - base, va + 6 - st), st))
        # direct `call rel32` is 5 bytes and `call [iat]` 6: cut at the call itself
        k = next((j for j, i in enumerate(x) if i.address == va), None)
        if k is not None:
            x = x[:k + 1]
            ps = [i.op_str for i in x if i.mnemonic == "push"][::-1]
            return [int(p, 0) if IMM.fullmatch(p) else None for p in ps]
    return []


def slot_names(pe, st):
    """UI slot id -> name. `Am_Register_Slot_Key(slot, name)` where name is the
    result of the string-resource helper called just before: push 0; push sid; call."""
    base = pe.OPTIONAL_HEADER.ImageBase
    out = {}
    for va in ve.sites_of(pe, "?Am_Register_Slot_Key@@YAXGPBD@Z"):
        a = call_args(pe, va)
        if not a or a[0] is None:
            continue
        if len(a) > 1 and a[1] is not None:                     # literal char*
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


def ref_targets(pe, names):
    """Reference slot -> target record-set slot (and its name). The target is
    `CDbRecSet(root.Get_Part(slot))` built just before each
    dbRdkSetUpReferenceFromRecordToAnotherRecord(from, to, slot, ., .)."""
    gp = sorted(ve.sites_of(pe, "?Get_Part@Am_Object@@QBE?AV1@G@Z"))
    starts = ve.function_starts(pe)
    out = {}
    for va in ve.sites_of(pe, ve.REF_SETUP):
        slot = g(call_args(pe, va), 2)
        tgt = None
        # Only the Get_Part within 200 bytes counts. Searching the whole function
        # gave wrong targets ("Revert Ag Key Sel" -> Zone Channel Assignment); the
        # real fix is run-time state (Get_Part on the root object), not done yet.
        lo = bisect.bisect_left(gp, va - 200)
        for x in gp[lo:bisect.bisect_left(gp, va)]:
            b = call_args(pe, x, 40)
            if len(b) > 1 and b[1] is not None:
                tgt = b[1]
        if slot is not None:
            out[slot] = {"target_slot": tgt, "target": names.get(tgt), "confidence": "candidate"}
    return out


TREE_NODES = ("??0CudTreeNonRecNodeInfo@@", "??0CudTreeRecSetNodeInfo@@")


def tree(pe, st, names=None):
    """The programmer's left-hand tree, in creation order. Node info constructors:
    CudTreeRecSetNodeInfo(template, menu_id, label_sid, root_slot, ...) for record
    lists (root_slot = the UI slot holding the list), CudTreeNonRecNodeInfo(template,
    menu_id, label_sid, ...) for single-record editors. Two overloads put menu_id
    first; both shapes are normalised here."""
    nodes = []
    for pre in TREE_NODES:
        for va in ve.sites_of(pe, pre):
            a = call_args(pe, va, 60)
            if g(a, 0) is not None and g(a, 1) is None:       # (menu_id, template, ...) overload
                a = [None, a[0]] + a[2:]
            names = names or {}
            menu = g(a, 1)
            if "RecSet" in pre:                 # (template, menu, label_sid, root_slot, ...)
                root = g(a, 3)
                label = names.get(root) or st.get(g(a, 2))
            else:                               # (template, menu, root_slot, ...)
                root = g(a, 2)
                label = names.get(root)         # string ids and slot ids share numbers: names only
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


def extract(pe):
    starts = ve.function_starts(pe)
    events = []
    for kind, pre in CTORS.items():
        for va in ve.sites_of(pe, pre):
            events.append((va, kind, call_args(pe, va)))
    events.sort()
    by_fn = defaultdict(list)
    for va, kind, a in events:
        i = bisect.bisect_right(starts, va) - 1
        by_fn[starts[i] if i >= 0 else 0].append((va, kind, a))
    return by_fn


def g(a, i):
    return a[i] if i < len(a) else None


def build(pe, st, links):
    by_fn = extract(pe)
    page_of_dialog = {}                  # dialog id -> {sheet, page}
    ctrl_label = {}                      # (dialog id, ctrl) -> label
    col_label = {}                       # (dialog id, col) -> header
    group_of_ctrl = {}                   # (dialog id, ctrl) -> group caption
    slot_ui = defaultdict(list)          # slot -> [(dialog id, ctrl)]
    col_slot = defaultdict(list)         # table column's 2nd arg is the UI slot it shows
    by_label = defaultdict(list)         # string id -> placements (a field id IS its label's string id)
    def place(sid, kind, page_dlg, sheet, group, label):
        if sid is None:
            return
        pg = page_of_dialog.get(page_dlg, {}) if page_dlg is not None else {}
        by_label[sid].append({"dialog": page_dlg, "sheet": pg.get("sheet", sheet), "page": pg.get("page"),
                              "group": group, "label": label, "as": kind})
    for fn, evs in by_fn.items():
        sheet = None
        page_dlg = None
        groups = {}                      # ctrl id inside group -> caption
        for va, kind, a in evs:
            if kind == "sheet":
                sheet = st.get(g(a, 2))
            elif kind in ("page", "dialog"):
                page_dlg = g(a, 1)
                if page_dlg is not None:
                    page_of_dialog.setdefault(page_dlg, {"sheet": sheet, "page": st.get(g(a, 2))})
            elif kind == "group":
                cap = st.get(g(a, 0))
                place(g(a, 0), "group", page_dlg, sheet, None, cap)
                for c in (g(a, 2), g(a, 5)):
                    if c is not None:
                        groups[c] = cap
            elif kind == "ctrl":
                ctrl, lab = g(a, 1), st.get(g(a, 2))
                place(g(a, 2), "control", page_dlg, sheet, groups.get(ctrl) or groups.get(g(a, 5)), lab)
                if ctrl is not None and page_dlg is not None:
                    if lab:
                        ctrl_label.setdefault((page_dlg, ctrl), lab)
                    grp = groups.get(ctrl) or groups.get(g(a, 5))
                    if grp:
                        group_of_ctrl.setdefault((page_dlg, ctrl), grp)
            elif kind == "column":
                col, lab = g(a, 0), st.get(g(a, 1))
                if g(a, 1) is not None:
                    # The page in scope is not reliable for tables: one function builds
                    # many tables and the last page seen leaks in (radio-wide settings
                    # came out under "ASTRO Call List"). Record the table only.
                    col_slot[g(a, 1)].append({"dialog": None, "sheet": None, "page": None,
                                              "as": "table column", "table": hex(fn), "column": col})
                place(g(a, 1), "column", page_dlg, sheet, None, lab)
                if col is not None and lab and page_dlg is not None:
                    col_label.setdefault((page_dlg, col), lab)
            elif kind == "slot":
                slot, ctrl, dlg = g(a, 1), g(a, 3), g(a, 4)
                if slot is not None and dlg is not None:
                    slot_ui[slot].append((dlg, ctrl))
    fields = {}
    for fid, slots in links.items():
        hits = []
        for s in slots:
            for dlg, ctrl in slot_ui.get(s, []):
                pg = page_of_dialog.get(dlg, {})
                hits.append({
                    "dialog": dlg, "ctrl": ctrl,
                    "sheet": pg.get("sheet"), "page": pg.get("page"),
                    "group": group_of_ctrl.get((dlg, ctrl)),
                    "label": ctrl_label.get((dlg, ctrl)) or col_label.get((dlg, ctrl)),
                })
        if hits:
            fields[str(fid)] = hits
    for sid, hits in by_label.items():
        if str(sid) not in fields:
            fields[str(sid)] = [dict(h, via="label id") for h in hits]
    for fid, slots in links.items():
        if str(fid) in fields:
            continue
        hits = [dict(h, via="column slot") for s in slots for h in col_slot.get(s, [])]
        if hits:
            fields[str(fid)] = hits
    return fields, page_of_dialog, slot_ui


def main(argv):
    if len(argv) < 2 or argv[1].startswith("-"):
        from re_paths import get_binary
        argv = [argv[0], str(get_binary("patport"))] + argv[1:]
    exe = argv[1]
    raw = argv[argv.index("--raw") + 1] if "--raw" in argv else os.path.join(REPO, "scratch", "fv_raw.json")
    vals = argv[argv.index("--values") + 1] if "--values" in argv else os.path.join(REPO, "schema", "field_values.json")
    out = argv[argv.index("-o") + 1] if "-o" in argv else os.path.join(REPO, "schema", "ui_layout.json")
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
        "_comment": "Where each field appears in the original programmer's UI (tools/ui_layout.py).",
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
