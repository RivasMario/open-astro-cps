"""open_astro.schema: decode / encode any block from the recovered schema,
checked on every block of the four fleet backups."""
import os

import pytest

from open_astro.schema import Schema, flat, get_bits, schema, set_bits
from open_astro.parsers.cpg_parser import CpgParser

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FLEET = ["205CFR2930.cpg", "205CMB2249_ADP.cpg", "407CHT0214.cpg", "721CLZ0655.cpg"]
FLEET = [os.path.join(ROOT, "backups", f) for f in FLEET if os.path.exists(os.path.join(ROOT, "backups", f))]
pytestmark = pytest.mark.skipif(not FLEET, reason="fleet backups not present")


def objects(path):
    cp = CpgParser(path)
    cp.parse()
    return [o for o in cp.objects() if o.get("crc_ok")]


def test_bits_roundtrip():
    buf = bytearray(4)
    set_bits(buf, 5, 11, 0x5A5)
    assert get_bits(bytes(buf), 5, 11) == 0x5A5
    with pytest.raises(ValueError):
        set_bits(buf, 0, 3, 8)


def test_both_families_load():
    assert len(schema("portable").blocks) == 169
    assert len(schema("mobile").blocks) == 191


@pytest.mark.parametrize("path", FLEET)
def test_fleet_decodes(path):
    S = schema()
    known = problems = 0
    for o in objects(path):
        d = S.decode(o["tag"], o["payload"])
        if d["known"]:
            known += 1
            problems += bool(d["problems"])
    # All 4 fleet backups decode with zero unframed/unknown list problems.
    assert known >= 110 and problems == 0


def test_previously_unframed_lists_decode():
    """Regression: 4-bit BCD strings (0x0fb2/0x0fcf/0x0fee/0x0fea/0x0057/0x0fbf)
    and union-padded Non-Dist ILS (0x0fd1) decode cleanly without falling back to
    unknown or corrupt fill framing."""
    S = schema()
    seen = {}
    for p in FLEET:
        for o in objects(p):
            tag = f"0x{o['tag']:04x}"
            if tag in ("0x0fb2", "0x0fcf", "0x0fd1", "0x0fee", "0x0fea", "0x0057", "0x0fbf"):
                d = S.decode(o["tag"], o["payload"])
                assert d["problems"] == [], (p, tag, d["problems"])
                def _first_list(rows):
                    for r in rows:
                        if r["kind"] == "list":
                            return r
                        if r["kind"] == "union" and r.get("fields"):
                            hit = _first_list(r["fields"])
                            if hit:
                                return hit
                    return None
                lst = _first_list(d["fields"])
                assert lst is not None, (p, tag, d["fields"])
                assert lst["framing"] in ("header", "header6"), (tag, lst["framing"])
                seen[tag] = (lst["framing"], lst["entry_size"], lst["count"])
    assert seen["0x0fb2"][:2] == ("header6", 4)
    assert seen["0x0fcf"][:2] == ("header6", 18)
    assert seen["0x0fd1"][:2] == ("header", 9)
    assert seen["0x0fee"][:2] == ("header6", 3)
    assert seen["0x0057"][:2] == ("header", 4)


@pytest.mark.parametrize("path", FLEET)
def test_every_scalar_roundtrips(path):
    """Writing each decoded value back unchanged must leave the payload identical,
    and flipping one value must change that field only."""
    S = schema()
    changed = 0
    for o in objects(path):
        d = S.decode(o["tag"], o["payload"])
        if not d["known"]:
            continue
        rows = [r for r in flat(d["fields"]) if "value" in r and "bit" in r and "count_for" not in r and "discriminates" not in r]
        for r in rows[:40]:                       # bound runtime; covers every block
            same = S.set_field(o["tag"], o["payload"], r["id"], r["value"], tuple(r["path"]))
            assert same == o["payload"], (d["tag"], r["id"])
            new = r["value"] ^ 1
            out = S.set_field(o["tag"], o["payload"], r["id"], new, tuple(r["path"]))
            d2 = S.decode(o["tag"], out)
            after = {(x["id"], tuple(x["path"])): x.get("value") for x in flat(d2["fields"])}
            before = {(x["id"], tuple(x["path"])): x.get("value") for x in flat(d["fields"])}
            assert after[(r["id"], tuple(r["path"]))] == new
            diff = [k for k in before if before[k] != after.get(k) and k != (r["id"], tuple(r["path"]))]
            # fields sharing bits with the flipped one (union views) may move with it
            def span(x):
                if "bit" in x:
                    return x["bit"], x["bit"] + x["bits"]
                return x["offset"] * 8, (x["offset"] + x.get("bytes", 0)) * 8
            a0, a1 = span(r)
            for k in diff:
                other = next(x for x in flat(d["fields"]) if (x["id"], tuple(x["path"])) == k)
                b0, b1 = span(other)
                assert a0 < b1 and b0 < a1, (d["tag"], r["id"], k)   # only overlapping views move
            changed += 1
    assert changed > 1000


def test_zone_names_decode():
    S = schema()
    p = os.path.join(ROOT, "backups", "205CFR2930.cpg")
    o = next(o for o in objects(p) if o["tag"] == 0x000D)
    d = S.decode(0x000D, o["payload"])
    lst = next(r for r in d["fields"] if r["kind"] == "list")
    assert lst["framing"] == "header" and lst["count"] == 2
    assert [e[0]["value"] for e in lst["entries"]] == ["Z1", "Z2"]


def test_string_set():
    S = schema()
    p = os.path.join(ROOT, "backups", "205CFR2930.cpg")
    o = next(o for o in objects(p) if o["tag"] == 0x000D)
    d = S.decode(0x000D, o["payload"])
    lst = next(r for r in d["fields"] if r["kind"] == "list")
    zid = lst["entries"][1][0]["id"]
    out = S.set_field(0x000D, o["payload"], zid, "PATROL", (lst["id"], 1))
    d2 = S.decode(0x000D, out)
    l2 = next(r for r in d2["fields"] if r["kind"] == "list")
    assert l2["entries"][1][0]["value"] == "PATROL" and l2["entries"][0][0]["value"] == "Z1"
    assert len(out) == len(o["payload"])


def test_cpg_block_edit_roundtrip(tmp_path):
    """Edit one field through CpgWriter.set_block_payload, write, re-read."""
    from open_astro.parsers.cpg_writer import CpgWriter
    S = schema()
    src = os.path.join(ROOT, "backups", "205CFR2930.cpg")
    w = CpgWriter(src)
    pl = w.get_block_payload(0x000D, 0)
    d = S.decode(0x000D, pl)
    lst = next(r for r in d["fields"] if r["kind"] == "list")
    new = S.set_field(0x000D, pl, lst["entries"][0][0]["id"], "BENCH", (lst["id"], 0))
    w.set_block_payload(0x000D, 0, new)
    out = tmp_path / "edited.cpg"
    w.write(str(out))
    o = next(o for o in objects(str(out)) if o["tag"] == 0x000D)
    assert o["payload"] == new
    others = {(x["tag"], x.get("instance")): x["payload"] for x in objects(src) if x["tag"] != 0x000D}
    after = {(x["tag"], x.get("instance")): x["payload"] for x in objects(str(out)) if x["tag"] != 0x000D}
    assert others == after
    with pytest.raises(ValueError):
        w.set_block_payload(0x000D, 0, new + b"\\0")
