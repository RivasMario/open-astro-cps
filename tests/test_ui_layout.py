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
    assert UL["stats"]["placed"] == 1116 and UL["stats"]["with sheet"] == 993
    assert ULM["stats"]["placed"] == 1189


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
