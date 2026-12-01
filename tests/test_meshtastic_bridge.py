"""Tests for the virtual Meshtastic / LoRa companion bridge exporter."""
from __future__ import annotations

import json
import os
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(REPO_ROOT, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from open_astro.exporters.meshtastic_bridge import (
    MeshtasticRadioBeacon,
    decode_bridge_frame,
    encode_bridge_frame,
    export_meshtastic_profile,
)


def test_export_meshtastic_profile_from_real_backup():
    sample = os.path.join(REPO_ROOT, "backups", "Radio4_RedmondPD_721CLZ0655_codeplug.json")
    with open(sample, "r", encoding="utf-8") as f:
        cp = json.load(f)

    profile = export_meshtastic_profile(cp, callsign="K7OA-1")
    assert profile["callsign"] == "K7OA-1"
    assert profile["serial_number"] == "721CLZ0655"
    assert profile["modem_preset"] == "LONG_FAST"
    assert profile["channel_count"] > 100
    first = profile["beacons"][0]
    assert len(first["meshtastic_text"]) <= 200
    assert "[OA] K7OA-1" in first["meshtastic_text"]


def test_meshtastic_beacon_loopback_and_cot_xml():
    beacon = MeshtasticRadioBeacon(
        callsign="K7OA-2",
        radio_model="Motorola XTL 5000",
        serial_number="500XTL0001",
        active_zone="ZONE 1",
        active_channel="TAC 1",
        rx_mhz=851.5125,
        tx_mhz=851.5125,
        rx_only=True,
        nac="$293",
        lat=47.6740,
        lon=-122.1215,
    )
    frame = encode_bridge_frame(beacon)
    decoded = decode_bridge_frame(frame)
    assert decoded == beacon
    cot = decoded.to_cot_xml()
    assert 'uid="OPENASTRO-500XTL0001"' in cot
    assert 'callsign="K7OA-2"' in cot
    assert "[RX-ONLY]" in cot
