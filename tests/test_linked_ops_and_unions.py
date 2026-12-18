"""Tests for cross-block union decoding, linked zone add/remove, and CFBF template hash parity."""
import hashlib
import os
import struct
import sys
from collections import defaultdict

import pytest

olefile = pytest.importorskip("olefile")

from open_astro.parsers.cfbf_writer import write_cfbf
from open_astro.parsers.cpg_parser import CpgParser
from open_astro.parsers.cpg_writer import CpgWriter
from open_astro.schema import Schema, schema
from open_astro.schema.linked_ops import add_zone, remove_zone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FLEET = ["205CFR2930.cpg", "205CMB2249_ADP.cpg", "407CHT0214.cpg", "721CLZ0655.cpg"]
CPG = os.path.join(ROOT, "backups", "205CFR2930.cpg")
pytestmark = pytest.mark.skipif(not os.path.exists(CPG), reason="fleet backups absent")


def test_cross_block_unions_all_resolved():
    """With build_context(), every union across all 4 fleet backups selects an active branch."""
    sch = schema("portable")
    unselected = []
    for fn in FLEET:
        p = os.path.join(ROOT, "backups", fn)
        if not os.path.exists(p):
            continue
        cp = CpgParser(p)
        cp.parse()
        objs = cp.objects()
        for dec in sch.decode_cpg(objs):
            assert dec.get("problems", []) == [], (fn, dec["tag"], dec["problems"])
            def walk(rows):
                for r in rows:
                    if r["kind"] == "union":
                        if "selected" not in r:
                            unselected.append((fn, dec["tag"], dec["instance"], r["id"]))
                        elif r.get("fields"):
                            walk(r["fields"])
                    elif r["kind"] == "list":
                        for e in r.get("entries", []):
                            walk(e)
            walk(dec.get("fields", []))
    assert unselected == []


def test_cfbf_writer_template_hash_parity(tmp_path):
    """write_cfbf(..., template_path=src) preserves exact outer SHA-256 on unchanged streams."""
    for fn in FLEET:
        src = os.path.join(ROOT, "backups", fn)
        if not os.path.exists(src):
            continue
        root_s, stgs = {}, defaultdict(dict)
        with olefile.OleFileIO(src) as ole:
            for p in ole.listdir(streams=True, storages=False):
                data = ole.openstream(p).read()
                if len(p) == 1:
                    root_s[p[0]] = data
                elif len(p) == 2:
                    stgs[p[0]][p[1]] = data
        out = str(tmp_path / fn)
        write_cfbf(out, root_s, dict(stgs), template_path=src)
        assert hashlib.sha256(open(out, "rb").read()).hexdigest() == hashlib.sha256(open(src, "rb").read()).hexdigest()


def test_cfbf_writer_preserves_root_clsid_on_resize(tmp_path):
    """When resizing streams, write_cfbf preserves Motorola's Root Entry CLSID."""
    raw = open(CPG, "rb").read()
    dir_start = struct.unpack_from("<I", raw, 48)[0]
    orig_clsid = raw[(dir_start + 1) * 512 + 80 : (dir_start + 1) * 512 + 96]

    w = CpgWriter(CPG)
    add_zone(w, "Z3", "CH3A")
    out = str(tmp_path / "z3.cpg")
    w.write(out)

    raw2 = open(out, "rb").read()
    dir_start2 = struct.unpack_from("<I", raw2, 48)[0]
    new_clsid = raw2[(dir_start2 + 1) * 512 + 80 : (dir_start2 + 1) * 512 + 96]
    assert new_clsid == orig_clsid and any(orig_clsid)


