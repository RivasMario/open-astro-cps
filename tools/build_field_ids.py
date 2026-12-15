"""Build a global field-id map from the per-block AddField extraction.

`block_field_layouts.json` records, per block, the field ids its builder adds.
Most ids belong to a single block (they are that object's own fields); a small
low range is shared boilerplate present in many blocks. Splitting the two turns
the raw extraction into something usable:

  * `field_ids.json` -- field id -> the block(s) that have it. Ids used by more
    than SHARED_LIMIT blocks go under `shared`, the rest under `per_block`. This
    is the reference an editor and a wire-mapping pass work from: given a block,
    its own field ids are the ones that need byte offsets.
  * the shared set is reported, not guessed at, since naming boilerplate fields
    needs a live layout table rather than more static reading.

Field ids are NOT byte offsets -- the length in the extraction is a register, so
neither column is a wire layout. Ids are stable within one PatPort build.

    python tools/build_field_ids.py [--layout schema/block_field_layouts.json]
"""
import argparse
import collections
import json
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHARED_LIMIT = 5          # used by more than this many blocks -> boilerplate


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--layout", default=os.path.join(REPO, "schema", "block_field_layouts.json"))
    ap.add_argument("-o", "--output", default=os.path.join(REPO, "schema", "field_ids.json"))
    args = ap.parse_args()

    try:
        with open(args.layout, encoding="utf-8") as f:
            doc = json.load(f)
    except FileNotFoundError:
        raise SystemExit("run tools/patport_field_layouts.py first")

    owners = collections.defaultdict(set)
    sites = collections.defaultdict(list)
    for block, rows in doc["blocks"].items():
        for r in rows:
            owners[r["offset"]].add(block)
            sites[r["offset"]].append(f"{block}@{r['site']}")

    per_block, shared = {}, {}
    for fid, blocks in owners.items():
        entry = {"blocks": sorted(blocks), "count": len(blocks), "sites": sites[fid][:8]}
        (shared if len(blocks) > SHARED_LIMIT else per_block)[str(fid)] = entry

    # Per-block ordered field list: the useful shape for an editor.
    by_block = {b: [r["offset"] for r in rows] for b, rows in doc["blocks"].items()}

    out = {
        "_comment": ("Field ids from PatPort block builders' AddField calls. Not byte "
                     "offsets; lengths are register expressions. `per_block` ids belong "
                     "to one or a few blocks and are that object's fields. `shared` ids "
                     "appear in many blocks and are boilerplate still to be named. "
                     "Build with tools/build_field_ids.py."),
        "_source": doc.get("_source"),
        "_stats": {
            "distinct_ids": len(owners),
            "per_block_ids": len(per_block),
            "shared_ids": len(shared),
            "blocks": len(by_block),
        },
        "shared_limit": SHARED_LIMIT,
        "per_block": dict(sorted(per_block.items(), key=lambda kv: int(kv[0]))),
        "shared": dict(sorted(shared.items(), key=lambda kv: int(kv[0]))),
        "by_block": {k: v for k, v in sorted(by_block.items())},
    }
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2)
    st = out["_stats"]
    print(f"[+] {st['distinct_ids']} ids: {st['per_block_ids']} per-block, "
          f"{st['shared_ids']} shared across >{SHARED_LIMIT} blocks -> {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
