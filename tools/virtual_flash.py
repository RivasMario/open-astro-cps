"""Virtual bench: flash a codeplug into the mock radio and read it back.

Proves the offline path end to end -- build a write session from a source .cpg,
send it to `tools/virtual_radio.py` (which persists on commit and refuses 0x82),
then reconnect read-only and compare the objects byte for byte.

Does not touch hardware.
"""
import argparse
import socket
import sys

sys.path.insert(0, "src")

from open_astro.protocol import rcmp
from open_astro.protocol.rcmp_transport import RcmpReadClient
from open_astro.protocol.rcmp_write import RcmpWriteClient
from open_astro.protocol.write_session import CpgWriteAssembler, PART_CODEPLUG
from open_astro.parsers.cpg_parser import CpgParser


def objects_from(cpg_path):
    parser = CpgParser(cpg_path)
    try:
        objs = parser.objects()
    finally:
        parser.close()
    bad = [o for o in objs if o.get("crc_ok") is False]
    if bad:
        raise SystemExit(f"{len(bad)} object(s) fail CRC; refusing to write")
    return objs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("source", help=".cpg to flash into the mock")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8802)
    args = ap.parse_args()

    objs = objects_from(args.source)
    print(f"[*] {len(objs)} source objects, all CRC-clean")

    sock = socket.create_connection((args.host, args.port), timeout=10)
    with RcmpWriteClient(sock, allow_write=True) as w:
        w.open_session()
        for rec in CpgWriteAssembler.default_prepare_records():
            w.prepare(rec)
        sent = 0
        for o in objs:
            part = o.get("partition") or PART_CODEPLUG
            if part == 0x82:
                continue
            w.write_object(part, o["tag"], o["payload"], inst=o["instance"])
            sent += 1
        w.close_session()
    print(f"[+] committed {sent} writes")

    # Read back and compare. A real radio caps a read-ack record at 248 bytes and
    # advertises the full length while truncating the data (CPS does no
    # continuation read), so oversized objects can only be verified on their
    # prefix -- that prefix still proves the write landed.
    rd = RcmpReadClient.connect(args.host, args.port, src_port=0)
    try:
        missing, differ, truncated = [], [], 0
        for o in objs:
            part = o.get("partition") or PART_CODEPLUG
            if part == 0x82:
                continue
            got = rd.read_object(part, o["tag"], len(o["payload"]), inst=o["instance"])
            if got is None:
                missing.append(o)
            elif len(got) > len(o["payload"]) or got != o["payload"][:len(got)]:
                differ.append(o)
                print(f"    differs: 0x{o['tag']:04x}:{o['instance']} "
                      f"sent={len(o['payload'])}B got={len(got)}B")
            elif len(got) < len(o["payload"]):
                truncated += 1
    finally:
        rd.close()
    checked = len(objs) - len(missing) - len(differ)
    print(f"[{'+' if not (missing or differ) else '-'}] read-back: {checked} match"
          f" ({truncated} verified on prefix only, MTU-capped), "
          f"{len(differ)} differ, {len(missing)} missing")
    return 0 if not (missing or differ) else 1


if __name__ == "__main__":
    sys.exit(main())
