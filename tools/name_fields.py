"""Add a `name` to every field in a block_fields JSON.

A field's id (the AddField key) is also the id of the programmer's own string
resource for that field's label: in PatPort R20, 1,985 of 1,988 field ids have
a same-id RT_STRING entry, e.g. 0x0FFB byte 5 bit 7 = "Receive Only
Personality". Only the label text is copied into the schema.

    python -P tools/name_fields.py <PatPort.exe|PatMobDepot.exe> <block_fields.json>
"""
from __future__ import annotations

import json
import sys

import pefile


def string_table(path):
    pe = pefile.PE(path, fast_load=True)
    pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]])
    out = {}
    for t in pe.DIRECTORY_ENTRY_RESOURCE.entries:
        if t.id != pefile.RESOURCE_TYPE["RT_STRING"]:
            continue
        for blk in t.directory.entries:
            for lang in blk.directory.entries:
                data = pe.get_data(lang.data.struct.OffsetToData, lang.data.struct.Size)
                o = 0
                for i in range(16):                    # 16 counted UTF-16 strings per block
                    n = int.from_bytes(data[o:o + 2], "little")
                    o += 2
                    s = data[o:o + 2 * n].decode("utf-16le", errors="replace")
                    o += 2 * n
                    if s:
                        out.setdefault((blk.id - 1) * 16 + i, s)
    return out


# Field IDs omitted from Motorola's PE RT_STRING resource table (6 portable, 7 mobile).
# Marked with name_source="fallback" so they are never confused with RT_STRING labels.
FALLBACK_NAMES = {
    8356: "Option Flag (Byte 5 Bit 2)",
    10009: "Advanced Key Serial Number (High 32-bit)",
    10010: "Advanced Key Serial Number (Low 32-bit)",
    14526: "Mobile Control Head Feature List",
    15117: "Trk Cfg Dyn Adj site OBT Chan Disable for Site2 Tx2",
    15118: "Trk Cfg Dyn Adj site OBT Chan Disable for Site3 Tx3",
    15119: "Trk Cfg Dyn Adj site OBT Chan Disable for Site4 Tx4",
}


def main(argv):
    if len(argv) != 3:
        print(__doc__)
        return 2
    names = string_table(argv[1])
    doc = json.load(open(argv[2], encoding="utf-8"))
    named = fallback = total = 0
    missing = set()
    for blk in doc["blocks"].values():
        for f in blk["fields"]:
            total += 1
            if f["id"] in names:
                f["name"] = names[f["id"]]
                f.pop("name_source", None)
                named += 1
            elif f["id"] in FALLBACK_NAMES:
                f["name"] = FALLBACK_NAMES[f["id"]]
                f["name_source"] = "fallback"
                named += 1
                fallback += 1
            else:
                f.pop("name", None)
                f.pop("name_source", None)
                missing.add(f["id"])
    doc["names_from"] = (
        "RT_STRING resource with the same id as the field (tools/name_fields.py); "
        f"{fallback} IDs omitted from RT_STRING use documented FALLBACK_NAMES (name_source='fallback')."
    )
    with open(argv[2], "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=1)
    print(f"[+] named {named}/{total} fields ({fallback} fallback); unnamed ids: {sorted(missing)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
