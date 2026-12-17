"""schema/ui_layout.json: where each field sits in the original programmer's UI
(sheet > page > group > label), recovered statically by tools/ui_layout.py."""
import json
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UL = json.load(open(os.path.join(ROOT, "schema", "ui_layout.json"), encoding="utf-8"))
ULM = json.load(open(os.path.join(ROOT, "schema", "ui_layout_mobile.json"), encoding="utf-8"))
BF = json.load(open(os.path.join(ROOT, "schema", "block_fields.json"), encoding="utf-8"))["blocks"]
NAME = {(k, str(f["id"])): f.get("name") for k, b in BF.items() for f in b["fields"]}


def test_coverage():
    # Exact UI bindings (ConnectCtrl + CudTblDlg::ConnectDbField + udSetCtrlRepSlot), 0 heuristics.
    assert UL["stats"]["placed"] == 1440 and UL["stats"]["with page caption"] == 1440
    assert UL["stats"]["with sheet"] == 1347
    assert ULM["stats"]["placed"] == 1528 and ULM["stats"]["with page caption"] == 1528


def test_no_bogus_column_slot_or_label_id_heuristics():
    # All placements come from exact binary bindings (every entry has a resolved page caption).
    vias = {h.get("via") for b in UL["fields"].values() for hs in b.values() for h in hs}
    assert "column slot" not in vias and "label id" not in vias
    assert vias <= {"ConnectCtrl", "ConnectDbField", "udSetCtrlRepSlot"}


def test_tree_order():
    labels = [n["label"] for n in UL["tree"]]
    assert labels[0] == "Radio Information" and labels[-1] == "Zone Channel Assignment"
    i = labels.index
    assert i("Conventional Personality") < i("MDC System") < i("ASTRO System") < i("Trunking System") < i("Scan List")
    roots = {n["label"]: n["root_slot"] for n in UL["tree"] if n["kind"] == "list"}
    assert roots["Secure Multikey"] == 19031 and roots["Zone Channel Assignment"] == 7500
    assert sum(1 for n in ULM["tree"] if n["label"] == "Hand Held Control Head") == 11


@pytest.mark.parametrize("block,fid,sheet,page", [
    ("0x000a", 25550, "Radio Wide", "General"),                    # Key Type
    ("0x0fe1", 10675, "Trunking Personality", "Emergency Revert"),  # Revert Talkgroup
    ("0x0ffb", 4501, "Conventional Personality", "ASTRO"),          # Adaptive Power
])
def test_known_placements(block, fid, sheet, page):
    hits = UL["fields"][block][str(fid)]
    assert any(h["sheet"] == sheet and h["page"] == page for h in hits)


def test_menu_items_placed_in_display_and_menu():
    # 0x0016:4313 and 0x0017:10283 are LCD softkey menu items, newly linked via UdcIshXchgInfoList.
    assert any(h["sheet"] == "Display & Menu" and h["page"] == "Menu Items" for h in UL["fields"]["0x0016"]["4313"])
    assert any(h["sheet"] == "Display & Menu" and h["page"] == "Menu Items" for h in UL["fields"]["0x0017"]["10283"])


def test_pages_have_captions():
    caps = [p["page"] for p in UL["pages"].values()]
    assert len(caps) == 241 and sum(1 for c in caps if c) == 210
