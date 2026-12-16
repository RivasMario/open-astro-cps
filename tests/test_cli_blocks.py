"""Tests for open-astro blocks / block / set-field."""
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from open_astro.cli import main
from open_astro.parsers import CpgParser

CPG = Path(__file__).resolve().parents[1] / "backups" / "205CFR2930.cpg"
pytestmark = pytest.mark.skipif(not CPG.exists(), reason="backups/205CFR2930.cpg absent")


def run(*argv):
    with patch("sys.argv", ["open-astro", *map(str, argv)]):
        main()


def test_blocks_lists_zone_block(capsys):
    run("blocks", CPG)
    assert "0x000d" in capsys.readouterr().out


def test_blocks_json(capsys):
    run("blocks", CPG, "--json")
    rows = json.loads(capsys.readouterr().out)
    assert any(r["tag"] == "0x000d" and r["known"] for r in rows)


def test_block_shows_zones(capsys):
    run("block", CPG, "0x000d")
    out = capsys.readouterr().out
    assert "Zone Name" in out and "Z1" in out and "Z2" in out


def _payloads(path):
    p = CpgParser(str(path))
    p.parse()
    return {(o["tag"], o["instance"]): o["payload"] for o in p.objects()}


def test_set_field_renames_zone(tmp_path, capsys):
    out = tmp_path / "o.cpg"
    run("set-field", CPG, "0x000d", "Zone Name", "BENCH", "-o", out, "--path", "11513,0")
    assert "Z1" in capsys.readouterr().out
    run("block", out, "0x000d")
    txt = capsys.readouterr().out
    assert "BENCH" in txt and "Z2" in txt
    a, b = _payloads(CPG), _payloads(out)
    diff = [k for k in a if a[k] != b[k]]
    assert diff == [(0x000d, 0)] or all(k[0] == 0x000d for k in diff)


def test_set_field_ambiguous_name(tmp_path, capsys):
    with pytest.raises(SystemExit):
        run("set-field", CPG, "0x000d", "Zone Name", "X", "-o", tmp_path / "o.cpg")
    assert "ambiguous" in capsys.readouterr().out


def test_set_field_refuses_same_file(tmp_path, capsys):
    with pytest.raises(SystemExit):
        run("set-field", CPG, "0x000d", "Zone Name", "X", "-o", CPG, "--path", "11513,0")
    assert "refusing" in capsys.readouterr().out
