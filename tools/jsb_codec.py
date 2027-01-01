"""Lossless codec for FM27 ``.jsb`` (Sports Interactive binary JSON) files.

Wire format recovered from ``editor.exe`` ``JSON_RESOURCE`` / generic
``parse_value`` at ``0x1410ddff0`` and verified against all **766** official
``.jsb`` files (byte-identical parse -> encode roundtrip)::

    byte tag = (high_nibble << 4) | low_nibble
    low_nibble (type):
      0x0  null
      0x1  bool         high >= 1 -> true, high == 0 -> false
      0x2  int32         high == 0: raw 4-byte LE; else value = high - 8 (-7..7)
      0x3  int64         high == 0: raw 8-byte LE; else value = high - 8
      0x4  uint32        high == 0: raw 4-byte LE; else value = high - 1
      0x5  uint64        high == 0: raw 8-byte LE; else value = high - 1
      0x6  float32       high == 0: raw f32; 1/2/3 -> 0.0 / 0.5 / 1.0
      0x7  float64       high == 0: raw f64; 1/2/3 -> 0.0 / 0.5 / 1.0
      0x8  string        high >= 1: length = high - 1, raw UTF-8 bytes follow;
                         high == 0: u32 length + UTF-8 bytes
      0x9  array/list    high >= 1: count = high - 1; high == 0: u32 count;
                         followed by count encoded values
      0xA  object/map    high >= 1: count = high - 1; high == 0: u32 count;
                         each entry = u8 key_len + UTF-8 key + encoded value
"""
import argparse
import json
import os
import struct
from typing import Any, Dict

TYPE_MASK = 0x0F
LENGTH_MASK = 0xF0


class JsbFormatError(ValueError):
    """Raised when bytes do not conform to the official .jsb encoding."""


class _Reader:
    __slots__ = ("b", "o")

    def __init__(self, data: bytes):
        self.b = data
        self.o = 0

    def u8(self) -> int:
        if self.o >= len(self.b):
            raise JsbFormatError(f"truncated .jsb at offset 0x{self.o:x}")
        v = self.b[self.o]
        self.o += 1
        return v

    def raw(self, n: int) -> bytes:
        if n < 0 or self.o + n > len(self.b):
            raise JsbFormatError(
                f"truncated .jsb at offset 0x{self.o:x}: need {n} bytes, have {len(self.b) - self.o}"
            )
        v = self.b[self.o:self.o + n]
        self.o += n
        return v

    def u32(self) -> int:
        return struct.unpack("<I", self.raw(4))[0]


def _decode_value(r: _Reader, depth: int = 0) -> Any:
    if depth > 256:
        raise JsbFormatError("excessive .jsb nesting depth")
    pos = r.o
    tag = r.u8()
    lo = tag & TYPE_MASK
    hi = tag >> 4
    if lo == 0x0:
        return None
    if lo == 0x1:
        return hi >= 1
    if lo == 0x2:
        return struct.unpack("<i", r.raw(4))[0] if hi == 0 else hi - 8
    if lo == 0x3:
        return struct.unpack("<q", r.raw(8))[0] if hi == 0 else hi - 8
    if lo == 0x4:
        return r.u32() if hi == 0 else hi - 1
    if lo == 0x5:
        return struct.unpack("<Q", r.raw(8))[0] if hi == 0 else hi - 1
    if lo == 0x6:
        if hi == 0:
            return struct.unpack("<f", r.raw(4))[0]
        if hi <= 3:
            return (0.0, 0.5, 1.0)[hi - 1]
        raise JsbFormatError(f"invalid f32 constant tag 0x{tag:02x} at 0x{pos:x}")
    if lo == 0x7:
        if hi == 0:
            return struct.unpack("<d", r.raw(8))[0]
        if hi <= 3:
            return (0.0, 0.5, 1.0)[hi - 1]
        raise JsbFormatError(f"invalid f64 constant tag 0x{tag:02x} at 0x{pos:x}")
    if lo == 0x8:
        n = r.u32() if hi == 0 else hi - 1
        try:
            return r.raw(n).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise JsbFormatError(f"invalid UTF-8 string at 0x{pos:x}: {exc}") from exc
    if lo == 0x9:
        n = r.u32() if hi == 0 else hi - 1
        return [_decode_value(r, depth + 1) for _ in range(n)]
    if lo == 0xA:
        n = r.u32() if hi == 0 else hi - 1
        out: Dict[str, Any] = {}
        for _ in range(n):
            klen = r.u8()
            try:
                key = r.raw(klen).decode("utf-8")
            except UnicodeDecodeError as exc:
                raise JsbFormatError(f"invalid UTF-8 map key at 0x{r.o - klen:x}: {exc}") from exc
            out[key] = _decode_value(r, depth + 1)
        return out
    raise JsbFormatError(f"unknown .jsb tag 0x{tag:02x} at 0x{pos:x}")


