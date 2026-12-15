"""Rig decode readiness check (offline)."""
import os
import tempfile
import unittest

from open_astro.models.channel import Channel
from open_astro.models.codeplug import EncryptionKey, RadioCodeplug, Zone

import importlib.util

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location(
    "decode_check", os.path.join(REPO, "tools", "decode_check.py"))
dc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dc)

KEY = "A1B2C3D4E5"


def cp(channels, keys=None):
    return RadioCodeplug(
        radio_model="H46UCF9PW6AN", bandsplit="700/800 MHz", serial_number="205CFR2930",
        zones=[Zone(zone_number=1, name="Z", channels=channels)],
        encryption_keys=[EncryptionKey(1, "K1", "ADP", KEY)] if keys is None else keys,
    )


def secure(**kw):
    base = dict(voice_type="ASTRO P25", secure_strapping="Secure", key_id=1)
    base.update(kw)
    return Channel(1, "SEC", 852.0, 852.0, **base)


class TestReady(unittest.TestCase):
    def test_clean_secure_channel_is_ready(self):
        with tempfile.TemporaryDirectory() as d:
            ready, problems, detail = dc.check(cp([secure()]), KEY, d)
        self.assertTrue(ready, problems)
        self.assertEqual(detail["channel_count"], 1)
        self.assertIn("-K " + KEY, detail["command"])

    def test_keys_but_only_clear_channels_is_not_ready(self):
        with tempfile.TemporaryDirectory() as d:
            ready, problems, _ = dc.check(cp([Channel(1, "CLR", 851.0, 851.0)]), KEY, d)
        self.assertFalse(ready)
        self.assertTrue(any("only prove cleartext" in p for p in problems))

    def test_secure_without_key_is_not_ready(self):
        with tempfile.TemporaryDirectory() as d:
            ready, problems, _ = dc.check(cp([secure(key_id=None)]), KEY, d)
        self.assertFalse(ready)
        self.assertTrue(any("no key assigned" in p for p in problems))

    def test_secure_with_no_key_table_is_not_ready(self):
        with tempfile.TemporaryDirectory() as d:
            ready, problems, _ = dc.check(cp([secure()], []), KEY, d)
        self.assertFalse(ready)
        self.assertTrue(any("defines no keys" in p for p in problems))


if __name__ == "__main__":
    unittest.main()
