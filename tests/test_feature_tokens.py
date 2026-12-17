"""schema/feature_tokens.json: official ASTRO 25 unified feature token vocabulary
recovered from PatPort.exe R20 and verified against PatMobDepot.exe R15."""
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FT = json.load(open(os.path.join(ROOT, "schema", "feature_tokens.json"), encoding="utf-8"))


def test_unified_vocabulary_size():
    assert len(FT["unified_feature_tokens"]) == 108
    for tag in ("0x0016", "0x0017", "0x0020", "0x0022", "0x0014", "0x0015", "0x001b"):
        assert tag in FT["blocks"]


def test_token_0x36_and_205cfr2930_softkey_bar():
    menu16 = FT["blocks"]["0x0016"]["tokens"]
    menu17 = FT["blocks"]["0x0017"]["tokens"]
    assert "PROG" in menu16["0x36"]
    assert "PROG" in menu17["0x36"]
    # Factory 205CFR2930 0x0016:0 bytes: 1e 21 36 37 1c 1a 8e
    bar = [menu16[b][0] if isinstance(menu16[b], list) else menu16[b]
           for b in ("0x1e", "0x21", "0x36", "0x37", "0x1c", "0x1a", "0x8e")]
    assert bar == ["ZONE", "SCAN", "PROG", "VIEW", "MUTE", "DIR", "CLCK"]


def test_physical_button_tokens_and_bco_ids():
    b20 = FT["blocks"]["0x0020"]
    assert b20["tokens"]["0x18"] == "Light"
    assert b20["tokens"]["0x19"] == "Monitor"
    assert b20["tokens"]["0x1f"] == "Emergency"
    assert b20["tokens"]["0x21"] == "Scan"
    assert b20["tokens"]["0x3a"] == "Nuisance Delete"
    assert len(b20["bco_ids"]) == 7
