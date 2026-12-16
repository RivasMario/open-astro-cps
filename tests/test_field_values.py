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
    assert typed(s) == 1899                       # every UI-linked field
    assert s["list"] == 252 and s["range"] == 290 and s["ref"] == 90
    assert s["(ref by name rule)"] == 51          # rule-based, marked "from": "name rule"
    assert typed(s) + s["no UI slot"] + s.get("slot, type not recovered", 0) == 2106


def test_mobile_coverage():
    s = FVM["stats"]
    assert typed(s) == 2291
    assert typed(s) + s["no UI slot"] + s["slot, type not recovered"] == 2518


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
    # One known exception: 0x0fe7 "Trunking Coverage Type" (2 bits) carries a
    # 5-entry list; the programmer filters it by radio type at run time.
    over = []
    for k, b in FV["fields"].items():
        for fid, v in b.items():
            n = FIELDS[(k, fid)].get("nbits")
            if v["type"] == "list" and n and n < 16 and "values" not in v and len(v["options"]) > 2 ** n:
                over.append((k, fid))
    assert over == [("0x0fe7", "11030")]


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
    # 230 of 234 checkable ranges fit. The 4 exceptions are 0x000a keypress
    # durations stored split across two 4-bit fields (an "MSN" nibble + a low one),
    # so one field's width covers only half the range.
    assert len(bad) == 4 and all(k == "0x000a" for k, _ in bad), bad


def test_receive_only_personality_is_bool():
    assert val("0x0ffb", 4562)["type"] == "bool"


def test_unlinked_classes():
    # Fields with no UI slot, classified by kind and name (rule-based).
    assert FV["unlinked_classes"] == {"hidden setting": 94, "nested list": 77, "block pointer": 19,
                                      "opaque": 12, "count": 5}
    u = FV["unlinked"]
    assert u["0x000c"]["25605"] == "opaque"          # Encrypted Pwd Part 1: copy as-is
    assert u["0x0018"]["9097"] == "count"            # List Entry Quantity
    assert u["0x000d"]["11513"] == "nested list"     # Zone Chan Text
    assert sum(len(b) for b in u.values()) == 207


def test_reference_targets():
    # measured: the emulator follows Get_Part(slot) into the "to" record set
    v = FV["fields"]["0x0ffa"]["14418"]                 # DVRS Private Call Key Select
    assert v["type"] == "ref" and v["target_slot"] == 19031 and v["target"] == "Secure Multikey"
    assert FV["fields"]["0x0fcb"]["8054"]["target"] == "Zone Channel Assignment"   # Revert Table Zone
    s = FV["stats"]
    assert s["(ref target known)"] == 32 and s["(ref target: paired zone)"] == 24
