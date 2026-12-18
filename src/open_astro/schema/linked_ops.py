"""Multi-block linked zone & channel creation/removal helpers.

Coordinates the 5 paired ISH blocks representing an ASTRO 25 Zone (0-indexed `z`):
  * `0x000D:0`      Non-Dist ILS (8B header + N × 17B zone names)
  * `0x0FFC:z`      Dist ILS Header Block (15B: 12B hdr + Protected/FPP/LastChan) -> `0x0FFD`
  * `0x0FFD:<inst>` Dist ILS Listlet (6B header + lleq × 35B channel assignment, maxLLeq=10)
  * `0x0FFE:z`      Dist ILS Header Block (12B hdr) -> `0x0FFF`
  * `0x0FFF:<inst>` Dist ILS Listlet (6B header + lleq × 17B channel alias, maxLLeq=20)
"""
from __future__ import annotations

import struct
from typing import List, Optional, Tuple

from open_astro.parsers.cpg_writer import CpgWriter
from open_astro.schema import schema

TAG_ZONE_NAMES = 0x000D
TAG_ZCA_HDR = 0x0FFC
TAG_ZCA_LIST = 0x0FFD
TAG_ZCN_HDR = 0x0FFE
TAG_ZCN_LIST = 0x0FFF
LIST_ZONE_NAMES_FID = 11513

ZCA_ENTRY_SZ = 35   # 0x0023
ZCA_MAX_LLEQ = 10   # 0x000a
ZCN_ENTRY_SZ = 17   # 0x0011
ZCN_MAX_LLEQ = 20   # 0x0014
ZONE_MAX_LEQ = 255  # 0x00ff


def _pack_ascii(text: str, size: int) -> bytes:
    raw = text.encode("latin1", errors="ignore")[: size - 1]
    return raw.ljust(size, b"\x00")


def _next_inst(writer: CpgWriter, tag: int) -> int:
    used = [inst for (t, inst) in writer._tag_map if t == tag]
    return max(used, default=-1) + 1


def _walk_listlet_chain(writer: CpgWriter, tag: int, first_inst: int) -> List[int]:
    chain: List[int] = []
    seen = set()
    cur = first_inst
    while cur not in seen:
        pl = writer.get_block_payload(tag, cur)
        if pl is None or len(pl) < 6:
            break
        seen.add(cur)
        chain.append(cur)
        next_tag, next_inst = struct.unpack(">HH", pl[:4])
        if next_tag != tag:
            break
        cur = next_inst
    return chain


def _default_channel_entry(personality_tag: int = 0x0FFB, personality_inst: int = 0) -> bytes:
    return struct.pack(">HH", personality_tag, personality_inst) + b"\x00" * (ZCA_ENTRY_SZ - 4)


def add_zone(
    writer: CpgWriter,
    name: str,
    first_channel_name: str = "CHAN 1",
    personality_tag: int = 0x0FFB,
    personality_inst: int = 0,
    family: str = "portable",
) -> int:
    """Append a complete linked zone (1 initial channel) across 0x000D/0x0FFC/0x0FFD/0x0FFE/0x0FFF.

    Returns the new 0-based zone index.
    """
    sch = schema(family)
    pl_000d = writer.get_block_payload(TAG_ZONE_NAMES, 0)
    if pl_000d is None:
        raise KeyError("block 0x000d:0 (zone names) not found")
    dec_d = sch.decode(TAG_ZONE_NAMES, pl_000d)
    lst_d = next(r for r in dec_d["fields"] if r["kind"] == "list" and r["id"] == LIST_ZONE_NAMES_FID)
    z_idx = int(lst_d["count"])

    new_000d = sch.add_list_entry(
        TAG_ZONE_NAMES, pl_000d, LIST_ZONE_NAMES_FID, entry_bytes=_pack_ascii(name, ZCN_ENTRY_SZ)
    )
    writer.set_block_payload(TAG_ZONE_NAMES, 0, new_000d, family=family, allow_resize=True)

    ffd_inst = _next_inst(writer, TAG_ZCA_LIST)
    fff_inst = _next_inst(writer, TAG_ZCN_LIST)

    pl_ffc = struct.pack(">HHHHHHBH", 1, ZCA_ENTRY_SZ, ZONE_MAX_LEQ, ZCA_MAX_LLEQ, TAG_ZCA_LIST, ffd_inst, 0, 1)
    pl_ffd = struct.pack(">HHH", 0, 0, 1) + _default_channel_entry(personality_tag, personality_inst)
    pl_ffe = struct.pack(">HHHHHH", 1, ZCN_ENTRY_SZ, ZONE_MAX_LEQ, ZCN_MAX_LLEQ, TAG_ZCN_LIST, fff_inst)
    pl_fff = struct.pack(">HHH", 0, 0, 1) + _pack_ascii(first_channel_name, ZCN_ENTRY_SZ)

    writer.add_block(TAG_ZCA_HDR, z_idx, pl_ffc, partition=0x80, family=family)
    writer.add_block(TAG_ZCA_LIST, ffd_inst, pl_ffd, partition=0x80, family=family)
    writer.add_block(TAG_ZCN_HDR, z_idx, pl_ffe, partition=0x80, family=family)
    writer.add_block(TAG_ZCN_LIST, fff_inst, pl_fff, partition=0x80, family=family)
    return z_idx


