"""schema/range_scaling[_mobile].json: stored <-> display scaling rules for
every range field, recovered from CudcIshDbCgXchg::Add / UdcIshXchgInfoList::Add."""
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import range_scaling as rs  # noqa: E402

RS = json.load(open(os.path.join(ROOT, "schema", "range_scaling.json"), encoding="utf-8"))
RSM = json.load(open(os.path.join(ROOT, "schema", "range_scaling_mobile.json"), encoding="utf-8"))
FV = json.load(open(os.path.join(ROOT, "schema", "field_values.json"), encoding="utf-8"))
FVM = json.load(open(os.path.join(ROOT, "schema", "field_values_mobile.json"), encoding="utf-8"))


def test_complete_portable_coverage():
    assert RS["stats"]["missing"] == 0
    assert RS["stats"]["total"] == 376
    assert RS["stats"]["by_rule"].get("unknown", 0) == 0
    expected = {
        (tag, fid)
        for tag, fdict in FV["fields"].items()
        for fid, info in fdict.items()
        if info["type"] == "range"
    }
    got = {(tag, fid) for tag, fdict in RS["fields"].items() for fid in fdict}
    assert got == expected


def test_complete_mobile_coverage():
    assert RSM["stats"]["missing"] == 0
    assert RSM["stats"]["total"] == 420
    assert RSM["stats"]["by_rule"].get("unknown", 0) == 0
    expected = {
        (tag, fid)
        for tag, fdict in FVM["fields"].items()
        for fid, info in fdict.items()
        if info["type"] == "range"
    }
    got = {(tag, fid) for tag, fdict in RSM["fields"].items() for fid in fdict}
    assert got == expected


def test_handoff_examples():
    # 0x0fe6 RFSS Response Time: stored 21 * 25 = 525 (exact default)
    rfss = RS["fields"]["0x0fe6"]["11288"]
    assert rfss["rule"] == "scale_mul" and rfss["factor"] == 25
    assert rs.eval_stored_to_display(rfss, 21) == 525

    # 0x000b Maximum Password Length: stored == shown
    pwd = RS["fields"]["0x000b"]["4843"]
    assert pwd["rule"] == "as_shown"
    assert rs.eval_stored_to_display(pwd, 8) == 8

    # 0x0fa8 ASTRO 25 Data Group ID: stored == shown
    dgid = RS["fields"]["0x0fa8"]["13836"]
    assert dgid["rule"] == "as_shown"
    assert rs.eval_stored_to_display(dgid, 10_000_000) == 10_000_000


def test_special_transforms():
    # Alert Tone Volume Offset lookup table (-26..25)
    atvo = RS["fields"]["0x000a"]["9295"]
    assert atvo["rule"] == "lookup_table"
    assert rs.eval_stored_to_display(atvo, 0) == 0
    assert rs.eval_stored_to_display(atvo, 130) == -26
    assert rs.eval_stored_to_display(atvo, 255) == -1
    assert rs.eval_stored_to_display(atvo, 125) == 25

    # Negation of (stored - 12) => 12 - stored
    fg = next(
        v for b in RS["fields"].values() for v in b.values() if v["rule"] == "neg_minus_12"
    )
    assert rs.eval_stored_to_display(fg, 12) == 0
    assert rs.eval_stored_to_display(fg, 24) == -12
    assert rs.eval_stored_to_display(fg, 0) == 12

    # Signed int8 (Treble/Bass)
    s8 = next(
        v for b in RS["fields"].values() for v in b.values() if v["rule"] == "signed_int8"
    )
    assert rs.eval_stored_to_display(s8, 0) == 0
    assert rs.eval_stored_to_display(s8, 255) == -1
    assert rs.eval_stored_to_display(s8, 224) == -32

    # Logical index with recovered double step & zero sentinel
    li0 = next(
        v for b in RS["fields"].values() for v in b.values()
        if v["rule"] == "logical_index_zero_sentinel"
    )
    assert rs.eval_stored_to_display(li0, 0) == "Disabled"
    assert rs.eval_stored_to_display(li0, 1) == pytest.approx(li0["min"] + li0["step"])


