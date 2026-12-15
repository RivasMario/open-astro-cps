"""Make the physical Scan button actually engage scan.

A Scan-keyed button needs three things in the codeplug; with any one missing the
firmware just bonks and the ``Z`` icon never lights:

1. **A non-empty scan member list** (``0x0049:0``). Factory default is all
   ``0xFF`` (empty), and the firmware refuses to start scan on an empty list.
2. **A zone/channel cursor list** (``0x0FF0:0``) naming the zone and per-zone
   channels the scan walks. All-``0xFF``/zero here is the same refusal.
3. **The personality -> scan-list pointer.** A conventional personality
   (``0x0FFB:x``) carries a ``(tag, instance)`` ref to its scan list; a null
   pointer (``00 00 00 00``) makes the channel's Scan button bonk regardless of
   member count.

Ground truth (do not guess these): ``backups/407CHT0214.cpg`` — a VHF radio whose
Scan button works — has ``0F F1 00 00`` at personality offset 11 and a populated
``0x0049``/``0x0FF1``/``0x0FF0`` triplet. ``backups/Radio4_RedmondPD_721CLZ0655_master_codeplug.json``
holds the same working objects from Radio 4 (commit 65dfe0e). Every other backup
in the fleet has the pointer null and every member ``0xFF``, which is exactly the
"scan does nothing" symptom.

Offsets used here are calibrated against the 407 record: the ref sits at payload
offset 11 (tag ``0x0FF1`` at ``[11:13]``, instance at ``[13:15]``). Verify with
:func:`references_scan_list` before trusting a write on a new model.

The member list is capped at 16 entries — the channel count of one zone, which is
also what the Depot "more than 16 Channels in each Zone" guard allows.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Sequence

TAG_PERSONALITY = 0x0FFB
TAG_SCAN_MEMBERS = 0x0049
TAG_SCAN_ZONE_CURSOR = 0x0FF0
TAG_SCAN_LIST = 0x0FF1
TAG_CHANNEL_NAMES = 0x0FFF

SCAN_LIST_INSTANCE = 0
REF_OFFSET = 11            # (tag:2, instance:2) inside a 0x0FFB record
LIST_COUNT_OFFSET = 21     # u8 member count inside 0x0FF1
MEMBERS_OFFSET = 13        # first member slot inside 0x0049 (0xFF = empty)
MAX_MEMBERS = 16

MISSING = 0xFF


class ScanLinkError(Exception):
    pass


def _objects(doc: Dict[str, Any]) -> List[Dict[str, Any]]:
    streams = doc.get("streams")
    if not isinstance(streams, list):
        raise ScanLinkError("not a structural dump (no 'streams' array)")
    return streams


def _tag_of(stream: Dict[str, Any]) -> Optional[int]:
    hexs = stream.get("decrypted_hex")
    if not isinstance(hexs, str) or len(hexs) < 4:
        return None
    return int.from_bytes(bytes.fromhex(hexs[:4]), "big")


def _payload(stream: Dict[str, Any]) -> bytes:
    blob = bytes.fromhex(stream["decrypted_hex"])
    return blob[6:-2]


def _set_payload(stream: Dict[str, Any], payload: bytes) -> None:
    """Re-frame ``payload`` with its tag/instance and a fresh CRC-16-CCITT."""
    from .cpg_parser import crc16_ccitt

    blob = bytes.fromhex(stream["decrypted_hex"])
    tag, inst = blob[0:2], blob[2:4]
    framed = tag + inst + (len(payload) + 2).to_bytes(2, "big") + payload
    crc = crc16_ccitt(framed[6:])
    stream["decrypted_hex"] = (framed + crc.to_bytes(2, "big")).hex()


def find_stream(doc: Dict[str, Any], tag: int, instance: int = 0) -> Optional[Dict[str, Any]]:
    for s in _objects(doc):
        if _tag_of(s) == tag and s.get("instance", 0) == instance:
            return s
    return None


def references_scan_list(personality: bytes) -> bool:
    """True when this personality record already points at scan list 0."""
    if len(personality) < REF_OFFSET + 4:
        return False
    tag = int.from_bytes(personality[REF_OFFSET:REF_OFFSET + 2], "big")
    inst = int.from_bytes(personality[REF_OFFSET + 2:REF_OFFSET + 4], "big")
    return tag == TAG_SCAN_LIST and inst == SCAN_LIST_INSTANCE


def personality_instances(doc: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [s for s in _objects(doc) if _tag_of(s) == TAG_PERSONALITY]


def zone_channel_counts(doc: Dict[str, Any]) -> List[int]:
    """Channel count per zone, read from the ``0x0FFF`` name tables (index = zone)."""
    counts: Dict[int, int] = {}
    for s in _objects(doc):
        if _tag_of(s) != TAG_CHANNEL_NAMES:
            continue
        body = _payload(s)
        if len(body) < 6:
            continue
        counts[int(s.get("instance", 0))] = int.from_bytes(body[4:6], "big")
    return [counts[i] for i in sorted(counts)]


def members_for_zone(doc: Dict[str, Any], zone_index: int) -> List[int]:
    """Every channel in the zone (0-based), capped at one rotary revolution."""
    counts = zone_channel_counts(doc)
    if zone_index >= len(counts) or counts[zone_index] <= 0:
        raise ScanLinkError(
            f"zone {zone_index + 1} has no readable channel count "
            f"(found {len(counts)} zone name tables)")
    return list(range(min(counts[zone_index], MAX_MEMBERS)))


def link_personalities(doc: Dict[str, Any]) -> int:
    """Point every conventional personality at scan list 0. Returns how many changed."""
    changed = 0
    for s in personality_instances(doc):
        payload = bytearray(_payload(s))
        if len(payload) < REF_OFFSET + 4:
            raise ScanLinkError(
                f"personality instance {s.get('instance')} is {len(payload)}B, too short for the ref at {REF_OFFSET}")
        if references_scan_list(bytes(payload)):
            continue
        payload[REF_OFFSET:REF_OFFSET + 4] = (
            TAG_SCAN_LIST.to_bytes(2, "big") + SCAN_LIST_INSTANCE.to_bytes(2, "big"))
        _set_payload(s, bytes(payload))
        changed += 1
    return changed


def _write_member_table(doc: Dict[str, Any], members: Sequence[int]) -> bool:
    """Fill ``0x0049:0`` with ``members``; returns True when anything changed."""
    if len(members) > MAX_MEMBERS:
        raise ScanLinkError(f"at most {MAX_MEMBERS} members are programmable, got {len(members)}")
    stream = find_stream(doc, TAG_SCAN_MEMBERS)
    if stream is None:
        raise ScanLinkError("codeplug has no scan member table (0x0049:0)")
    payload = bytearray(_payload(stream))
    if len(payload) < MEMBERS_OFFSET:
        raise ScanLinkError("scan member table is too short")
    new = bytearray(payload)
    for i in range(MEMBERS_OFFSET, len(new)):
        new[i] = MISSING
    for i, m in enumerate(members):
        if MEMBERS_OFFSET + i >= len(new):
            break
        new[MEMBERS_OFFSET + i] = m & 0xFF
    if new == payload:
        return False
    _set_payload(stream, bytes(new))
    return True


def _write_cursor(doc: Dict[str, Any], zone_index: int, channel_indexes: Sequence[int]) -> bool:
    """Fill the zone/channel cursor list ``0x0FF0:0``.

    Ground truth is Radio 4's working object ``00000000000f010001000000...``:
    ``[6:8] = 01 00`` is the zone count, ``[8] = 01`` the 1-based zone and
    ``[9] = 00`` the channel count (the tail stays zero). The 16 channels are
    implicitly contiguous, so only the zone is written here.
    """
    stream = find_stream(doc, TAG_SCAN_ZONE_CURSOR)
    if stream is None:
        raise ScanLinkError("codeplug has no scan cursor table (0x0FF0:0)")
    payload = bytearray(_payload(stream))
    if len(payload) < 10:
        raise ScanLinkError("scan cursor table is too short")
    new = bytearray(payload)
    for i in range(6, len(new)):
        new[i] = 0
    new[6:8] = (1).to_bytes(2, "big")        # one zone in the cursor list
    new[8] = zone_index + 1                  # 1-based zone
    new[9] = 0                               # channel count within the zone
    if new == payload:
        return False
    _set_payload(stream, bytes(new))
    return True


def _write_list_header(doc: Dict[str, Any], count: int) -> bool:
    """Record the member count in ``0x0FF1:0`` (offset 21).

    Ground truth: Radio 4 has three members and ``03`` at offset 21; the VHF radio
    has ``02``. The rest of the object (refs at ``[8:10]``/``[17:19]``, ``0a``
    trailer) is left untouched.
    """
    stream = find_stream(doc, TAG_SCAN_LIST)
    if stream is None:
        raise ScanLinkError("codeplug has no scan list (0x0FF1:0)")
    payload = bytearray(_payload(stream))
    while len(payload) <= LIST_COUNT_OFFSET:      # truncated dumps stop early
        payload.append(0)
    count &= 0xFF
    if payload[LIST_COUNT_OFFSET] == count:
        return False
    payload[LIST_COUNT_OFFSET] = count
    _set_payload(stream, bytes(payload))
    return True


def link_scan(doc: Dict[str, Any], zone_index: int = 0, channel_indexes: Optional[Sequence[int]] = None) -> Dict[str, Any]:
    """Populate scan list 1 for one zone and wire personalities to it.

    ``channel_indexes`` are 0-based channel positions within ``zone_index``. When
    omitted, the whole zone is used -- the usual "scan everything on this zone".

    Note the two different counts that are written. The *member* slots hold one
    byte per channel and stop at 16 (a rotary revolution); a wider zone still
    records its true size in the ``0x0FF1`` count so the scheduler walks all of
    them. Returns a report dict.
    """
    counts = zone_channel_counts(doc)
    if zone_index >= len(counts) or counts[zone_index] <= 0:
        raise ScanLinkError(f"zone {zone_index + 1} has no readable channel count")
    zone_size = counts[zone_index]
    if channel_indexes is None:
        channel_indexes = range(min(zone_size, MAX_MEMBERS))
    members = list(channel_indexes)
    if not members:
        raise ScanLinkError("at least one channel is required")
    if len(members) > MAX_MEMBERS:
        raise ScanLinkError(f"at most {MAX_MEMBERS} member slots, got {len(members)}")
    report = {
        "personalities_linked": link_personalities(doc),
        "members_written": _write_member_table(doc, members),
        "cursor_written": _write_cursor(doc, zone_index, members),
        "header_written": _write_list_header(doc, zone_size),
        "zone_index": zone_index,
        "members": members,
    }
    report["changed"] = any(report[k] for k in
                            ("personalities_linked", "members_written", "cursor_written", "header_written"))
    return report


def scan_state(doc: Dict[str, Any]) -> Dict[str, Any]:
    """Read-only summary used by the UIs to explain why scan bonks."""
    problems = []
    stream = find_stream(doc, TAG_SCAN_MEMBERS)
    members: List[int] = []
    if stream is None:
        problems.append("no 0x0049 member table")
    else:
        body = _payload(stream)[MEMBERS_OFFSET:]
        members = [b for b in body if b != MISSING]
        if not members:
            problems.append("scan list is empty (all 0xFF) - firmware bonks on Scan")
    linked = [s.get("instance") for s in personality_instances(doc) if references_scan_list(_payload(s))]
    total = len(personality_instances(doc))
    if total and not linked:
        problems.append("no personality points at scan list 1 - Scan key does nothing")
    return {
        "members": members,
        "member_count": len(members),
        "personalities_total": total,
        "personalities_linked": linked,
        "problems": problems,
        "scan_ready": not problems,
    }


def edit_json_file(path: str, zone_index: int = 0, channel_indexes: Optional[Sequence[int]] = None,
                   write: bool = False) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        doc = json.load(f)
    report = link_scan(doc, zone_index, channel_indexes)
    if write and report["changed"]:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(doc, f, indent=2)
    return report