def _rekey_block_instance(writer: CpgWriter, tag: int, old_inst: int, new_inst: int, family: str) -> None:
    pl = writer.get_block_payload(tag, old_inst)
    if pl is None:
        return
    writer.remove_block(tag, old_inst, family=family)
    writer.add_block(tag, new_inst, pl, partition=0x80, family=family)


def remove_zone(writer: CpgWriter, index: int, family: str = "portable") -> None:
    """Remove zone `index` and all of its paired 0x0FFC/0x0FFD/0x0FFE/0x0FFF blocks,
    compacting subsequent 0x0FFC/0x0FFE instances so zone indices remain contiguous."""
    sch = schema(family)
    pl_000d = writer.get_block_payload(TAG_ZONE_NAMES, 0)
    if pl_000d is None:
        raise KeyError("block 0x000d:0 (zone names) not found")
    dec_d = sch.decode(TAG_ZONE_NAMES, pl_000d)
    lst_d = next(r for r in dec_d["fields"] if r["kind"] == "list" and r["id"] == LIST_ZONE_NAMES_FID)
    count = int(lst_d["count"])
    if not (0 <= index < count):
        raise IndexError(f"zone index {index} out of range 0..{count - 1}")

    new_000d = sch.remove_list_entry(TAG_ZONE_NAMES, pl_000d, LIST_ZONE_NAMES_FID, index)
    writer.set_block_payload(TAG_ZONE_NAMES, 0, new_000d, family=family, allow_resize=True)

    # Remove paired 0x0FFC + 0x0FFD chain
    pl_ffc = writer.get_block_payload(TAG_ZCA_HDR, index)
    if pl_ffc is not None:
        first_tag, first_inst = struct.unpack(">HH", pl_ffc[8:12])
        if first_tag == TAG_ZCA_LIST:
            for ci in _walk_listlet_chain(writer, TAG_ZCA_LIST, first_inst):
                writer.remove_block(TAG_ZCA_LIST, ci, family=family)
        writer.remove_block(TAG_ZCA_HDR, index, family=family)

    # Remove paired 0x0FFE + 0x0FFF chain
    pl_ffe = writer.get_block_payload(TAG_ZCN_HDR, index)
    if pl_ffe is not None:
        first_tag, first_inst = struct.unpack(">HH", pl_ffe[8:12])
        if first_tag == TAG_ZCN_LIST:
            for ci in _walk_listlet_chain(writer, TAG_ZCN_LIST, first_inst):
                writer.remove_block(TAG_ZCN_LIST, ci, family=family)
        writer.remove_block(TAG_ZCN_HDR, index, family=family)

    # Compact trailing header instances (index+1 .. count-1 -> index .. count-2)
    for z in range(index + 1, count):
        _rekey_block_instance(writer, TAG_ZCA_HDR, z, z - 1, family)
        _rekey_block_instance(writer, TAG_ZCN_HDR, z, z - 1, family)
