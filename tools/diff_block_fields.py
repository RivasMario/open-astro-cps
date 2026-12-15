"""Diff two block_fields.json files (e.g. portable vs mobile programmer).

Per item id: present in one only, identical field layout, or changed. A field
is compared on (layout, id, kind, byte_off, msb, nbits); changed blocks list
which field ids were added, removed or moved.

    python tools/diff_block_fields.py schema/block_fields.json schema/block_fields_mobile.json [--json out.json]
"""
from __future__ import annotations

import json
import sys

KEYS = ("layout", "kind", "byte_off", "msb", "nbits")


def sig(f):
    return tuple(f.get(k) for k in KEYS)


def diff(a, b):
    A, B = a["blocks"], b["blocks"]
    out = {"only_a": sorted(set(A) - set(B)), "only_b": sorted(set(B) - set(A)),
           "same": [], "changed": {}}
    for k in sorted(set(A) & set(B)):
        fa = {f["id"]: sig(f) for f in A[k]["fields"]}
        fb = {f["id"]: sig(f) for f in B[k]["fields"]}
        if fa == fb:
            out["same"].append(k)
            continue
        out["changed"][k] = {
            "fields_a": len(fa), "fields_b": len(fb),
            "added": sorted(set(fb) - set(fa)),
            "removed": sorted(set(fa) - set(fb)),
            "moved": sorted(i for i in set(fa) & set(fb) if fa[i] != fb[i]),
        }
    return out


def main(argv):
    a = json.load(open(argv[1], encoding="utf-8"))
    b = json.load(open(argv[2], encoding="utf-8"))
    d = diff(a, b)
    print(f"A={argv[1]} ({len(a['blocks'])} blocks)  B={argv[2]} ({len(b['blocks'])} blocks)")
    print(f"only A: {len(d['only_a'])}  only B: {len(d['only_b'])}  "
          f"same layout: {len(d['same'])}  changed: {len(d['changed'])}")
    for k, v in d["changed"].items():
        print(f"  {k}: {v['fields_a']}->{v['fields_b']} fields, +{len(v['added'])} "
              f"-{len(v['removed'])} ~{len(v['moved'])}")
    if "--json" in argv:
        json.dump(d, open(argv[argv.index("--json") + 1], "w", encoding="utf-8"), indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
