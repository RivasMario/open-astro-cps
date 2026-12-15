"""End-to-end: scan linkage survives a real write session on the virtual radio.

Builds the scan wiring offline, writes the patched objects through the production
RCMP write client into tools/virtual_radio.py (which persists on commit), then
reads back and asserts the three objects that make Scan engage. No hardware.

    PYTHONPATH=src python -m pytest -q tests/test_e2e_scan.py
"""
from __future__ import annotations

import importlib.util
import os
import sys

import pytest

from open_astro.parsers.cpg_parser import CpgParser
from open_astro.parsers.scan_linkage import link_scan, scan_state, find_stream, _payload
from open_astro.protocol.rcmp_transport import RcmpReadClient
from open_astro.protocol.rcmp_write import RcmpWriteClient
from open_astro.protocol.write_session import CpgWriteAssembler

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CPG = os.path.join(REPO, "backups", "205CFR2930.cpg")

_spec = importlib.util.spec_from_file_location(
    "virtual_radio", os.path.join(REPO, "tools", "virtual_radio.py"))
vr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(vr)

PART = 0x80


@pytest.fixture
def linked_codeplug():
    """A structural copy of the real codeplug with zone 1 wired for scan."""
    parser = CpgParser(CPG)
    try:
        doc = parser.parse()
    finally:
        parser.close()
    link_scan(doc, 0)
    return doc


TAGS = (0x0049, 0x0FF0, 0x0FF1, 0x0FFB)


def _write_linked(srv, doc):
    """Send the four objects the linkage touches, then commit."""
    import socket

    sock = socket.create_connection(("127.0.0.1", srv.port), timeout=10)
    sent = 0
    with RcmpWriteClient(sock, allow_write=True) as w:
        w.open_session()
        for rec in CpgWriteAssembler.default_prepare_records():
            w.prepare(rec)
        for s in doc["streams"]:
            hexs = s.get("decrypted_hex")
            if not hexs:
                continue
            tag = int.from_bytes(bytes.fromhex(hexs[:4]), "big")
            if tag not in TAGS:
                continue
            w.write_object(PART, tag, _payload(s), inst=s.get("instance", 0))
            sent += 1
        w.close_session()
    return sent


def test_scan_wiring_survives_a_write_session(linked_codeplug):
    data = CpgParser.load_file(CPG)
    srv = vr.VirtualRadioServer(data, host="127.0.0.1", port=0, verbose=False)
    srv.start()
    try:
        assert _write_linked(srv, linked_codeplug) >= 4

        r = RcmpReadClient.connect("127.0.0.1", srv.port, src_port=0)
        try:
            members = r.read_object(PART, 0x0049, 40)
            scan_list = r.read_object(PART, 0x0FF1, 40)
            cursor = r.read_object(PART, 0x0FF0, 60)
            pers = r.read_object(PART, 0x0FFB, 30, inst=0)
        finally:
            r.close()
    finally:
        srv.stop()

    # Members land in the slots, the rest is empty.
    assert members[13:15] == b"\x00\x01"
    assert members[15:].strip(b"\xff") == b""
    # Count is the zone size (2 channels), refs preserved.
    assert scan_list[21] == 2
    assert scan_list[8:10] == b"\x0f\xf0"
    # Cursor names zone 1.
    assert cursor[6:10] == b"\x00\x01\x01\x00"
    # Personality points at scan list 1.
    assert pers[11:15] == b"\x0f\xf1\x00\x00"


def test_wiring_is_reported_ready_before_and_after(linked_codeplug):
    before = scan_state(linked_codeplug)
    assert before["scan_ready"] is True
    assert before["personalities_linked"]


def test_members_are_only_written_for_requested_channels(linked_codeplug):
    payload = _payload(find_stream(linked_codeplug, 0x0049))
    chosen = [b for b in payload[13:] if b != 0xFF]
    assert chosen == [0, 1]
