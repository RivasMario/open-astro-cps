import json
import os
import tempfile
import unittest

from open_astro.parsers.button_edit import (
    BUTTON_POSITIONS,
    FUNCTION_TOKENS,
    HEADER_LEN,
    TAG_BTN_CONV,
    TAG_BTN_TRK,
    TAG_MENU_CONV,
    TAG_MENU_TRK,
    ButtonPatchError,
    ButtonPatcher,
    resolve_function,
    resolve_position,
)

# Real 0x0020:0 (Conv) and 0x0022:0 (Trk) payloads from backups/205CFR2930.cpg:
# Non-Dist ILS header 0000 0002 0007 0007 + 7 [BCO_id, token] pairs.
CONV_HEX = "0000000200070007031f041d601861196225941f8623"
TRK_HEX = "00000002000700070323041d60186138622994238623"
MENU_CONV_HEX = "00000001001000071e2136371c1a8e"  # ZONE SCAN PROG VIEW MUTE DIR CLCK


def make_objects():
    return [
        {"tag": TAG_BTN_CONV, "instance": 0, "partition": 0x80, "payload": bytes.fromhex(CONV_HEX)},
        {"tag": TAG_BTN_TRK, "instance": 0, "partition": 0x80, "payload": bytes.fromhex(TRK_HEX)},
        {"tag": TAG_MENU_CONV, "instance": 0, "partition": 0x80, "payload": bytes.fromhex(MENU_CONV_HEX)},
    ]


class TestResolvers(unittest.TestCase):
    def test_official_unified_tokens(self):
        self.assertEqual(resolve_function("light"), 0x18)
        self.assertEqual(resolve_function("monitor"), 0x19)
        self.assertEqual(resolve_function("talkaround"), 0x1a)
        self.assertEqual(resolve_function("mute"), 0x1c)
        self.assertEqual(resolve_function("channel-select"), 0x1d)
        self.assertEqual(resolve_function("zone-select"), 0x1e)
        self.assertEqual(resolve_function("emergency"), 0x1f)
        self.assertEqual(resolve_function("scan"), 0x21)
        self.assertEqual(resolve_function("unprogrammed"), 0x23)
        self.assertEqual(resolve_function("prog"), 0x36)
        self.assertEqual(resolve_function("scan-list-program"), 0x36)
        self.assertEqual(resolve_function("nuisance-delete"), 0x3a)
        self.assertEqual(resolve_function("clock"), 0x8e)

    def test_function_by_hex(self):
        self.assertEqual(resolve_function("0x21"), 0x21)
        self.assertEqual(resolve_function("1f"), 0x1f)
        self.assertEqual(resolve_function("0x36"), 0x36)

    def test_function_unknown_raises(self):
        with self.assertRaises(ButtonPatchError):
            resolve_function("teleport")

    def test_position_and_aliases(self):
        self.assertEqual(resolve_position("orange")[1], 0)
        self.assertEqual(resolve_position("top")[1], 0)
        self.assertEqual(resolve_position("purple")[1], 2)
        self.assertEqual(resolve_position("side3")[1], 4)

    def test_position_unknown_raises(self):
        with self.assertRaises(ButtonPatchError):
            resolve_position("pinky")


class TestButtonPatcher(unittest.TestCase):
    def test_count_pairs_and_menus(self):
        p = ButtonPatcher(make_objects())
        self.assertEqual(p.button_count(), 7)
        self.assertEqual(p.current_tokens("conv"), [0x1f, 0x1d, 0x18, 0x19, 0x25, 0x1f, 0x23])
        self.assertEqual(p.current_tokens("trk"), [0x23, 0x1d, 0x18, 0x38, 0x29, 0x23, 0x23])
        self.assertEqual(p.current_menu_items("conv"), [0x1e, 0x21, 0x36, 0x37, 0x1c, 0x1a, 0x8e])

    def test_patch_side3_preserves_bco_id(self):
        objs = make_objects()
        p = ButtonPatcher(objs)
        p.patch_button("side3", "scan", press="conv")
        pairs = p.current_pairs("conv")
        self.assertEqual(pairs[4], (0x62, 0x21))  # BCO 0x62 preserved, token -> Scan (0x21)
        self.assertEqual(p.current_pairs("trk")[4], (0x62, 0x29))  # Trk untouched
        edits = p.generate_edits(objs)
        self.assertEqual(len(edits), 1)
        self.assertTrue(edits[0].startswith("80:0020:0:"))

    def test_patch_both_modes(self):
        objs = make_objects()
        p = ButtonPatcher(objs)
        p.patch_button("orange", "scan", press="both")
        self.assertEqual(p.current_pairs("conv")[0], (0x03, 0x21))
        self.assertEqual(p.current_pairs("trk")[0], (0x03, 0x21))
        self.assertEqual(len(p.generate_edits(objs)), 2)

    def test_purple_backlight_warning(self):
        p = ButtonPatcher(make_objects())
        notes = p.patch_button("side1", "scan")
        self.assertTrue(any("backlight" in n.lower() for n in notes))

    def test_no_edit_when_unchanged(self):
        objs = make_objects()
        p = ButtonPatcher(objs)
        p.patch_button("side1", "light")  # already 0x18 on BCO 0x60
        self.assertEqual(p.generate_edits(objs), [])

    def test_missing_table_raises(self):
        with self.assertRaises(ButtonPatchError):
            ButtonPatcher([]).button_count()

    def test_from_file_structural_dump_shape(self):
        from open_astro.parsers.cpg_writer import crc16_ccitt

        payload = bytes.fromhex(CONV_HEX)
        crc = crc16_ccitt(payload)
        blob = b"\x00\x20\x00\x00" + (len(payload) + 2).to_bytes(2, "big") + payload + crc.to_bytes(2, "big")
        doc = {"streams": [{"name": "DataStg/Strm_50", "decrypted_hex": blob.hex()}]}
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
            json.dump(doc, tf)
            path = tf.name
        try:
            p = ButtonPatcher.from_file(path)
            self.assertEqual(p.button_count(), 7)
            self.assertEqual(p.current_pairs("conv")[0], (0x03, 0x1f))
            self.assertEqual(p.generate_edits(), [])
        finally:
            os.remove(path)


if __name__ == "__main__":
    unittest.main()
