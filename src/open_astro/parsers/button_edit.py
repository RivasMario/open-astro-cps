"""Offline button-assignment and softkey-menu editing for ASTRO 25 codeplugs.

Verified directly against PatPort.exe R20 and PatMobDepot.exe R15 (see
`docs/findings/controls_and_tokens.md` and `schema/feature_tokens.json`):

  * `0x0020:0` — Conventional Physical Buttons (Non-Dist ILS 8-byte header,
    `ledSz = 2`, 7 `[BCO_id, feature_token]` pairs).
  * `0x0022:0` — Trunking Physical Buttons (same `[BCO_id, feature_token]` layout).
  * `0x0016:0` — Conventional LCD Display & Menu Softkey Items (`ledSz = 1`).
  * `0x0017:0` — Trunking LCD Display & Menu Softkey Items (`ledSz = 1`).

All control blocks share ONE unified ASTRO 25 feature token vocabulary (108
tokens in `schema/feature_tokens.json`).
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

TAG_BTN_CONV = 0x0020
TAG_BTN_TRK = 0x0022
TAG_MENU_CONV = 0x0016
TAG_MENU_TRK = 0x0017

# Backward-compatible aliases (previously pointed to 0x0016/0x0017 softkey menus).
TAG_BTN_SHORT = TAG_BTN_CONV
TAG_BTN_LONG = TAG_BTN_TRK

HEADER_LEN = 8  # Non-Dist ILS: [u16 listType=0][u16 ledSz][u16 maxLeq][u16 leq]

# Canonical slugs -> on-wire feature token from PatPort.exe R20 / schema/feature_tokens.json.
FUNCTION_TOKENS: Dict[str, int] = {
    "unprogrammed": 0x23,
    "blank": 0x26,
    "light": 0x18,
    "monitor": 0x19,
    "talkaround": 0x1a,
    "direct": 0x1a,
    "mute": 0x1c,
    "channel-select": 0x1d,
    "zone-select": 0x1e,
    "emergency": 0x1f,
    "scan": 0x21,
    "call-alert": 0x25,
    "page": 0x25,
    "pl-disable": 0x27,
    "volume-set-tone": 0x29,
    "tx-low-power": 0x2a,
    "status": 0x2b,
    "message": 0x2c,
    "prog": 0x36,
    "scan-list-program": 0x36,
    "view": 0x37,
    "site-display-search": 0x38,
    "nuisance-delete": 0x3a,
    "hub-monitor": 0x48,
    "clock": 0x8e,
    "zone-up": 0x01,
    "zone-down": 0x02,
}

# Load any additional official labels from schema/feature_tokens.json (without overwriting canonical slugs).
_SCHEMA_TOKENS_PATH = Path(__file__).resolve().parents[3] / "schema" / "feature_tokens.json"
_OFFICIAL_LABELS: Dict[int, str] = {}
if _SCHEMA_TOKENS_PATH.exists():
    try:
        _ft_doc = json.load(open(_SCHEMA_TOKENS_PATH, encoding="utf-8"))
        for _hex_k, _by_blk in _ft_doc.get("unified_feature_tokens", {}).items():
            _tok = int(_hex_k, 16)
            _pref = (
                _by_blk.get("0x0020_conv_buttons")
                or _by_blk.get("0x0022_trk_buttons")
                or _by_blk.get("0x0016_conv_menu")
                or _by_blk.get("0x0017_trk_menu")
                or next(iter(_by_blk.values()), None)
            )
            if isinstance(_pref, list) and _pref:
                _pref = _pref[0]
            if isinstance(_pref, str):
                _OFFICIAL_LABELS[_tok] = _pref
                _slug = re.sub(r"[^a-z0-9]+", "-", _pref.lower()).strip("-")
                if _slug and _slug not in FUNCTION_TOKENS:
                    FUNCTION_TOKENS[_slug] = _tok
    except Exception:
        pass

TOKEN_NAMES: Dict[int, str] = {}
for _name, _tok in FUNCTION_TOKENS.items():
    TOKEN_NAMES.setdefault(_tok, _name)

# Physical control slug -> (index in 0x0020/0x0022, human description).
BUTTON_POSITIONS: Dict[str, Tuple[int, str]] = {
    "orange": (0, "Top Orange Button (BCO 0x03)"),
    "rotary": (1, "Rotary / 16-Pos Selector (BCO 0x04)"),
    "side1": (2, "Side Button 1 / Purple (BCO 0x60)"),
    "side2": (3, "Side Button 2 / 1-Dot (BCO 0x61)"),
    "side3": (4, "Side Button 3 / 2-Dot (BCO 0x62)"),
    "rsm-orange": (5, "RSM Orange Button (BCO 0x94)"),
    "data": (6, "Data / Accessory Button (BCO 0x86)"),
}
BUTTON_BCO_IDS: Dict[str, int] = {
    "orange": 0x03,
    "rotary": 0x04,
    "side1": 0x60,
    "side2": 0x61,
    "side3": 0x62,
    "rsm-orange": 0x94,
    "data": 0x86,
}
BUTTON_ALIASES = {"top": "orange", "red": "orange", "purple": "side1"}
BACKLIGHT_SUPPRESSED = {"side1"}


class ButtonPatchError(Exception):
    pass


def resolve_function(name_or_value: str) -> int:
    """Map a function slug ('monitor', 'scan', 'prog') or hex byte ('0x21' / '21') to a token int."""
    key = str(name_or_value).strip().lower()
    if key in FUNCTION_TOKENS:
        return FUNCTION_TOKENS[key]
    slug = re.sub(r"[^a-z0-9]+", "-", key).strip("-")
    if slug in FUNCTION_TOKENS:
        return FUNCTION_TOKENS[slug]
    try:
        val = int(key, 16) if (key.startswith("0x") or any(c in "abcdef" for c in key)) else int(key, 0)
    except ValueError:
        raise ButtonPatchError(
            f"unknown function '{name_or_value}' (use a name like 'scan' or a hex byte like 0x21)")
    if not (0 <= val <= 0xFF):
        raise ButtonPatchError(f"function token 0x{val:x} out of byte range")
    return val


def resolve_position(slug: str) -> Tuple[str, int, str]:
    """Return (canonical_slug, index, description) for a physical button slug/alias."""
    key = str(slug).strip().lower()
    key = BUTTON_ALIASES.get(key, key)
    if key not in BUTTON_POSITIONS:
        raise ButtonPatchError(f"unknown button '{slug}' (see --list-buttons)")
    idx, desc = BUTTON_POSITIONS[key]
    return key, idx, desc


def function_label(token: int) -> str:
    name = TOKEN_NAMES.get(token) or _OFFICIAL_LABELS.get(token)
    return f"{name} (0x{token:02x})" if name else f"0x{token:02x} (unknown)"


def _normalize_mode(mode: str) -> List[Tuple[str, int]]:
    m = mode.strip().lower()
    if m in ("conv", "short"):
        return [("conv", TAG_BTN_CONV)]
    if m in ("trk", "trunking", "long"):
        return [("trk", TAG_BTN_TRK)]
    if m == "both":
        return [("conv", TAG_BTN_CONV), ("trk", TAG_BTN_TRK)]
    raise ButtonPatchError("mode/press must be 'conv'/'short', 'trk'/'long', or 'both'")


def _entry_stride(pl: bytes, default: int) -> int:
    if len(pl) >= 4:
        led = int.from_bytes(pl[2:4], "big")
        if led in (1, 2):
            return led
    return default


class ButtonPatcher:
    """Patch physical button tables (`0x0020` Conv / `0x0022` Trk, `[BCO_id, token]` pairs)
    and LCD softkey menu tables (`0x0016` Conv / `0x0017` Trk, 1-byte tokens)."""

    def __init__(self, objects: List[Dict[str, Any]]):
        self.objects = [dict(o) for o in objects]
        self._original_objects = [
            {
                **o,
                "payload": bytes(o["payload"]) if isinstance(o.get("payload"), (bytes, bytearray)) else o.get("payload")
            }
            for o in objects
        ]

    @classmethod
    def from_file(cls, path: str) -> "ButtonPatcher":
        """Load codeplug objects from a .cpg file or structural JSON dump."""
        import os
        from .cpg_parser import CpgParser

        if not os.path.exists(path):
            raise ButtonPatchError(f"file not found: {path}")

        if path.lower().endswith(".cpg"):
            parser = CpgParser(path)
            try:
                objs = parser.objects()
            finally:
                parser.close()
        else:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("streams"), list):
                objs = []
                for s in data["streams"]:
                    hexs = s.get("decrypted_hex")
                    if not hexs:
                        continue
                    blob = bytes.fromhex(hexs)
                    if len(blob) < 8:
                        continue
                    tag = int.from_bytes(blob[0:2], "big")
                    inst = int.from_bytes(blob[2:4], "big")
                    objs.append({
                        "tag": tag,
                        "instance": inst,
                        "partition": 0x80,
                        "payload": blob[6:-2],
                    })
            else:
                objs = data.get("objects", data)
                if not isinstance(objs, list):
                    raise ButtonPatchError("invalid JSON dump: expected 'objects' list")
                for o in objs:
                    if isinstance(o.get("payload"), str):
                        o["payload"] = bytes.fromhex(o["payload"])

        return cls(objs)

    def save_json(self, path: str) -> None:
        serializable = []
        for o in self.objects:
            entry = dict(o)
            if isinstance(entry.get("payload"), (bytes, bytearray)):
                entry["payload"] = entry["payload"].hex()
            serializable.append(entry)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"objects": serializable}, f, indent=2)

    def _find(self, tag: int, instance: int = 0) -> Optional[Dict[str, Any]]:
        for o in self.objects:
            if o.get("tag") == tag and o.get("instance", 0) == instance:
                return o
        return None

    def button_count(self) -> int:
        obj = self._find(TAG_BTN_CONV) or self._find(TAG_BTN_TRK)
        if not obj:
            raise ButtonPatchError("no physical button table (0x0020/0x0022) present in objects")
        pl = obj["payload"]
        if len(pl) < HEADER_LEN:
            raise ButtonPatchError("button table too short to hold a header")
        return int.from_bytes(pl[6:8], "big")

    def current_pairs(self, mode: str = "conv") -> List[Tuple[int, int]]:
        """Return `[(bco_id, token), ...]` for `0x0020` (conv) or `0x0022` (trk)."""
        targets = _normalize_mode(mode)
        tag = targets[0][1]
        obj = self._find(tag)
        if not obj:
            return []
        pl = obj["payload"]
        stride = _entry_stride(pl, 2)
        count = int.from_bytes(pl[6:8], "big")
        if stride == 2:
            return [(pl[HEADER_LEN + 2 * i], pl[HEADER_LEN + 2 * i + 1]) for i in range(count)]
        return [(0, pl[HEADER_LEN + i]) for i in range(count)]

    def current_tokens(self, press: str = "short") -> List[int]:
        """Return the feature token bytes for `conv`/`short` (`0x0020`) or `trk`/`long` (`0x0022`)."""
        return [tok for _, tok in self.current_pairs(press)]

    def current_menu_items(self, mode: str = "conv") -> List[int]:
        """Return LCD softkey menu token bytes from `0x0016` (conv) or `0x0017` (trk)."""
        tag = TAG_MENU_CONV if mode.strip().lower() in ("conv", "short") else TAG_MENU_TRK
        obj = self._find(tag)
        if not obj:
            return []
        pl = obj["payload"]
        count = int.from_bytes(pl[6:8], "big")
        return list(pl[HEADER_LEN:HEADER_LEN + count])

    def set_button(self, position: str, function: str, long_press: bool = False) -> List[str]:
        """Set a physical button assignment (`long_press=False` -> Conv 0x0020, `True` -> Trk 0x0022)."""
        return self.patch_button(position, function, press="trk" if long_press else "conv")

    def patch_button(self, position: str, function: str, press: str = "short") -> List[str]:
        """Set `position` to `function` for conv/short (`0x0020`), trk/long (`0x0022`), or both."""
        slug, idx, desc = resolve_position(position)
        token = resolve_function(function)
        want_bco = BUTTON_BCO_IDS[slug]
        targets = _normalize_mode(press)

        notes: List[str] = []
        touched = False
        for label, tag in targets:
            obj = self._find(tag)
            if not obj:
                notes.append(f"no {label} button table (0x{tag:04x}) present; skipped")
                continue
            pl = bytearray(obj["payload"])
            stride = _entry_stride(pl, 2)
            count = int.from_bytes(pl[6:8], "big")
            if stride == 2:
                hit = next((i for i in range(count) if pl[HEADER_LEN + 2 * i] == want_bco), None)
                if hit is None:
                    raise ButtonPatchError(
                        f"{slug} (BCO 0x{want_bco:02x}) not present in {label} table (0x{tag:04x})")
                pl[HEADER_LEN + 2 * hit + 1] = token
            else:
                if idx >= count:
                    raise ButtonPatchError(
                        f"{slug} is index {idx} but the {label} table has only {count} entries")
                pl[HEADER_LEN + idx] = token
            obj["payload"] = bytes(pl)
            touched = True
        if not touched:
            raise ButtonPatchError("no physical button table (0x0020/0x0022) was present to patch")
        if slug in BACKLIGHT_SUPPRESSED:
            notes.append(
                f"{desc} is hardwired to the LCD backlight on Model III radios; the LCD "
                f"controller may suppress this remap (software change still written).")
        return notes

    def generate_edits(self, original_objects: Optional[List[Dict[str, Any]]] = None) -> List[str]:
        """Emit `--edit PART:TAG:INST:HEX` strings for modified button/menu tables."""
        if original_objects is None:
            original_objects = getattr(self, "_original_objects", [])
        orig = {(o.get("tag"), o.get("instance", 0)): o.get("payload") for o in original_objects}
        edits: List[str] = []
        for o in self.objects:
            key = (o.get("tag"), o.get("instance", 0))
            if key[0] not in (TAG_BTN_CONV, TAG_BTN_TRK, TAG_MENU_CONV, TAG_MENU_TRK):
                continue
            if orig.get(key) is not None and orig[key] != o.get("payload"):
                part = o.get("partition", 0x80)
                edits.append(f"{part:02x}:{o['tag']:04x}:{o.get('instance', 0):x}:{o['payload'].hex()}")
        return edits
