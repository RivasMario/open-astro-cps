"""Gates on schema/block_fields.json (emulated PatPort block builders)."""
import json
import os
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tools"))

import check_block_fields as cbf  # noqa: E402

DOC = json.load(open(cbf.SCHEMA, encoding="utf-8"))
BLOCKS = DOC["blocks"]


def test_shape():
    assert len(BLOCKS) == 169
    assert DOC["problems"] == []
    assert sum(len(b["fields"]) for b in BLOCKS.values()) == 2534


@pytest.mark.parametrize("key", sorted(BLOCKS))
def test_no_bit_overlap(key):
    assert cbf.overlaps(BLOCKS[key]) == []


def test_0ffb_byte20_tiles():
    """0x0FFB byte 20: seven fields, 1+1+1+1+1+2+1 bits, MSB 7 down to 0 (hand-checked)."""
    fs = [f for f in BLOCKS["0x0ffb"]["fields"] if f.get("top") and f["byte_off"] == 20]
    got = [(f["id"], f["nbits"], f["msb"]) for f in sorted(fs, key=lambda f: f["ordinal"])]
    assert got == [(4541, 1, 7), (4723, 1, 6), (4692, 1, 5), (4693, 1, 4),
                   (4694, 1, 3), (4607, 2, 2), (4552, 1, 0)]
    bits = sorted(b for f in fs for b in cbf.bits_of(f))
    assert bits == list(range(160, 168))


def test_0ffb_byte21_is_16bit():
    f = next(f for f in BLOCKS["0x0ffb"]["fields"] if f["id"] == 4724)
    assert (f["byte_off"], f["nbits"], f["msb"], f["kind"]) == (21, 16, 7, "num")


def test_0049_head():
    """0x0049 (12-byte Dist ILS Header Block): 8-bit number at byte 12, then 36-char 4-bit BCD string at byte 13."""
    a, b = BLOCKS["0x0049"]["fields"][:2]
    assert BLOCKS["0x0049"]["blk_layouts"][0]["num_cfg_bytes"] == 12
    assert (a["id"], a["kind"], a["byte_off"], a["nbits"], a["msb"]) == (8803, "num", 12, 8, 7)
    assert (b["id"], b["kind"], b["byte_off"], b["char_type"], b["a5"]) == (8908, "str", 13, 4, 36)


def test_extent_fits_fleet_payloads():
    paths = [os.path.join(REPO, "backups", f) for f in cbf.FLEET]
    paths = [p for p in paths if os.path.exists(p)]
    if not paths:
        pytest.skip("fleet backups not present")
    lens = cbf.payload_lengths(paths)
    too_long = {}
    for key, blk in BLOCKS.items():
        seen = lens.get(int(key, 16))
        if blk["fields"] and seen and cbf.extent_bytes(blk) > min(seen):
            too_long[key] = (cbf.extent_bytes(blk), sorted(seen))
    assert too_long == {}


# --- mobile programmer (PatMobDepot.exe R15) ---------------------------------
MOBILE = json.load(open(os.path.join(REPO, "schema", "block_fields_mobile.json"), encoding="utf-8"))


def test_mobile_shape():
    assert len(MOBILE["blocks"]) == 191
    assert MOBILE["problems"] == []
    assert sum(len(b["fields"]) for b in MOBILE["blocks"].values()) == 2972


@pytest.mark.parametrize("key", sorted(MOBILE["blocks"]))
def test_mobile_no_bit_overlap(key):
    assert cbf.overlaps(MOBILE["blocks"][key]) == []


def test_portable_vs_mobile_diff():
    import diff_block_fields as dbf
    d = dbf.diff(DOC, MOBILE)
    assert (len(d["only_a"]), len(d["only_b"]), len(d["same"]), len(d["changed"])) == (16, 38, 119, 34)
    # Shared fields keep their position, except two that mobile nests in a sub-record
    # in 0x0021 / 0x0023 (byte 18/19 at top level -> byte 0/1 of layout 1).
    moved = {k: v["moved"] for k, v in d["changed"].items() if v["moved"]}
    assert moved == {"0x0021": [4044, 4201], "0x0023": [4044, 4201]}


def test_extraction_is_order_independent():
    """Regression: 0x003c / 0x0fe7 / 0x0ffd came out empty when one emulator was
    reused across blocks; with GetUnionMap() fixed, all union branches are recovered."""
    assert len(BLOCKS["0x003c"]["fields"]) == 100
    assert len(BLOCKS["0x0fe7"]["fields"]) == 111
    assert len(BLOCKS["0x0ffd"]["fields"]) == 34
    assert len(BLOCKS["0x003d"]["fields"]) == 25
    assert len(BLOCKS["0x0fd1"]["fields"]) == 11
    assert len(BLOCKS["0x0fd4"]["fields"]) == 13


def test_field_names():
    """Field id == the programmer's string resource id for its label."""
    named = sum(1 for b in BLOCKS.values() for f in b["fields"] if f.get("name"))
    assert named == 2528
    byname = {(f["byte_off"], f["msb"]): f["name"] for f in BLOCKS["0x0ffb"]["fields"] if f.get("top")}
    assert byname[(5, 7)] == "Receive Only Personality"
    assert byname[(10, 6)] == "Battery Saver"
    assert BLOCKS["0x0ffd"]["fields"][0]["name"] == "Personality Type"
    mnamed = sum(1 for b in MOBILE["blocks"].values() for f in b["fields"] if f.get("name"))
    assert mnamed == 2965
