"""Tests for scan linkage -- the "Scan button does nothing" fix.

Ground truth for the populated shapes: the 407CHT0214 personality/scan triplet and
the Radio 4 working objects recorded in `backups/Radio4_RedmondPD_721CLZ0655_master_codeplug.json`.
"""
import json
import unittest

from open_astro.parsers.scan_linkage import (
    ScanLinkError, MISSING, REF_OFFSET, link_personalities, link_scan, references_scan_list,
    scan_state, _payload, find_stream, _set_payload,
)


def stream(tag, instance, payload_hex):
    """Build a structural stream entry with a valid tag/instance/len/CRC frame."""
    payload = bytes.fromhex(payload_hex)
    blob = tag.to_bytes(2, "big") + instance.to_bytes(2, "big")
    framed = blob + (len(payload) + 2).to_bytes(2, "big") + payload
    from open_astro.parsers.cpg_parser import crc16_ccitt
    framed += crc16_ccitt(framed[6:]).to_bytes(2, "big")
    return {"name": "DataStg/Strm_x", "instance": instance, "decrypted_hex": framed.hex()}


# Shape taken from 205CFR2930: null ref, empty member list.
PERS_NULL = "000fcd000040748000001c000000000102000122200001000003801000000fbe00000000000001010101000ffa00000ff30000000000000ff7000000000000262626260000000000000000"
# Same record as 407CHT0214 (the working radio): ref -> 0x0FF1:0 at offset 11.
PERS_LINKED = "000fcd00004c748011001d0ff100000182000022220000010203801000000fbe00000000000001010101000ffa00000ff30000000000000ff7000000000000262626260000000000000000"

MEMBERS_EMPTY = "00010012003200140fcf000000ffffffffffffffffffffffffffffffffffff"
CURSOR_EMPTY = "00000000000f000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
LIST_EMPTY = "00010003000f000f0ff0000000ffffff000fe7000000000000000000000a"
# Radio 4's working objects.
LIST_WORKING = "00010003000f000f0ff000001601ff00000fe7000003000000000000000a"
CURSOR_WORKING = "00000000000f010001000000000000000000000000000000000000000000000000000000000000000000000000000000000000"


def make_doc(pers=("null", ), members=MEMBERS_EMPTY, cursor=CURSOR_EMPTY, lst=LIST_EMPTY):
    pers_payload = {
        "null": PERS_NULL, "linked": PERS_LINKED,
    }
    streams = [stream(0x0049, 0, members), stream(0x0FF0, 0, cursor), stream(0x0FF1, 0, lst)]
    for i, kind in enumerate(pers):
        streams.append(stream(0x0FFB, i, pers_payload[kind]))
    return {"format": "cpg/structural", "streams": streams}


class TestDetection(unittest.TestCase):
    def test_null_ref_is_not_linked(self):
        self.assertFalse(references_scan_list(bytes.fromhex(PERS_NULL)))

    def test_ground_truth_ref_is_linked(self):
        self.assertTrue(references_scan_list(bytes.fromhex(PERS_LINKED)))
        self.assertEqual(bytes.fromhex(PERS_LINKED)[REF_OFFSET:REF_OFFSET + 4].hex(), "0ff10000")

    def test_scan_state_flags_empty_list_and_null_ref(self):
        state = scan_state(make_doc())
        self.assertFalse(state["scan_ready"])
        self.assertEqual(len(state["problems"]), 2)

    def test_scan_state_on_ground_truth_is_not_ready_only_for_members(self):
        state = scan_state(make_doc(pers=("linked",), lst=LIST_WORKING, cursor=CURSOR_WORKING))
        # Ref is present, so only the (deliberately still empty) member list flags.
        self.assertEqual(state["personalities_linked"], [0])
        self.assertTrue(all("personality" not in p for p in state["problems"]))


class TestLinking(unittest.TestCase):
    def test_link_personality_plants_the_ref(self):
        doc = make_doc()
        self.assertEqual(link_personalities(doc), 1)
        self.assertEqual(_payload(doc["streams"][3])[REF_OFFSET:REF_OFFSET + 4].hex(), "0ff10000")

    def test_link_is_idempotent(self):
        doc = make_doc()
        self.assertEqual(link_personalities(doc), 1)
        self.assertEqual(link_personalities(doc), 0)

    def test_members_and_cursor_match_ground_truth_shape(self):
        doc = make_doc(pers=("linked",))
        report = link_scan(doc, zone_index=0, channel_indexes=(0, 1))
        self.assertTrue(report["changed"])
        self.assertEqual(report["personalities_linked"], 0)   # already linked

        members = _payload(find_stream(doc, 0x0049))
        self.assertEqual(members[13:15].hex(), "0001")
        self.assertEqual(members[15:], bytes([MISSING]) * (len(members) - 15))

        cursor = _payload(find_stream(doc, 0x0FF0))
        self.assertEqual(cursor[6:10].hex(), "00010100")   # zone count, 1-based zone, channel count

        self.assertEqual(_payload(find_stream(doc, 0x0FF1))[21], 2)

    def test_list_header_matches_radio4_count_width(self):
        doc = make_doc(pers=("linked",))
        link_scan(doc, 0, (0, 1, 2))
        body = _payload(find_stream(doc, 0x0FF1))
        self.assertEqual(body[21], 3)       # Radio 4 records a bare u8 count here
        self.assertEqual(body[8:10].hex(), "0ff0")   # neighbouring ref preserved
        self.assertEqual(body[29], 0x0A)             # trailer preserved

    def test_linked_streams_keep_a_valid_crc(self):
        from open_astro.parsers.cpg_parser import crc16_ccitt
        doc = make_doc()
        result = link_scan(doc, 0, (0,))
        self.assertTrue(result["changed"])
        for s in doc["streams"]:
            blob = bytes.fromhex(s["decrypted_hex"])
            self.assertEqual(blob[4:6], (len(blob) - 6).to_bytes(2, "big"))
            crc = int.from_bytes(blob[-2:], "big")
            self.assertEqual(crc16_ccitt(blob[6:-2]), crc)

    def test_rejects_empty_member_list(self):
        with self.assertRaises(ScanLinkError):
            link_scan(make_doc(), 0, ())

    def test_rejects_more_than_sixteen_members(self):
        with self.assertRaises(ScanLinkError):
            link_scan(make_doc(), 0, tuple(range(17)))

    def test_rejects_non_structural_document(self):
        with self.assertRaises(ScanLinkError):
            link_scan({"zones": []}, 0, (0,))


if __name__ == "__main__":
    unittest.main()
