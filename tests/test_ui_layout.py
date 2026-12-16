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
    # 1,116 via page bindings and label ids, + 78 as table columns (column's 2nd arg = slot)
    assert UL["stats"]["placed"] == 1194 and UL["stats"]["with sheet"] == 993
    assert ULM["stats"]["placed"] == 1266


def test_table_columns_have_no_guessed_page():
    cols = [h for b in UL["fields"].values() for hs in b.values() for h in hs if h.get("via") == "column slot"]
    assert cols and all(h["page"] is None and h["sheet"] is None for h in cols)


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


def test_label_id_placements_match_field_names():
    # A field's id is its label's string id, so a control placed via its label id
    # must show exactly the field's name.
    n = 0
    for k, b in UL["fields"].items():
        for fid, hits in b.items():
            for h in hits:
                if h.get("via") == "label id" and h.get("label"):
                    n += 1
                    assert h["label"] == NAME[(k, fid)], (k, fid)
    assert n >= 590


def test_pages_have_captions():
    caps = [p["page"] for p in UL["pages"].values()]
    assert len(caps) == 182 and sum(1 for c in caps if c) >= 170
