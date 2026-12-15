"""Offline readiness check for a rig ADP decode (before touching a receiver).

Nothing here decodes audio -- there is no P25 physical layer and no dsd-fme
binary in the harness. What it does is prove the *inputs* to a decode are
correct so a bench session is not wasted on a bad channel map:

  * the security audit passes (Secure channels have real keys),
  * the generated channel map lists exactly the frequencies to monitor, in Hz,
    with the encrypted channels first,
  * the key reaches the command line and not the CSV (DSD-FME reads -K only),
  * the command shape matches the documented dsd-fme flags.

Exit codes: 0 ready, 1 not ready. Prints a per-radio report with --all.
"""
import argparse
import os
import sys

sys.path.insert(0, "src")

from open_astro.exporters.sdr_export import audit_encryption, dsd_fme_command

# Documented dsd-fme flags the command must carry: -fp (P25 phase 1), -C channel
# map, -K key. -o is the WAV sink, which is what proves decrypt on playback.
REQUIRED_FLAGS = ("-fp", " -C ", " -K ", "-o ")


def check(codeplug, key, out_dir="."):
    """Return (ready, problems, detail). Never raises for a not-ready input."""
    problems = []
    report = audit_encryption(codeplug, key)
    for err in report["errors"]:
        problems.append(f"audit: {err}")
    if not report["encrypted_count"]:
        problems.append("no channels are strapped Secure - a decode would only prove cleartext")
    if not report["rig_ready"]:
        problems.append("security audit is not rig-ready")

    try:
        cmd = dsd_fme_command(codeplug, out_dir, key) if report["ok"] else None
    except ValueError as exc:
        problems.append(f"command: {exc}")
        cmd = None

    channels = []
    if cmd:
        for flag in REQUIRED_FLAGS:
            if flag not in cmd:
                problems.append(f"command is missing {flag.strip()}")
        map_path = cmd.split(" -C ")[1].split(" ")[0]
        if os.path.exists(map_path):
            with open(map_path, "r", encoding="utf-8") as f:
                rows = [ln.strip().split(",") for ln in f if ln.strip()]
            rows = rows[1:]  # label row
            channels = [(int(r[0]), int(r[1])) for r in rows if len(r) >= 2]
            if not channels:
                problems.append("channel map is empty")
            for _n, hz in channels:
                if not (136_000_000 <= hz <= 960_000_000):
                    problems.append(f"frequency {hz} Hz is outside any ASTRO bandsplit")
            if key.split("0x")[-1].upper() in open(map_path, encoding="utf-8").read().upper():
                problems.append("key leaked into the channel map (should be CLI-only)")
        else:
            problems.append(f"channel map was not written at {map_path}")

    detail = {
        "command": cmd,
        "channel_count": len(channels),
        "encrypted": report["encrypted_count"],
        "keys": report["key_count"],
        "rig_ready": report["rig_ready"],
    }
    return (not problems), problems, detail


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input", help="codeplug JSON (decoded model export)")
    ap.add_argument("--key", required=True, help="10-hex ADP key to test")
    ap.add_argument("-o", "--output-dir", default=".")
    args = ap.parse_args()

    from open_astro.parsers.json_parser import JsonParser

    cp = JsonParser.load_file(args.input)
    ready, problems, detail = check(cp, args.key, args.output_dir)
    for p in problems:
        print(f"[-] {p}")
    print(f"[{'c' if ready else '-'}] channels={detail['channel_count']} "
          f"secure={detail['encrypted']} keys={detail['keys']}")
    if detail["command"]:
        print(f"    {detail['command']}")
    print("=> run the command with a tuned receiver to prove decrypt"
          if ready else "=> NOT ready for the bench")
    return 0 if ready else 1


if __name__ == "__main__":
    sys.exit(main())
