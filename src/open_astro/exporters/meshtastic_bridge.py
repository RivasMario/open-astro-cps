"""Meshtastic / LoRa Companion Bridge for OpenAstro CPS codeplugs (offline/virtual).

Generates Meshtastic-compatible channel presets, tactical callsign/channel status
JSON frames, and ATAK/CoT-compatible XML position/radio-status beacons from an
OpenAstro codeplug JSON without requiring live LoRa hardware.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from typing import Any


@dataclass
class MeshtasticRadioBeacon:
    callsign: str
    radio_model: str
    serial_number: str
    active_zone: str
    active_channel: str
    rx_mhz: float
    tx_mhz: float
    rx_only: bool
    nac: str = "$293"
    lat: float = 0.0
    lon: float = 0.0
    alt_m: float = 0.0

    def to_compact_text(self) -> str:
        """Format a <= 200-byte Meshtastic text-channel status payload."""
        mode = "RX-ONLY" if self.rx_only else "TX/RX"
        return (
            f"[OA] {self.callsign} ({self.radio_model}) | "
            f"{self.active_zone}/{self.active_channel} "
            f"{self.rx_mhz:.4f}MHz NAC:{self.nac} [{mode}]"
        )

    def to_cot_xml(self, uid: str | None = None) -> str:
        """Build a minimal ATAK Cursor-on-Target (CoT) XML event for virtual testing."""
        now = datetime.now(timezone.utc)
        iso_now = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        stale = now.replace(year=now.year).strftime("%Y-%m-%dT%H:%M:%SZ")
        event_uid = uid or f"OPENASTRO-{self.serial_number}"
        return (
            f'<event version="2.0" uid="{event_uid}" type="a-f-G-U-C" '
            f'how="m-g" time="{iso_now}" start="{iso_now}" stale="{stale}">'
            f'<point lat="{self.lat:.6f}" lon="{self.lon:.6f}" hae="{self.alt_m:.1f}" ce="9999.0" le="9999.0"/>'
            f'<detail><contact callsign="{self.callsign}"/>'
            f'<remarks>{self.to_compact_text()}</remarks></detail></event>'
        )


def export_meshtastic_profile(codeplug: dict[str, Any], callsign: str = "OPENASTRO-1") -> dict[str, Any]:
    """Build a Meshtastic companion bridge profile from an OpenAstro codeplug dict."""
    model = codeplug.get("radio_model") or codeplug.get("model") or "ASTRO 25"
    serial = codeplug.get("serial_number") or codeplug.get("serial") or "UNKNOWN"
    zones = codeplug.get("zones") or []

    beacons: list[dict[str, Any]] = []
    for z in zones:
        z_name = str(z.get("name") or f"Zone {z.get('zone_number', 1)}")
        for ch in z.get("channels") or []:
            beacon = MeshtasticRadioBeacon(
                callsign=callsign,
                radio_model=str(model),
                serial_number=str(serial),
                active_zone=z_name,
                active_channel=str(ch.get("name") or f"CH{ch.get('channel_number', 1)}"),
                rx_mhz=float(ch.get("rx_frequency") or 0.0),
                tx_mhz=float(ch.get("tx_frequency") or 0.0),
                rx_only=bool(ch.get("rx_only", False)),
                nac=str(ch.get("rx_nac") or "$293"),
            )
            entry = asdict(beacon)
            entry["meshtastic_text"] = beacon.to_compact_text()
            beacons.append(entry)

    return {
        "bridge_version": "0.3.0",
        "callsign": callsign,
        "radio_model": model,
        "serial_number": serial,
        "lora_region": "US",
        "modem_preset": "LONG_FAST",
        "channel_count": len(beacons),
        "beacons": beacons,
    }


def encode_bridge_frame(beacon: MeshtasticRadioBeacon) -> bytes:
    """Serialize a beacon into a length-prefixed UTF-8 frame for virtual loopback tests."""
    payload = json.dumps(asdict(beacon), separators=(",", ":")).encode("utf-8")
    return len(payload).to_bytes(2, "big") + payload


def decode_bridge_frame(frame: bytes) -> MeshtasticRadioBeacon:
    """Deserialize a length-prefixed virtual bridge frame."""
    if len(frame) < 2:
        raise ValueError("Bridge frame too short")
    length = int.from_bytes(frame[:2], "big")
    body = frame[2 : 2 + length]
    if len(body) != length:
        raise ValueError("Truncated bridge frame")
    data = json.loads(body.decode("utf-8"))
    return MeshtasticRadioBeacon(**data)
