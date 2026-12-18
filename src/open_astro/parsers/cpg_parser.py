"""
Offline .cpg codeplug parser.

Reads a Motorola ASTRO 25 .cpg file without a radio, using the format
reverse-engineered in docs/CPG_FILE_FORMAT.md:
  * container = OLE Structured Storage (compound file)
  * header    = 800-byte AdkMotFhHeader (model / serial / UUID / encrypt flags)
  * payload   = named ISH data streams, each encrypted + CRC-16-CCITT checked
  * crypto    = legacy RC4 keyed by MD5("A8Z6J9QP5")[:5] + 11 zero bytes

Status: the container, header size, RC4 key, and CRC-16 are verified. The exact
per-stream encryption (fhAdk's CFhAdkEncrypt adds a salt/expansion beyond plain
RC4) and the stream->field mapping still need a real sample to calibrate, so
this parser produces a faithful STRUCTURAL dump (header fields + per-stream
decrypted bytes + CRC status) rather than fully-typed channels yet. The CRC
column tells you immediately whether the stream crypto is right.

See also the standalone script cleanroom_flasher/cpg_reader.py.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional, Tuple

HEADER_SIZE = 0x320            # CFhAdkFileHeader::GetHeaderSize
HEADER_STREAM = "AdkFileHeader"   # confirmed from real .cpg samples (plaintext)
MASTER_PASSPHRASE = b"A8Z6J9QP5"  # fhAdk10c.dll @0x10012018
DIR_RECORD_SIZE = 10


def derive_rc4_key(passphrase: bytes = MASTER_PASSPHRASE) -> bytes:
    """40-bit CryptDeriveKey(CALG_RC4, CALG_MD5): MD5(pass)[:5] + 11 zero bytes."""
    return hashlib.md5(passphrase).digest()[:5] + b"\x00" * 11


def rc4(key: bytes, data: bytes) -> bytes:
    S = list(range(256))
    j = 0
    for i in range(256):
        j = (j + S[i] + key[i % len(key)]) & 0xFF
        S[i], S[j] = S[j], S[i]
    out = bytearray()
    i = j = 0
    for b in data:
        i = (i + 1) & 0xFF
        j = (j + S[i]) & 0xFF
        S[i], S[j] = S[j], S[i]
        out.append(b ^ S[(S[i] + S[j]) & 0xFF])
    return bytes(out)


def strm0_checksum(data: bytes) -> int:
    """Strm_0 directory checksum: big-endian `(sum(data) - 0x5555) & 0xFFFF`.
    Recovered from `fhAdk10c.dll` `CFhAdkIshArchHandler::CalcDirStrmChecksum` (`0x10008220`)."""
    return (sum(data) - 0x5555) & 0xFFFF


def crc16_ccitt(data: bytes, init: int = 0x0000) -> int:
    """CRC-16-CCITT, poly 0x1021 (cgIsh10c.dll @0x100077AA)."""
    crc = init
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if (crc & 0x8000) else (crc << 1) & 0xFFFF
    return crc


def _ascii_fields(blob: bytes, minlen: int = 3) -> List[str]:
    out, cur = [], bytearray()
    for b in blob:
        if 0x20 <= b < 0x7F:
            cur.append(b)
        else:
            if len(cur) >= minlen:
                out.append(cur.decode("latin1"))
            cur.clear()
    if len(cur) >= minlen:
        out.append(cur.decode("latin1"))
    return out


# AdkFileHeader field offsets, mapped from real samples (cleartext, 800 bytes):
HDR_UUID_OFF = 12     # 16-byte GUID (GetUUID)
HDR_MODEL_OFF = 28    # null-padded ASCII model number
HDR_SERIAL_OFF = 48   # null-padded ASCII serial number


def _cstr(blob: bytes, off: int, maxlen: int = 20) -> Optional[str]:
    """Null-terminated ASCII at a fixed offset."""
    if off >= len(blob):
        return None
    chunk = blob[off:off + maxlen].split(b"\x00", 1)[0]
    try:
        s = chunk.decode("ascii").strip()
    except UnicodeDecodeError:
        return None
    return s or None


def parse_header(blob: bytes) -> Dict[str, Any]:
    """Parse the cleartext 800-byte AdkFileHeader into named fields."""
    h: Dict[str, Any] = {}
    if len(blob) >= HDR_UUID_OFF + 16:
        h["uuid"] = blob[HDR_UUID_OFF:HDR_UUID_OFF + 16].hex()
    h["model"] = _cstr(blob, HDR_MODEL_OFF)
    h["serial"] = _cstr(blob, HDR_SERIAL_OFF)
    return h


def parse_directory(payload: bytes) -> List[Dict[str, Any]]:
    """Parse DataStg/Strm_0 directory payload into 10-byte stream descriptors.

    Accepts either a full decrypted Strm_0 stream (10*N + 2-byte trailer) or
    a raw multiple of 10 bytes. Each 10-byte record is:
      [tag: u16_be, instance: u16_be, flags: u16_be, stream_crc: u16_be, stream_id: u16_be]
    """
    if len(payload) >= 2 and len(payload) % DIR_RECORD_SIZE == 2:
        body = payload[:-2]
    else:
        body = payload[: (len(payload) // DIR_RECORD_SIZE) * DIR_RECORD_SIZE]

    records: List[Dict[str, Any]] = []
    for off in range(0, len(body), DIR_RECORD_SIZE):
        rec = body[off:off + DIR_RECORD_SIZE]
        tag = int.from_bytes(rec[0:2], "big")
        inst = int.from_bytes(rec[2:4], "big")
        flags = int.from_bytes(rec[4:6], "big")
        scrc = int.from_bytes(rec[6:8], "big")
        sid = int.from_bytes(rec[8:10], "big")
        records.append({
            "tag": f"0x{tag:04X}",
            "instance": inst,
            "flags": flags,
            "stream_crc": scrc,
            "stream_id": sid,
        })
    return records


def _guess_model(fields: List[str]) -> Optional[str]:
    """Fallback model heuristic from scanned ASCII fields."""
    import re
    for f in fields:
        if re.fullmatch(r"[HM][0-9A-Z]{10,11}", f):
            return f
    return None


def _guess_serial(fields: List[str]) -> Optional[str]:
    """Fallback serial heuristic from scanned ASCII fields."""
    import re
    model = _guess_model(fields)
    for f in fields:
        if f != model and re.fullmatch(r"\d{3}[A-Z]{2,3}\d{3,4}", f):
            return f
    return None


class CpgData(dict):
    """Container for decoded .cpg objects, indexed by (partition, tag, instance).
    Also exposes metadata attributes: model, serial, flashcode, header, objects."""

    def __init__(self, objects_map: Dict[Tuple[int, int, int], bytes],
                 header: Optional[Dict[str, Any]] = None,
                 model: Optional[str] = None,
                 serial: Optional[str] = None,
                 flashcode: Optional[str] = None):
        super().__init__(objects_map)
        self.objects = self
        self.header = header or {}
        self.model = model or self.header.get("model") or "UNKNOWN"
        self.serial = serial or self.header.get("serial") or "UNKNOWN"
        self.flashcode = flashcode or "UNKNOWN"

    def get_object(self, partition: int, tag: int, instance: int = 0) -> Optional[bytes]:
        return self.get((partition, tag, instance))


class CpgParser:
    """Structural reader for a .cpg file. Requires `olefile` (pip install olefile)."""

    def __init__(self, path: str):
        try:
            import olefile
        except ImportError as e:
            raise RuntimeError(
                "Reading .cpg files needs the 'olefile' package. "
                "Install it with:  pip install olefile"
            ) from e
        if not olefile.isOleFile(path):
            raise ValueError(f"{path} is not an OLE compound file (a .cpg should be)")
        self._ole = olefile.OleFileIO(path)
        self.key = derive_rc4_key()

    def _streams(self) -> List[List[str]]:
        return self._ole.listdir(streams=True, storages=False)

    def _read(self, path: List[str]) -> bytes:
        with self._ole.openstream(path) as s:
            return s.read()

    def directory(self) -> List[Dict[str, Any]]:
        """Decode DataStg/Strm_0, the .cpg object directory (VERIFIED on the
        3 real backups: every entry matches its stream's tag/instance/CRC).

        Strm_0 decrypts (RC4) to N 10-byte big-endian records

            <item_id:u16> <instance:u16> <partition:u16> <stream_crc:u16> <stream:u16>

        followed by a 2-byte big-endian checksum `(sum(records) - 0x5555) & 0xFFFF`
        (`CFhAdkIshArchHandler::CalcDirStrmChecksum`, `fhAdk10c.dll @ 0x10008220`). `stream` is the N in DataStg/Strm_N; `partition` is the RCMP
        partition the object lives in (0x80 / 0x81 / 0x85) -- so the .cpg itself
        says where each object is written, no capture needed.
        """
        try:
            raw = self._read(["DataStg", "Strm_0"])
        except OSError:
            return []
        dec = rc4(self.key, raw)
        out = []
        for k in range(len(dec) // 10):
            iid, inst, part, crc, strm = (int.from_bytes(dec[10 * k + o:10 * k + o + 2], "big")
                                          for o in (0, 2, 4, 6, 8))
            out.append({"item_id": iid, "instance": inst, "partition": part,
                        "stream_crc": crc, "stream": strm})
        return out

    def objects(self) -> List[Dict[str, Any]]:
        """Yield the fully-decoded ISH objects stored in the .cpg.

        Each DataStg/Strm_N stream decrypts (RC4) to the self-describing framing
        `<tag:u16><instance:u16><len:u16><payload[len]><crc:u16>` where
        tag == the live RCMP object id, instance == the RCMP instance, and
        crc == CRC-16-CCITT over payload. This is the raw object the write path
        sends; it is returned here so a write-session can be assembled from a
        source codeplug (see protocol/write_session.py). The plaintext header
        stream and the Strm_0 directory index are skipped.

        Returns a list of dicts: {name, tag, instance, length, payload,
        stored_crc, crc_ok, partition}. `crc_ok` False means the object did not
        validate and must not be trusted for a write. `partition` comes from the
        Strm_0 directory (None if the directory has no entry for the stream).
        """
        part_of = {d["stream"]: d["partition"] for d in self.directory()}
        out: List[Dict[str, Any]] = []
        for p in self._streams():
            if not p:
                continue
            leaf = p[-1]
            if leaf == HEADER_STREAM or leaf == "Strm_0":
                continue  # plaintext header / directory index, not an object
            raw = self._read(p)
            if len(raw) < 8:
                continue
            dec = rc4(self.key, raw)
            tag = int.from_bytes(dec[0:2], "big")
            inst = int.from_bytes(dec[2:4], "big")
            length = int.from_bytes(dec[4:6], "big")
            payload = dec[6:-2]
            stored_crc = int.from_bytes(dec[-2:], "big")
            out.append({
                "name": "/".join(p),
                "tag": tag,
                "instance": inst,
                "length": length,
                "payload": payload,
                "stored_crc": stored_crc,
                "crc_ok": crc16_ccitt(payload) == stored_crc,
                "partition": part_of.get(int(leaf.split("_")[-1]))
                             if leaf.startswith("Strm_") else None,
            })
        return out

    def parse(self, decrypt: bool = True) -> Dict[str, Any]:
        """Return a structural dict: header + directory + per-stream info (decrypted + CRC)."""
        result: Dict[str, Any] = {
            "format": "cpg/ole-compound",
            "rc4_key": self.key[:5].hex(),
            "header": None,
            "directory": None,
            "streams": [],
            "note": "Structural dump. Field->channel mapping needs a sample to "
                    "calibrate; if every crc is bad the stream crypto differs "
                    "from plain RC4 (see docs/CPG_FILE_FORMAT.md).",
        }
        header_raw = None
        header_name = None
        size_best = None
        dir_records: Optional[List[Dict[str, Any]]] = None
        actual_by_sid: Dict[int, Dict[str, Any]] = {}

        for p in self._streams():
            raw = self._read(p)
            # Header: the stream literally named "AdkFileHeader" (plaintext),
            # confirmed from real samples; fall back to the 800-byte size match.
            if p and p[-1] == HEADER_STREAM:
                header_raw, header_name = raw, "/".join(p)
            if size_best is None or abs(len(raw) - HEADER_SIZE) < abs(size_best[1] - HEADER_SIZE):
                size_best = ("/".join(p), len(raw), raw)
            entry: Dict[str, Any] = {"name": "/".join(p), "size": len(raw)}
            if decrypt and len(raw) >= 8 and (not p or p[-1] != HEADER_STREAM):
                dec = rc4(self.key, raw)
                # Stream framing: 2B tag, 2B instance, 2B payload length, payload, 2B CRC-16
                tag = int.from_bytes(dec[:2], "big")
                inst = int.from_bytes(dec[2:4], "big")
                length = int.from_bytes(dec[4:6], "big")
                payload = dec[6:-2]
                tail = dec[-2:]
                tail_crc = int.from_bytes(tail, "big")
                entry["tag"] = f"0x{tag:04X}"
                entry["instance"] = inst
                entry["payload_len"] = length
                if p and p[-1] == "Strm_0":
                    entry["crc_ok"] = True  # Directory stream index
                    dir_records = parse_directory(dec)
                else:
                    entry["crc_ok"] = crc16_ccitt(payload) == tail_crc
                    if p and p[-1].startswith("Strm_"):
                        try:
                            sid = int(p[-1].split("_", 1)[1])
                            actual_by_sid[sid] = {
                                "tag": entry["tag"],
                                "instance": inst,
                                "stream_crc": tail_crc,
                            }
                        except ValueError:
                            pass
                entry["ascii"] = _ascii_fields(dec, 4)[:8]
                # Full decrypted stream -- button/scan tables are patched from
                # this hex and re-written byte-exact, so a 64-byte head sample
                # would truncate any object longer than that.
                entry["decrypted_hex"] = dec.hex()
            result["streams"].append(entry)

        if dir_records is not None:
            matched = 0
            for r in dir_records:
                act = actual_by_sid.get(r["stream_id"])
                if (
                    act is not None
                    and act["tag"] == r["tag"]
                    and act["instance"] == r["instance"]
                    and act["stream_crc"] == r["stream_crc"]
                ):
                    matched += 1
            result["directory"] = {
                "stream": "DataStg/Strm_0",
                "record_count": len(dir_records),
                "matched_streams": matched,
                "all_matched": matched == len(dir_records),
                "records": dir_records,
            }

        if header_raw is None and size_best is not None:
            header_name, _, header_raw = size_best
        if header_raw is not None:
            fields = _ascii_fields(header_raw)
            parsed = parse_header(header_raw)
            result["header"] = {
                "stream": header_name,
                "size": len(header_raw),
                "encrypted": False,          # header is stored in cleartext
                "uuid": parsed.get("uuid"),
                "model": parsed.get("model") or _guess_model(fields),
                "serial": parsed.get("serial") or _guess_serial(fields),
            }
        return result

    @classmethod
    def load_file(cls, path: str) -> CpgData:
        """Extract raw decrypted Partition 0x80/0x81 objects and metadata."""
        import re
        with cls(path) as parser:
            parsed = parser.parse()
            header = parsed.get("header") or {}
            objs = parser.objects()
            obj_map: Dict[Tuple[int, int, int], bytes] = {}
            for o in objs:
                p = o.get("partition") or 0x80
                t = o["tag"]
                i = o["instance"]
                obj_map[(p, t, i)] = o["payload"]

            model = header.get("model")
            serial = header.get("serial")
            flashcode = None

            if (0x81, 0x1004, 0) in obj_map:
                p1004 = obj_map[(0x81, 0x1004, 0)]
                m = re.search(rb"\x02\x12([A-Z0-9]+)\x00([A-Z0-9]+)\x00", p1004)
                if m:
                    if not serial:
                        serial = m.group(1).decode("ascii", errors="replace")
                    if not model:
                        model = m.group(2).decode("ascii", errors="replace")

            if (0x81, 0x1006, 0) in obj_map:
                p1006 = obj_map[(0x81, 0x1006, 0)]
                m = re.search(rb"([0-9A-Z]{6}-[0-9A-Z]{6}-[0-9A-Z])", p1006)
                if m:
                    flashcode = m.group(1).decode("ascii", errors="replace")

            return CpgData(obj_map, header=header, model=model, serial=serial, flashcode=flashcode)

    def to_json(self, filepath: str, decrypt: bool = True) -> Dict[str, Any]:
        data = self.parse(decrypt=decrypt)
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        return data

    def close(self) -> None:
        self._ole.close()

    def __enter__(self) -> "CpgParser":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