def test_linked_add_and_remove_zone_roundtrip(tmp_path):
    """Adding and removing a linked zone keeps 0x000D/0x0FFC/0x0FFD/0x0FFE/0x0FFF and all CRCs valid."""
    sch = schema("portable")
    w = CpgWriter(CPG)
    z_idx = add_zone(w, "Z3", "TAC 1")
    assert z_idx == 2
    p1 = str(tmp_path / "added.cpg")
    w.write(p1)

    cp1 = CpgParser(p1)
    cp1.parse()
    objs1 = cp1.objects()
    assert all(o["crc_ok"] for o in objs1)
    o_d = next(o for o in objs1 if o["tag"] == 0x000D)
    names = [e[0]["value"] for e in sch.decode(0x000D, o_d["payload"])["fields"][0]["entries"]]
    assert names == ["Z1", "Z2", "Z3"]
    assert any(o["tag"] == 0x0FFC and o["instance"] == 2 for o in objs1)
    assert any(o["tag"] == 0x0FFE and o["instance"] == 2 for o in objs1)

    # Remove middle zone Z2 (index 1) -> Z1, Z3; 0x0FFC:2 and 0x0FFE:2 compact to instance 1
    w2 = CpgWriter(p1)
    remove_zone(w2, 1)
    p2 = str(tmp_path / "removed.cpg")
    w2.write(p2)

    cp2 = CpgParser(p2)
    cp2.parse()
    objs2 = cp2.objects()
    assert all(o["crc_ok"] for o in objs2)
    o_d2 = next(o for o in objs2 if o["tag"] == 0x000D)
    names2 = [e[0]["value"] for e in sch.decode(0x000D, o_d2["payload"])["fields"][0]["entries"]]
    assert names2 == ["Z1", "Z3"]
    assert sorted(o["instance"] for o in objs2 if o["tag"] == 0x0FFC) == [0, 1]
    assert sorted(o["instance"] for o in objs2 if o["tag"] == 0x0FFE) == [0, 1]

    # Verify Strm_0 trailing checksum matches CalcDirStrmChecksum after both add and remove
    from open_astro.parsers.cpg_parser import strm0_checksum
    for path in (CPG, p1, p2):
        s0 = bytes(CpgWriter(path).streams["Strm_0"])
        assert len(s0) % 10 == 2
        assert struct.unpack(">H", s0[-2:])[0] == strm0_checksum(s0[:-2])


def test_mobile_blank_codeplugs_if_present(tmp_path):
    """Optional offline check against AstroP25/blankcp XTL 1500/2500/5000 blank .cpg files."""
    mdir = os.path.join(ROOT, "scratch", "mobile_blank")
    mfiles = ["XTL5000_M20KTS9PW1AN.cpg", "XTL2500_M21URM9PW1AN.cpg", "XTL1500_M28KSS9PW1AN.cpg"]
    if not all(os.path.exists(os.path.join(mdir, f)) for f in mfiles):
        pytest.skip("scratch/mobile_blank blank XTL codeplugs not present")
    from open_astro.parsers.cpg_parser import strm0_checksum
    sch = schema("mobile")
    for fn in mfiles:
        fp = os.path.join(mdir, fn)
        cp = CpgParser(fp)
        cp.parse()
        objs = cp.objects()
        assert all(o["crc_ok"] for o in objs), fn
        w = CpgWriter(fp)
        s0 = bytes(w.streams["Strm_0"])
        assert struct.unpack(">H", s0[-2:])[0] == strm0_checksum(s0[:-2]), fn
        out = str(tmp_path / fn)
        w.write(out)
        assert hashlib.sha256(open(out, "rb").read()).hexdigest() == hashlib.sha256(open(fp, "rb").read()).hexdigest()
        unsel = []
        for dec in sch.decode_cpg(objs):
            if not dec["known"]:
                continue
            assert dec["problems"] == [], (fn, dec["tag"], dec["problems"])
            def walk(rows):
                for r in rows:
                    if r["kind"] == "union":
                        if "selected" not in r:
                            unsel.append((dec["tag"], r["id"]))
                        elif r.get("fields"):
                            walk(r["fields"])
                    elif r["kind"] == "list":
                        for e in r.get("entries", []):
                            walk(e)
            walk(dec.get("fields", []))
        assert unsel == [], (fn, unsel)
