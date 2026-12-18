"""schema/field_values.json: allowed values per codeplug field, recovered from the
programmer's own option lists and ranges (tools/patport_value_emu.py ->
tools/build_field_values.py). Keys are block, then field id from block_fields.json."""
import json
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FV = json.load(open(os.path.join(ROOT, "schema", "field_values.json"), encoding="utf-8"))
BF = json.load(open(os.path.join(ROOT, "schema", "block_fields.json"), encoding="utf-8"))["blocks"]
FIELDS = {(k, str(f["id"])): f for k, b in BF.items() for f in b["fields"]}


def val(block, fid):
    return FV["fields"][block][str(fid)]


FVM = json.load(open(os.path.join(ROOT, "schema", "field_values_mobile.json"), encoding="utf-8"))
NOT_TYPED = ("no UI slot", "slot, type not recovered")


def typed(stats):
    return sum(v for k, v in stats.items() if k not in NOT_TYPED and not k.startswith("("))


def test_coverage():
    s = FV["stats"]
    assert typed(s) == 2356                       # 100% of UI-linked fields typed (incl. 22 sibling HPD)
    assert s["list"] == 346 and s["range"] == 382 and s["ref"] == 122
    assert s.get("(ref by name rule)", 0) == 0    # all 122 refs measured (0x0fe6:13658 is bool)
    assert typed(s) + s["no UI slot"] + s.get("slot, type not recovered", 0) == 2534


def test_mobile_coverage():
    s = FVM["stats"]
    assert typed(s) == 2781
    assert s["ref"] == 122 and s["(ref target known)"] == 122
    assert typed(s) + s["no UI slot"] + s.get("slot, type not recovered", 0) == 2972


def test_portable_vs_mobile_values():
    # Same field, different allowed values: mobile keypress durations top out at 750 ms
    # (one nibble), portable at 6200 ms (split over two nibbles).
    p, m = FV["fields"]["0x000a"]["9344"], FVM["fields"]["0x000a"]["9344"]
    assert p["range"]["max"] == 6200 and m["range"]["max"] == 750
    assert FVM["fields"]["0x000a"]["9270"]["options"][0] == "Limited Keypad"
    assert FV["fields"]["0x000a"]["9270"]["options"][0] == "No Keypad"


def test_slot_defaults_are_typed():
    n = sum(1 for b in FV["fields"].values() for v in b.values() if v.get("from") == "slot default")
    assert n == FV["stats"]["(typed from slot default)"] and n > 500
    for b in FV["fields"].values():
        for v in b.values():
            if v.get("from") == "slot default":
                assert v["type"] in ("int", "bool", "string") and "default" in v


def test_every_entry_is_a_known_field():
    for k, b in FV["fields"].items():
        for fid in b:
            assert (k, fid) in FIELDS


def test_lists_are_resolved_labels():
    for k, b in FV["fields"].items():
        for fid, v in b.items():
            if v["type"] == "list":
                assert v["options"], (k, fid)
                assert all(isinstance(o, str) for o in v["options"]), (k, fid)


def test_lists_fit_their_field():
    # Known exceptions: 0x0fe7:11030 (runtime-filtered 2-bit field) and multi-field
    # CList transforms where 2+ flag fields share a single 3- or 5-option UI dropdown.
    expected = {
        ("0x000a", "9243"), ("0x000a", "9415"),
        ("0x0036", "9786"), ("0x0036", "9787"), ("0x0036", "9788"),
        ("0x0036", "9789"), ("0x0036", "9790"), ("0x0036", "9791"),
        ("0x0fbd", "14264"), ("0x0fbd", "14269"), ("0x0fbd", "14274"),
        ("0x0fd0", "11306"), ("0x0fd0", "13406"),
        ("0x0fd5", "10610"),
        ("0x0fe7", "11030"),
        ("0x0ff1", "9611"), ("0x0ff1", "9624"),
        ("0x0ffd", "11538"), ("0x0ffd", "11542"), ("0x0ffd", "11552"),
    }
    over = {
        (k, fid)
        for k, b in FV["fields"].items()
        for fid, v in b.items()
        if v["type"] == "list"
        and (n := FIELDS[(k, fid)].get("nbits"))
        and n < 16
        and "values" not in v
        and len(v["options"]) > 2 ** n
    }
    assert over == expected


@pytest.mark.parametrize("block,fid,options", [
    ("0x000b", 4868, ["English", "Français", "Español", "Português"]),
    ("0x000c", 9425, ["Disabled", "12 hr", "24 hr"]),
    ("0x0fcd", 4651, ["Or", "And"]),
])
def test_known_lists(block, fid, options):
    v = val(block, fid)
    assert v["type"] == "list" and v["options"] == options


@pytest.mark.parametrize("block,fid,rng", [
    ("0x0034", 9524, {"min": 0, "max": 6375, "default": 875, "step": 25}),
    ("0x0ffa", 14433, {"min": 1, "max": 10, "default": 5, "step": 1}),
])
def test_known_ranges(block, fid, rng):
    v = val(block, fid)
    assert v["type"] == "range" and v["range"] == rng


def test_range_steps_fit_field():
    # (max - min) / step stored counts must fit the field's bits
    bad = []
    for k, b in FV["fields"].items():
        for fid, v in b.items():
            if v["type"] != "range":
                continue
            r, n = v["range"], FIELDS[(k, fid)].get("nbits")
            if not n or not isinstance(r["step"], int) or r["step"] <= 0:
                continue
            if not all(isinstance(r[x], int) for x in ("min", "max")):
                continue
            if (r["max"] - r["min"]) // r["step"] >= 2 ** n:
                bad.append((k, fid))
    # The 6 exceptions are 4 split-nibble 0x000a keypress durations, 0x0fc6:11156
    # (multi-field CList transform unpackObtTableFreq), and 0x0fd1:10761
    # (8-bit RFSS ID in union branch #2 sharing the 1..65535 Type II Sys ID range).
    assert set(bad) == {
        ("0x000a", "9308"), ("0x000a", "9344"), ("0x000a", "13324"), ("0x000a", "13325"),
        ("0x0fc6", "11156"), ("0x0fd1", "10761"),
    }, bad


def test_receive_only_personality_is_bool():
    assert val("0x0ffb", 4562)["type"] == "bool"


def test_unlinked_classes():
    # Remaining fields with no UI slot after CList + UdcIshXchgInfoList recovery.
    assert FV["unlinked_classes"] == {"hidden setting": 27, "nested list": 87, "block pointer": 26,
                                      "union container": 33, "count": 5}
    u = FV["unlinked"]
    assert u["0x0018"]["9097"] == "count"            # List Entry Quantity
    assert u["0x000d"]["11513"] == "nested list"     # Zone Chan Text
    assert sum(len(b) for b in u.values()) == 178


def test_reference_targets():
    # All 99 portable refs resolve to measured targets (98 via emulator, 1 dynamic runtime switch).
    v = FV["fields"]["0x0ffa"]["14418"]                 # DVRS Private Call Key Select
    assert v["type"] == "ref" and v["target_slot"] == 19031 and v["target"] == "Secure Multikey"
    assert FV["fields"]["0x0fcb"]["8054"]["target"] == "Zone Channel Assignment"   # Revert Table Zone
    assert FV["fields"]["0x002e"]["3639"]["target"] == "Zone Channel Assignment"   # OTAC Zone 1
    assert FV["fields"]["0x0fe4"]["11660"]["target_slots"] == [20350, 13575]       # Trunking Call ID List
    s = FV["stats"]
    assert s["ref"] == 122 and s["(ref target known)"] == 122
