"""schema/field_rules.json: dependency formulas between fields (enable / valid /
value ...), recovered statically by tools/field_rules.py."""
import json
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FR = json.load(open(os.path.join(ROOT, "schema", "field_rules.json"), encoding="utf-8"))
FRM = json.load(open(os.path.join(ROOT, "schema", "field_rules_mobile.json"), encoding="utf-8"))
BY = {r["name"]: r for r in FR["rules"]}


def test_counts():
    s = FR["stats"]
    assert s["formulas"] == 1791 and s["attached to a field"] == 883
    assert s["field -> field"] == 336 and s["field -> field (transitive)"] == 582
    assert s["attached to option item"] == 65
    assert s["category:range_bound"] == 5 and s.get("category:unresolved", 0) == 0
    assert s["category:dynamic_owner"] == 19
    assert FRM["stats"]["attached to a field"] == 885
    assert FRM["stats"]["field -> field (transitive)"] == 571


@pytest.mark.parametrize("name,prop,target,depends", [
    ("conEMCEquippedExtIsEnabled", "enabled", 14039, 9268),        # Secure Type <- Secure Hardware Equipped
    ("conQCIISysCallFMTWithFreqC", "enabled", 14746, 14740),      # Tone C Frequency <- Call Format
    ("conDVRSIsNotEnabledOrARSModeIsServer", "valid", 14432, 3794),  # ARS Mode <- DVRS Operation Enable
])
def test_known_rules(name, prop, target, depends):
    r = BY[name]
    assert prop in r["property"]
    assert target in r["target_fields"] and depends in r["depends_on_fields"]


def test_enabled_formulas_are_named_like_it():
    # the property naming is from the formulas' own names; check it holds broadly
    en = [r["name"] for r in FR["rules"] if "enabled" in r["property"]]
    hits = sum(1 for n in en if n and any(w in n.lower() for w in ("enab", "applic", "avail", "app", "exist", "equip", "is")))
    assert len(en) == 550 and hits == 476
