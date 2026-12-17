"""Variable-length list add/remove + CFBF v3 `.cpg` rebuild round-trip tests."""
import os

import pytest

from open_astro.parsers.cpg_parser import CpgParser
from open_astro.parsers.cpg_writer import CpgWriter
from open_astro.schema import schema

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_CPG = os.path.join(ROOT, "backups", "205CFR2930.cpg")
pytestmark = pytest.mark.skipif(not os.path.exists(SRC_CPG), reason="fleet backup not present")


def _parse_all(path):
    with CpgParser(path) as cp:
        objs = cp.objects()
        return objs


def test_add_and_remove_zone_cpg_roundtrip(tmp_path):
    """Add a 3rd zone ('Z3') to 0x000D, write resized .cpg via CFBF v3 rebuilder,
    verify all CRCs + untouched streams, then remove 'Z2' and verify again."""
    S = schema("portable")
    orig_objs = _parse_all(SRC_CPG)
    orig_by_key = {(o["tag"], o["instance"]): o["payload"] for o in orig_objs}

    w = CpgWriter(SRC_CPG)
    pl0 = w.get_block_payload(0x000D, 0)
    assert len(pl0) == 42  # 8 + 2 * 17

    # Add 3rd zone and name it "Z3"
    pl1 = S.add_list_entry(0x000D, pl0, 11513)
    assert len(pl1) == 59  # 8 + 3 * 17
    d1 = S.decode(0x000D, pl1)
    zid = d1["fields"][0]["entries"][0][0]["id"]
    pl1 = S.set_field(0x000D, pl1, zid, "Z3", (11513, 2))

    # Default allow_resize=False still refuses
    with pytest.raises(ValueError):
        w.set_block_payload(0x000D, 0, pl1)

    w.set_block_payload(0x000D, 0, pl1, allow_resize=True)
    out1 = str(tmp_path / "added.cpg")
    w.write(out1)

    # Re-parse with CpgParser (verifies OLE2, RC4, headers, CRCs)
    objs1 = _parse_all(out1)
    assert len(objs1) == len(orig_objs)
    for o in objs1:
        assert o.get("crc_ok"), f"CRC failed on 0x{o['tag']:04x}:{o['instance']}"
        k = (o["tag"], o["instance"])
        if k == (0x000D, 0):
            d = S.decode(0x000D, o["payload"])
            lst = next(r for r in d["fields"] if r["kind"] == "list")
            assert [e[0]["value"] for e in lst["entries"]] == ["Z1", "Z2", "Z3"]
        else:
            assert o["payload"] == orig_by_key[k], f"unrelated block changed: {k}"

    # Remove middle entry ("Z2", index 1) and round-trip back to 2 entries
    pl2 = S.remove_list_entry(0x000D, pl1, 11513, 1)
    assert len(pl2) == 42
    w2 = CpgWriter(out1)
    w2.set_block_payload(0x000D, 0, pl2, allow_resize=True)
    out2 = str(tmp_path / "removed.cpg")
    w2.write(out2)

    objs2 = _parse_all(out2)
    z = next(o for o in objs2 if o["tag"] == 0x000D)
    lst2 = next(r for r in S.decode(0x000D, z["payload"])["fields"] if r["kind"] == "list")
    assert [e[0]["value"] for e in lst2["entries"]] == ["Z1", "Z3"]


def test_header_max_leq_enforced():
    S = schema("portable")
    w = CpgWriter(SRC_CPG)
    # Set 0x000D maxLeq (bytes 4..6) equal to current leq (2) and verify overflow is refused
    pl = bytearray(w.get_block_payload(0x000D, 0))
    pl[4:6] = (2).to_bytes(2, "big")
    with pytest.raises(ValueError, match="full"):
        S.add_list_entry(0x000D, bytes(pl), 11513)


def test_header6_and_counted_list_resize():
    S = schema("portable")
    w = CpgWriter(SRC_CPG)

    # header6: 0x0fb2 (6B header + 1 * 4B BCD entry = 10B)
    pl_fb2 = w.get_block_payload(0x0fb2, 0)
    lst_fb2 = next(r for r in S.decode(0x0fb2, pl_fb2)["fields"] if r["kind"] == "list")
    with pytest.raises(ValueError, match="full"):
        S.add_list_entry(0x0fb2, pl_fb2, lst_fb2["id"], max_entries=1)
    pl_fb2_add = S.add_list_entry(0x0fb2, pl_fb2, lst_fb2["id"], entry_bytes=b"\x99\x88\x77\x66", max_entries=5)
    assert len(pl_fb2_add) == len(pl_fb2) + 4
    assert pl_fb2_add[:4] == pl_fb2[:4]  # nextLink preserved
    assert int.from_bytes(pl_fb2_add[4:6], "big") == 2
    pl_fb2_rem = S.remove_list_entry(0x0fb2, pl_fb2_add, lst_fb2["id"], 1)
    assert pl_fb2_rem == pl_fb2

    # counted: 0x0018 (ListFormat=1 contiguous LEQ)
    pl_18 = w.get_block_payload(0x0018, 0)
    if pl_18 is not None:
        dec18 = S.decode(0x0018, pl_18)
        lst18 = next(r for r in dec18["fields"] if r["kind"] == "list")
        esz = lst18["entry_size"]
        cnt = lst18["count"]
        pl_18_add = S.add_list_entry(0x0018, pl_18, lst18["id"])
        assert len(pl_18_add) == len(pl_18) + esz
        lst18_after = next(r for r in S.decode(0x0018, pl_18_add)["fields"] if r["kind"] == "list")
        assert lst18_after["count"] == cnt + 1
        assert S.remove_list_entry(0x0018, pl_18_add, lst18["id"], cnt) == pl_18


def test_partition_82_resize_refused(monkeypatch):
    S = schema("portable")
    monkeypatch.setattr(S.blocks["0x000d"], "partition", "0x82")
    w = CpgWriter(SRC_CPG)
    with pytest.raises(PermissionError):
        w.set_block_payload(0x000D, 0, b"\x00", allow_resize=True)
