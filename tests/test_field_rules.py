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
    assert s["formulas"] == 1791 and s["attached to a field"] == 330 and s["field -> field"] == 130
    assert FRM["stats"]["attached to a field"] == 335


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
    hits = sum(1 for n in en if any(w in n.lower() for w in ("enab", "applic", "avail", "app", "exist", "equip", "is")))
    # 436 of 504 match these words; the other 68 are still conditions
    # ("...GatingConstraint", "...Allowed", "...NotNone")
    assert len(en) == 504 and hits == 436
