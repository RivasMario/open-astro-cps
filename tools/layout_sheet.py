"""Printer-view of a block's recovered field layout, for working a block out by hand.

Reads `schema/block_fields.json` (from `tools/patport_field_emu.py`): one row per
field with its byte offset, MSB start and width in bits. This prints a block's
fields in builder order next to the wire payload of a real object of that tag
from the backups, so each field can be read off real bytes while it is named.

    python tools/layout_sheet.py 0x0049
    python tools/layout_sheet.py 0x0016 --wire 0x0016
"""
import argparse
import json
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCHEMA = os.path.join(REPO, "schema", "block_fields.json")


def wire_samples(tag, limit=3):
    """Real payloads for `tag` out of any structural dump in backups/."""
    out = []
    bdir = os.path.join(REPO, "backups")
    for name in sorted(os.listdir(bdir)):
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(bdir, name), encoding="utf-8") as f:
                doc = json.load(f)
        except Exception:
            continue
        for s in doc.get("streams", []):
            h = s.get("decrypted_hex")
            if not h or int(h[:4], 16) != tag:
                continue
            body = bytes.fromhex(h)[6:-2]
            out.append((name, body))
            if len(out) >= limit:
                return out
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("tag", help="item id, e.g. 0x0049")
    ap.add_argument("--wire", help="different tag to pull wire samples from")
    args = ap.parse_args()

    tag = int(args.tag, 0)
    try:
        with open(SCHEMA, encoding="utf-8") as f:
            doc = json.load(f)
    except FileNotFoundError:
        raise SystemExit("run tools/patport_field_emu.py first")

    blk = doc["blocks"].get(f"0x{tag:04x}")
    if not blk or not blk["fields"]:
        print(f"no fields for 0x{tag:04x}" + (f" ({blk['note']})" if blk and blk.get("note") else ""))
        return 1

    fields = sorted(blk["fields"], key=lambda f: (f["layout"], f["ordinal"]))
    print(f"0x{tag:04x}: {len(fields)} fields")
    print("layout  byte  msb  bits  kind   id     name")
    for f in fields:
        bits = f.get("nbits", "")
        top = "" if f.get("top") else "  (nested)"
        print(f"  {f['layout']:<5} {f['byte_off']:<5} {f['msb']:<4} {bits!s:<5} {f['kind']:<6} {f['id']:<6} {f.get('name', '')}{top}")

    samples = wire_samples(int(args.wire, 0) if args.wire else tag)
    if samples:
        print("\nwire payloads for reference:")
        for name, body in samples:
            print(f"  {name}: {body.hex()}")
    else:
        print("\nno wire samples in backups/ for this tag")
    return 0


if __name__ == "__main__":
    sys.exit(main())
