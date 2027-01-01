"""Generic reader for official FM27 ``.dat`` table containers.

Verified layouts (``editor_re/REPORT.md`` §10.2, all installed 2700_fm files)::

    tad.  (12-byte header):  03 01 "tad." a0 0f ae 0e <u16 payload_offset=12>
        payload @12 = zstd stream OR embedded unencrypted "fmf." archive
        (people_db/basic_people_db/pl_hist_index/non_pl_hist_index and
         client_db/server_db/lang_db/lang_db_general)
    tadc  (8-byte header):   03 01 "tadc" <u16 flags (01 00 | 03 00)>
        payload @8 = zstd stream (pl_hist_dt/id, non_pl_hist_dt/id)
    summary variant:         03 01 "tad." 03 00 06 00 00 00 ff ff ff ff ...
        self-describing summary table, not zstd/fmf (exposed raw)

The module is read-only and never rewrites official files.
"""
import argparse
import io
import json
import os
import struct
import zstandard as z


class DatFormatError(ValueError):
    """Raised when a .dat file does not match a known official container."""


def _zstd_all(data: bytes) -> bytes:
    return z.ZstdDecompressor().stream_reader(
        io.BytesIO(data), read_across_frames=True
    ).read()


def parse_dat_bytes(data: bytes, max_payload_bytes: int = None) -> dict:
    """Parse a container header and decode its payload (with optional size cap)."""
    if len(data) < 8 or data[:2] != b"\x03\x01":
        raise DatFormatError("not an FM27 .dat container (missing 03 01 magic)")
    magic = data[2:6]
    if magic == b"tadc":
        flags = struct.unpack_from("<H", data, 6)[0]
        payload = data[8:]
        out = {
            "variant": "tadc",
            "header_hex": data[:8].hex(),
            "payload_offset": 8,
            "flags": flags,
            "compression": "zstd",
        }
        if max_payload_bytes is None or len(payload) <= max_payload_bytes:
            try:
                out["payload"] = _zstd_all(payload)
                out["kind"] = "zstd"
            except z.ZstdError:
                out["kind"] = "raw-or-unknown"
                out["payload"] = payload
        else:
            out["kind"] = "zstd-skipped"
        return out
    if magic == b"tad.":
        variant_word = struct.unpack_from("<H", data, 6)[0]
        if variant_word == 0x0FA0 and len(data) >= 12:
            payload_offset = struct.unpack_from("<H", data, 10)[0]
            if payload_offset < 12 or payload_offset > len(data):
                raise DatFormatError(f"invalid tad. payload offset {payload_offset}")
            payload = data[payload_offset:]
            out = {
                "variant": "tad.",
                "header_hex": data[:payload_offset].hex(),
                "payload_offset": payload_offset,
                "flags": variant_word,
            }
            if payload[:6] == b"\x02\x01fmf.":
                out["kind"] = "nested_fmf"
                out["payload"] = payload
                out["compression"] = "none"
            elif payload[:4] == b"\x28\xb5\x2f\xfd":
                out["kind"] = "zstd"
                out["compression"] = "zstd"
                if max_payload_bytes is None or len(payload) <= max_payload_bytes:
                    out["payload"] = _zstd_all(payload)
            else:
                out["kind"] = "raw"
                out["compression"] = "none"
                out["payload"] = payload
            return out
        if variant_word == 0x0003:
            # summary.dat-style self-describing table:
            # u32 at +8 = number of top-level summary entries; record stream
            # starts at +12 (verified from editor.exe 0x140c898d0).
            summary_count = struct.unpack_from("<I", data, 8)[0] if len(data) >= 12 else 0
            return {
                "variant": "tad.summary",
                "header_hex": data[:12].hex(),
                "payload_offset": 12,
                "flags": variant_word,
                "summary_count": summary_count,
                "kind": "summary",
                "compression": "none",
                "payload": data[12:],
                "total_bytes": len(data),
            }
        raise DatFormatError(f"unsupported tad. variant word 0x{variant_word:04x}")
    raise DatFormatError(f"unknown .dat container magic {magic!r}")


def parse_dat(path: str, max_payload_bytes: int = None) -> dict:
    with open(path, "rb") as f:
        data = f.read()
    info = parse_dat_bytes(data, max_payload_bytes=max_payload_bytes)
    info["path"] = path
    info["total_bytes"] = len(data)
    return info


def main(argv=None):
    ap = argparse.ArgumentParser(description="Inspect / extract an official FM27 .dat container")
    ap.add_argument("dat")
    ap.add_argument("--out", default=None, help="Write extracted payload to this path")
    ap.add_argument("--max-payload", type=int, default=None, help="Skip decompress above this many compressed bytes")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    info = parse_dat(args.dat, max_payload_bytes=args.max_payload)
    if args.out:
        payload = info.get("payload")
        if payload is None:
            raise SystemExit("Payload was not decompressed; raise --max-payload or omit it")
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "wb") as f:
            f.write(payload)
    if args.json:
        printable = {k: v for k, v in info.items() if k != "payload"}
        printable["payload_bytes"] = len(info.get("payload", b"")) if "payload" in info else None
        print(json.dumps(printable, ensure_ascii=False, indent=2))
    else:
        summary = {k: v for k, v in info.items() if k != "payload"}
        summary["payload_bytes"] = len(info["payload"]) if "payload" in info else None
        print(summary)


if __name__ == "__main__":
    main()
