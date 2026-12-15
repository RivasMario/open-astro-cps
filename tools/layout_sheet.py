"""Printer-view of extracted block layouts, for working a block out by hand.

`tools/patport_field_layouts.py` gives one row per `AddField` call: the offset
constant (a bitstream field id, not a byte offset), the compiler's length
expression, and the call site. That is not a usable schema on its own -- the
lengths are register loads, so neither column is a byte layout.

What it is good for is a worksheet. This prints a block's calls in address order
next to the wire payload of a real object of that tag from the backups, so the
field ids can be matched to an observed layout a block at a time, and any pattern
that falls out can be written down. Signalling blocks (MDC, DTMF, Quik-Call,
Singletone, aliases) have no field work done at all and are the intended targets.

    python tools/layout_sheet.py 0x0049
    python tools/layout_sheet.py 0x0016 --wire 0x0016
"""
import argparse
import json
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCHEMA = os.path.join(REPO, "schema", "block_field_layouts.json")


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
        raise SystemExit("run tools/patport_field_layouts.py first")

    rows = doc["blocks"].get(f"0x{tag:04x}")
    if not rows:
        print(f"no layout extracted for 0x{tag:04x}")
        return 1

    rows = sorted(rows, key=lambda r: int(r["site"], 16))
    print(f"0x{tag:04x}: {len(rows)} AddField calls")
    print("field id  length  site")
    for r in rows:
        print(f"  {r['offset']:<7} {r['length']:<7} {r['site']}")

    ids = [r["offset"] for r in rows]
    print(f"\nfield ids {min(ids)}-{max(ids)}; "
          f"{'contiguous' if max(ids)-min(ids)+1 == len(set(ids)) else 'sparse'}")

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
