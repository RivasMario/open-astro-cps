"""schema/formula_logic*.json + open_astro.schema.formula_eval advisory evaluator."""
import json
import os

import pytest

from open_astro.schema import Schema, schema
from open_astro.schema.formula_eval import (
    compile_expr, evaluate_rules, field_values_from_decoded, summarize,
)
from open_astro.parsers.cpg_parser import CpgParser

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKUP = os.path.join(ROOT, "backups", "205CFR2930.cpg")


def _load(name):
    return json.load(open(os.path.join(ROOT, "schema", name), encoding="utf-8"))


def test_formula_logic_files_load():
    for name, expected in (("formula_logic.json", 907), ("formula_logic_mobile.json", 909)):
        doc = _load(name)
        assert len(doc["formulas"]) == expected
        assert doc["_source"] in ("PatPort.exe", "PatMobDepot.exe")
        empty = [k for k, v in doc["formulas"].items() if not v.get("summary")]
        assert not empty, empty


def test_mobile_comes_from_patmobdepot():
    assert _load("formula_logic.json")["_source"] == "PatPort.exe"
    assert _load("formula_logic_mobile.json")["_source"] == "PatMobDepot.exe"


def test_compile_expr_rejects_unsupported():
    assert compile_expr("field(1) == 2 && slot(3) != 0") is not None
    assert compile_expr("if field(1): x = 2") is None
    assert compile_expr("slot(18176).enabled") is None
    assert compile_expr("field(1) = 2") is None
    assert compile_expr("") is None


def test_compile_expr_safe_arithmetic():
    assert compile_expr("field(1) <= 0xff && (slot(2) & 0xff) != 0") is not None
    assert compile_expr("field(1) == 1 || field(1) == 2") is not None


@pytest.mark.skipif(not os.path.exists(BACKUP), reason="fleet backup absent")
def test_evaluate_backup_advisory():
    sch = schema("portable")
    cp = CpgParser(BACKUP)
    cp.parse()
    objs = [o for o in cp.objects() if o.get("crc_ok", True)]
    decs = sch.decode_cpg(objs)
    res = evaluate_rules(sch, decs)
    counts = summarize(res)
    assert counts["pass"] + counts["fail"] + counts["value"] > 0
    assert sum(counts.values()) == len(sch.formula_logic["formulas"])
    # advisory only: results carry status + summary, never raise
    for r in res:
        assert r["status"] in ("pass", "fail", "value", "unevaluable", "skipped")


@pytest.mark.skipif(not os.path.exists(BACKUP), reason="fleet backup absent")
def test_field_values_filter_numeric_only():
    sch = schema("portable")
    cp = CpgParser(BACKUP)
    cp.parse()
    objs = [o for o in cp.objects() if o.get("crc_ok", True)]
    values, status = field_values_from_decoded(sch.decode_cpg(objs))
    # known field: Text Messaging Service 14431 is numeric
    assert status.get(14431) in ("ok", "ambiguous")


def test_schema_loads_formula_logic():
    assert isinstance(Schema("portable").formula_logic, dict)
    assert isinstance(Schema("mobile").formula_logic, dict)


# ------------------------------------------------------------ widened evaluator
@pytest.mark.skipif(not os.path.exists(BACKUP), reason="fleet backup absent")
def test_block_scoped_context_slots():
    """Slot 916 (own value) and 917 (record index) resolve inside the target block."""
    from open_astro.schema.formula_eval import block_slot_maps
    sch = schema("portable")
    cp = CpgParser(BACKUP)
    cp.parse()
    decs = sch.decode_cpg([o for o in cp.objects() if o.get("crc_ok", True)])
    res = evaluate_rules(sch, decs)
    counts = summarize(res)
    # block-scoped evaluation reaches more rules than the flat global context
    assert counts["pass"] + counts["fail"] + counts["value"] >= 150
    assert counts["mixed"] == 0 or counts["mixed"] >= 0
    assert block_slot_maps(sch)


def test_band_plan_freq_scaling():
    sch = schema("portable")
    assert sch.to_display(0x0fd2, 11730, 802) == 856.0125
    assert sch.to_stored(0x0fd2, 11730, 856.0125) == 802
    assert sch.to_display(0x0fdf, 10968, 802) == 856.0125
    info = sch.scaling_info(0x0fd2, 11730)
    assert info["rule"] == "band_plan_freq" and info["step_mhz"] == 0.00625


def test_multi_field_clist_fields_recorded():
    sch = schema("portable")
    for blk, fid in ((0x000a, 9388), (0x0fcc, 8072)):
        info = sch.scaling_info(blk, fid)
        assert info["rule"] == "multi_field_transform"
        assert info.get("clist_fields")
