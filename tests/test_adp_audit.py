"""ADP security audit + rig decode command."""
import unittest

from open_astro.exporters.sdr_export import audit_encryption, dsd_fme_command
from open_astro.models.channel import Channel
from open_astro.models.codeplug import EncryptionKey, RadioCodeplug, Zone

KEY = "A1B2C3D4E5"


def cp(channels, keys=None):
    return RadioCodeplug(
        radio_model="H46UCF9PW6AN",
        bandsplit="700/800 MHz",
        zones=[Zone(zone_number=1, name="ZONE 1", channels=channels)],
        encryption_keys=keys if keys is not None else [EncryptionKey(1, "K1", "ADP", KEY)],
    )


def secure(**kw):
    base = dict(voice_type="ASTRO P25", secure_strapping="Secure", key_id=1, key_name="K1")
    base.update(kw)
    return Channel(2, "SEC", 852.0, 852.0, **base)


class TestAudit(unittest.TestCase):
    def test_clean_secure_channel_passes(self):
        report = audit_encryption(cp([Channel(1, "CLR", 851.0, 851.0, voice_type="ASTRO P25"), secure()]), KEY)
        self.assertTrue(report["ok"], report["errors"])
        self.assertTrue(report["rig_ready"])
        self.assertEqual(report["encrypted_channels"], ["ZONE 1/SEC"])

    def test_secure_channel_without_key_id_fails(self):
        report = audit_encryption(cp([secure(key_id=None)]), KEY)
        self.assertFalse(report["ok"])
        self.assertTrue(any("no key assigned" in e for e in report["errors"]))

    def test_unknown_key_id_fails(self):
        report = audit_encryption(cp([secure(key_id=7)]), KEY)
        self.assertFalse(report["ok"])
        self.assertTrue(any("unknown key id 7" in e for e in report["errors"]))

    def test_empty_key_body_fails(self):
        report = audit_encryption(cp([secure()], [EncryptionKey(1, "K1", "ADP", "")]), KEY)
        self.assertFalse(report["ok"])
        self.assertTrue(any("empty key body" in e for e in report["errors"]))

    def test_short_key_body_fails(self):
        report = audit_encryption(cp([secure()], [EncryptionKey(1, "K1", "ADP", "A1B2")]), KEY)
        self.assertFalse(report["ok"])

    def test_secure_channels_with_no_keys_fails(self):
        report = audit_encryption(cp([secure()], []), KEY)
        self.assertFalse(report["ok"])
        self.assertTrue(any("defines no keys" in e for e in report["errors"]))

    def test_all_clear_is_ok_but_warns(self):
        report = audit_encryption(cp([Channel(1, "CLR", 851.0, 851.0)], []), None)
        self.assertTrue(report["ok"])
        self.assertFalse(report["rig_ready"])          # no key supplied
        self.assertTrue(report["warnings"])

    def test_keys_but_no_secure_channels_is_ok(self):
        report = audit_encryption(cp([Channel(1, "CLR", 851.0, 851.0)]), KEY)
        self.assertTrue(report["ok"])
        self.assertEqual(report["encrypted_count"], 0)

    def test_supplied_key_wrong_length_fails(self):
        report = audit_encryption(cp([secure()]), "A1B2")
        self.assertFalse(report["ok"])
        self.assertFalse(report["rig_ready"])

    def test_unknown_strapping_warns(self):
        report = audit_encryption(cp([Channel(1, "X", 851.0, 851.0, secure_strapping="Weird")]), KEY)
        self.assertTrue(any("unknown strapping" in w for w in report["warnings"]))


class TestRigCommand(unittest.TestCase):
    def test_command_targets_encrypted_frequencies_and_passes_key(self):
        cmd = dsd_fme_command(cp([secure()]), ".", KEY)
        self.assertIn("-K " + KEY, cmd)
        self.assertIn("adp_chan_map.csv", cmd)

    def test_command_refuses_when_audit_fails(self):
        with self.assertRaises(ValueError):
            dsd_fme_command(cp([secure(key_id=None)]), ".", KEY)


if __name__ == "__main__":
    unittest.main()
