"""Minimal pure-Python MS-CFB v3 (OLE2 Compound File) writer for resizing `.cpg` streams.

Used by `CpgWriter.write()` only when one or more streams changed length (same-size
edits continue using `olefile`'s in-place sector overwrite). Supports 512-byte sectors,
64-byte mini-sectors (< 4096 bytes), and up to 109 FAT sectors (~7 MB, far above any
ASTRO 25 codeplug).
"""
from __future__ import annotations

import math
import shutil
import struct
from typing import Dict, List, Optional, Tuple

SECTOR_SIZE = 512
MINI_SECTOR_SIZE = 64
MINI_CUTOFF = 4096

FREESECT = 0xFFFFFFFF
ENDOFCHAIN = 0xFFFFFFFE
FATSECT = 0xFFFFFFFD
NOSTREAM = 0xFFFFFFFF

STGTY_STORAGE = 1
STGTY_STREAM = 2
STGTY_ROOT = 5


def _cfb_name_key(name: str) -> Tuple[int, bytes]:
    """MS-CFB §2.6.4 directory ordering: shorter UTF-16LE name first, then case-insensitive code unit."""
    enc = name.upper().encode("utf-16-le")
    return (len(enc), enc)


def _pad(data: bytes, unit: int, fill: bytes = b"\x00") -> bytes:
    rem = len(data) % unit
    return data if rem == 0 else data + fill * (unit - rem)


def _build_bst(indices: List[int], names: Dict[int, str],
               left: Dict[int, int], right: Dict[int, int]) -> int:
    """Build a balanced BST (all-black nodes valid for MS-CFB readers) over directory entry IDs."""
    if not indices:
        return NOSTREAM
    ordered = sorted(indices, key=lambda i: _cfb_name_key(names[i]))

    def build(sub: List[int]) -> int:
        if not sub:
            return NOSTREAM
        mid = len(sub) // 2
        nid = sub[mid]
        left[nid] = build(sub[:mid])
        right[nid] = build(sub[mid + 1:])
        return nid

    return build(ordered)


def _pack_dir_entry(
    name: str,
    obj_type: int,
    left_id: int,
    right_id: int,
    child_id: int,
    start_sect: int,
    size: int,
    clsid: bytes = b"\x00" * 16,
    state_bits: int = 0,
    ctime: int = 0,
    mtime: int = 0,
    color: int = 1,
) -> bytes:
    raw_name = (name + "\x00").encode("utf-16-le")
    if len(raw_name) > 64:
        raise ValueError(f"CFBF entry name too long: {name!r}")
    name_field = raw_name.ljust(64, b"\x00")
    return struct.pack(
        "<64sHBBIII16sIQQIII",
        name_field,
        len(raw_name),
        obj_type,
        color,
        left_id,
        right_id,
        child_id,
        clsid,
        state_bits,
        ctime,
        mtime,
        start_sect,
        size & 0xFFFFFFFF,
        0,             # upper 32 bits (unused in v3)
    )