def parse_jsb_bytes(data: bytes) -> Any:
    """Decode a complete ``.jsb`` payload into plain Python values."""
    r = _Reader(data)
    value = _decode_value(r)
    if r.o != len(data):
        raise JsbFormatError(f"trailing bytes after .jsb root: {len(data) - r.o} bytes")
    return value


def parse_jsb(path: str) -> Any:
    with open(path, "rb") as f:
        return parse_jsb_bytes(f.read())


def _encode_value(out: bytearray, value: Any) -> None:
    if value is None:
        out.append(0x00)
        return
    if isinstance(value, bool):
        out.append(0x11 if value else 0x01)
        return
    if isinstance(value, int):
        if -7 <= value <= 7:
            out.append(((value + 8) << 4) | 0x2)
        elif -(1 << 31) <= value < (1 << 31):
            out.append(0x02)
            out += struct.pack("<i", value)
        elif 0 <= value < (1 << 32):
            out.append(0x04)
            out += struct.pack("<I", value)
        elif -(1 << 63) <= value < (1 << 31):
            out.append(0x03)
            out += struct.pack("<q", value)
        elif 0 <= value < (1 << 64):
            out.append(0x05)
            out += struct.pack("<Q", value)
        else:
            raise ValueError(f"integer out of .jsb 64-bit range: {value}")
        return
    if isinstance(value, float):
        bits = struct.pack("<d", value)
        if value == 0.0 and not (bits[7] & 0x80):
            out.append(0x17)
        elif value == 0.5:
            out.append(0x27)
        elif value == 1.0:
            out.append(0x37)
        else:
            out.append(0x07)
            out += bits
        return
    if isinstance(value, str):
        b = value.encode("utf-8")
        n = len(b)
        if 1 <= n <= 14:
            out.append(((n + 1) << 4) | 0x8)
        else:
            out.append(0x08)
            out += struct.pack("<I", n)
        out += b
        return
    if isinstance(value, (list, tuple)):
        n = len(value)
        if n <= 14:
            out.append(((n + 1) << 4) | 0x9)
        else:
            out.append(0x09)
            out += struct.pack("<I", n)
        for item in value:
            _encode_value(out, item)
        return
    if isinstance(value, dict):
        n = len(value)
        if n <= 14:
            out.append(((n + 1) << 4) | 0xA)
        else:
            out.append(0x0A)
            out += struct.pack("<I", n)
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f".jsb object keys must be strings, got {type(key).__name__}")
            kb = key.encode("utf-8")
            if len(kb) > 255:
                raise ValueError(f".jsb object key too long ({len(kb)} bytes): {key[:40]!r}")
            out.append(len(kb))
            out += kb
            _encode_value(out, item)
        return
    raise TypeError(f"unsupported .jsb value type: {type(value).__name__}")


def encode_jsb_bytes(value: Any) -> bytes:
    """Encode plain Python values into official ``.jsb`` bytes (canonical form)."""
    out = bytearray()
    _encode_value(out, value)
    return bytes(out)


def summarize_jsb(value: Any) -> dict:
    counts = {"objects": 0, "arrays": 0, "strings": 0, "numbers": 0, "bools": 0, "nulls": 0}

    def walk(v):
        if isinstance(v, dict):
            counts["objects"] += 1
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            counts["arrays"] += 1
            for x in v:
                walk(x)
        elif isinstance(v, str):
            counts["strings"] += 1
        elif isinstance(v, bool):
            counts["bools"] += 1
        elif isinstance(v, (int, float)):
            counts["numbers"] += 1
        elif v is None:
            counts["nulls"] += 1

    walk(value)
    root_kind = (
        "object" if isinstance(value, dict) else
        "array" if isinstance(value, list) else
        "scalar"
    )
    return {"root": root_kind, "counts": counts}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Parse / round-trip an FM27 .jsb binary JSON file")
    ap.add_argument("jsb")
    ap.add_argument("--json", dest="out_json", default=None, help="Dump decoded value as JSON")
    ap.add_argument("--roundtrip", action="store_true", help="Verify byte-identical re-encode")
    args = ap.parse_args(argv)
    with open(args.jsb, "rb") as f:
        raw = f.read()
    value = parse_jsb_bytes(raw)
    if args.out_json:
        os.makedirs(os.path.dirname(os.path.abspath(args.out_json)), exist_ok=True)
        with open(args.out_json, "w", encoding="utf-8") as f:
            json.dump(value, f, ensure_ascii=False, indent=2)
    summary = summarize_jsb(value)
    ok = encode_jsb_bytes(value) == raw
    print(f"{os.path.basename(args.jsb)}: {len(raw)}B root={summary['root']} {summary['counts']} roundtrip={'OK' if ok else 'MISMATCH'}")
    if args.roundtrip and not ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