def test_fleet_values_fit_recovered_rules():
    """Every fleet backup range value (excluding unframed 0x0fd1 and Not-Applicable zero-packed
    fields) must evaluate within [min, max] and step alignment."""
    from open_astro.parsers.cpg_parser import CpgParser
    from open_astro.schema import Schema, flat

    fleet = [
        os.path.join(ROOT, "backups", name)
        for name in rs.PRIMARY_FLEET
        if os.path.exists(os.path.join(ROOT, "backups", name))
    ]
    if not fleet:
        pytest.skip("fleet backups not present")

    sch = Schema("portable")
    checked = 0
    bad = []
    for fp in fleet:
        for blk in CpgParser(fp).objects():
            if blk.get("partition") != 0x80:
                continue
            btag = f"0x{blk['tag']:04x}"
            if btag not in RS["fields"] or btag == "0x0fd1":
                continue
            dec = sch.decode(btag, blk["payload"])
            if not dec.get("known"):
                continue
            for row in flat(dec["fields"]):
                fid_s = str(row["id"])
                rinfo = RS["fields"][btag].get(fid_s)
                if not rinfo or "value" not in row or not isinstance(row["value"], int):
                    continue
                stored = row["value"]
                if stored == 0 and rinfo.get("pack") in (
                    "packZeroIfObjNotApplicable", "packOneifInvalid", "packApcoRfssAlsNum"
                ):
                    continue
                shown = rs.eval_stored_to_display(rinfo, stored)
                checked += 1
                if isinstance(shown, (int, float)):
                    rng = rinfo["range"]
                    rmin, rmax = rng.get("min"), rng.get("max")
                    if rmin is not None and rmax is not None:
                        eps = 1e-6 if isinstance(shown, float) or isinstance(rmin, float) else 0
                        if shown < rmin - eps or shown > rmax + eps:
                            bad.append((os.path.basename(fp), btag, fid_s, stored, shown, rng))
    assert checked > 2400
    assert bad == []


def test_schema_to_display_and_to_stored_roundtrip():
    """Verify open_astro.schema.Schema loads range_scaling.json and round-trips display <-> stored."""
    from open_astro.schema import eval_to_display, eval_to_stored, schema

    sch = schema("portable")
    assert sch.to_display(0x0fe6, 11288, 21) == 525
    assert sch.to_stored(0x0fe6, 11288, 525) == 21
    with pytest.raises(ValueError):
        sch.to_stored(0x0fe6, 11288, 510)  # not a multiple of 25

    assert sch.to_display(0x000a, 9295, 130) == -26
    assert sch.to_stored(0x000a, 9295, -26) == 130
    assert sch.to_stored(0x000a, 9295, 25) == 125

    # Sentinel string round-trip
    assert eval_to_display({"rule": "scale_mul_zero_sentinel", "factor": 25, "sentinel_stored": 0, "sentinel_label": "Infinite"}, 0) == "Infinite"
    assert eval_to_stored({"rule": "scale_mul_zero_sentinel", "factor": 25, "sentinel_stored": 0, "sentinel_label": "Infinite"}, "infinite") == 0
    assert eval_to_stored({"rule": "scale_mul_zero_sentinel", "factor": 25, "sentinel_stored": 0, "sentinel_label": "Infinite"}, 250) == 10

    # neg_minus_12 & signed_int8 & offset_mul & offset_add & scale_div & logical_index
    assert eval_to_stored({"rule": "neg_minus_12"}, -12) == 24
    assert eval_to_stored({"rule": "signed_int8"}, -32) == 224
    assert eval_to_stored({"rule": "offset_mul", "add_before_mul": 1, "factor": 25}, 75) == 2
    assert eval_to_stored({"rule": "offset_add", "offset": 1}, 5) == 4
    assert eval_to_stored({"rule": "scale_div", "divisor": 10}, 12.5) == 125
    assert eval_to_stored({"rule": "logical_index_zero_sentinel", "min": 0.0, "step": 0.5, "sentinel_stored": 0, "sentinel_label": "Disabled"}, "Disabled") == 0
    assert eval_to_stored({"rule": "logical_index_zero_sentinel", "min": 0.0, "step": 0.5, "sentinel_stored": 0, "sentinel_label": "Disabled"}, 1.5) == 3

    # set_field(..., display=True) on a real backup block (0x0034:9524 XL Scan Unsquelch Duration, factor 25)
    from open_astro.parsers.cpg_parser import CpgParser
    p = os.path.join(ROOT, "backups", "205CFR2930.cpg")
    if os.path.exists(p):
        objs = [o for o in CpgParser(p).objects() if o["tag"] == 0x0034]
        if objs:
            pl = objs[0]["payload"]
            patched = sch.set_field(0x0034, pl, 9524, 750, display=True)
            dec = sch.decode(0x0034, patched)
            row = next(r for r in dec["fields"] if r["id"] == 9524)
            assert row["value"] == 30 and row["display"] == 750
