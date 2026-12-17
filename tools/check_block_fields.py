"""Check schema/block_fields.json against itself and against real .cpg payloads.

Two gates, both offline:
  * tiling  -- within one DataLayout no two num fields claim the same bit;
  * extent  -- a block's top-level fields end inside the real payload length
               that object has in the fleet backups (fields past the end mean
               the offsets are wrong, or a cfg-byte prefix is not accounted for).

    python tools/check_block_fields.py [--json] [backups/*.cpg ...]
"""
from __future__ import annotations

import glob
import json
import os
import sys
from collections import defaultdict

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "src"))

SCHEMA = os.path.join(REPO, "schema", "block_fields.json")
FLEET = ["205CFR2930.cpg", "205CMB2249_ADP.cpg", "407CHT0214.cpg", "721CLZ0655.cpg"]


def bits_of(f):
    """Absolute bit indexes a num/name field covers (byte*8 + 7-msb, MSB first)."""
    n = f.get("nbits")
    if f["kind"] not in ("num", "name") or not n:
        return range(0)
    start = f["byte_off"] * 8 + (7 - f["msb"])
    return range(start, start + n)


def overlaps(block):
    by_layout = defaultdict(list)
    for f in block["fields"]:
        by_layout[f["layout"]].append(f)
    bad = []
    for lay, fs in by_layout.items():
        owner = {}
        for f in fs:
            for b in bits_of(f):
                if b in owner and owner[b] != f["id"]:
                    bad.append((lay, b, owner[b], f["id"]))
                owner.setdefault(b, f["id"])
    return bad


def extent_bytes(block):
    end = 0
    for f in block["fields"]:
        if not f.get("top"):
            continue
        r = bits_of(f)
        if r:
            end = max(end, (r[-1] // 8) + 1)
        elif f["kind"] in ("str", "char"):
            end = max(end, f["byte_off"] + (f.get("num_chars", f.get("a5", 0)) * f.get("char_type", 8) + 7) // 8)
        else:
            # list/union starts at byte_off and may contain 0 entries (e.g. empty 6B/8B ILS block)
            end = max(end, f["byte_off"])
    return end


def payload_lengths(paths):
    from open_astro.parsers.cpg_parser import CpgParser
    lens = defaultdict(set)
    for p in paths:
        cp = CpgParser(p)
        cp.parse()
        for o in cp.objects():
            if o.get("crc_ok"):
                lens[o["tag"]].add(len(o["payload"]))
    return lens


def main(argv):
    paths = [a for a in argv[1:] if not a.startswith("-")] or \
        [os.path.join(REPO, "backups", f) for f in FLEET if os.path.exists(os.path.join(REPO, "backups", f))]
    doc = json.load(open(SCHEMA, encoding="utf-8"))
    lens = payload_lengths(paths)
    report = {"overlap": {}, "too_long": {}, "fits": 0, "unseen": 0}
    for key, blk in doc["blocks"].items():
        ov = overlaps(blk)
        if ov:
            report["overlap"][key] = len(ov)
        if not blk["fields"]:
            continue
        seen = lens.get(int(key, 16))
        if not seen:
            report["unseen"] += 1
            continue
        ext = extent_bytes(blk)
        if ext > min(seen):
            report["too_long"][key] = {"extent": ext, "payload": sorted(seen)}
        else:
            report["fits"] += 1
    if "--json" in argv:
        print(json.dumps(report, indent=1))
    else:
        print(f"fits={report['fits']} too_long={len(report['too_long'])} "
              f"overlap={len(report['overlap'])} unseen={report['unseen']}")
        for k, v in report["too_long"].items():
            print(f"  too long {k}: fields end at byte {v['extent']}, payload {v['payload']}")
        for k, v in report["overlap"].items():
            print(f"  overlap  {k}: {v} bits")
    return 1 if report["overlap"] or report["too_long"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