def _read_template_meta(template_path: str) -> Dict[Tuple[str, ...], Tuple[bytes, int, int, int]]:
    """Read (clsid, state_bits, ctime, mtime) for Root Entry and storages from a CFBF v3 file."""
    meta: Dict[Tuple[str, ...], Tuple[bytes, int, int, int]] = {}
    try:
        raw = open(template_path, "rb").read()
        if len(raw) < SECTOR_SIZE * 2 or raw[:8] != b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
            return meta
        dir_start = struct.unpack_from("<I", raw, 48)[0]
        # Read first directory sector (Root Entry + top-level entries like DataStg)
        base = (dir_start + 1) * SECTOR_SIZE
        for i in range(min(16, (len(raw) - base) // 128)):
            e = struct.unpack_from("<64sHBBIII16sIQQIII", raw, base + i * 128)
            if e[2] not in (STGTY_ROOT, STGTY_STORAGE):
                continue
            nm = e[0][:max(0, e[1] - 2)].decode("utf-16-le", errors="ignore")
            meta[(nm,)] = (e[7], e[8], e[9], e[10])
    except OSError:
        pass
    return meta


def write_cfbf(
    output_path: str,
    root_streams: Dict[str, bytes],
    storages: Dict[str, Dict[str, bytes]],
    template_path: Optional[str] = None,
) -> None:
    """Write a compliant MS-CFB v3 file with given root streams and nested storages.

    When `template_path` is supplied:
      * If the exact stream set and sizes match the template, the template container is copied
        and stream bytes are updated in place (preserving the exact outer CFBF SHA-256 hash).
      * Otherwise, Root Entry / storage CLSIDs, state bits, and timestamps are preserved.
    """
    if template_path:
        try:
            import olefile
            with olefile.OleFileIO(template_path) as ole:
                existing = {
                    tuple(p): ole.get_size(p)
                    for p in ole.listdir(streams=True, storages=False)
                }
            wanted: Dict[Tuple[str, ...], bytes] = {(k,): v for k, v in root_streams.items()}
            for stg, smap in storages.items():
                for k, v in smap.items():
                    wanted[(stg, k)] = v
            if {k: len(v) for k, v in wanted.items()} == existing:
                shutil.copyfile(template_path, output_path)
                with olefile.OleFileIO(output_path, write_mode=True) as ole_out:
                    for path_t, data in wanted.items():
                        ole_out.write_stream(list(path_t), data)
                return
        except OSError:
            pass

    tmpl_meta = _read_template_meta(template_path) if template_path else {}
    fat: List[int] = []
    minifat: List[int] = []
    sectors: List[bytes] = []
    ministream = bytearray()

    def alloc_regular(data: bytes) -> int:
        if not data:
            return ENDOFCHAIN
        padded = _pad(data, SECTOR_SIZE)
        n = len(padded) // SECTOR_SIZE
        start = len(sectors)
        for i in range(n):
            sectors.append(padded[i * SECTOR_SIZE:(i + 1) * SECTOR_SIZE])
            fat.append(start + i + 1 if i + 1 < n else ENDOFCHAIN)
        return start

    def alloc_mini(data: bytes) -> int:
        if not data:
            return ENDOFCHAIN
        padded = _pad(data, MINI_SECTOR_SIZE)
        n = len(padded) // MINI_SECTOR_SIZE
        start = len(minifat)
        ministream.extend(padded)
        for i in range(n):
            minifat.append(start + i + 1 if i + 1 < n else ENDOFCHAIN)
        return start

    def alloc_stream(data: bytes) -> int:
        return alloc_mini(data) if len(data) < MINI_CUTOFF else alloc_regular(data)

    # Directory entries: 0 = Root Entry
    names: Dict[int, str] = {0: "Root Entry"}
    types: Dict[int, int] = {0: STGTY_ROOT}
    starts: Dict[int, int] = {0: ENDOFCHAIN}
    sizes: Dict[int, int] = {0: 0}
    children: Dict[int, int] = {0: NOSTREAM}
    left: Dict[int, int] = {0: NOSTREAM}
    right: Dict[int, int] = {0: NOSTREAM}
    next_id = 1

    root_child_ids: List[int] = []
    for sname, data in sorted(root_streams.items()):
        eid = next_id
        next_id += 1
        names[eid] = sname
        types[eid] = STGTY_STREAM
        starts[eid] = alloc_stream(data)
        sizes[eid] = len(data)
        children[eid] = NOSTREAM
        left[eid] = right[eid] = NOSTREAM
        root_child_ids.append(eid)

    for stg_name, stg_streams in sorted(storages.items()):
        stg_id = next_id
        next_id += 1
        names[stg_id] = stg_name
        types[stg_id] = STGTY_STORAGE
        starts[stg_id] = 0
        sizes[stg_id] = 0
        left[stg_id] = right[stg_id] = NOSTREAM
        sub_ids: List[int] = []
        for sname, data in sorted(stg_streams.items()):
            eid = next_id
            next_id += 1
            names[eid] = sname
            types[eid] = STGTY_STREAM
            starts[eid] = alloc_stream(data)
            sizes[eid] = len(data)
            children[eid] = NOSTREAM
            left[eid] = right[eid] = NOSTREAM
            sub_ids.append(eid)
        children[stg_id] = _build_bst(sub_ids, names, left, right)
        root_child_ids.append(stg_id)

    children[0] = _build_bst(root_child_ids, names, left, right)

    # Write mini-stream container & MiniFAT into regular sectors
    if ministream:
        starts[0] = alloc_regular(bytes(ministream))
        sizes[0] = len(ministream)
    if minifat:
        mf_bytes = b"".join(struct.pack("<I", x) for x in minifat)
        mf_padded = _pad(mf_bytes, SECTOR_SIZE, b"\xff")
        minifat_start = alloc_regular(mf_padded)
        minifat_count = len(mf_padded) // SECTOR_SIZE
    else:
        minifat_start = ENDOFCHAIN
        minifat_count = 0

    # Write directory sectors (4 entries of 128 bytes per 512-byte sector)
    dir_raw = bytearray()
    for eid in range(next_id):
        clsid, sbits, ctime, mtime = tmpl_meta.get((names[eid],), (b"\x00" * 16, 0, 0, 0))
        dir_raw.extend(_pack_dir_entry(
            names[eid], types[eid], left[eid], right[eid], children[eid], starts[eid], sizes[eid],
            clsid=clsid, state_bits=sbits, ctime=ctime, mtime=mtime,
        ))
    dir_padded = _pad(bytes(dir_raw), SECTOR_SIZE)
    dir_start = alloc_regular(dir_padded)

    # Allocate FAT sectors (128 uint32 entries per 512-byte sector)
    entries_per_fat = SECTOR_SIZE // 4
    num_fat = 1
    while math.ceil((len(fat) + num_fat) / entries_per_fat) > num_fat:
        num_fat += 1
    if num_fat > 109:
        raise ValueError("CFBF file exceeds 109 inline DIFAT sectors")

    fat_sector_ids: List[int] = []
    for _ in range(num_fat):
        fat_sector_ids.append(len(fat))
        fat.append(FATSECT)

    fat_bytes = b"".join(struct.pack("<I", x) for x in fat)
    fat_padded = _pad(fat_bytes, SECTOR_SIZE, b"\xff")
    for i in range(num_fat):
        sectors.append(fat_padded[i * SECTOR_SIZE:(i + 1) * SECTOR_SIZE])

    difat = fat_sector_ids + [FREESECT] * (109 - len(fat_sector_ids))
    header = struct.pack(
        "<8s16sHHHHH6s9I109I",
        b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",
        b"\x00" * 16,
        0x003E, 0x0003,  # v3.62
        0xFFFE,          # little-endian
        9, 6,            # sector shift 512, mini-sector shift 64
        b"\x00" * 6,     # reserved (6 bytes)
        0,               # num_dir_sectors (0 for v3)
        num_fat,
        dir_start,
        0,               # transaction signature
        MINI_CUTOFF,
        minifat_start,
        minifat_count,
        ENDOFCHAIN,      # first DIFAT sector
        0,               # num DIFAT sectors
        *difat,
    )
    assert len(header) == SECTOR_SIZE
    with open(output_path, "wb") as f:
        f.write(header)
        for sec in sectors:
            f.write(sec)
