"""Tests for the schema-driven codeplug editor API (offline)."""
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402

from open_astro.web.app import REPO_ROOT, app  # noqa: E402

client = TestClient(app)
CPG = "backups/205CFR2930.cpg"
pytestmark = pytest.mark.skipif(not (REPO_ROOT / CPG).exists(), reason="backup absent")
OUT = "exports/edited/_test_editor_api.cpg"


def _flat(rows):
    for r in rows:
        if r["kind"] == "list":
            for e in r["entries"]:
                yield from _flat(e)
        else:
            yield r


def _zone_names(body):
    return [r["value"] for r in _flat(body["fields"]) if r["name"] and "zone name" in r["name"].lower()]


@pytest.fixture(autouse=True)
def _cleanup():
    yield
    f = REPO_ROOT / OUT
    if f.exists():
        f.unlink()


def test_blocks_listing():
    r = client.get("/api/editor/blocks", params={"path": CPG})
    assert r.status_code == 200
    b = r.json()
    assert sum(1 for x in b["blocks"] if x["known"]) > 100
    assert {"tag", "instance", "partition", "length", "known", "field_count", "problems", "label"} <= set(b["blocks"][0])


def test_block_zone_names_editable():
    r = client.get("/api/editor/block", params={"path": CPG, "tag": "0x000d"})
    assert r.status_code == 200
    body = r.json()
    names = [x["value"] for x in _flat(body["fields"]) if x["kind"] == "str"]
    assert "Z1" in names and "Z2" in names
    z = [x for x in _flat(body["fields"]) if x["kind"] == "str" and x["value"] == "Z1"][0]
    assert z["editable"] is True and "info" in z and "placement" in z and "rules" in z


def test_tree():
    r = client.get("/api/editor/tree")
    assert r.status_code == 200 and r.json()["tree"] and r.json()["pages"]


def _z1():
    body = client.get("/api/editor/block", params={"path": CPG, "tag": "0x000d"}).json()
    return [x for x in _flat(body["fields"]) if x["kind"] == "str" and x["value"] == "Z1"][0]


def test_apply_rename_roundtrip():
    z = _z1()
    edit = {"tag": "0x000d", "instance": 0, "field": z["id"], "path": z["path"], "value": "BENCH"}
    r = client.post("/api/editor/apply", json={"path": CPG, "out_path": OUT, "edits": [edit]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["out_path"] == OUT
    assert body["applied"][0]["old"] == "Z1" and body["applied"][0]["new"] == "BENCH"
    r2 = client.get("/api/editor/block", params={"path": OUT, "tag": "0x000d"})
    vals = [x["value"] for x in _flat(r2.json()["fields"]) if x["kind"] == "str"]
    assert "BENCH" in vals and "Z2" in vals


def test_refuse_overwrite_source():
    z = _z1()
    edit = {"tag": "0x000d", "instance": 0, "field": z["id"], "path": z["path"], "value": "X"}
    r = client.post("/api/editor/apply", json={"path": CPG, "out_path": CPG, "edits": [edit]})
    assert r.status_code == 400


def test_refuse_outside_repo_out_path():
    z = _z1()
    edit = {"tag": "0x000d", "instance": 0, "field": z["id"], "path": z["path"], "value": "X"}
    r = client.post("/api/editor/apply", json={"path": CPG, "out_path": "../evil.cpg", "edits": [edit]})
    assert r.status_code == 400


def test_refuse_out_of_range_and_toolong():
    z = _z1()
    r = client.post("/api/editor/apply", json={"path": CPG, "out_path": OUT, "edits": [
        {"tag": "0x000d", "instance": 0, "field": z["id"], "path": z["path"], "value": "A" * 200}]})
    assert r.status_code == 400
    b = client.get("/api/editor/blocks", params={"path": CPG}).json()["blocks"]
    from open_astro.schema import schema, flat as sflat
    sch = schema("portable")
    for blk in b:
        if not blk["known"] or blk["partition"] in ("0x82", 0x82):
            continue
        body = client.get("/api/editor/block", params={"path": CPG, "tag": blk["tag"], "instance": blk["instance"]}).json()
        for row in _flat(body["fields"]):
            if row["editable"] and row["info"].get("type") == "range" and "bits" in row:
                rg = row["info"]["range"]
                bad = max(rg["max"], (rg["max"] - rg["min"]) / (rg.get("step") or 1)) + 1
                if bad < (1 << row["bits"]):
                    r = client.post("/api/editor/apply", json={"path": CPG, "out_path": OUT, "edits": [
                        {"tag": blk["tag"], "instance": blk["instance"], "field": row["id"],
                         "path": row["path"], "value": int(bad)}]})
                    assert r.status_code == 400
                    return
    pytest.skip("no range field with headroom found")


def test_missing_edit_field_400():
    r = client.post("/api/editor/apply", json={"path": CPG, "out_path": OUT, "edits": [
        {"tag": "0x000d", "instance": 0, "field": 999999, "path": [], "value": 1}]})
    assert r.status_code == 400
