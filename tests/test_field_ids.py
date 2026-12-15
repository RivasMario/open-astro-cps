"""The field-id map derives cleanly from the layout extraction."""
import json
import os
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LAYOUT = os.path.join(REPO, "schema", "block_field_layouts.json")


def have_layout():
    return os.path.exists(LAYOUT)


def test_field_ids_builds_and_splits():
    if not have_layout():
        return  # extraction needs PatPort.exe; skip quietly when absent
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, "ids.json")
        subprocess.run([sys.executable, "-I", os.path.join(REPO, "tools", "build_field_ids.py"),
                        "-o", out], check=True, capture_output=True)
        doc = json.load(open(out, encoding="utf-8"))

    sc = doc["_stats"]
    assert sc["distinct_ids"] == sc["per_block_ids"] + sc["shared_ids"]
    # The two sets must be disjoint, or the split means nothing.
    assert not (set(doc["per_block"]) & set(doc["shared"]))
    # Shared ids are exactly the ones over the limit.
    assert all(v["count"] > doc["shared_limit"] for v in doc["shared"].values())
    assert all(v["count"] <= doc["shared_limit"] for v in doc["per_block"].values())


def test_every_extracted_field_has_an_owner():
    if not have_layout():
        return
    lay = json.load(open(LAYOUT, encoding="utf-8"))
    ids = json.load(open(os.path.join(REPO, "schema", "field_ids.json"), encoding="utf-8"))
    for block, rows in lay["blocks"].items():
        for r in rows:
            assert str(r["offset"]) in ids["per_block"] or str(r["offset"]) in ids["shared"]
            # and the block that used it is recorded
            owner = ids["per_block"].get(str(r["offset"])) or ids["shared"][str(r["offset"])]
            assert block in owner["blocks"]


def test_offsets_are_ids_not_byte_positions():
    """Ids exceed any wire record length, which is why they are not offsets."""
    if not have_layout():
        return
    lay = json.load(open(LAYOUT, encoding="utf-8"))
    # 0x0FFB is a 35-byte wire record; its field ids are far larger.
    ids = [r["offset"] for r in lay["blocks"]["0x0ffb"]]
    assert max(ids) > 35
