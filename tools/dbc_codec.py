"""Lossless FM27/legacy .dbc & details.aom codec and high-level patch builder.

Binary .dbc format (verified 100% lossless across all 6 real FM27 editor data files):
    9-byte header: 03 01 "cbd." + u16 schema (0x0006) + 00
    followed by a standard zstd frame containing:
        rec1:        Record (summary metadata: dchc, desc, auth, vers, beta, ...)
        rec2:        Record (editor metadata & optional rule_group: EdBr, EdDt, svvs, ...)
        u32 count:   number of db_changes records
        changes:     `count` Records (each with dtty, duni, prty, nwvl, vers, [rdui], [odvl], ...)

Legacy dialects verified against the 741-file falsobohemio corpus (2026-12-13):
    FM20: 02 01 "cbd." 05 00 00 + zlib(TLV); the TLV has one leading 00
          byte. Its 332,036-byte stream and all 1,753 changes round-trip.
    FM21-23: 03 01 "cbd." 06 00 00 followed by chunks of
          ``u32 compressed_frame_size + zstd(frame)``. Large files contain
          multiple frames, commonly with 128 KiB of TLV per frame.
    All 740 FM21-23 TLV streams round-trip through parse/encode byte-exactly.

Record format:
    u32 field_count
    field_count * (4B reversed-FourCC tag + u8 flag(1) + u8 type + value)

Value types:
    0x00: null (0B)
    0x01: i32 (4B LE)
    0x02: u32 / FourCC (4B LE)
    0x03: bool (1B)
    0x04: f32 (4B LE)
    0x05: f64 (8B LE)
    0x0a: nested Record
    0x0b: List -> u32 count + count * (u8 flag + u8 type + value)
    0x0d: Color (4B RGBA/BGRA)
    0x0f: db_unique_id pair -> (u32 db_id, u32 unique_id) (8B)
    0x10: i8 (1B)
    0x11: u8 (1B; decoded with Editor 27's signed-int8 semantics)
    0x12: u16 (2B LE; decoded with Editor 27's signed-int16 semantics)
    0x13: i8 (1B; used by community-editor comp/lvdo metadata)
    0x14: i16 (2B LE; used by community-editor nati metadata)
    0x15: u32 single record/comp ID (4B LE)
    0x18: u64 (8B LE)
    0x1a: UTF-8 string -> u32 byte_len + bytes
    0x20: packed FM date -> u32 LE: (year << 17) | (day_of_year << 8) | extra
"""
import argparse
import datetime
import json
import os
import secrets
import struct
import sys
import zlib
from typing import Any, Dict, List, Optional

import zstandard as z

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fmf_decrypt
import fmf_pack
import fm27_db_catalog
import fm27_schema
import fm27_db_index

DBC_MAGIC = b"\x03\x01cbd.\x06\x00\x00"
AOM_MAGIC = b"\x03\x01moa.\x04\x00"
DEFAULT_HANDLER = "LEAGUE_DATA_UPDATE_TYPE_HANDLER"
DEFAULT_VERS = 3754
DEFAULT_RGVS = 1684
DEFAULT_ED_BRANCH = "fm27-rel-03-launch"
DEFAULT_DB_VER = "2700"

TYPE_NULL = 0x00
TYPE_I32 = 0x01
TYPE_U32 = 0x02
TYPE_BOOL = 0x03
TYPE_F32 = 0x04
TYPE_F64 = 0x05
TYPE_RECORD = 0x0A
TYPE_LIST = 0x0B
TYPE_COLOR = 0x0D
TYPE_UID_PAIR = 0x0F
TYPE_I8 = 0x10
TYPE_U8 = 0x11
TYPE_U16 = 0x12
# 0x13 is a signed int8 in FM26-converted/community-editor metadata (comp/lvdo/inud).
# The former 2-byte definition was inferred, not verified against an official occurrence.
# No official examples or 1,276 parseable official sicomps members use this type.
TYPE_I8_ALT = 0x13
TYPE_I16 = TYPE_I8_ALT  # Backward-compatible legacy name; the on-disk width is 1 byte.
# Likewise 0x14 is signed int16 in the same dialect (for example nati=0x02f0).
# No official examples or 1,276 parseable official sicomps members use this type.
TYPE_I16_ALT = 0x14
TYPE_I64 = TYPE_I16_ALT  # Backward-compatible legacy name; the on-disk width is 2 bytes.
TYPE_ID32 = 0x15
# dchc uses its tagged width: official examples are 3x U64; realism has 66x I32, 101x U64.
# Official sicomps records do not contain dchc; both integer widths need no special case.
TYPE_U64 = 0x18
TYPE_ID32_ALT = 0x19  # FM27 schema-4 rule groups: extra 32-bit id value
TYPE_STRING = 0x1A
TYPE_U24 = 0x52  # FM27 rule-group 24-bit id
TYPE_DATE = 0x20


def fourcc_to_u32(code: str) -> int:
    b = code.encode("latin1")
    if len(b) != 4:
        raise ValueError(f"FourCC must be 4 chars, got {code!r}")
    return struct.unpack("<I", b[::-1])[0]


def u32_to_fourcc(v: int) -> str:
    return struct.pack("<I", v)[::-1].decode("latin1")


def encode_fm_date(date_str: str, extra: int = 0) -> bytes:
    """Encode 'YYYY-MM-DD' into 4-byte FM27 type-0x20 date."""
    y, m, d = (int(x) for x in date_str.split("-"))
    dt = datetime.date(y, m, d)
    doy = dt.timetuple().tm_yday
    u32 = (y << 17) | (doy << 8) | (extra & 0xFF)
    return struct.pack("<I", u32)


def decode_fm_date(raw4: bytes) -> dict:
    u32 = struct.unpack("<I", raw4)[0]
    y = u32 >> 17
    doy = (u32 >> 8) & 0x1FF
    ex = u32 & 0xFF
    iso = None
    if y >= 1 and 1 <= doy <= 366:
        try:
            dt = datetime.date(y, 1, 1) + datetime.timedelta(days=doy - 1)
            iso = dt.isoformat()
        except ValueError:
            pass
    return {"iso": iso, "year": y, "doy": doy, "extra": ex, "hex": raw4.hex()}


def compact_int_typed(v: int):
    """Pack signed integer using FM27's compact type convention.

    Verified in official Editor 27 (2026-11-29):
      - 0x11 is SIGNED int8 (-128..127); e.g. PPAB=-85 is stored as 0x11 0xab,
        while positive values 128..32767 (such as PCAB=195, PPAB=199, Phes=186)
        MUST use 0x12 (signed int16), otherwise Editor 27 reads them as negative!
      - 0x12 is SIGNED int16 (-32768..32767)
      - 0x01 is SIGNED int32
    """
    if -128 <= v <= 127:
        return TYPE_U8, v
    if -32768 <= v <= 32767:
        return TYPE_U16, v
    return TYPE_I32, v


class _Reader:
    def __init__(self, data: bytes):
        self.d = data
        self.p = 0

    def rem(self) -> int:
        return len(self.d) - self.p

    def u8(self) -> int:
        v = self.d[self.p]; self.p += 1; return v

    def i8(self) -> int:
        v = struct.unpack_from("<b", self.d, self.p)[0]; self.p += 1; return v

    def u16(self) -> int:
        v = struct.unpack_from("<H", self.d, self.p)[0]; self.p += 2; return v

    def i16(self) -> int:
        v = struct.unpack_from("<h", self.d, self.p)[0]; self.p += 2; return v

    def u32(self) -> int:
        v = struct.unpack_from("<I", self.d, self.p)[0]; self.p += 4; return v

    def i32(self) -> int:
        v = struct.unpack_from("<i", self.d, self.p)[0]; self.p += 4; return v

    def u64(self) -> int:
        v = struct.unpack_from("<Q", self.d, self.p)[0]; self.p += 8; return v

    def i64(self) -> int:
        v = struct.unpack_from("<q", self.d, self.p)[0]; self.p += 8; return v

    def f32(self) -> float:
        v = struct.unpack_from("<f", self.d, self.p)[0]; self.p += 4; return v

    def f64(self) -> float:
        v = struct.unpack_from("<d", self.d, self.p)[0]; self.p += 8; return v

    def raw(self, n: int) -> bytes:
        v = self.d[self.p:self.p + n]; self.p += n; return v


def _read_value(r: _Reader, t: int):
    if t == TYPE_NULL:
        return None
    if t == TYPE_I32:
        return r.i32()
    if t == TYPE_U32:
        return r.u32()
    if t == TYPE_BOOL:
        return bool(r.u8())
    if t == TYPE_F32:
        return r.f32()
    if t == TYPE_F64:
        return r.f64()
    if t == TYPE_RECORD:
        return _read_record(r)
    if t == TYPE_LIST:
        n = r.u32()
        items = []
        for _ in range(n):
            fl = r.u8()
            it = r.u8()
            items.append({"flag": fl, "type": it, "value": _read_value(r, it)})
        return items
    if t == TYPE_COLOR:
        return r.raw(4).hex()
    if t == TYPE_UID_PAIR:
        return [r.u32(), r.u32()]
    if t == TYPE_I8:
        return r.i8()
    if t == TYPE_U8:
        return r.i8()
    if t == TYPE_U16:
        return r.i16()
    if t == TYPE_I8_ALT:
        return r.i8()
    if t == TYPE_I16_ALT:
        return r.i16()
    if t == TYPE_ID32:
        return r.u32()
    if t == TYPE_ID32_ALT:
        return r.u32()
    if t == TYPE_U24:
        return int.from_bytes(r.raw(3), "little")
    if t == TYPE_U64:
        return r.u64()
    if t == TYPE_STRING:
        n = r.u32()
        raw = r.raw(n)
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return {"raw_hex": raw.hex()}
    if t == TYPE_DATE:
        return decode_fm_date(r.raw(4))
    raise ValueError(f"Unsupported .dbc value type 0x{t:02x} at offset 0x{r.p:x}")


def _read_record(r: _Reader) -> list:
    n = r.u32()
    fields = []
    for _ in range(n):
        tag_raw = r.raw(4)
        tag = tag_raw[::-1].decode("latin1")
        flag = r.u8()
        t = r.u8()
        val = _read_value(r, t)
        item = {"tag": tag, "type": t, "value": val}
        if flag != 1:
            item["flag"] = flag
        fields.append(item)
    return fields


def _write_value(out: bytearray, t: int, val):
    if t == TYPE_NULL:
        return
    if t == TYPE_I32:
        out += struct.pack("<i", val)
    elif t == TYPE_U32:
        out += struct.pack("<I", val)
    elif t == TYPE_BOOL:
        out.append(1 if val else 0)
    elif t == TYPE_F32:
        out += struct.pack("<f", val)
    elif t == TYPE_F64:
        out += struct.pack("<d", val)
    elif t == TYPE_RECORD:
        _write_record(out, val)
    elif t == TYPE_LIST:
        out += struct.pack("<I", len(val))
        for it in val:
            out.append(it.get("flag", 1))
            out.append(it["type"])
            _write_value(out, it["type"], it["value"])
    elif t == TYPE_COLOR:
        out += bytes.fromhex(val)
    elif t == TYPE_UID_PAIR:
        out += struct.pack("<II", val[0], val[1])
    elif t == TYPE_I8:
        out += struct.pack("<b", val)
    elif t == TYPE_U8:
        out.append(val & 0xFF)
    elif t == TYPE_U16:
        out += struct.pack("<H", val & 0xFFFF)
    elif t == TYPE_I8_ALT:
        out += struct.pack("<b", val)
    elif t == TYPE_I16_ALT:
        out += struct.pack("<h", val)
    elif t == TYPE_ID32:
        out += struct.pack("<I", val)
    elif t == TYPE_ID32_ALT:
        out += struct.pack("<I", val)
    elif t == TYPE_U24:
        out += val.to_bytes(3, "little")
    elif t == TYPE_U64:
        out += struct.pack("<Q", val)
    elif t == TYPE_STRING:
        if isinstance(val, dict) and "raw_hex" in val:
            raw = bytes.fromhex(val["raw_hex"])
        else:
            raw = val.encode("utf-8")
        out += struct.pack("<I", len(raw)) + raw
    elif t == TYPE_DATE:
        if isinstance(val, dict) and "hex" in val:
            out += bytes.fromhex(val["hex"])
        elif isinstance(val, dict) and val.get("iso"):
            out += encode_fm_date(val["iso"], val.get("extra", 0))
        elif isinstance(val, str):
            out += encode_fm_date(val)
        else:
            raise ValueError(f"Invalid date value: {val!r}")
    else:
        raise ValueError(f"Unsupported .dbc value type 0x{t:02x}")


def _write_record(out: bytearray, fields: list):
    out += struct.pack("<I", len(fields))
    for f in fields:
        tag_raw = f["tag"].encode("latin1")[::-1]
        if len(tag_raw) != 4:
            raise ValueError(f"Tag must be 4 bytes, got {f['tag']!r}")
        out += tag_raw
        out.append(f.get("flag", 1))
        out.append(f["type"])
        _write_value(out, f["type"], f["value"])


def parse_dbc_raw(raw_bytes: bytes, legacy_prefix: bool = False) -> dict:
    """Parse uncompressed .dbc TLV into a lossless JSON-serializable dict.

    FM20/schema-5 streams have one leading zero byte. It is opt-in here rather
    than guessed from the bytes, because a schema-6 record count of 2,048 has
    the same initial five bytes as legacy prefix 00 + record count 8.
    """
    prefix = b""
    if legacy_prefix:
        if not raw_bytes or raw_bytes[:1] != b"\x00":
            raise ValueError("FM20/schema-5 TLV must start with a zero prefix byte")
        prefix, raw_bytes = raw_bytes[:1], raw_bytes[1:]
    r = _Reader(raw_bytes)
    summary = _read_record(r)
    header_meta = _read_record(r)
    count = r.u32()
    changes = [_read_record(r) for _ in range(count)]
    if r.rem() != 0:
        raise ValueError(f"Unconsumed {r.rem()} bytes at end of .dbc")
    doc = {
        "summary": summary,
        "meta": header_meta,
        "changes": changes,
    }
    if prefix:
        doc["raw_prefix_hex"] = prefix.hex()
    return doc


def encode_dbc_raw(doc: dict) -> bytes:
    """Encode lossless .dbc dict back into exact uncompressed TLV bytes."""
    out = bytearray.fromhex(doc.get("raw_prefix_hex", ""))
    _write_record(out, doc["summary"])
    _write_record(out, doc["meta"])
    changes = doc["changes"]
    out += struct.pack("<I", len(changes))
    for ch in changes:
        _write_record(out, ch)
    return bytes(out)


def _decode_sized_zstd_frames(data: bytes) -> bytes:
    """Decode the FM21-23 sequence of sized zstd frames without data loss."""
    out = []
    offset = 0
    while offset < len(data):
        if len(data) - offset < 5:
            raise ValueError("truncated legacy DBC frame header")
        size = struct.unpack_from("<I", data, offset)[0]
        start = offset + 4
        end = start + size
        if size == 0 or end > len(data):
            raise ValueError(
                f"invalid legacy DBC zstd frame length {size} at offset {offset}"
            )
        dec = z.ZstdDecompressor().decompressobj()
        out.append(dec.decompress(data[start:end]))
        if not dec.eof or dec.unused_data:
            raise ValueError("legacy DBC zstd frame is truncated or has trailing bytes")
        offset = end
    return b"".join(out)


def parse_dbc(dbc_bytes: bytes) -> dict:
    """Parse FM27 direct-zstd, FM21-23 sized-zstd, or FM20 zlib .dbc."""
    if len(dbc_bytes) < 13 or dbc_bytes[2:6] != b"cbd.":
        raise ValueError("Invalid .dbc magic header")
    if dbc_bytes[:2] not in (b"\x02\x01", b"\x03\x01"):
        raise ValueError(f"Unsupported .dbc header version: {dbc_bytes[:2].hex()}")
    hdr9 = dbc_bytes[:9]
    layout = "direct-zstd"
    legacy_prefix = False
    try:
        if dbc_bytes[:2] == b"\x02\x01":
            dec = zlib.decompressobj()
            raw = dec.decompress(dbc_bytes[9:]) + dec.flush()
            if not dec.eof or dec.unused_data:
                raise ValueError("FM20 zlib payload has a truncated frame or trailing data")
            layout = "legacy-zlib"
            legacy_prefix = True
        elif dbc_bytes[9:13] == b"\x28\xb5\x2f\xfd":
            # Original FM27 path, including its decompressor behavior.
            raw = z.ZstdDecompressor().decompressobj().decompress(dbc_bytes[9:])
        elif dbc_bytes[13:17] == b"\x28\xb5\x2f\xfd":
            raw = _decode_sized_zstd_frames(dbc_bytes[9:])
            layout = "legacy-sized-zstd"
        else:
            raise ValueError("Unsupported .dbc compression variant (not zstd or zlib)")
    except (z.ZstdError, zlib.error) as exc:
        raise ValueError(f"Invalid compressed .dbc payload: {exc}") from exc
    doc = parse_dbc_raw(raw, legacy_prefix=legacy_prefix)
    doc["header_hex"] = hdr9.hex()
    if layout != "direct-zstd":
        doc["compression"] = layout
    if layout == "legacy-sized-zstd":
        doc["compression_prefix_hex"] = dbc_bytes[9:13].hex()
    return doc


def encode_dbc(doc: dict, zstd_level: int = 3) -> bytes:
    """Encode a .dbc dict, preserving its FM27 or legacy compression dialect."""
    hdr9 = bytes.fromhex(doc["header_hex"]) if "header_hex" in doc else DBC_MAGIC
    if len(hdr9) != 9:
        raise ValueError(f".dbc header must be 9 bytes, got {len(hdr9)}")
    raw = encode_dbc_raw(doc)
    layout = doc.get("compression", "direct-zstd")
    if layout == "legacy-zlib":
        return hdr9 + zlib.compress(raw)
    if layout == "legacy-sized-zstd":
        comp = z.ZstdCompressor(level=zstd_level, write_checksum=False).compress(raw)
        return hdr9 + struct.pack("<I", len(comp)) + comp
    if layout != "direct-zstd":
        raise ValueError(f"Unsupported .dbc compression layout: {layout!r}")
    comp = z.ZstdCompressor(level=zstd_level, write_checksum=True).compress(raw)
    return hdr9 + comp


def parse_aom(aom_bytes: bytes) -> dict:
    """Parse _data/details.aom metadata entry losslessly."""
    if len(aom_bytes) < 12 or aom_bytes[:6] != b"\x03\x01moa.":
        raise ValueError("Invalid .aom magic header")
    o = 8
    h_len = struct.unpack_from("<I", aom_bytes, o)[0]; o += 4
    handler = aom_bytes[o:o + h_len].decode("utf-8", "replace"); o += h_len
    t_len = struct.unpack_from("<I", aom_bytes, o)[0]; o += 4
    title = aom_bytes[o:o + t_len].decode("utf-8", "replace"); o += t_len
    mid26 = aom_bytes[o:o + 26]; o += 26
    a_len = struct.unpack_from("<I", aom_bytes, o)[0]; o += 4
    author = aom_bytes[o:o + a_len].decode("utf-8", "replace"); o += a_len
    tail = aom_bytes[o:]
    return {
        "header_hex": aom_bytes[:8].hex(),
        "handler": handler,
        "title": title,
        "mid26_hex": mid26.hex(),
        "author": author,
        "tail_hex": tail.hex(),
        "raw_hex": aom_bytes.hex(),
    }


def encode_aom(aom_doc: dict) -> bytes:
    """Encode details.aom dict back to exact binary bytes."""
    if aom_doc.get("raw_hex"):
        return bytes.fromhex(aom_doc["raw_hex"])
    hdr = bytes.fromhex(aom_doc.get("header_hex", AOM_MAGIC.hex()))
    handler = aom_doc.get("handler", DEFAULT_HANDLER).encode("utf-8")
    title = aom_doc.get("title", "").encode("utf-8")
    mid26 = bytes.fromhex(aom_doc.get("mid26_hex", "00" * 10 + "ff" * 16))
    author = aom_doc.get("author", "").encode("utf-8")
    tail = bytes.fromhex(aom_doc.get("tail_hex", "00000100"))
    return (
        hdr
        + struct.pack("<I", len(handler)) + handler
        + struct.pack("<I", len(title)) + title
        + mid26
        + struct.pack("<I", len(author)) + author
        + tail
    )


# ---------------------------------------------------------------------------
# High-level Patch Builder (for AI / JSON-driven FM27 database patch creation)
# ---------------------------------------------------------------------------

def _fld(tag: str, t: int, val) -> dict:
    return {"tag": tag, "type": t, "value": val}


def _rand_rdui() -> int:
    return secrets.randbelow(0x7FFFFFFE) + 1


def _normalize_color_hex(color: str) -> str:
    """Normalize '#RRGGBB' or 'RRGGBBAA' / 'AARRGGBB' color string into 8 lowercase hex chars (4 bytes)."""
    h = str(color).strip().lstrip("#").lower()
    if len(h) == 6:
        h += "ff"
    if len(h) != 8:
        raise ValueError(f"Color must be 6 or 8 hex chars (#RRGGBB or RRGGBBAA), got {color!r}")
    try:
        bytes.fromhex(h)
    except ValueError as exc:
        raise ValueError(f"Invalid hex color: {color!r}") from exc
    return h


_STRING_VALUE_TYPES = {
    "null": TYPE_NULL,
    "i32": TYPE_I32,
    "u32": TYPE_U32,
    "bool": TYPE_BOOL,
    "float": TYPE_F32,
    "f32": TYPE_F32,
    "f64": TYPE_F64,
    "color": TYPE_COLOR,
    "i8": TYPE_I8,
    "u8": TYPE_U8,
    "u16": TYPE_U16,
    "i16": TYPE_U16,  # 0x12 is the real 2-byte signed integer; 0x13 is an int8 dialect.
    "i64": TYPE_U64,  # 0x18 is the real 8-byte integer; 0x14 is an int16 dialect.
    "id32": TYPE_ID32,
    "u64": TYPE_U64,
    "string": TYPE_STRING,
    "date": TYPE_DATE,
}


def _resolve_typed_value(value_type, value):
    """Resolve an explicit `value_type` (int TYPE_* or schema string name) into (type_code, encoded_value)."""
    if isinstance(value_type, int):
        if value_type == TYPE_COLOR and isinstance(value, str):
            return TYPE_COLOR, _normalize_color_hex(value)
        if value_type == TYPE_DATE and isinstance(value, str):
            return TYPE_DATE, {"iso": value, "extra": 0}
        return value_type, value

    key = str(value_type).strip().lower()
    if key == "int":
        return compact_int_typed(int(value))
    if key not in _STRING_VALUE_TYPES:
        raise ValueError(f"Unsupported value_type {value_type!r}")
    t = _STRING_VALUE_TYPES[key]
    if t == TYPE_NULL:
        return TYPE_NULL, None
    if t == TYPE_BOOL:
        return TYPE_BOOL, bool(value)
    if t in (TYPE_F32, TYPE_F64):
        return t, float(value)
    if t in (TYPE_I8, TYPE_U8, TYPE_I16, TYPE_U16, TYPE_I32, TYPE_U32, TYPE_I64, TYPE_U64, TYPE_ID32):
        return t, int(value)
    if t == TYPE_STRING:
        return TYPE_STRING, str(value)
    if t == TYPE_DATE:
        return TYPE_DATE, ({"iso": value, "extra": 0} if isinstance(value, str) else value)
    if t == TYPE_COLOR:
        return TYPE_COLOR, _normalize_color_hex(value)
    return t, value


_RAW_TLV_EXTRA_TYPE_NAMES = {
    "record": TYPE_RECORD,
    "list": TYPE_LIST,
    "uid_pair": TYPE_UID_PAIR,
    "uidpair": TYPE_UID_PAIR,
    "id32_alt": TYPE_ID32_ALT,
    "u24": TYPE_U24,
}


def _raw_tlv_type_code(value_type) -> int:
    """Resolve a raw TLV type given as an int code or a friendly name."""
    if isinstance(value_type, bool):
        raise ValueError(f"Invalid raw TLV type bool: {value_type!r}")
    if isinstance(value_type, int):
        return value_type
    key = str(value_type).strip().lower()
    if key in _STRING_VALUE_TYPES:
        return _STRING_VALUE_TYPES[key]
    if key in _RAW_TLV_EXTRA_TYPE_NAMES:
        return _RAW_TLV_EXTRA_TYPE_NAMES[key]
    raise ValueError(f"Unknown raw TLV type {value_type!r}")


def _normalize_tlv_raw_value(type_code: int, value):
    if type_code == TYPE_RECORD:
        if not isinstance(value, list):
            raise ValueError("TLV record value must be a list of field objects {tag,type,value}")
        return [_normalize_tlv_field_dict(f) for f in value]
    if type_code == TYPE_LIST:
        if not isinstance(value, list):
            raise ValueError("TLV list value must be a list of item objects {type,value}")
        return [_normalize_tlv_item(it) for it in value]
    if type_code == TYPE_DATE and isinstance(value, str):
        return {"iso": value, "extra": 0}
    if type_code == TYPE_COLOR and isinstance(value, str):
        return _normalize_color_hex(value)
    if type_code == TYPE_UID_PAIR:
        if not isinstance(value, (list, tuple)) or len(value) != 2:
            raise ValueError("uid_pair value must be a 2-element [id1, id2] list")
        return [int(value[0]), int(value[1])]
    return value


def _normalize_tlv_field_dict(f) -> dict:
    if not isinstance(f, dict):
        raise ValueError("TLV field must be an object {tag,type,value}")
    tag = f.get("tag")
    if not isinstance(tag, str) or len(tag) != 4:
        raise ValueError(f"TLV field tag must be a 4-char FourCC, got {tag!r}")
    if "type" not in f:
        raise ValueError(f"TLV field {tag!r} requires 'type'")
    tc = _raw_tlv_type_code(f["type"])
    return _fld(tag, tc, _normalize_tlv_raw_value(tc, f.get("value")))


def _normalize_tlv_item(it) -> dict:
    if isinstance(it, dict):
        if "type" not in it:
            raise ValueError("TLV list item object requires 'type'")
        tc = _raw_tlv_type_code(it["type"])
        return {"flag": it.get("flag", 1), "type": tc,
                "value": _normalize_tlv_raw_value(tc, it.get("value"))}
    if isinstance(it, bool):
        return _litem_impl(TYPE_BOOL, it)
    if isinstance(it, int):
        t, v = compact_int_typed(it)
        return {"flag": 1, "type": t, "value": v}
    if isinstance(it, float):
        return {"flag": 1, "type": TYPE_F32, "value": it}
    if isinstance(it, str):
        return {"flag": 1, "type": TYPE_STRING, "value": it}
    raise ValueError(f"Unsupported raw TLV list item: {it!r}")


def _default_old_value_for_type(tc: int, value):
    if tc == TYPE_DATE:
        return TYPE_DATE, {"iso": "1900-01-01", "extra": 0}
    if tc == TYPE_BOOL:
        return TYPE_BOOL, not bool(value)
    if tc == TYPE_STRING:
        return TYPE_STRING, ""
    if tc in (TYPE_F32, TYPE_F64):
        return tc, 0.0
    if tc in (TYPE_I8, TYPE_U8, TYPE_I16, TYPE_U16, TYPE_I32, TYPE_U32,
              TYPE_I64, TYPE_U64, TYPE_ID32, TYPE_ID32_ALT, TYPE_U24):
        return TYPE_U8, 0
    return TYPE_NULL, None


def _litem_impl(t: int, val) -> dict:
    return {"flag": 1, "type": t, "value": val}


def _ref_record(ref_tag: str, target_id: int) -> dict:
    db_t, db_v = compact_int_typed(target_id)
    return _fld("nwvl", TYPE_RECORD, [
        _fld(ref_tag, TYPE_UID_PAIR, [target_id, target_id]),
        _fld("DBID", db_t, db_v),
    ])


def _extract_ref_uid(val) -> Optional[int]:
    """Return the first UID pair target inside a TYPE_RECORD value, or None."""
    if isinstance(val, list):
        for f in val:
            if isinstance(f, dict) and f.get("type") == TYPE_UID_PAIR:
                v = f.get("value")
                if isinstance(v, list) and v:
                    return v[-1]
    return None


def _classify_value(vtype: int, val):
    """Normalize a value into (kind, comparable value) for value verification."""
    scalar = {
        TYPE_BOOL, TYPE_I8, TYPE_U8, TYPE_I16, TYPE_U16,
        TYPE_I32, TYPE_U32, TYPE_I64, TYPE_U64,
        TYPE_F32, TYPE_F64, TYPE_STRING,
    }
    if vtype in scalar:
        return ("float" if isinstance(val, float) else "scalar"), val
    if vtype == TYPE_DATE and isinstance(val, dict):
        return "date", val.get("iso")
    if vtype == TYPE_COLOR:
        return "color", val
    if vtype == TYPE_RECORD:
        return "ref", _extract_ref_uid(val)
    if vtype == TYPE_NULL:
        return "null", None
    return "other", val


class PatchBuilder:
    """High-level builder for FM27 database patches (.dbc + details.aom + .fmf)."""

    def __init__(self, title: str, author: str = "FM27AI", description: str = "",
                 edit_date: str = None):
        self.title = title
        self.author = author
        self.description = description or title
        self.edit_date = edit_date or datetime.date.today().isoformat()
        self.changes = []
        self.schema = fm27_schema.load_schema()
        self._table_name_to_id = {
            **fm27_schema.ENTITY_TO_DTTY,
            **{
                v.lower(): int(k) for k, v in self.schema["tables"].items()
                if k.lstrip("-").isdigit()
            },
        }
        self._next_new_db_id = 2002200001
        self._allocated_uids = set()
        self._existing_db_uids = None
        self.refs = {}  # symbolic ref name -> {"kind", "db_id", "uid"}
        # Pre-encoding scalar values for official Editor value verification.
        self.value_manifest: List[Dict[str, Any]] = []

    def _load_existing_db_uids(self) -> set:
        if self._existing_db_uids is not None:
            return self._existing_db_uids
        uids = set()
        sp = fm27_db_index.DEFAULT_SQLITE_PATH
        if os.path.isfile(sp):
            import sqlite3
            conn = sqlite3.connect(sp)
            try:
                for tbl in ("entities", "people"):
                    for row in conn.execute(f"SELECT uid FROM {tbl}"):
                        uids.add(int(row[0]))
            finally:
                conn.close()
        self._existing_db_uids = uids
        return uids

    def _alloc_new_ids(self, db_id: int = None, uid: int = None) -> tuple:
        """Allocate collision-free (db_id, uid) cleanly above FM27's 2700_fm max UID (2002042637)."""
        if db_id is None:
            db_id = self._next_new_db_id
            self._next_new_db_id += 1
        if uid is None:
            existing = self._load_existing_db_uids()
            while True:
                cand = secrets.randbelow(140_000_000) + 2002200001
                if cand not in self._allocated_uids and cand not in existing:
                    uid = cand
                    break
        self._allocated_uids.add(uid)
        return db_id, uid

    _TABLE_ALIASES = {
        "player": "person",
        "staff": "person",
        "comp": "competition",
        "national_team": "national team",
        "media_source": "media source",
        "stage_name": "stage name",
        "local_region": "local region",
    }

    def resolve_table(self, table) -> int:
        if isinstance(table, int):
            return table
        key = str(table).strip().lower()
        if key.isdigit():
            return int(key)
        key = self._TABLE_ALIASES.get(key, key)
        if key in self._table_name_to_id:
            return self._table_name_to_id[key]
        raise ValueError(f"Unknown FM27 table: {table!r}")

    def add_raw_change(self, dtty: int, db_id: int, uid: int, prty: str,
                       nwvl_type: int, nwvl_val, odvl_type: int = None, odvl_val=None,
                       extra_fields: list = None):
        rec = [
            _fld("dtty", TYPE_U8, dtty),
            _fld("duni", TYPE_UID_PAIR, [db_id, uid]),
            _fld("prty", TYPE_U32, fourcc_to_u32(prty)),
            _fld("nwvl", nwvl_type, nwvl_val),
            _fld("vers", TYPE_U16, DEFAULT_VERS),
            _fld("rdui", TYPE_I32, _rand_rdui()),
        ]
        if odvl_type is not None:
            rec.append(_fld("odvl", odvl_type, odvl_val))
        if extra_fields:
            rec.extend(extra_fields)
        self.changes.append(rec)
        _scalar_types = {
            TYPE_BOOL, TYPE_I8, TYPE_U8, TYPE_I16, TYPE_U16,
            TYPE_I32, TYPE_U32, TYPE_I64, TYPE_U64,
            TYPE_F32, TYPE_F64, TYPE_STRING,
        }
        if dtty == 55 and prty in ("ADDR", "REMR") and nwvl_type == TYPE_RECORD and isinstance(nwvl_val, list):
            nf = {f.get("tag"): f for f in nwvl_val if isinstance(f, dict)}
            tgt_dtty = nf.get("dtty", {}).get("value")
            tgt_duni = nf.get("duni", {}).get("value")
            if isinstance(tgt_dtty, int) and isinstance(tgt_duni, list) and len(tgt_duni) == 2:
                self.value_manifest.append({
                    "dtty": dtty,
                    "duni": [db_id, uid],
                    "prty": prty,
                    "kind": "meta_op",
                    "target_dtty": tgt_dtty,
                    "target_duni": list(tgt_duni),
                    "value": tgt_duni[-1],
                })
                return
        if not any(isinstance(f, dict) and f.get("tag") == "lsop" for f in (extra_fields or [])):
            list_field = None
            if nwvl_type == TYPE_RECORD and isinstance(nwvl_val, list):
                nf = {f.get("tag"): f for f in nwvl_val if isinstance(f, dict)}
                if (
                    nf.get("lsop", {}).get("value") == 1
                    and isinstance(nf.get("id  "), dict)
                    and isinstance(nf.get("valu"), dict)
                ):
                    field_code = u32_to_fourcc(nf["id  "].get("value"))
                    fk, fv = _classify_value(nf["valu"].get("type"), nf["valu"].get("value"))
                    list_field = (field_code, fk, fv)
            if list_field is not None:
                self.value_manifest.append({
                    "dtty": dtty,
                    "duni": [db_id, uid],
                    "prty": prty,
                    "kind": "list",
                    "field_prty": list_field[0],
                    "field_kind": list_field[1],
                    "value": list_field[2],
                })
            else:
                kind = None
                val = nwvl_val
                if nwvl_type in _scalar_types:
                    kind = "scalar"
                elif nwvl_type == TYPE_DATE and isinstance(nwvl_val, dict):
                    kind, val = "date", nwvl_val.get("iso")
                elif nwvl_type == TYPE_COLOR:
                    kind = "color"
                elif nwvl_type == TYPE_RECORD:
                    kind, val = "ref", _extract_ref_uid(nwvl_val)
                elif nwvl_type == TYPE_NULL:
                    kind, val = "null", None
                if kind and (kind != "ref" or val is not None):
                    self.value_manifest.append({
                        "dtty": dtty,
                        "duni": [db_id, uid],
                        "prty": prty,
                        "kind": kind,
                        "value": val,
                    })

    def _lookup_old_person(self, uid: int):
        try:
            import sqlite3
            if not os.path.exists(fm27_db_index.DEFAULT_SQLITE_PATH):
                return None
            conn = sqlite3.connect(fm27_db_index.DEFAULT_SQLITE_PATH)
            try:
                row = conn.execute(
                    "SELECT ca, pa, club_uid, nation_uid FROM people WHERE uid = ?", (uid,)
                ).fetchone()
                return row
            finally:
                conn.close()
        except Exception:
            return None

    def edit_field(self, table, uid: int, field_code: str, value=None,
                   db_id: int = None, value_type: int = None,
                   club_id: int = None, nation_id: int = None,
                   comp_id: int = None, cont_id: int = None,
                   city_id: int = None, stadium_id: int = None,
                   award_id: int = None, person_id: int = None,
                   date: str = None, color: str = None,
                   old_value=None):
        """Edit a single property on an existing database record (with valid odvl & catalog guards)."""
        dtty = self.resolve_table(table)
        if db_id is None:
            db_id = uid

        # Catalog-guided guards: catch casing typos, wrong table, and auto-coerce date/color/ref/float values
        auto_ref = None
        finfo = fm27_db_catalog.get_field_info(field_code, dtty=dtty)
        if finfo is None:
            valid_dttys = fm27_db_catalog.get_field_dttys(field_code)
            if valid_dttys:
                first_info = fm27_db_catalog.get_field_info(field_code, dtty=valid_dttys[0])
                expected_names = "/".join(
                    fm27_schema.BUILTIN_TABLES.get(str(d), f"table#{d}") for d in valid_dttys
                )
                raise ValueError(
                    f"Field {field_code!r} ({first_info['name']}) belongs to table {expected_names!r} "
                    f"(dtty={list(valid_dttys)}), not {table!r} (dtty={dtty})"
                )
            suggested = fm27_db_catalog.suggest_fourcc(field_code)
            if suggested:
                raise ValueError(
                    f"FourCC case mismatch {field_code!r}; official FM27 FourCC is {suggested!r}"
                )
        else:
            ftype = finfo["type"]
            no_explicit_ref = all(
                x is None for x in (club_id, nation_id, comp_id, cont_id, city_id, stadium_id, award_id, person_id, date, color)
            )
            if no_explicit_ref and value is not None:
                if ftype == "date" and isinstance(value, str) and value_type is None:
                    date, value = value, None
                elif ftype == "color" and isinstance(value, str) and value_type is None:
                    color, value = value, None
                elif ftype.startswith("ref:"):
                    ref_kind = ftype.split(":", 1)[1]
                    meta = fm27_db_catalog.REF_TARGET_META.get(ref_kind)
                    if meta:
                        sub_tag, skind, _td = meta
                        resolved_uid = fm27_db_index.resolve_uid(skind, value) if skind else int(value)
                        if ref_kind == "club":
                            club_id, value = resolved_uid, None
                        elif ref_kind in ("nation", "national_team"):
                            nation_id, value = resolved_uid, None
                        else:
                            auto_ref = (sub_tag, resolved_uid)
                            value = None
                elif ftype == "float" and value_type is None and isinstance(value, (int, float)) and not isinstance(value, bool):
                    value = float(value)
            if ftype in ("int", "float") and isinstance(value, (int, float)) and not isinstance(value, bool):
                mn, mx = finfo.get("min"), finfo.get("max")
                if (mn is not None and value < mn) or (mx is not None and value > mx):
                    raise ValueError(
                        f"Value {value} for {field_code!r} ({finfo['name']}) out of valid FM27 range [{mn}..{mx}]"
                    )

        od_t, od_v = None, None
        old_p = self._lookup_old_person(uid) if (dtty == 1 and old_value is None) else None

        if auto_ref is not None:
            nw_t, nw_v = TYPE_RECORD, _ref_record(auto_ref[0], auto_ref[1])["value"]
            od_t, od_v = TYPE_NULL, None
        elif club_id is not None:
            nw_t, nw_v = TYPE_RECORD, _ref_record("Ttea", club_id)["value"]
            if old_p and old_p[2]:
                od_t, od_v = TYPE_RECORD, [_fld("Ttea", TYPE_UID_PAIR, [old_p[2], old_p[2]])]
            else:
                od_t, od_v = TYPE_NULL, None
        elif nation_id is not None:
            nw_t, nw_v = TYPE_RECORD, _ref_record("Nnat", nation_id)["value"]
            if old_p and old_p[3]:
                od_t, od_v = TYPE_RECORD, [_fld("Nnat", TYPE_UID_PAIR, [old_p[3], old_p[3]])]
            else:
                od_t, od_v = TYPE_NULL, None
        elif comp_id is not None:
            nw_t, nw_v = TYPE_RECORD, _ref_record("comp", comp_id)["value"]
            od_t, od_v = TYPE_NULL, None
        elif cont_id is not None:
            nw_t, nw_v = TYPE_RECORD, _ref_record("cont", cont_id)["value"]
            od_t, od_v = TYPE_NULL, None
        elif city_id is not None:
            nw_t, nw_v = TYPE_RECORD, _ref_record("city", city_id)["value"]
            od_t, od_v = TYPE_NULL, None
        elif stadium_id is not None:
            nw_t, nw_v = TYPE_RECORD, _ref_record("stad", stadium_id)["value"]
            od_t, od_v = TYPE_NULL, None
        elif award_id is not None:
            nw_t, nw_v = TYPE_RECORD, _ref_record("awrd", award_id)["value"]
            od_t, od_v = TYPE_NULL, None
        elif person_id is not None:
            nw_t, nw_v = TYPE_RECORD, _ref_record("Pers", person_id)["value"]
            od_t, od_v = TYPE_NULL, None
        elif date is not None:
            nw_t, nw_v = TYPE_DATE, {"iso": date, "extra": 0}
            od_t, od_v = TYPE_DATE, {"iso": "1900-01-01", "extra": 0}
        elif color is not None:
            nw_t, nw_v = TYPE_COLOR, _normalize_color_hex(color)
            od_t, od_v = TYPE_NULL, None
        elif value is None:
            nw_t, nw_v = TYPE_NULL, None
            if dtty == 1 and field_code == "Pcti" and old_p and old_p[2]:
                od_t, od_v = TYPE_RECORD, [_fld("Ttea", TYPE_UID_PAIR, [old_p[2], old_p[2]])]
            else:
                od_t, od_v = TYPE_NULL, None
        elif value_type is not None:
            nw_t, nw_v = _resolve_typed_value(value_type, value)
            if nw_t == TYPE_DATE:
                od_t, od_v = TYPE_DATE, {"iso": "1900-01-01", "extra": 0}
            elif nw_t == TYPE_BOOL:
                od_t, od_v = TYPE_BOOL, not nw_v
            elif nw_t == TYPE_STRING:
                od_t, od_v = TYPE_STRING, ""
            elif nw_t in (TYPE_F32, TYPE_F64):
                od_t, od_v = nw_t, 0.0
            elif nw_t in (TYPE_I8, TYPE_U8, TYPE_I16, TYPE_U16, TYPE_I32, TYPE_U32, TYPE_I64, TYPE_U64):
                od_t, od_v = TYPE_U8, 0
            else:
                od_t, od_v = TYPE_NULL, None
        elif isinstance(value, bool):
            nw_t, nw_v = TYPE_BOOL, value
            od_t, od_v = TYPE_BOOL, not value
        elif isinstance(value, int):
            nw_t, nw_v = compact_int_typed(value)
            if old_p and field_code == "PCAB" and old_p[0] is not None:
                od_t, od_v = compact_int_typed(old_p[0])
            elif old_p and field_code == "PPAB" and old_p[1] is not None:
                od_t, od_v = compact_int_typed(old_p[1])
            else:
                od_t, od_v = TYPE_U8, 0
        elif isinstance(value, float):
            nw_t, nw_v = TYPE_F32, value
            od_t, od_v = TYPE_F32, 0.0
        elif isinstance(value, str):
            nw_t, nw_v = TYPE_STRING, value
            od_t, od_v = TYPE_STRING, ""
        else:
            raise ValueError(f"Cannot infer FM27 binary type for {field_code}={value!r}")

        self.add_raw_change(dtty, db_id, uid, field_code, nw_t, nw_v, odvl_type=od_t, odvl_val=od_v)

    def remove_record(self, table, uid: int, db_id: int = None):
        """Remove an existing database record (table 55 REMR operation)."""
        dtty = self.resolve_table(table)
        if db_id is None:
            db_id = uid
        rem_nw = [
            _fld("dtty", TYPE_U8, dtty),
            _fld("duni", TYPE_UID_PAIR, [db_id, uid]),
        ]
        self.add_raw_change(
            55, 1, 1, "REMR", TYPE_RECORD, rem_nw,
            extra_fields=[_fld("DBCI", TYPE_I32, _rand_rdui())],
        )

    def create_record(self, table, fields: dict = None, uid: int = None,
                      db_id: int = None, person_type=None) -> tuple:
        """Create a new record in any of the 22 official FM27 tables.

        Emits the table-55 ``ADDR`` meta operation followed by one typed change per
        supplied field. ``fields`` maps a 4-char FourCC to a plain value (same forms
        accepted by ``edit_field``: scalar, ISO date string, hex color, reference id)
        or to an explicit control dict such as ``{"value": 1, "value_type": "u16"}``.
        For the Person table (dtty=1), ``person_type`` selects ``dcty``: ``1``/``staff``
        = Non-Player (default), ``2``/``player`` = Player.
        """
        dtty = self.resolve_table(table)
        db_id, uid = self._alloc_new_ids(db_id=db_id, uid=uid)
        addr_nw = [_fld("dtty", TYPE_U8, dtty)]
        if dtty == 1:
            if person_type is None:
                pcty = 1
            elif isinstance(person_type, str):
                low = person_type.strip().lower()
                if low in ("player", "2"):
                    pcty = 2
                elif low in ("staff", "non_player", "non-player", "nonplayer", "official", "1", ""):
                    pcty = 1
                else:
                    pcty = int(low)
            else:
                pcty = int(person_type)
            addr_nw.append(_fld("dcty", TYPE_U32, pcty))
        addr_nw.append(_fld("duni", TYPE_UID_PAIR, [db_id, uid]))
        self.add_raw_change(
            55, 1, 1, "ADDR", TYPE_RECORD, addr_nw,
            extra_fields=[_fld("ISCF", TYPE_BOOL, True), _fld("DBCI", TYPE_I32, _rand_rdui())],
        )
        ctrl_keys = (
            "value", "value_type", "date", "color",
            "club_id", "nation_id", "comp_id", "cont_id", "city_id",
            "stadium_id", "award_id", "person_id", "old_value",
        )
        for code, spec_v in (fields or {}).items():
            if not isinstance(code, str) or len(code) != 4:
                raise ValueError(
                    f"create_record({table!r}): field code must be a 4-char FourCC, got {code!r}"
                )
            if isinstance(spec_v, dict) and any(k in spec_v for k in ctrl_keys):
                kwargs = {k: spec_v[k] for k in ctrl_keys if k in spec_v}
                self.edit_field(table, uid, code, db_id=db_id, **kwargs)
            else:
                self.edit_field(table, uid, code, value=spec_v, db_id=db_id)
        return db_id, uid

    def transfer_player(self, person_uid: int, club_id=None,
                        contract_expiry: str = None, join_date: str = None,
                        club_job: int = None, wage: int = None,
                        contract_type=None, squad_number: int = None,
                        contract_signed: str = None, cancel_loan: bool = False,
                        db_id: int = None):
        """Transfer an existing player to `club_id` (or None for free agent)."""
        if cancel_loan:
            self.edit_field("Person", person_uid, "Pion", value=False, db_id=db_id)
            self.edit_field("Person", person_uid, "PLcl", value=None, db_id=db_id)
        if club_id is None:
            self.edit_field("Person", person_uid, "Pcti", value=None, db_id=db_id)
        else:
            self.edit_field("Person", person_uid, "Pcti", club_id=club_id, db_id=db_id)
        if club_job is not None:
            self.edit_field("Person", person_uid, "PCJO", value=club_job, db_id=db_id)
        if contract_type is not None:
            ct_v = self._resolve_enum(contract_type, self._CONTRACT_TYPE_MAP, "contract_type")
            self.edit_field("Person", person_uid, "Pces", value=ct_v, db_id=db_id)
        if join_date is not None:
            self.edit_field("Person", person_uid, "Pcjd", date=join_date, db_id=db_id)
        if contract_signed is not None:
            self.edit_field("Person", person_uid, "Pcsd", date=contract_signed, db_id=db_id)
        if contract_expiry is not None:
            self.edit_field("Person", person_uid, "Pcex", date=contract_expiry, db_id=db_id)
        if wage is not None:
            self.edit_field("Person", person_uid, "Pcwg", value=int(wage), db_id=db_id)
        if squad_number is not None:
            self.edit_field("Person", person_uid, "Psnu", value=int(squad_number), db_id=db_id)

    # --- Complete player creation lookup maps & realistic attribute templates ---
    _ETHNICITY_MAP = {
        "unknown": -1, "未知": -1,
        "northern_european": 0, "北欧": 0,
        "mediterranean": 1, "hispanic": 1, "地中海": 1, "拉丁": 1,
        "north_african": 2, "middle_eastern": 2, "北非": 2, "中东": 2,
        "african": 3, "caribbean": 3, "非洲": 3,
        "asian": 4, "south_asian": 4, "南亚": 4, "亚洲": 4,
        "south_east_asian": 5, "东南亚": 5,
        "pacific_islander": 6, "太平洋岛民": 6,
        "native_american": 7, "美洲原住民": 7,
        "native_australian": 8, "澳洲原住民": 8,
        "mixed": 9, "mixed_race": 9, "混血": 9,
        "east_asian": 10, "东亚": 10,
    }
    _HAIR_COLOUR_MAP = {
        "black": 0, "黑": 0, "黑色": 0,
        "blonde": 1, "blond": 1, "金": 1, "金色": 1,
        "brown": 2, "棕": 2, "棕色": 2,
        "grey": 3, "gray": 3, "灰": 3, "灰色": 3,
        "light_blonde": 4, "light_blond": 4, "浅金": 4, "浅金色": 4,
        "light_brown": 5, "浅棕": 5, "浅棕色": 5,
        "red": 6, "红": 6, "红色": 6,
    }
    _HAIR_LENGTH_MAP = {
        "bald": 0, "光头": 0,
        "short": 1, "短": 1, "短发": 1,
        "medium": 2, "中": 2, "中长": 2,
        "long": 3, "长": 3, "长发": 3,
    }
    _BODY_TYPE_MAP = {
        "ectomorph": 1, "瘦长": 1, "纤瘦": 1,
        "ecto_mesomorph": 2, "偏瘦": 2, "偏瘦健壮": 2,
        "mesomorph": 3, "中等": 3, "中等体型": 3,
        "meso_endomorph": 4, "偏壮": 4,
        "endomorph": 5, "强壮": 5,
    }
    _GENDER_MAP = {"male": 0, "男": 0, "female": 1, "女": 1}
    _NAT_INFO_MAP = {
        "none": 0, "无": 0,
        "eligible": 80, "具备资格": 80,
        "played": 81, "已为国出战": 81,
        "declared": 83, "宣布为国效力": 83,
        "relative_born": 84,
        "born": 85, "born_in_nation": 85, "出生在此国": 85,
        "not_eligible": 86,
    }
    _CONTRACT_TYPE_MAP = {
        "part_time": 0, "兼职": 0,
        "full_time": 1, "全职": 1,
        "amateur": 2, "业余": 2,
        "youth": 3, "青训": 3,
        "non_contract": 4, "非合同": 4,
        "future_pro": 5, "未来职业": 5,
    }
    _SQUAD_STATUS_MAP = {
        "not_set": 0,
        "first_team": 26, "一线队": 26,
        "reserve": 23, "预备队": 23,
        "u25": 4, "u23": 5, "u22": 21, "u21": 6, "u20": 7,
        "u19": 8, "u18": 9, "u17": 10, "u16": 11,
    }
    _POS_ALIAS = {
        "GK": "Pgoa", "门将": "Pgoa",
        "DL": "Pdls", "LB": "Pdls", "左后卫": "Pdls",
        "DC": "Pdce", "CB": "Pdce", "中后卫": "Pdce", "中卫": "Pdce",
        "DR": "Pdrs", "RB": "Pdrs", "右后卫": "Pdrs",
        "WBL": "Pwbl", "LWB": "Pwbl", "左翼卫": "Pwbl",
        "DM": "Pdmc", "CDM": "Pdmc", "DMC": "Pdmc", "后腰": "Pdmc",
        "WBR": "Pwbr", "RWB": "Pwbr", "右翼卫": "Pwbr",
        "ML": "Pmls", "LM": "Pmls", "左前卫": "Pmls",
        "MC": "Pmce", "CM": "Pmce", "中前卫": "Pmce", "中场": "Pmce",
        "MR": "Pmrs", "RM": "Pmrs", "右前卫": "Pmrs",
        "AML": "Paml", "LW": "Paml", "左边锋": "Paml",
        "AMC": "Pamc", "CAM": "Pamc", "前腰": "Pamc",
        "AMR": "Pamr", "RW": "Pamr", "右边锋": "Pamr",
        "ST": "Pace", "STC": "Pace", "CF": "Pace", "FW": "Pace", "前锋": "Pace", "中锋": "Pace",
    }
    _ALL_POS_CODES = [
        "Pgoa", "Pdls", "Pdce", "Pdrs", "Pwbl", "Pdmc", "Pwbr",
        "Pmls", "Pmce", "Pmrs", "Paml", "Pamc", "Pamr", "Pace",
    ]
    _ALL_OUTFIELD_ATTRS = [
        # Technical (14)
        "PDcs", "PDcr", "PDdr", "PDfn", "PDft", "PDfk", "PDhd",
        "PDls", "PDlt", "PDmr", "PDps", "PDpn", "PDtk", "PDtc",
        # Mental (14)
        "PDag", "PDan", "PDbr", "PDcp", "PDcc", "PDdc", "PDde",
        "PDfl", "PDld", "PDmv", "PDpt", "PDtm", "PDvs", "PDwr",
        # Physical (8)
        "PDac", "PDal", "PDbl", "PDjm", "PDnf", "PDpc", "PDsm", "PDst",
    ]
    _ALL_GK_ATTRS = [
        "PDae", "PDca", "PDcm", "PDec", "PDhn", "PDkc",
        "PDoo", "PDrf", "PDro", "PDtp", "PDth",
    ]
    _ALL_PERSONALITY_ATTRS = [
        "Pada", "Pamb", "Pcvy", "Ploy", "Ppre", "Ppro", "Pspo", "Ptem",
    ]
    _ALL_HIDDEN_ATTRS = [
        "PDcy", "PDim", "PDij", "PDdt", "PDvt",
    ]
    _TRAIT_ALIAS = {
        "places shots": "PMps", "搓射": "PMps", "推射死角": "PMps",
        "shoots with power": "PMsp", "大力射门": "PMsp",
        "likes to try to break offside trap": "PMot", "反越位": "PMot",
        "moves into channels": "PMmc", "拉边接应": "PMmc",
        "runs with ball often": "PMro", "经常带球突破": "PMro",
        "cuts inside from right wing": "PMcr", "右路内切": "PMcr",
        "cuts inside from left wing": "PMcl", "左路内切": "PMcl",
        "cuts inside from both wings": "PMci", "双路内切": "PMci",
        "tries killer balls often": "PMkb", "经常尝试致命直塞": "PMkb",
        "plays one-twos": "PM12", "撞墙配合": "PM12",
        "dictates tempo": "PMdi", "控制节奏": "PMdi",
        "comes deep to get ball": "PMcd", "回撤拿球": "PMcd",
        "curls ball": "PMcb", "兜弧线球": "PMcb",
        "tries tricks": "PMtt", "花式过人": "PMtt",
        "likes to lob keeper": "PMlk", "喜欢吊射": "PMlk",
        "likes to round keeper": "PMrk", "过门将": "PMrk",
        "tries first time shots": "PMft", "不停球直接射门": "PMft",
        "knocks ball past opponent": "PMpo", "人球分过": "PMpo",
        "gets forward whenever possible": "PMgf", "积极前插": "PMgf",
        "dives into tackles": "PMdt", "喜欢放铲": "PMdt",
        "does not dive into tackles": "PMnd", "不轻易倒地铲球": "PMnd",
        "marks opponent tightly": "PMmt", "贴身盯防": "PMmt",
        "plays short simple passes": "PMss", "短传渗透": "PMss",
        "tries long range passes": "PMrp", "经常长传转移": "PMrp",
        "avoids using weaker foot": "PMaw", "避免使用逆足": "PMaw",
    }
    _ARCHETYPE_OFFSETS = {
        "ST": {
            "PDfn": 3, "PDmv": 3, "PDcp": 2, "PDan": 2, "PDft": 2, "PDdr": 2, "PDtc": 2,
            "PDac": 2, "PDpc": 2, "PDal": 1, "PDbl": 1, "PDhd": 1, "PDpn": 2, "PDls": 1,
            "PDmr": -5, "PDtk": -5, "PDpt": -4, "PDlt": -5, "PDcs": -3, "PDfk": -1,
        },
        "WINGER": {
            "PDac": 3, "PDpc": 3, "PDdr": 3, "PDal": 3, "PDfl": 2, "PDtc": 2, "PDcr": 2,
            "PDft": 2, "PDmv": 2, "PDfn": 1, "PDbl": 1, "PDps": 1, "PDvs": 1,
            "PDmr": -4, "PDtk": -4, "PDpt": -3, "PDhd": -3, "PDjm": -3, "PDlt": -4, "PDst": -2,
        },
        "AMC": {
            "PDvs": 3, "PDps": 3, "PDtc": 3, "PDft": 3, "PDfl": 2, "PDdr": 2, "PDdc": 2,
            "PDcp": 2, "PDmv": 2, "PDan": 2, "PDfn": 1, "PDls": 2, "PDfk": 1, "PDcs": 1,
            "PDmr": -4, "PDtk": -3, "PDpt": -3, "PDhd": -3, "PDjm": -3, "PDlt": -4,
        },
        "CM": {
            "PDps": 3, "PDft": 2, "PDtc": 2, "PDdc": 2, "PDvs": 2, "PDtm": 2, "PDwr": 2,
            "PDsm": 2, "PDcp": 2, "PDan": 1, "PDcc": 1, "PDtk": 1, "PDpt": 1, "PDnf": 1,
            "PDlt": -3, "PDfn": -1, "PDhd": -1,
        },
        "DM": {
            "PDtk": 3, "PDpt": 3, "PDmr": 2, "PDwr": 2, "PDtm": 2, "PDcc": 2, "PDdc": 2,
            "PDan": 2, "PDbr": 2, "PDag": 2, "PDst": 2, "PDsm": 2, "PDps": 1, "PDcp": 1,
            "PDfn": -4, "PDfl": -4, "PDcr": -3, "PDcs": -3, "PDdr": -2, "PDfk": -2,
        },
        "FB": {
            "PDac": 2, "PDpc": 2, "PDsm": 3, "PDwr": 2, "PDtk": 2, "PDmr": 2, "PDpt": 2,
            "PDcr": 2, "PDan": 1, "PDcc": 1, "PDtm": 2, "PDal": 1, "PDnf": 1,
            "PDfn": -4, "PDls": -3, "PDfl": -2, "PDpn": -3, "PDcs": -2,
        },
        "CB": {
            "PDmr": 3, "PDtk": 3, "PDpt": 3, "PDhd": 3, "PDjm": 3, "PDst": 3, "PDbr": 2,
            "PDcc": 2, "PDan": 2, "PDdc": 2, "PDag": 1, "PDcp": 1,
            "PDfn": -6, "PDfl": -5, "PDcr": -5, "PDdr": -4, "PDcs": -5, "PDfk": -4, "PDls": -4, "PDmv": -4,
        },
        "GK": {
            "PDan": 2, "PDcc": 2, "PDdc": 2, "PDpt": 3, "PDal": 2, "PDjm": 2, "PDcp": 1, "PDbr": 1,
            "PDfn": -7, "PDdr": -7, "PDcr": -7, "PDmr": -7, "PDtk": -7, "PDls": -7, "PDcs": -7, "PDmv": -6, "PDlt": -6,
        },
    }

    @classmethod
    def _resolve_enum(cls, val, mapping: dict, field_name: str):
        if val is None:
            return None
        if isinstance(val, int):
            return val
        key = str(val).strip().lower().replace("-", "_").replace(" ", "_")
        if key in mapping:
            return mapping[key]
        raise ValueError(f"Unknown {field_name} value: {val!r}")

    @classmethod
    def _infer_archetype(cls, pos_map: dict) -> str:
        if not pos_map:
            return "ST"
        best_code = max(pos_map.items(), key=lambda kv: kv[1])[0]
        return {
            "Pgoa": "GK",
            "Pdce": "CB",
            "Pdls": "FB", "Pdrs": "FB", "Pwbl": "FB", "Pwbr": "FB",
            "Pdmc": "DM",
            "Pmce": "CM",
            "Pamc": "AMC",
            "Paml": "WINGER", "Pamr": "WINGER", "Pmls": "WINGER", "Pmrs": "WINGER",
            "Pace": "ST",
        }.get(best_code, "ST")

    @classmethod
    def _generate_realistic_attrs(cls, ca: int, pos_map: dict, explicit: dict) -> dict:
        """Fill all 36 outfield (or 11 GK) + 8 personality + 5 hidden + reputation attributes
        consistently with `ca` and primary position so Editor 27 computes a valid RCA."""
        ca_eff = ca if (isinstance(ca, int) and ca > 0) else 100
        # Calibrated FM27 scale: CA 80 -> ~9, CA 110 -> ~11, CA 140 -> ~13, CA 175 -> ~15.5, CA 195 -> ~17
        base = max(4, min(18, round(4.2 + (ca_eff / 200.0) * 12.6)))
        arch = cls._infer_archetype(pos_map)
        offsets = cls._ARCHETYPE_OFFSETS.get(arch, {})
        out = {}

        # Outfield 36 attributes
        for code in cls._ALL_OUTFIELD_ATTRS:
            v = base + offsets.get(code, 0)
            out[code] = max(1, min(20, v))

        # GK 11 attributes (only full-scale for GK; modest 1..3 for outfielders if not set)
        if arch == "GK":
            gk_base = max(5, min(19, base + 1))
            for code in cls._ALL_GK_ATTRS:
                delta = -2 if code == "PDec" else 0
                out[code] = max(1, min(20, gk_base + delta))

        # Dual feet defaults
        out["PDri"] = 20
        out["PDlf"] = 10

        # 8 personality hidden attributes
        out.update({
            "Pada": 12, "Pamb": 14, "Pcvy": 5, "Ploy": 13,
            "Ppre": 13, "Ppro": 15, "Pspo": 13, "Ptem": 13,
        })

        # 5 match hidden attributes
        out.update({
            "PDcy": max(8, min(18, base + 1)),
            "PDim": max(8, min(18, base + 1)),
            "PDij": 6,
            "PDdt": 7,
            "PDvt": 11,
        })

        # Reputation (0..200 scale)
        out["PCRP"] = max(20, min(200, ca_eff))
        out["PHRP"] = max(25, min(200, ca_eff + 5))
        out["PWRP"] = max(10, min(200, int(ca_eff * 0.8)))

        # Explicit user overrides always win
        for k, v in (explicit or {}).items():
            out[k] = v

        # Calibrate generated attributes against exact FM27 ERCL so CA ≈ RCA
        if pos_map and len(explicit or {}) < 25:
            try:
                import fm27_rca
                pos_idx = max(pos_map.items(), key=lambda kv: kv[1])[0]
                pid = fm27_rca.resolve_position_index(pos_idx)
                row_w = fm27_rca.ATTR_WEIGHT_TABLE[pid]
                editable = [
                    spec[0] for idx, spec in enumerate(fm27_rca.ATTRIBUTE_SPECS)
                    if row_w[idx] > 0 and spec[0] not in (explicit or {})
                    and spec[0] not in ("PDlf", "PDri", "PDcc")
                    and (arch == "GK" or spec[0] not in cls._ALL_GK_ATTRS)
                    and spec[0] in out
                ]
                for _ in range(18):
                    cur_rca = fm27_rca.calculate_player_rca(
                        positions=pos_map, attributes=out, ca=ca_eff, default_attr=10
                    )["rca"]
                    diff = ca_eff - cur_rca
                    if abs(diff) <= 2 or (ca_eff <= 20 and cur_rca <= 20):
                        break
                    step = 1 if diff > 0 else -1
                    # Adjust more attributes per pass when far from target, sorted by weight
                    ranked = sorted(editable, key=lambda c: row_w[fm27_rca.resolve_attribute_index(c)], reverse=True)
                    n_step = max(1, min(len(ranked), max(2, abs(diff) // 2)))
                    changed = False
                    for code in ranked:
                        nv = out[code] + step
                        if 1 <= nv <= 20:
                            out[code] = nv
                            changed = True
                            n_step -= 1
                            if n_step == 0:
                                break
                    if not changed:
                        break
            except Exception:
                pass
        return out

    def _emit_list_add_item(self, dtty: int, db_id: int, uid: int, list_tag: str,
                            field_updates: list, initial_olvl: list):
        """Emit FM27 lsop=0 (append row) + one lsop=1 change per field on the newly added item.

        `field_updates`: list of (field_fourcc, valu_type, valu_val)
        `initial_olvl`:  list of default _fld(...) representing the freshly appended empty item
        """
        self.add_raw_change(
            dtty, db_id, uid, list_tag, TYPE_RECORD,
            [_fld("lsop", TYPE_U8, 0)],
        )
        cur_state = [dict(f) for f in initial_olvl]
        for fcode, vtype, vval in field_updates:
            self.add_raw_change(
                dtty, db_id, uid, list_tag, TYPE_RECORD,
                [
                    _fld("id  ", TYPE_U32, fourcc_to_u32(fcode)),
                    _fld("valu", vtype, vval),
                    _fld("lsop", TYPE_U8, 1),
                    _fld("olvl", TYPE_RECORD, [dict(f) for f in cur_state]),
                ],
            )
            # Update rolling olvl snapshot so subsequent field edits match the current item
            replaced = False
            for f in cur_state:
                if f["tag"] == fcode:
                    f["type"] = vtype
                    f["value"] = vval
                    replaced = True
                    break
            if not replaced:
                cur_state.append(_fld(fcode, vtype, vval))

    def loan_player(self, person_uid: int, loaning_club_id=None,
                    start_date: str = None, end_date: str = None,
                    fee_to_buy: int = None, monthly_fee: int = None,
                    wage_pct: int = None, wage_paid: int = None,
                    can_recall: bool = None, can_play_cup: bool = None,
                    can_play_against_parent: bool = None, squad_number: int = None,
                    db_id: int = None):
        """Configure (or cancel when loaning_club_id=None) a player loan with full clauses."""
        if loaning_club_id is None:
            self.edit_field("Person", person_uid, "Pion", value=False, db_id=db_id)
            self.edit_field("Person", person_uid, "PLcl", value=None, db_id=db_id)
            return
        self.edit_field("Person", person_uid, "Pion", value=True, db_id=db_id)
        self.edit_field("Person", person_uid, "PLcl", club_id=loaning_club_id, db_id=db_id)
        if start_date:
            self.edit_field("Person", person_uid, "PLsd", date=start_date, db_id=db_id)
        if end_date:
            self.edit_field("Person", person_uid, "PLed", date=end_date, db_id=db_id)
        if fee_to_buy is not None:
            self.edit_field("Person", person_uid, "PLfb", value=fee_to_buy, db_id=db_id)
        if monthly_fee is not None:
            self.edit_field("Person", person_uid, "PLmf", value=monthly_fee, db_id=db_id)
        if wage_pct is not None:
            self.edit_field("Person", person_uid, "PLwc", value=wage_pct, db_id=db_id)
        if wage_paid is not None:
            self.edit_field("Person", person_uid, "PLwg", value=wage_paid, db_id=db_id)
        if can_recall is not None:
            self.edit_field("Person", person_uid, "PLbr", value=bool(can_recall), db_id=db_id)
        if can_play_cup is not None:
            self.edit_field("Person", person_uid, "PLic", value=bool(can_play_cup), db_id=db_id)
        if can_play_against_parent is not None:
            self.edit_field("Person", person_uid, "PLoc", value=bool(can_play_against_parent), db_id=db_id)
        if squad_number is not None:
            self.edit_field("Person", person_uid, "PLsn", value=int(squad_number), db_id=db_id)

    def add_future_transfer(self, person_uid: int, dest_club_id: int, transfer_date: str,
                            fee: int = None, wage: int = None, contract_expiry: str = None,
                            contract_type=None, next_sale_pct: int = None,
                            release_clause: int = None, db_id: int = None):
        """Schedule a future transfer (PFcl/PFdt/PFtf/PFwa/PFed/PFcs/PFns/PFfr)."""
        self.edit_field("Person", person_uid, "PFcl", club_id=dest_club_id, db_id=db_id)
        self.edit_field("Person", person_uid, "PFdt", date=transfer_date, db_id=db_id)
        if fee is not None:
            self.edit_field("Person", person_uid, "PFtf", value=int(fee), db_id=db_id)
        if wage is not None:
            self.edit_field("Person", person_uid, "PFwa", value=int(wage), db_id=db_id)
        if contract_expiry:
            self.edit_field("Person", person_uid, "PFed", date=contract_expiry, db_id=db_id)
        if contract_type is not None:
            ct_v = self._resolve_enum(contract_type, self._CONTRACT_TYPE_MAP, "contract_type")
            self.edit_field("Person", person_uid, "PFcs", value=ct_v, db_id=db_id)
        if next_sale_pct is not None:
            self.edit_field("Person", person_uid, "PFns", value=int(next_sale_pct), db_id=db_id)
        if release_clause is not None:
            self.edit_field("Person", person_uid, "PFfr", value=int(release_clause), db_id=db_id)

    def add_club_kit(self, club_uid: int, kit_slot: str = "home", part: str = "shirt",
                     fg_color: str = "ffffffff", bg_color: str = "ff0000ff",
                     outline_color: str = None, number_color: str = None,
                     kit_style: int = 0, back_style: int = 0, alt_number: int = 1,
                     db_id: int = None):
        """Add/override a club kit item (`Tko1..3` outfield, `Tkg1..3` GK) per official team kit.xml."""
        if db_id is None:
            db_id = club_uid
        slot_tag = {
            "home": "Tko1", "主场": "Tko1", "1": "Tko1",
            "away": "Tko2", "客场": "Tko2", "2": "Tko2",
            "third": "Tko3", "第三": "Tko3", "3": "Tko3",
            "gk_home": "Tkg1", "门将主场": "Tkg1",
            "gk_away": "Tkg2", "门将客场": "Tkg2",
            "gk_third": "Tkg3", "门将第三": "Tkg3",
        }.get(str(kit_slot).strip().lower(), kit_slot)
        part_enum = {
            "shirt": 1, "球衣": 1, "icon": 2, "图标": 2,
            "text": 3, "文字": 3, "shorts": 4, "短裤": 4, "socks": 5, "球袜": 5,
        }.get(str(part).strip().lower(), int(part) if str(part).isdigit() else 1)

        updates = [
            ("ktpr", TYPE_U8, part_enum),
            ("kits", *compact_int_typed(int(kit_style))),
            ("ksfg", TYPE_COLOR, _normalize_color_hex(fg_color)),
            ("ksbg", TYPE_COLOR, _normalize_color_hex(bg_color)),
        ]
        if outline_color:
            updates.append(("ksou", TYPE_COLOR, _normalize_color_hex(outline_color)))
        if number_color and part_enum not in (3, 5):
            updates.append(("nmcl", TYPE_COLOR, _normalize_color_hex(number_color)))
        if part_enum == 1 and back_style:
            updates.append(("bost", TYPE_U8, int(back_style)))
        if alt_number:
            updates.append(("ktal", TYPE_U8, int(alt_number)))

        self._emit_list_add_item(
            3, db_id, club_uid, slot_tag, updates,
            initial_olvl=[_fld("ktpr", TYPE_U8, 1), _fld("kits", TYPE_U8, 0)],
        )

    def add_club_affiliation(self, club_uid: int, affiliated_club_id: int,
                             aff_type: int = 1, is_main_club: bool = True,
                             yearly_fee: int = 0, players_on_loan: bool = True,
                             first_option: bool = False, play_friendlies: bool = True,
                             financial_help: bool = False, shared_scouting: bool = False,
                             cannot_same_div: bool = False, start_date: str = None,
                             db_id: int = None):
        """Add an affiliation relationship (`Cafl`) to a club (official CAfT enum)."""
        if db_id is None:
            db_id = club_uid
        type_map = {
            "normal": 1, "sub_team": 2, "feeder": 3, "卫星": 3,
            "b_club": 4, "c_club": 5, "good_relations": 16,
            "shared_youth": 18, "regional_academy": 22,
        }
        t_val = aff_type if isinstance(aff_type, int) else type_map.get(str(aff_type).lower(), 1)
        updates = [
            ("affl", TYPE_RECORD, _ref_record("Ttea", affiliated_club_id)["value"]),
            ("ismc", TYPE_BOOL, bool(is_main_club)),
            ("type", TYPE_U8, t_val),
            ("golo", TYPE_BOOL, bool(players_on_loan)),
            ("fotb", TYPE_BOOL, bool(first_option)),
            ("plfr", TYPE_BOOL, bool(play_friendlies)),
            ("fnhl", TYPE_BOOL, bool(financial_help)),
            ("scks", TYPE_BOOL, bool(shared_scouting)),
            ("cpsd", TYPE_BOOL, bool(cannot_same_div)),
        ]
        if yearly_fee:
            updates.append(("yfee", *compact_int_typed(int(yearly_fee))))
        if start_date:
            updates.append(("stdt", TYPE_DATE, {"iso": start_date, "extra": 0}))
        self._emit_list_add_item(
            3, db_id, club_uid, "Cafl", updates,
            initial_olvl=[_fld("affl", TYPE_NULL, None), _fld("type", TYPE_U8, 1)],
        )

    def add_club_rival(self, club_uid: int, rival_club_id: int, level: int = 80,
                       no_transfers: bool = False, db_id: int = None):
        """Add a rival club entry (`Crvc`) to a club."""
        if db_id is None:
            db_id = club_uid
        updates = [
            ("club", TYPE_RECORD, _ref_record("Ttea", rival_club_id)["value"]),
            ("leve", *compact_int_typed(max(1, min(100, int(level))))),
        ]
        if no_transfers:
            updates.append(("rcdt", TYPE_BOOL, True))
        self._emit_list_add_item(
            3, db_id, club_uid, "Crvc", updates,
            initial_olvl=[_fld("club", TYPE_NULL, None), _fld("leve", TYPE_U8, 50)],
        )

    def add_person_relation(self, person_uid: int, kind: str, target_uid: int,
                            level: int = 80, permanent: bool = False, db_id: int = None):
        """Add Favourite/Disliked Club or Person (`Pfvc`/`Pdsc`/`Pfvp`/`Pdsp`) to a person."""
        if db_id is None:
            db_id = person_uid
        cfg = {
            "favourite_club": ("Pfvc", "club", "Ttea"),
            "disliked_club": ("Pdsc", "club", "Ttea"),
            "favourite_person": ("Pfvp", "pers", "Pers"),
            "disliked_person": ("Pdsp", "pers", "Pers"),
        }
        if kind not in cfg:
            raise ValueError(f"Unknown relation kind {kind!r}, choose from {list(cfg)}")
        list_tag, field_name, ref_tag = cfg[kind]
        updates = [
            (field_name, TYPE_RECORD, _ref_record(ref_tag, target_uid)["value"]),
            ("leve", *compact_int_typed(max(1, min(100, int(level))))),
        ]
        if permanent and list_tag in ("Pfvp", "Pdsp"):
            updates.append(("perm", TYPE_BOOL, True))
        self._emit_list_add_item(
            1, db_id, person_uid, list_tag, updates,
            initial_olvl=[_fld(field_name, TYPE_NULL, None), _fld("leve", TYPE_U8, 50)],
        )

    def add_playing_history(self, person_uid: int, year: int, club_id: int,
                            comp_id: int = None, apps: int = 0, goals: int = 0,
                            on_loan: bool = False, transfer_fee: int = None, db_id: int = None):
        """Add a career season row (`Plhs`) to a player's playing history."""
        if db_id is None:
            db_id = person_uid
        updates = [
            ("year", *compact_int_typed(int(year))),
            ("clid", TYPE_RECORD, _ref_record("Ttea", club_id)["value"]),
            ("apps", *compact_int_typed(int(apps))),
            ("gols", *compact_int_typed(int(goals))),
        ]
        if comp_id is not None:
            updates.append(("divi", TYPE_RECORD, _ref_record("comp", comp_id)["value"]))
        if on_loan:
            updates.append(("onln", TYPE_BOOL, True))
        if transfer_fee is not None:
            updates.append(("cash", *compact_int_typed(int(transfer_fee))))
        self._emit_list_add_item(
            1, db_id, person_uid, "Plhs", updates,
            initial_olvl=[_fld("year", TYPE_U16, 2000), _fld("clid", TYPE_NULL, None)],
        )

    def add_person_language(self, person_uid: int, lang_id: int, proficiency: int = 10,
                            db_id: int = None):
        """Add an additional spoken language (`PElg`) with proficiency 1..10."""
        if db_id is None:
            db_id = person_uid
        updates = [
            ("lang", TYPE_RECORD, _ref_record("lang", lang_id)["value"]),
            ("prof", TYPE_U8, max(0, min(10, int(proficiency)))),
        ]
        self._emit_list_add_item(
            1, db_id, person_uid, "PElg", updates,
            initial_olvl=[_fld("lang", TYPE_NULL, None), _fld("prof", TYPE_U8, 0)],
        )

    def _emit_list_add_ref(self, dtty: int, db_id: int, uid: int, list_tag: str,
                           item_field: str, ref_tag: str, target_id: int,
                           default_olvl_fields: list):
        """Emit the standard FM27 lsop=0 (append) + lsop=1 (set ref) list change pair."""
        self.add_raw_change(
            dtty, db_id, uid, list_tag, TYPE_RECORD,
            [_fld("lsop", TYPE_U8, 0)],
        )
        self.add_raw_change(
            dtty, db_id, uid, list_tag, TYPE_RECORD,
            [
                _fld("id  ", TYPE_U32, fourcc_to_u32(item_field)),
                _fld("valu", TYPE_RECORD, _ref_record(ref_tag, target_id)["value"]),
                _fld("lsop", TYPE_U8, 1),
                _fld("olvl", TYPE_RECORD, default_olvl_fields),
            ],
        )

    def create_player(self, first_name: str, second_name: str, dob: str,
                      nation_id: int = None, club_id: int = None,
                      ca: int = None, pa: int = None,
                      height: int = None, common_name: str = None,
                      full_name: str = None, shirt_name: str = None,
                      gender=None, ethnicity=None, skin_tone: int = None,
                      hair_colour=None, hair_length=None, body_type=None,
                      birth_city_id: int = None, nationality_info=None,
                      second_nations: list = None,
                      contract_expiry: str = None, join_date: str = None,
                      contract_signed: str = None, contract_type=None,
                      wage: int = None, squad_number: int = None,
                      preferred_squad_number: int = None, squad_status=None,
                      club_job: int = None,
                      left_foot: int = None, right_foot: int = None,
                      positions: dict = None,
                      attributes: dict = None,
                      traits: list = None,
                      intl_apps: int = None, intl_goals: int = None,
                      u21_apps: int = None, u21_goals: int = None,
                      auto_fill: bool = True,
                      db_id: int = None, uid: int = None) -> tuple:
        """Create a complete, Editor-27-ready new player record.

        Supports full bio/appearance (ethnicity, skin tone, hair, body type, birth city,
        nationality info, second nations), contract (type, wage, squad number/status, dates),
        all 14 positions (unlisted default to 1), all 36 outfield / 11 GK / 8 personality /
        5 hidden attributes (auto-filled consistently with CA & primary position when
        `auto_fill=True`), and player traits (PPMs).
        """
        db_id, uid = self._alloc_new_ids(db_id=db_id, uid=uid)

        def _set_int(code: str, val: int, od: int = 0):
            t, v = compact_int_typed(val)
            od_t, od_v = compact_int_typed(od)
            self.add_raw_change(1, db_id, uid, code, t, v, odvl_type=od_t, odvl_val=od_v)

        def _set_date(code: str, iso: str):
            self.add_raw_change(
                1, db_id, uid, code, TYPE_DATE, {"iso": iso, "extra": 0},
                odvl_type=TYPE_DATE, odvl_val={"iso": "1900-01-01", "extra": 0},
            )

        # 1. ADDR record in table 55
        addr_nw = [
            _fld("dtty", TYPE_U8, 1),          # Person table
            _fld("dcty", TYPE_U32, 2),         # Person type 2 = Player
            _fld("duni", TYPE_UID_PAIR, [db_id, uid]),
        ]
        self.add_raw_change(
            55, 1, 1, "ADDR", TYPE_RECORD, addr_nw,
            extra_fields=[
                _fld("ISCF", TYPE_BOOL, True),
                _fld("DBCI", TYPE_I32, _rand_rdui()),
            ],
        )

        # 2. Identity & Bio / Appearance
        self.add_raw_change(
            1, db_id, uid, "Pfna", TYPE_STRING, first_name,
            odvl_type=TYPE_STRING, odvl_val="",
            extra_fields=[_fld("ISLF", TYPE_BOOL, True)],
        )
        self.add_raw_change(
            1, db_id, uid, "Psna", TYPE_STRING, second_name,
            odvl_type=TYPE_STRING, odvl_val="",
            extra_fields=[_fld("ISLF", TYPE_BOOL, True)],
        )
        if full_name:
            self.add_raw_change(
                1, db_id, uid, "Pfln", TYPE_STRING, full_name,
                odvl_type=TYPE_STRING, odvl_val="",
            )
        if common_name:
            self.add_raw_change(
                1, db_id, uid, "Pcna", TYPE_STRING, common_name,
                odvl_type=TYPE_STRING, odvl_val="",
                extra_fields=[_fld("ISLF", TYPE_BOOL, True)],
            )
        if shirt_name:
            self.add_raw_change(
                1, db_id, uid, "PShN", TYPE_STRING, shirt_name,
                odvl_type=TYPE_STRING, odvl_val="",
            )
        if gender is not None:
            is_female = bool(self._resolve_enum(gender, self._GENDER_MAP, "gender"))
            if is_female:
                self.add_raw_change(1, db_id, uid, "Pife", TYPE_BOOL, True, odvl_type=TYPE_BOOL, odvl_val=False)
        if ethnicity is not None:
            _set_int("Peth", self._resolve_enum(ethnicity, self._ETHNICITY_MAP, "ethnicity"), od=-1)
        if hair_colour is not None:
            _set_int("Phcl", self._resolve_enum(hair_colour, self._HAIR_COLOUR_MAP, "hair_colour"), od=0)
        if hair_length is not None:
            _set_int("Phln", self._resolve_enum(hair_length, self._HAIR_LENGTH_MAP, "hair_length"), od=2)
        if skin_tone is not None:
            # User-facing 1..20 -> FM27 enum 0..19 (-1 = Unknown)
            sk_enum = (skin_tone - 1) if (1 <= skin_tone <= 20) else skin_tone
            _set_int("Pskt", sk_enum, od=-1)
        if body_type is not None:
            _set_int("Pbdt", self._resolve_enum(body_type, self._BODY_TYPE_MAP, "body_type"), od=3)
        if height is not None:
            _set_int("Phes", height, od=0)
        _set_date("Pdob", dob)
        if birth_city_id is not None:
            self.add_raw_change(
                1, db_id, uid, "Pcbi", TYPE_RECORD, _ref_record("city", birth_city_id)["value"],
                odvl_type=TYPE_NULL, odvl_val=None,
            )
        if nation_id is not None:
            self.add_raw_change(
                1, db_id, uid, "Pnti", TYPE_RECORD, _ref_record("Nnat", nation_id)["value"],
                odvl_type=TYPE_NULL, odvl_val=None,
            )
        nat_info_val = (
            self._resolve_enum(nationality_info, self._NAT_INFO_MAP, "nationality_info")
            if nationality_info is not None
            else (85 if auto_fill else None)
        )
        if nat_info_val is not None:
            _set_int("PnrI", nat_info_val, od=0)

        for sn_id in (second_nations or []):
            self._emit_list_add_ref(
                1, db_id, uid, "PNRs", "nati", "Nnat", sn_id,
                default_olvl_fields=[_fld("ntin", TYPE_U8, 80), _fld("nati", TYPE_NULL, None)],
            )

        # 3. Club & Contract
        if club_id is not None:
            self.add_raw_change(
                1, db_id, uid, "Pcti", TYPE_RECORD, _ref_record("Ttea", club_id)["value"],
                odvl_type=TYPE_NULL, odvl_val=None,
            )
            if club_job is not None:
                _set_int("PCJO", club_job, od=0)
            ct_val = (
                self._resolve_enum(contract_type, self._CONTRACT_TYPE_MAP, "contract_type")
                if contract_type is not None
                else (1 if (wage and wage > 0) else 3 if auto_fill else None)
            )
            if ct_val is not None:
                _set_int("Pces", ct_val, od=0)
        if join_date is not None:
            _set_date("Pcjd", join_date)
        signed_iso = contract_signed or (join_date if (auto_fill and club_id is not None) else None)
        if signed_iso is not None:
            _set_date("Pcsd", signed_iso)
        if contract_expiry is not None:
            _set_date("Pcex", contract_expiry)
        if wage is not None:
            _set_int("Pcwg", wage, od=0)
        if squad_number is not None:
            _set_int("Psnu", squad_number, od=0)
        if preferred_squad_number is not None:
            _set_int("Ppsq", preferred_squad_number, od=0)
        if squad_status is not None:
            _set_int("PMsq", self._resolve_enum(squad_status, self._SQUAD_STATUS_MAP, "squad_status"), od=0)

        # 4. International stats
        if intl_apps is not None:
            _set_int("Piap", intl_apps, od=0)
        if intl_goals is not None:
            _set_int("Pigl", intl_goals, od=0)
        if u21_apps is not None:
            _set_int("Puia", u21_apps, od=0)
        if u21_goals is not None:
            _set_int("Puig", u21_goals, od=0)

        # 5. CA / PA
        if ca is not None:
            _set_int("PCAB", ca, od=0)
        if pa is not None:
            _set_int("PPAB", pa, od=0)

        # 6. Positions (normalize aliases + extract any position codes placed in attributes)
        raw_attrs = {}
        pos_map = {}
        for k, v in (positions or {}).items():
            raw_k = str(k).strip()
            code = self._POS_ALIAS.get(raw_k.upper(), self._POS_ALIAS.get(raw_k, raw_k))
            if code not in self._ALL_POS_CODES:
                raise ValueError(
                    f"Unknown player position {k!r}; use GK/DL/DC/DR/WBL/DM/WBR/ML/MC/MR/AML/AMC/AMR/ST "
                    f"(or CB/LB/RB/CDM/CM/CAM/LW/RW/CF)"
                )
            pos_map[code] = max(1, min(20, int(v)))
        for k, v in (attributes or {}).items():
            if k in self._ALL_POS_CODES:
                pos_map[k] = max(1, min(20, int(v)))
            else:
                acode = fm27_db_catalog.resolve_player_attr_code(k)
                finfo = fm27_db_catalog.get_field_info(acode)
                iv = int(v)
                if finfo and finfo["type"] == "int":
                    mn, mx = finfo.get("min"), finfo.get("max")
                    if (mn is not None and iv < mn) or (mx is not None and iv > mx):
                        raise ValueError(f"Attribute {k!r} ({acode}) value {iv} out of range [{mn}..{mx}]")
                raw_attrs[acode] = iv
        if auto_fill and not pos_map:
            pos_map["Pace"] = 20
        if auto_fill and pos_map:
            for code in self._ALL_POS_CODES:
                _set_int(code, pos_map.get(code, 1), od=0)
        else:
            for code, val in pos_map.items():
                _set_int(code, val, od=0)

        # 7. Attributes (auto-complete all 36 outfield + 8 personality + 5 hidden + rep if auto_fill)
        if left_foot is not None:
            raw_attrs["PDlf"] = max(1, min(20, int(left_foot)))
        if right_foot is not None:
            raw_attrs["PDri"] = max(1, min(20, int(right_foot)))

        final_attrs = (
            self._generate_realistic_attrs(ca, pos_map, raw_attrs)
            if auto_fill
            else raw_attrs
        )
        for code, val in final_attrs.items():
            _set_int(code, int(val), od=0)

        # 8. Player Traits (PPMs)
        for tr in (traits or []):
            tr_str = str(tr).strip()
            code = tr_str if (len(tr_str) == 4 and tr_str.startswith("PM")) else self._TRAIT_ALIAS.get(tr_str.lower())
            if not code:
                raise ValueError(f"Unknown player trait: {tr!r}")
            self.add_raw_change(1, db_id, uid, code, TYPE_BOOL, True, odvl_type=TYPE_BOOL, odvl_val=False)

        return db_id, uid

    def add_player_home_grown(self, db_id: int, uid: int,
                              home_grown_clubs: list = None,
                              home_grown_nations: list = None):
        """Attach Trained-at-Club (Phgc) and Trained-in-Nation (Phgn) entries to a player."""
        for hc in (home_grown_clubs or []):
            cid = hc["club_id"] if isinstance(hc, dict) else int(hc)
            hgty = int(hc.get("type", 1)) if isinstance(hc, dict) else 1
            updates = [("club", TYPE_RECORD, _ref_record("Ttea", cid)["value"])]
            if hgty != 1:
                updates.append(("hgty", TYPE_U8, hgty))
            self._emit_list_add_item(
                1, db_id, uid, "Phgc", updates,
                initial_olvl=[_fld("hgty", TYPE_U8, 1), _fld("club", TYPE_NULL, None)],
            )
        for hn in (home_grown_nations or []):
            nid = hn["nation_id"] if isinstance(hn, dict) else int(hn)
            hgty = int(hn.get("type", 1)) if isinstance(hn, dict) else 1
            updates = [("nati", TYPE_RECORD, _ref_record("Nnat", nid)["value"])]
            if hgty != 1:
                updates.append(("hgty", TYPE_U8, hgty))
            self._emit_list_add_item(
                1, db_id, uid, "Phgn", updates,
                initial_olvl=[_fld("hgty", TYPE_U8, 1), _fld("nati", TYPE_NULL, None)],
            )

    def create_staff(self, first_name: str, second_name: str, dob: str,
                     nation_id: int = None, club_id: int = None,
                     role: str = "manager", ca: int = 130, pa: int = 150,
                     wage: int = None, join_date: str = None, contract_expiry: str = None,
                     attributes: dict = None, db_id: int = None, uid: int = None) -> tuple:
        """Create a new Non-Player / Staff record (Manager, Coach, Scout, DoF, Physio)."""
        db_id, uid = self._alloc_new_ids(db_id=db_id, uid=uid)

        role_field = {
            "manager": "PPmn", "主教练": "PPmn",
            "assistant": "PPam", "助理教练": "PPam",
            "coach": "PPco", "教练": "PPco",
            "gk_coach": "PPgk", "门将教练": "PPgk",
            "fitness": "PPfc", "体能教练": "PPfc",
            "scout": "PPsc", "球探": "PPsc",
            "dof": "PPdf", "体育总监": "PPdf",
            "hoyd": "PPhy", "青训主管": "PPhy",
            "physio": "PPph", "队医": "PPph",
        }.get(str(role).strip().lower(), "PPmn")

        self.add_raw_change(
            55, 1, 1, "ADDR", TYPE_RECORD,
            [
                _fld("dtty", TYPE_U8, 1),
                _fld("dcty", TYPE_U32, 1),  # Person type 1 = Non-Player
                _fld("duni", TYPE_UID_PAIR, [db_id, uid]),
            ],
            extra_fields=[_fld("ISCF", TYPE_BOOL, True), _fld("DBCI", TYPE_I32, _rand_rdui())],
        )
        self.add_raw_change(1, db_id, uid, "Pfna", TYPE_STRING, first_name,
                            odvl_type=TYPE_STRING, odvl_val="", extra_fields=[_fld("ISLF", TYPE_BOOL, True)])
        self.add_raw_change(1, db_id, uid, "Psna", TYPE_STRING, second_name,
                            odvl_type=TYPE_STRING, odvl_val="", extra_fields=[_fld("ISLF", TYPE_BOOL, True)])
        self.add_raw_change(1, db_id, uid, "Pdob", TYPE_DATE, {"iso": dob, "extra": 0},
                            odvl_type=TYPE_DATE, odvl_val={"iso": "1900-01-01", "extra": 0})
        if nation_id is not None:
            self.add_raw_change(1, db_id, uid, "Pnti", TYPE_RECORD, _ref_record("Nnat", nation_id)["value"],
                                odvl_type=TYPE_NULL, odvl_val=None)
        if club_id is not None:
            self.add_raw_change(1, db_id, uid, "Pcti", TYPE_RECORD, _ref_record("Ttea", club_id)["value"],
                                odvl_type=TYPE_NULL, odvl_val=None)
        if join_date:
            self.add_raw_change(1, db_id, uid, "Pcjd", TYPE_DATE, {"iso": join_date, "extra": 0},
                                odvl_type=TYPE_DATE, odvl_val={"iso": "1900-01-01", "extra": 0})
        if contract_expiry:
            self.add_raw_change(1, db_id, uid, "Pcex", TYPE_DATE, {"iso": contract_expiry, "extra": 0},
                                odvl_type=TYPE_DATE, odvl_val={"iso": "1900-01-01", "extra": 0})
        if wage is not None:
            t, v = compact_int_typed(wage)
            self.add_raw_change(1, db_id, uid, "Pcwg", t, v, odvl_type=TYPE_U8, odvl_val=0)
        for code, val in [(role_field, 20), ("PCAB", ca), ("PPAB", pa)]:
            if val is not None:
                t, v = compact_int_typed(val)
                self.add_raw_change(1, db_id, uid, code, t, v, odvl_type=TYPE_U8, odvl_val=0)
        for code, val in (attributes or {}).items():
            t, v = compact_int_typed(int(val))
            self.add_raw_change(1, db_id, uid, code, t, v, odvl_type=TYPE_U8, odvl_val=0)
        return db_id, uid

    def create_club(self, name: str, nation_id: int = None, short_name: str = None,
                    city_id: int = None, stadium_id: int = None, comp_id: int = None,
                    reputation: int = 5000, balance: int = 10000000, transfer_budget: int = 5000000,
                    facilities: dict = None, db_id: int = None, uid: int = None) -> tuple:
        """Create a brand-new Club record (dtty=3)."""
        db_id, uid = self._alloc_new_ids(db_id=db_id, uid=uid)

        self.add_raw_change(
            55, 1, 1, "ADDR", TYPE_RECORD,
            [_fld("dtty", TYPE_U8, 3), _fld("duni", TYPE_UID_PAIR, [db_id, uid])],
            extra_fields=[_fld("ISCF", TYPE_BOOL, True), _fld("DBCI", TYPE_I32, _rand_rdui())],
        )
        self.add_raw_change(3, db_id, uid, "Cnam", TYPE_STRING, name, odvl_type=TYPE_STRING, odvl_val="")
        self.add_raw_change(3, db_id, uid, "Csna", TYPE_STRING, short_name or name, odvl_type=TYPE_STRING, odvl_val="")
        if nation_id is not None:
            self.add_raw_change(3, db_id, uid, "Cnti", TYPE_RECORD, _ref_record("Nnat", nation_id)["value"],
                                odvl_type=TYPE_NULL, odvl_val=None)
        if city_id is not None:
            self.add_raw_change(3, db_id, uid, "Ccti", TYPE_RECORD, _ref_record("city", city_id)["value"],
                                odvl_type=TYPE_NULL, odvl_val=None)
        if stadium_id is not None:
            self.add_raw_change(3, db_id, uid, "Csti", TYPE_RECORD, _ref_record("stad", stadium_id)["value"],
                                odvl_type=TYPE_NULL, odvl_val=None)
        if comp_id is not None:
            self.add_raw_change(3, db_id, uid, "Cdvi", TYPE_RECORD, _ref_record("comp", comp_id)["value"],
                                odvl_type=TYPE_NULL, odvl_val=None)
        for code, val in [("Crep", reputation), ("Ccba", balance), ("Ctbu", transfer_budget)]:
            if val is not None:
                t, v = compact_int_typed(val)
                self.add_raw_change(3, db_id, uid, code, t, v, odvl_type=TYPE_U8, odvl_val=0)
        for code, val in (facilities or {}).items():
            if str(code).strip().lower() == "all":
                for fc in fm27_db_catalog.ALL_CLUB_FACILITY_CODES:
                    t, v = compact_int_typed(max(1, min(20, int(val))))
                    self.add_raw_change(3, db_id, uid, fc, t, v, odvl_type=TYPE_U8, odvl_val=0)
            else:
                fc = fm27_db_catalog.resolve_club_facility_code(code)
                t, v = compact_int_typed(max(1, min(20, int(val))))
                self.add_raw_change(3, db_id, uid, fc, t, v, odvl_type=TYPE_U8, odvl_val=0)
        return db_id, uid

    def edit_player(self, person_uid: int, ca: int = None, pa: int = None,
                    height: int = None, weight: int = None, dob: str = None,
                    first_name: str = None, second_name: str = None,
                    common_name: str = None, full_name: str = None, shirt_name: str = None,
                    nation_id: int = None, club_id=...,
                    wage: int = None, join_date: str = None, contract_signed: str = None,
                    contract_expiry: str = None, contract_type=None,
                    squad_number: int = None, preferred_squad_number: int = None,
                    squad_status=None, left_foot: int = None, right_foot: int = None,
                    positions: dict = None, attributes: dict = None,
                    traits: list = None, remove_traits: list = None,
                    second_nations: list = None,
                    home_grown_clubs: list = None, home_grown_nations: list = None,
                    intl_apps: int = None, intl_goals: int = None,
                    u21_apps: int = None, u21_goals: int = None,
                    current_rep: int = None, home_rep: int = None, world_rep: int = None,
                    db_id: int = None):
        """High-level declarative editor for an existing player (supports EN/ZH positions, attrs, traits, HG)."""
        eff_db = db_id if db_id is not None else person_uid
        for code, val in [
            ("Pfna", first_name), ("Psna", second_name), ("Pcna", common_name),
            ("Pfln", full_name), ("PShN", shirt_name),
        ]:
            if val is not None:
                self.edit_field("Person", person_uid, code, value=val, db_id=db_id)
        if dob is not None:
            self.edit_field("Person", person_uid, "Pdob", date=dob, db_id=db_id)
        if nation_id is not None:
            self.edit_field("Person", person_uid, "Pnti", nation_id=nation_id, db_id=db_id)
        if club_id is not ...:
            if club_id is None:
                self.edit_field("Person", person_uid, "Pcti", value=None, db_id=db_id)
            else:
                self.edit_field("Person", person_uid, "Pcti", club_id=club_id, db_id=db_id)
        for code, dt in [("Pcjd", join_date), ("Pcsd", contract_signed), ("Pcex", contract_expiry)]:
            if dt is not None:
                self.edit_field("Person", person_uid, code, date=dt, db_id=db_id)
        if contract_type is not None:
            ct_v = self._resolve_enum(contract_type, self._CONTRACT_TYPE_MAP, "contract_type")
            self.edit_field("Person", person_uid, "Pces", value=ct_v, db_id=db_id)
        if squad_status is not None:
            ss_v = self._resolve_enum(squad_status, self._SQUAD_STATUS_MAP, "squad_status")
            self.edit_field("Person", person_uid, "PMsq", value=ss_v, db_id=db_id)
        for code, val in [
            ("PCAB", ca), ("PPAB", pa), ("Phes", height), ("Pwei", weight),
            ("Pcwg", wage), ("Psnu", squad_number), ("Ppsq", preferred_squad_number),
            ("PDlf", left_foot), ("PDri", right_foot),
            ("Piap", intl_apps), ("Pigl", intl_goals), ("Puia", u21_apps), ("Puig", u21_goals),
            ("PCRP", current_rep), ("PHRP", home_rep), ("PWRP", world_rep),
        ]:
            if val is not None:
                self.edit_field("Person", person_uid, code, value=int(val), db_id=db_id)
        for k, v in (positions or {}).items():
            raw_k = str(k).strip()
            pcode = self._POS_ALIAS.get(raw_k.upper(), self._POS_ALIAS.get(raw_k, raw_k))
            if pcode not in self._ALL_POS_CODES:
                raise ValueError(f"Unknown player position {k!r}")
            self.edit_field("Person", person_uid, pcode, value=int(v), db_id=db_id)
        for k, v in (attributes or {}).items():
            acode = fm27_db_catalog.resolve_player_attr_code(k)
            self.edit_field("Person", person_uid, acode, value=int(v), db_id=db_id)
        for tr in (traits or []):
            tr_s = str(tr).strip()
            tcode = tr_s if (len(tr_s) == 4 and tr_s.startswith("PM")) else self._TRAIT_ALIAS.get(tr_s.lower())
            if not tcode:
                raise ValueError(f"Unknown player trait: {tr!r}")
            self.edit_field("Person", person_uid, tcode, value=True, db_id=db_id)
        for tr in (remove_traits or []):
            tr_s = str(tr).strip()
            tcode = tr_s if (len(tr_s) == 4 and tr_s.startswith("PM")) else self._TRAIT_ALIAS.get(tr_s.lower())
            if not tcode:
                raise ValueError(f"Unknown player trait: {tr!r}")
            self.edit_field("Person", person_uid, tcode, value=False, db_id=db_id)
        for sn_id in (second_nations or []):
            self._emit_list_add_ref(
                1, eff_db, person_uid, "PNRs", "nati", "Nnat", sn_id,
                default_olvl_fields=[_fld("ntin", TYPE_U8, 80), _fld("nati", TYPE_NULL, None)],
            )
        if home_grown_clubs or home_grown_nations:
            self.add_player_home_grown(
                eff_db, person_uid,
                home_grown_clubs=home_grown_clubs,
                home_grown_nations=home_grown_nations,
            )

    def edit_club(self, club_uid: int, name: str = None, short_name: str = None,
                  nation_id: int = None, city_id: int = None, stadium_id: int = None,
                  comp_id=..., reputation: int = None, balance: int = None,
                  transfer_budget: int = None, wage_budget: int = None,
                  color: str = None, facilities: dict = None, db_id: int = None):
        """High-level declarative editor for an existing club (finances, facilities, stadium, division, color)."""
        if name is not None:
            self.edit_field("Club", club_uid, "Cnam", value=name, db_id=db_id)
        if short_name is not None:
            self.edit_field("Club", club_uid, "Csna", value=short_name, db_id=db_id)
        if nation_id is not None:
            self.edit_field("Club", club_uid, "Cnti", nation_id=nation_id, db_id=db_id)
        if city_id is not None:
            self.edit_field("Club", club_uid, "Ccti", city_id=city_id, db_id=db_id)
        if stadium_id is not None:
            self.edit_field("Club", club_uid, "Csti", stadium_id=stadium_id, db_id=db_id)
        if comp_id is not ...:
            if comp_id is None:
                self.edit_field("Club", club_uid, "Cdvi", value=None, db_id=db_id)
            else:
                self.edit_field("Club", club_uid, "Cdvi", comp_id=comp_id, db_id=db_id)
        for code, val in [
            ("Crep", reputation), ("Ccba", balance), ("Ctbu", transfer_budget), ("Cwbu", wage_budget),
        ]:
            if val is not None:
                self.edit_field("Club", club_uid, code, value=int(val), db_id=db_id)
        if color is not None:
            self.edit_field("Club", club_uid, "Ccol", color=color, db_id=db_id)
        if facilities:
            resolved_facs = {}
            if "all" in facilities:
                for fc in fm27_db_catalog.ALL_CLUB_FACILITY_CODES:
                    resolved_facs[fc] = int(facilities["all"])
            for k, v in facilities.items():
                if str(k).strip().lower() == "all":
                    continue
                resolved_facs[fm27_db_catalog.resolve_club_facility_code(k)] = int(v)
            for fc, fv in resolved_facs.items():
                self.edit_field("Club", club_uid, fc, value=fv, db_id=db_id)

    def edit_staff(self, person_uid: int, ca: int = None, pa: int = None,
                   dob: str = None, nation_id: int = None, club_id=...,
                   role: str = None, wage: int = None,
                   join_date: str = None, contract_expiry: str = None,
                   attributes: dict = None, db_id: int = None):
        """High-level declarative editor for an existing staff / manager record."""
        role_map = {
            "manager": "PPmn", "主教练": "PPmn",
            "assistant": "PPam", "助理教练": "PPam",
            "coach": "PPco", "教练": "PPco",
            "gk_coach": "PPgk", "门将教练": "PPgk",
            "fitness": "PPfc", "体能教练": "PPfc",
            "scout": "PPsc", "球探": "PPsc",
            "dof": "PPdf", "体育总监": "PPdf",
            "hoyd": "PPhy", "青训主管": "PPhy",
            "physio": "PPph", "队医": "PPph",
        }
        if dob is not None:
            self.edit_field("Person", person_uid, "Pdob", date=dob, db_id=db_id)
        if nation_id is not None:
            self.edit_field("Person", person_uid, "Pnti", nation_id=nation_id, db_id=db_id)
        if club_id is not ...:
            if club_id is None:
                self.edit_field("Person", person_uid, "Pcti", value=None, db_id=db_id)
            else:
                self.edit_field("Person", person_uid, "Pcti", club_id=club_id, db_id=db_id)
        if join_date is not None:
            self.edit_field("Person", person_uid, "Pcjd", date=join_date, db_id=db_id)
        if contract_expiry is not None:
            self.edit_field("Person", person_uid, "Pcex", date=contract_expiry, db_id=db_id)
        if wage is not None:
            self.edit_field("Person", person_uid, "Pcwg", value=int(wage), db_id=db_id)
        if role is not None:
            rf = role_map.get(str(role).strip().lower())
            if not rf:
                raise ValueError(f"Unknown staff role {role!r}; choose from {sorted(role_map)}")
            self.edit_field("Person", person_uid, rf, value=20, db_id=db_id)
        if ca is not None:
            self.edit_field("Person", person_uid, "PCAB", value=int(ca), db_id=db_id)
        if pa is not None:
            self.edit_field("Person", person_uid, "PPAB", value=int(pa), db_id=db_id)
        for k, v in (attributes or {}).items():
            acode = fm27_db_catalog.resolve_player_attr_code(k)
            self.edit_field("Person", person_uid, acode, value=int(v), db_id=db_id)

    def edit_stadium(self, stadium_uid: int, name: str = None, city_id: int = None,
                     capacity: int = None, seating: int = None, expansion: int = None,
                     db_id: int = None):
        """High-level declarative editor for an existing stadium."""
        if name is not None:
            self.edit_field("Stadium", stadium_uid, "Snam", value=name, db_id=db_id)
        if city_id is not None:
            self.edit_field("Stadium", stadium_uid, "Scti", city_id=city_id, db_id=db_id)
        if expansion is not None:
            self.edit_field("Stadium", stadium_uid, "Secy", value=int(expansion), db_id=db_id)
        if capacity is not None:
            self.edit_field("Stadium", stadium_uid, "Scpy", value=int(capacity), db_id=db_id)
        if seating is not None:
            self.edit_field("Stadium", stadium_uid, "Sscy", value=int(seating), db_id=db_id)

    def edit_comp(self, comp_uid: int, name: str = None, short_name: str = None,
                  reputation: int = None, nation_id=..., db_id: int = None):
        """High-level declarative editor for an existing competition."""
        if name is not None:
            self.edit_field("Competition", comp_uid, "cnam", value=name, db_id=db_id)
        if short_name is not None:
            self.edit_field("Competition", comp_uid, "csna", value=short_name, db_id=db_id)
        if reputation is not None:
            self.edit_field("Competition", comp_uid, "crep", value=int(reputation), db_id=db_id)
        if nation_id is not ...:
            if nation_id is None:
                self.edit_field("Competition", comp_uid, "cnti", value=None, db_id=db_id)
            else:
                self.edit_field("Competition", comp_uid, "cnti", nation_id=nation_id, db_id=db_id)

    def edit_nation(self, nation_uid: int, name: str = None, short_name: str = None,
                    youth_rating: int = None, reputation: int = None, db_id: int = None):
        """High-level declarative editor for a nation (dtty=10) & national team (dtty=9).

        Automatically routes `name`/`short_name` to Nation (dtty=10) and `youth_rating`
        (`NYRt`) / `reputation` (`Nrep`) to National Team (dtty=9).
        """
        if name is not None:
            self.edit_field("Nation", nation_uid, "Nnam", value=name, db_id=db_id)
        if short_name is not None:
            self.edit_field("Nation", nation_uid, "Nsna", value=short_name, db_id=db_id)
        if youth_rating is not None:
            self.edit_field("National Team", nation_uid, "NYRt", value=int(youth_rating), db_id=db_id)
        if reputation is not None:
            self.edit_field("National Team", nation_uid, "Nrep", value=int(reputation), db_id=db_id)

    def create_stadium(self, name: str, city_id: int = None,
                       capacity: int = 30000, seating: int = None, expansion: int = None,
                       db_id: int = None, uid: int = None) -> tuple:
        """Create a brand-new Stadium record (dtty=21)."""
        db_id, uid = self._alloc_new_ids(db_id=db_id, uid=uid)

        self.add_raw_change(
            55, 1, 1, "ADDR", TYPE_RECORD,
            [_fld("dtty", TYPE_U8, 21), _fld("duni", TYPE_UID_PAIR, [db_id, uid])],
            extra_fields=[_fld("ISCF", TYPE_BOOL, True), _fld("DBCI", TYPE_I32, _rand_rdui())],
        )
        self.add_raw_change(21, db_id, uid, "Snam", TYPE_STRING, name, odvl_type=TYPE_STRING, odvl_val="")
        if city_id is not None:
            self.add_raw_change(21, db_id, uid, "Scti", TYPE_RECORD, _ref_record("city", city_id)["value"],
                                odvl_type=TYPE_NULL, odvl_val=None)
        for code, val in [("Secy", expansion or max(capacity, 40000)), ("Scpy", capacity), ("Sscy", seating or capacity)]:
            t, v = compact_int_typed(val)
            self.add_raw_change(21, db_id, uid, code, t, v, odvl_type=TYPE_U8, odvl_val=0)
        return db_id, uid

    def build_dbc_doc(self) -> dict:
        summary = [
            _fld("dchc", TYPE_U64, len(self.changes)),
            _fld("desc", TYPE_STRING, self.description),
            _fld("auth", TYPE_STRING, self.author),
            _fld("vers", TYPE_U16, DEFAULT_VERS),
            _fld("beta", TYPE_BOOL, False),
        ]
        meta = [
            _fld("verf", TYPE_LIST, []),
            _fld("XSvC", TYPE_U8, 1),
            _fld("EdBr", TYPE_STRING, DEFAULT_ED_BRANCH),
            _fld("EdDt", TYPE_DATE, {"iso": self.edit_date, "extra": 0}),
            _fld("desc", TYPE_STRING, self.description),
            _fld("fles", TYPE_LIST, []),
            _fld("auth", TYPE_STRING, self.author),
            _fld("orvs", TYPE_STRING, DEFAULT_DB_VER),
            _fld("svvs", TYPE_STRING, DEFAULT_DB_VER),
            _fld("EDvb", TYPE_U8, 1),
            _fld("EDfb", TYPE_NULL, None),
            _fld("vers", TYPE_U16, DEFAULT_VERS),
            _fld("RGvs", TYPE_U16, DEFAULT_RGVS),
            _fld("beta", TYPE_BOOL, False),
        ]
        return {
            "header_hex": DBC_MAGIC.hex(),
            "summary": summary,
            "meta": meta,
            "changes": self.changes,
        }

    def build_aom_doc(self) -> dict:
        return {
            "header_hex": AOM_MAGIC.hex(),
            "handler": DEFAULT_HANDLER,
            "title": self.title,
            "mid26_hex": "00" * 10 + "ff" * 16,
            "author": self.author,
            "tail_hex": "00000100",
        }

    def write_fmf(self, out_path: str, magic: bytes = b"afe.", comp_mode: int = 0) -> dict:
        import re
        dbc_bytes = encode_dbc(self.build_dbc_doc())
        aom_bytes = encode_aom(self.build_aom_doc())
        title_b = self.title.encode("utf-8")
        safe_stem = re.sub(r'[<>:"/\\|?*]', "_", self.title).strip(" .") or "patch"
        dbc_name_b = safe_stem.encode("utf-8")
        now_ts = int(datetime.datetime.now().timestamp())
        fmf_bytes = fmf_pack.build_fmf(
            title=title_b,
            top_entries=[(dbc_name_b, b".dbc", dbc_bytes, now_ts, now_ts)],
            folder_entries=[(b"_data", [(b"details", b".aom", aom_bytes, now_ts, now_ts)])],
            magic=magic,
            comp_mode=comp_mode,
        )
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        with open(out_path, "wb") as f:
            f.write(fmf_bytes)
        return {
            "out_path": out_path,
            "fmf_size": len(fmf_bytes),
            "dbc_size": len(dbc_bytes),
            "aom_size": len(aom_bytes),
            "changes": len(self.changes),
            "dbc_bytes": dbc_bytes,
            "aom_bytes": aom_bytes,
        }


def _opt_resolve(kind: str, val, refs: dict = None):
    if val is None:
        return None
    if isinstance(val, str) and val.startswith("$"):
        alias = val[1:].strip()
        if refs and alias in refs:
            return refs[alias]["uid"]
        raise ValueError(f"Unknown local $ref {val!r}; declare 'ref': {alias!r} on a create_* entry")
    return fm27_db_index.resolve_uid(kind, val)


def _resolve_target_pair(kind: str, val, refs: dict = None, club_uid: int = None) -> tuple:
    """Resolve an entity target into `(db_id, uid)` supporting both `$ref` and DB lookup."""
    if isinstance(val, str) and val.startswith("$"):
        alias = val[1:].strip()
        if refs and alias in refs:
            entry = refs[alias]
            return entry["db_id"], entry["uid"]
        raise ValueError(f"Unknown local $ref {val!r}; declare 'ref': {alias!r} on a create_* entry")
    uid = fm27_db_index.resolve_uid(kind, val, club_uid=club_uid)
    return None, uid


def _register_ref(pb: PatchBuilder, ref_name, kind: str, db_id: int, uid: int):
    if not ref_name:
        return
    alias = str(ref_name).strip().lstrip("$")
    if alias in pb.refs:
        raise ValueError(f"Duplicate local ref {alias!r} in spec")
    pb.refs[alias] = {"kind": kind, "db_id": db_id, "uid": uid}


def apply_spec_to_builder(pb: PatchBuilder, spec: dict):
    """Apply all DB sections of a JSON spec onto `pb` in topological dependency order.

    Creation order: `create_stadiums` -> `create_clubs` -> `create_players` -> `create_staff`
    -> edits / transfers / loans / future_transfers / kits / affiliations / rivals / relations
    / playing_history / languages -> `remove_records`.

    Supports symbolic `$ref` cross-references between newly created entities in the same patch
    (e.g. `"ref": "star_arena"` on `create_stadiums`, then `"stadium": "$star_arena"` on `create_clubs`).
    """
    refs = pb.refs

    # 1. Create Stadiums
    for st in spec.get("create_stadiums", []):
        db_id, uid = pb.create_stadium(
            name=st["name"],
            city_id=_opt_resolve("city", st.get("city_id", st.get("city")), refs),
            capacity=st.get("capacity", 30000),
            seating=st.get("seating"),
            expansion=st.get("expansion"),
            db_id=st.get("db_id"),
            uid=st.get("uid"),
        )
        _register_ref(pb, st.get("ref"), "stadium", db_id, uid)

    # 2. Create Clubs (may reference newly created stadiums via `$ref`)
    for cl in spec.get("create_clubs", []):
        db_id, uid = pb.create_club(
            name=cl["name"],
            short_name=cl.get("short_name"),
            nation_id=_opt_resolve("nation", cl.get("nation_id", cl.get("nation")), refs),
            city_id=_opt_resolve("city", cl.get("city_id", cl.get("city")), refs),
            stadium_id=_opt_resolve("stadium", cl.get("stadium_id", cl.get("stadium")), refs),
            comp_id=_opt_resolve("comp", cl.get("comp_id", cl.get("comp")), refs),
            reputation=cl.get("reputation", 5000),
            balance=cl.get("balance", 10000000),
            transfer_budget=cl.get("transfer_budget", 5000000),
            facilities=cl.get("facilities"),
            db_id=cl.get("db_id"),
            uid=cl.get("uid"),
        )
        _register_ref(pb, cl.get("ref"), "club", db_id, uid)

    # 3. Create Players (may reference newly created clubs via `$ref`)
    for cp in spec.get("create_players", []):
        nat_uid = _opt_resolve("nation", cp.get("nation_id", cp.get("nation")), refs)
        club_uid = _opt_resolve("club", cp.get("club_id", cp.get("club")), refs)
        birth_city_uid = _opt_resolve("city", cp.get("birth_city_id", cp.get("birth_city")), refs)
        sec_nats = [_opt_resolve("nation", sn, refs) for sn in (cp.get("second_nations") or []) if sn is not None]
        db_id, uid = pb.create_player(
            first_name=cp["first_name"],
            second_name=cp["second_name"],
            dob=cp["dob"],
            nation_id=nat_uid,
            club_id=club_uid,
            ca=cp.get("ca"),
            pa=cp.get("pa"),
            height=cp.get("height"),
            common_name=cp.get("common_name"),
            full_name=cp.get("full_name"),
            shirt_name=cp.get("shirt_name"),
            gender=cp.get("gender"),
            ethnicity=cp.get("ethnicity"),
            skin_tone=cp.get("skin_tone"),
            hair_colour=cp.get("hair_colour"),
            hair_length=cp.get("hair_length"),
            body_type=cp.get("body_type"),
            birth_city_id=birth_city_uid,
            nationality_info=cp.get("nationality_info"),
            second_nations=sec_nats,
            contract_expiry=cp.get("contract_expiry"),
            join_date=cp.get("join_date"),
            contract_signed=cp.get("contract_signed"),
            contract_type=cp.get("contract_type"),
            wage=cp.get("wage"),
            squad_number=cp.get("squad_number"),
            preferred_squad_number=cp.get("preferred_squad_number"),
            squad_status=cp.get("squad_status"),
            club_job=cp.get("club_job"),
            left_foot=cp.get("left_foot"),
            right_foot=cp.get("right_foot"),
            positions=cp.get("positions"),
            attributes=cp.get("attributes"),
            traits=cp.get("traits"),
            intl_apps=cp.get("intl_apps"),
            intl_goals=cp.get("intl_goals"),
            u21_apps=cp.get("u21_apps"),
            u21_goals=cp.get("u21_goals"),
            auto_fill=cp.get("auto_fill", True),
            db_id=cp.get("db_id"),
            uid=cp.get("uid"),
        )
        _register_ref(pb, cp.get("ref"), "person", db_id, uid)
        hg_clubs = [
            {"club_id": _opt_resolve("club", x.get("club_id", x.get("club")) if isinstance(x, dict) else x, refs),
             "type": x.get("type", 1) if isinstance(x, dict) else 1}
            for x in (cp.get("home_grown_clubs") or [])
        ]
        hg_nations = [
            {"nation_id": _opt_resolve("nation", x.get("nation_id", x.get("nation")) if isinstance(x, dict) else x, refs),
             "type": x.get("type", 1) if isinstance(x, dict) else 1}
            for x in (cp.get("home_grown_nations") or [])
        ]
        if hg_clubs or hg_nations:
            pb.add_player_home_grown(db_id, uid, home_grown_clubs=hg_clubs, home_grown_nations=hg_nations)
        for fc in (cp.get("favourite_clubs") or []):
            cid = _opt_resolve("club", fc.get("club_id", fc.get("club")) if isinstance(fc, dict) else fc, refs)
            pb.add_person_relation(uid, "favourite_club", cid,
                                   level=fc.get("level", 85) if isinstance(fc, dict) else 85, db_id=db_id)
        for dc in (cp.get("disliked_clubs") or []):
            cid = _opt_resolve("club", dc.get("club_id", dc.get("club")) if isinstance(dc, dict) else dc, refs)
            pb.add_person_relation(uid, "disliked_club", cid,
                                   level=dc.get("level", 85) if isinstance(dc, dict) else 85, db_id=db_id)
        for ph in (cp.get("playing_history") or []):
            pb.add_playing_history(
                uid, year=ph["year"],
                club_id=_opt_resolve("club", ph.get("club_id", ph.get("club")), refs),
                comp_id=_opt_resolve("comp", ph.get("comp_id", ph.get("comp")), refs),
                apps=ph.get("apps", 0), goals=ph.get("goals", 0),
                on_loan=ph.get("on_loan", False), transfer_fee=ph.get("transfer_fee"),
                db_id=db_id,
            )

    # 4. Create Staff (may reference newly created clubs via `$ref`)
    for cs in spec.get("create_staff", []):
        db_id, uid = pb.create_staff(
            first_name=cs["first_name"],
            second_name=cs["second_name"],
            dob=cs["dob"],
            nation_id=_opt_resolve("nation", cs.get("nation_id", cs.get("nation")), refs),
            club_id=_opt_resolve("club", cs.get("club_id", cs.get("club")), refs),
            role=cs.get("role", "manager"),
            ca=cs.get("ca", 130),
            pa=cs.get("pa", 150),
            wage=cs.get("wage"),
            join_date=cs.get("join_date"),
            contract_expiry=cs.get("contract_expiry"),
            attributes=cs.get("attributes"),
            db_id=cs.get("db_id"),
            uid=cs.get("uid"),
        )
        _register_ref(pb, cs.get("ref"), "person", db_id, uid)

    # 4b. Generic record creation for ANY of the 22 official tables (ADDR + typed fields)
    for cr in spec.get("create_records", []):
        if not isinstance(cr, dict) or not cr.get("table"):
            raise ValueError("create_records entry requires 'table'")
        tbl = cr["table"]
        dtty_cr = pb.resolve_table(tbl)
        resolved_fields = {}
        for code, val in (cr.get("fields") or {}).items():
            finfo = (fm27_db_catalog.get_field_info(code, dtty=dtty_cr)
                     if isinstance(code, str) and len(code) == 4 else None)
            is_ref_field = bool(finfo and str(finfo.get("type", "")).startswith("ref:"))
            if is_ref_field and isinstance(val, str) and val.startswith("$"):
                alias = val[1:].strip()
                if alias not in refs:
                    raise ValueError(
                        f"Unknown local $ref {val!r}; declare 'ref': {alias!r} on a create_* entry"
                    )
                val = refs[alias]["uid"]
            elif (is_ref_field and isinstance(val, dict)
                  and isinstance(val.get("value"), str) and val["value"].startswith("$")):
                alias = val["value"][1:].strip()
                if alias not in refs:
                    raise ValueError(
                        f"Unknown local $ref {val['value']!r}; declare 'ref': {alias!r} on a create_* entry"
                    )
                val = {**val, "value": refs[alias]["uid"]}
            resolved_fields[code] = val
        db_id, uid = pb.create_record(
            tbl, fields=resolved_fields, uid=cr.get("uid"), db_id=cr.get("db_id"),
            person_type=cr.get("person_type"),
        )
        _register_ref(pb, cr.get("ref"), str(tbl).strip().lower(), db_id, uid)

    # 5. High-level declarative player & club editors, plus raw edits / transfers / loans / lists
    for ep in spec.get("edit_players", []):
        c_hint = _opt_resolve("club", ep.get("player_club"), refs)
        if "uid" in ep:
            p_db_id, p_uid = ep.get("db_id"), ep["uid"]
        else:
            p_db_id, p_uid = _resolve_target_pair("player", ep.get("player", ep.get("person")), refs, club_uid=c_hint)
        club_arg = ...
        if "club_id" in ep or "club" in ep:
            raw_c = ep.get("club_id", ep.get("club"))
            club_arg = None if raw_c is None else _opt_resolve("club", raw_c, refs)
        sec_nats = [_opt_resolve("nation", sn, refs) for sn in (ep.get("second_nations") or []) if sn is not None]
        hg_clubs = [
            {"club_id": _opt_resolve("club", x.get("club_id", x.get("club")) if isinstance(x, dict) else x, refs),
             "type": x.get("type", 1) if isinstance(x, dict) else 1}
            for x in (ep.get("home_grown_clubs") or [])
        ]
        hg_nations = [
            {"nation_id": _opt_resolve("nation", x.get("nation_id", x.get("nation")) if isinstance(x, dict) else x, refs),
             "type": x.get("type", 1) if isinstance(x, dict) else 1}
            for x in (ep.get("home_grown_nations") or [])
        ]
        pb.edit_player(
            person_uid=p_uid,
            ca=ep.get("ca"), pa=ep.get("pa"),
            height=ep.get("height"), weight=ep.get("weight"), dob=ep.get("dob"),
            first_name=ep.get("first_name"), second_name=ep.get("second_name"),
            common_name=ep.get("common_name"), full_name=ep.get("full_name"), shirt_name=ep.get("shirt_name"),
            nation_id=_opt_resolve("nation", ep.get("nation_id", ep.get("nation")), refs),
            club_id=club_arg,
            wage=ep.get("wage"), join_date=ep.get("join_date"),
            contract_signed=ep.get("contract_signed"), contract_expiry=ep.get("contract_expiry"),
            contract_type=ep.get("contract_type"),
            squad_number=ep.get("squad_number"), preferred_squad_number=ep.get("preferred_squad_number"),
            squad_status=ep.get("squad_status"),
            left_foot=ep.get("left_foot"), right_foot=ep.get("right_foot"),
            positions=ep.get("positions"), attributes=ep.get("attributes"),
            traits=ep.get("traits"), remove_traits=ep.get("remove_traits"),
            second_nations=sec_nats or None,
            home_grown_clubs=hg_clubs or None, home_grown_nations=hg_nations or None,
            intl_apps=ep.get("intl_apps"), intl_goals=ep.get("intl_goals"),
            u21_apps=ep.get("u21_apps"), u21_goals=ep.get("u21_goals"),
            current_rep=ep.get("current_rep"), home_rep=ep.get("home_rep"), world_rep=ep.get("world_rep"),
            db_id=p_db_id,
        )
    for ec in spec.get("edit_clubs", []):
        if "uid" in ec:
            c_db_id, c_uid = ec.get("db_id"), ec["uid"]
        else:
            c_db_id, c_uid = _resolve_target_pair("club", ec.get("club_id", ec.get("club")), refs)
        comp_arg = ...
        if "comp_id" in ec or "comp" in ec or "division" in ec:
            raw_d = ec.get("comp_id", ec.get("comp", ec.get("division")))
            comp_arg = None if raw_d is None else _opt_resolve("comp", raw_d, refs)
        pb.edit_club(
            club_uid=c_uid,
            name=ec.get("name"), short_name=ec.get("short_name"),
            nation_id=_opt_resolve("nation", ec.get("nation_id", ec.get("nation")), refs),
            city_id=_opt_resolve("city", ec.get("city_id", ec.get("city")), refs),
            stadium_id=_opt_resolve("stadium", ec.get("stadium_id", ec.get("stadium")), refs),
            comp_id=comp_arg,
            reputation=ec.get("reputation"), balance=ec.get("balance"),
            transfer_budget=ec.get("transfer_budget"), wage_budget=ec.get("wage_budget"),
            color=ec.get("color"), facilities=ec.get("facilities"),
            db_id=c_db_id,
        )
    for es in spec.get("edit_staff", []):
        c_hint = _opt_resolve("club", es.get("staff_club", es.get("player_club")), refs)
        if "uid" in es:
            s_db_id, s_uid = es.get("db_id"), es["uid"]
        else:
            s_db_id, s_uid = _resolve_target_pair("staff", es.get("staff", es.get("person")), refs, club_uid=c_hint)
        club_arg = ...
        if "club_id" in es or "club" in es:
            raw_c = es.get("club_id", es.get("club"))
            club_arg = None if raw_c is None else _opt_resolve("club", raw_c, refs)
        pb.edit_staff(
            person_uid=s_uid,
            ca=es.get("ca"), pa=es.get("pa"), dob=es.get("dob"),
            nation_id=_opt_resolve("nation", es.get("nation_id", es.get("nation")), refs),
            club_id=club_arg, role=es.get("role"), wage=es.get("wage"),
            join_date=es.get("join_date"), contract_expiry=es.get("contract_expiry"),
            attributes=es.get("attributes"), db_id=s_db_id,
        )
    for est in spec.get("edit_stadiums", []):
        if "uid" in est:
            st_db_id, st_uid = est.get("db_id"), est["uid"]
        else:
            st_db_id, st_uid = _resolve_target_pair("stadium", est.get("stadium_id", est.get("stadium")), refs)
        pb.edit_stadium(
            stadium_uid=st_uid,
            name=est.get("name"),
            city_id=_opt_resolve("city", est.get("city_id", est.get("city")), refs),
            capacity=est.get("capacity"), seating=est.get("seating"), expansion=est.get("expansion"),
            db_id=st_db_id,
        )
    for ecp in spec.get("edit_comps", []):
        if "uid" in ecp:
            cp_db_id, cp_uid = ecp.get("db_id"), ecp["uid"]
        else:
            cp_db_id, cp_uid = _resolve_target_pair("comp", ecp.get("comp_id", ecp.get("comp")), refs)
        nat_arg = ...
        if "nation_id" in ecp or "nation" in ecp:
            raw_n = ecp.get("nation_id", ecp.get("nation"))
            nat_arg = None if raw_n is None else _opt_resolve("nation", raw_n, refs)
        pb.edit_comp(
            comp_uid=cp_uid,
            name=ecp.get("name"), short_name=ecp.get("short_name"),
            reputation=ecp.get("reputation"), nation_id=nat_arg, db_id=cp_db_id,
        )
    for ent in spec.get("edit_nations", []):
        if "uid" in ent:
            n_db_id, n_uid = ent.get("db_id"), ent["uid"]
        else:
            n_db_id, n_uid = _resolve_target_pair("nation", ent.get("nation_id", ent.get("nation")), refs)
        pb.edit_nation(
            nation_uid=n_uid,
            name=ent.get("name"), short_name=ent.get("short_name"),
            youth_rating=ent.get("youth_rating"), reputation=ent.get("reputation"),
            db_id=n_db_id,
        )
    for bq in spec.get("bulk_squad_edits", []):
        club_target = bq.get("club_id", bq.get("club"))
        club_uid = _opt_resolve("club", club_target, refs)
        sq = fm27_db_index.list_club_squad(
            club_uid,
            include_staff=bool(bq.get("include_staff", False)),
            limit=int(bq.get("limit", 200)),
        )
        excl = set(int(u) for u in (bq.get("exclude_uids") or []))
        min_ca = bq.get("min_ca")
        max_ca = bq.get("max_ca")
        min_pa = bq.get("min_pa")
        max_pa = bq.get("max_pa")
        min_by = bq.get("min_birth_year")
        max_by = bq.get("max_birth_year")
        ca_delta = bq.get("ca_delta")
        pa_min = bq.get("pa_min")
        pa_set = bq.get("pa")
        hg_clubs = [
            {"club_id": _opt_resolve("club", x.get("club_id", x.get("club")) if isinstance(x, dict) else x, refs),
             "type": x.get("type", 1) if isinstance(x, dict) else 1}
            for x in (bq.get("home_grown_clubs") or [])
        ]
        hg_nations = [
            {"nation_id": _opt_resolve("nation", x.get("nation_id", x.get("nation")) if isinstance(x, dict) else x, refs),
             "type": x.get("type", 1) if isinstance(x, dict) else 1}
            for x in (bq.get("home_grown_nations") or [])
        ]
        for m in sq["members"]:
            uid = m["uid"]
            if uid in excl:
                continue
            if min_ca is not None and m["ca"] < min_ca:
                continue
            if max_ca is not None and m["ca"] > max_ca:
                continue
            if min_pa is not None and m["pa"] < min_pa:
                continue
            if max_pa is not None and m["pa"] > max_pa:
                continue
            if min_by is not None and (not m["birth_year"] or m["birth_year"] < min_by):
                continue
            if max_by is not None and (not m["birth_year"] or m["birth_year"] > max_by):
                continue
            new_ca = None
            new_pa = pa_set
            if ca_delta is not None and m["ca"] > 0:
                new_ca = max(1, min(200, m["ca"] + int(ca_delta)))
            if pa_min is not None:
                cur_pa = new_pa if (isinstance(new_pa, int) and new_pa > 0) else m["pa"]
                if cur_pa <= 0 or cur_pa < int(pa_min):
                    new_pa = max(1, min(200, int(pa_min)))
            # Guard: never emit CA > fixed PA
            eff_pa = new_pa if new_pa is not None else m["pa"]
            if new_ca is not None and isinstance(eff_pa, int) and eff_pa > 0 and new_ca > eff_pa:
                new_pa = new_ca
            pb.edit_player(
                person_uid=uid,
                ca=new_ca,
                pa=new_pa,
                wage=bq.get("wage"),
                contract_expiry=bq.get("contract_expiry"),
                contract_type=bq.get("contract_type"),
                attributes=bq.get("attributes"),
                traits=bq.get("traits"),
                remove_traits=bq.get("remove_traits"),
                home_grown_clubs=hg_clubs or None,
                home_grown_nations=hg_nations or None,
            )
    for ed in spec.get("edits", []):
        table = ed.get("table", "Person")
        uid = ed.get("uid")
        db_id = ed.get("db_id")
        if uid is None:
            for k, kind in [
                ("player", "player"), ("person", "person"), ("staff", "staff"),
                ("club", "club"), ("nation", "nation"), ("comp", "comp"),
                ("city", "city"), ("stadium", "stadium"), ("award", "award"),
                ("continent", "continent"), ("injury", "injury"), ("media_source", "media_source"),
                ("language", "language"), ("national_team", "national_team"), ("derby", "derby"),
                ("region", "region"), ("stage_name", "stage_name"), ("team", "team"),
                ("weather", "weather"), ("description", "description"), ("currency", "currency"),
                ("local_region", "local_region"), ("agreement", "agreement"),
            ]:
                if k in ed:
                    c_hint = _opt_resolve("club", ed.get("player_club"), refs) if k in ("player", "person", "staff") else None
                    if kind in ("player", "person", "staff", "club", "nation", "comp", "city", "stadium", "award") or (isinstance(ed[k], str) and ed[k].startswith("$")):
                        ref_db_id, uid = _resolve_target_pair(kind, ed[k], refs, club_uid=c_hint)
                    else:
                        ref_db_id, uid = None, int(ed[k])
                    if db_id is None and ref_db_id is not None:
                        db_id = ref_db_id
                    if "table" not in ed:
                        if k == "nation" and ed.get("field") in fm27_db_catalog.NATIONAL_TEAM_FIELDS:
                            table = "National Team"
                        else:
                            table = {
                                "player": "Person", "person": "Person", "staff": "Person",
                                "club": "Club", "nation": "Nation", "comp": "Competition",
                                "city": "City", "stadium": "Stadium", "award": "Award",
                                "continent": "Continent", "injury": "Injury", "media_source": "Media Source",
                                "language": "Language", "national_team": "National Team", "derby": "Derby",
                                "region": "Region", "stage_name": "Stage Name", "team": "Team",
                                "weather": "Weather", "description": "Description", "currency": "Currency",
                                "local_region": "Local Region", "agreement": "Agreement",
                            }[k]
                    break
        if uid is None:
            raise ValueError(f"Edit entry missing 'uid' or entity name: {ed!r}")
        raw_val = ed.get("value")
        if isinstance(raw_val, str) and raw_val.startswith("$"):
            alias = raw_val[1:].strip()
            raw_val = refs[alias]["uid"] if alias in refs else _opt_resolve("club", raw_val, refs)
        pb.edit_field(
            table=table,
            uid=uid,
            field_code=ed["field"],
            value=raw_val,
            db_id=db_id,
            value_type=ed.get("value_type", ed.get("type")),
            club_id=_opt_resolve("club", ed.get("club_id", ed.get("club_name")), refs),
            nation_id=_opt_resolve("nation", ed.get("nation_id", ed.get("nation_name")), refs),
            comp_id=_opt_resolve("comp", ed.get("comp_id", ed.get("comp_name")), refs),
            cont_id=ed.get("cont_id"),
            city_id=_opt_resolve("city", ed.get("city_id", ed.get("city_name")), refs),
            stadium_id=_opt_resolve("stadium", ed.get("stadium_id", ed.get("stadium_name")), refs),
            award_id=_opt_resolve("award", ed.get("award_id", ed.get("award_name")), refs),
            person_id=_opt_resolve("person", ed.get("person_id", ed.get("person_name")), refs),
            date=ed.get("date"),
            color=ed.get("color"),
        )
    for tr in spec.get("transfers", []):
        c_hint = _opt_resolve("club", tr.get("from_club"), refs)
        if "uid" in tr:
            p_db_id, p_uid = tr.get("db_id"), tr["uid"]
        else:
            p_db_id, p_uid = _resolve_target_pair("player", tr["player"], refs, club_uid=c_hint)
        c_raw = tr.get("club_id", tr.get("club"))
        c_uid = _opt_resolve("club", c_raw, refs)
        pb.transfer_player(
            person_uid=p_uid,
            club_id=c_uid,
            contract_expiry=tr.get("contract_expiry"),
            join_date=tr.get("join_date"),
            club_job=tr.get("club_job"),
            wage=tr.get("wage"),
            contract_type=tr.get("contract_type"),
            squad_number=tr.get("squad_number"),
            contract_signed=tr.get("contract_signed"),
            cancel_loan=tr.get("cancel_loan", False),
            db_id=p_db_id,
        )
    for ln in spec.get("loans", []):
        c_hint = _opt_resolve("club", ln.get("from_club"), refs)
        if "uid" in ln:
            p_db_id, p_uid = ln.get("db_id"), ln["uid"]
        else:
            p_db_id, p_uid = _resolve_target_pair("player", ln["player"], refs, club_uid=c_hint)
        pb.loan_player(
            person_uid=p_uid,
            loaning_club_id=_opt_resolve("club", ln.get("club_id", ln.get("club")), refs),
            start_date=ln.get("start_date"),
            end_date=ln.get("end_date"),
            fee_to_buy=ln.get("fee_to_buy"),
            monthly_fee=ln.get("monthly_fee"),
            wage_pct=ln.get("wage_pct"),
            wage_paid=ln.get("wage_paid"),
            can_recall=ln.get("can_recall"),
            can_play_cup=ln.get("can_play_cup"),
            can_play_against_parent=ln.get("can_play_against_parent"),
            squad_number=ln.get("squad_number"),
            db_id=p_db_id,
        )
    for ft in spec.get("future_transfers", []):
        c_hint = _opt_resolve("club", ft.get("from_club"), refs)
        if "uid" in ft:
            p_db_id, p_uid = ft.get("db_id"), ft["uid"]
        else:
            p_db_id, p_uid = _resolve_target_pair("player", ft["player"], refs, club_uid=c_hint)
        pb.add_future_transfer(
            person_uid=p_uid,
            dest_club_id=_opt_resolve("club", ft.get("club_id", ft.get("club")), refs),
            transfer_date=ft["transfer_date"],
            fee=ft.get("fee"),
            wage=ft.get("wage"),
            contract_expiry=ft.get("contract_expiry"),
            contract_type=ft.get("contract_type"),
            next_sale_pct=ft.get("next_sale_pct"),
            release_clause=ft.get("release_clause"),
            db_id=p_db_id,
        )
    for kt in spec.get("club_kits", []):
        c_db_id, c_uid = _resolve_target_pair("club", kt.get("club_id", kt.get("club")), refs)
        pb.add_club_kit(
            club_uid=c_uid,
            kit_slot=kt.get("kit_slot", "home"),
            part=kt.get("part", "shirt"),
            fg_color=kt.get("fg_color", "ffffffff"),
            bg_color=kt.get("bg_color", "ff0000ff"),
            outline_color=kt.get("outline_color"),
            number_color=kt.get("number_color"),
            kit_style=kt.get("kit_style", 0),
            back_style=kt.get("back_style", 0),
            alt_number=kt.get("alt_number", 1),
            db_id=c_db_id,
        )
    for af in spec.get("club_affiliations", []):
        c_db_id, c_uid = _resolve_target_pair("club", af.get("club_id", af.get("club")), refs)
        pb.add_club_affiliation(
            club_uid=c_uid,
            affiliated_club_id=_opt_resolve("club", af.get("affiliated_club_id", af.get("affiliated_club")), refs),
            aff_type=af.get("type", 1),
            is_main_club=af.get("is_main_club", True),
            yearly_fee=af.get("yearly_fee", 0),
            players_on_loan=af.get("players_on_loan", True),
            first_option=af.get("first_option", False),
            play_friendlies=af.get("play_friendlies", True),
            financial_help=af.get("financial_help", False),
            shared_scouting=af.get("shared_scouting", False),
            cannot_same_div=af.get("cannot_same_div", False),
            start_date=af.get("start_date"),
            db_id=c_db_id,
        )
    for rv in spec.get("club_rivals", []):
        c_db_id, c_uid = _resolve_target_pair("club", rv.get("club_id", rv.get("club")), refs)
        pb.add_club_rival(
            club_uid=c_uid,
            rival_club_id=_opt_resolve("club", rv.get("rival_club_id", rv.get("rival_club")), refs),
            level=rv.get("level", 80),
            no_transfers=rv.get("no_transfers", False),
            db_id=c_db_id,
        )
    for pr in spec.get("person_relations", []):
        if "uid" in pr:
            p_db_id, p_uid = pr.get("db_id"), pr["uid"]
        else:
            p_db_id, p_uid = _resolve_target_pair("person", pr["person"], refs)
        kind = pr["kind"]
        tgt_kind = "club" if "club" in kind else "person"
        t_uid = _opt_resolve(tgt_kind, pr.get("target_id", pr.get("target")), refs)
        pb.add_person_relation(p_uid, kind, t_uid, level=pr.get("level", 80),
                               permanent=pr.get("permanent", False), db_id=p_db_id)
    for ph in spec.get("playing_history", []):
        if "uid" in ph:
            p_db_id, p_uid = ph.get("db_id"), ph["uid"]
        else:
            p_db_id, p_uid = _resolve_target_pair("player", ph["player"], refs)
        pb.add_playing_history(
            p_uid, year=ph["year"],
            club_id=_opt_resolve("club", ph.get("club_id", ph.get("club")), refs),
            comp_id=_opt_resolve("comp", ph.get("comp_id", ph.get("comp")), refs),
            apps=ph.get("apps", 0), goals=ph.get("goals", 0),
            on_loan=ph.get("on_loan", False), transfer_fee=ph.get("transfer_fee"),
            db_id=p_db_id,
        )
    for lg in spec.get("person_languages", []):
        if "uid" in lg:
            p_db_id, p_uid = lg.get("db_id"), lg["uid"]
        else:
            p_db_id, p_uid = _resolve_target_pair("person", lg["person"], refs)
        pb.add_person_language(p_uid, lang_id=int(lg["lang_id"]), proficiency=lg.get("proficiency", 10), db_id=p_db_id)

    # 5c. Generic raw TLV changes (any table / field / TLV type, full escape hatch)
    for i, rc in enumerate(spec.get("raw_changes") or []):
        if not isinstance(rc, dict):
            raise ValueError(f"raw_changes[{i}] must be an object")
        table = rc.get("table", rc.get("dtty"))
        field = rc.get("field", rc.get("prty"))
        if table is None:
            raise ValueError(f"raw_changes[{i}] requires 'table' or 'dtty'")
        if not isinstance(field, str) or len(field) != 4:
            raise ValueError(f"raw_changes[{i}].field must be a 4-char FourCC, got {field!r}")
        dtty = pb.resolve_table(table)
        uid = rc.get("uid")
        db_id = rc.get("db_id")
        if isinstance(uid, str) and uid.startswith("$") and refs:
            alias = uid[1:].strip()
            if alias not in refs:
                raise ValueError(f"raw_changes[{i}]: unknown local $ref {uid!r}")
            if db_id is None:
                db_id = refs[alias]["db_id"]
            uid = refs[alias]["uid"]
        if isinstance(db_id, str) and db_id.startswith("$") and refs:
            alias = db_id[1:].strip()
            if alias not in refs:
                raise ValueError(f"raw_changes[{i}]: unknown local $ref {db_id!r}")
            db_id = refs[alias]["db_id"]
        if uid is None:
            raise ValueError(f"raw_changes[{i}] requires 'uid'")
        uid = int(uid)
        db_id = uid if db_id is None else int(db_id)
        if "nwvl" in rc and isinstance(rc["nwvl"], dict):
            nw_type = _raw_tlv_type_code(rc["nwvl"].get("type"))
            nw_val = _normalize_tlv_raw_value(nw_type, rc["nwvl"].get("value"))
        elif "value_type" in rc or "type" in rc:
            nw_type = _raw_tlv_type_code(rc.get("value_type", rc.get("type")))
            nw_val = _normalize_tlv_raw_value(nw_type, rc.get("value"))
        else:
            # No explicit TLV type: delegate to catalog-aware edit_field.
            pb.edit_field(table, uid, field, value=rc.get("value"), db_id=db_id,
                          old_value=rc.get("old_value"))
            continue
        if isinstance(rc.get("odvl"), dict):
            od_type = _raw_tlv_type_code(rc["odvl"].get("type"))
            od_val = _normalize_tlv_raw_value(od_type, rc["odvl"].get("value"))
        elif "old_value_type" in rc or "old_value" in rc:
            od_type = _raw_tlv_type_code(rc.get("old_value_type", "null"))
            od_val = _normalize_tlv_raw_value(od_type, rc.get("old_value"))
        else:
            od_type, od_val = _default_old_value_for_type(nw_type, nw_val)
        extras = [_normalize_tlv_field_dict(x) for x in (rc.get("extra_fields") or [])]
        pb.add_raw_change(
            dtty, db_id, uid, field, nw_type, nw_val,
            odvl_type=od_type, odvl_val=od_val, extra_fields=extras or None,
        )

    # 6. Remove Records
    for rm in spec.get("remove_records", []):
        table = rm.get("table", "Person")
        uid = rm.get("uid")
        db_id = rm.get("db_id")
        if uid is None:
            for k, kind in [("player", "player"), ("person", "person"), ("staff", "staff"),
                            ("club", "club"), ("comp", "comp"), ("stadium", "stadium"),
                            ("city", "city"), ("award", "award"), ("nation", "nation")]:
                if k in rm:
                    ref_db_id, uid = _resolve_target_pair(kind, rm[k], refs)
                    if db_id is None and ref_db_id is not None:
                        db_id = ref_db_id
                    table = {"player": "Person", "person": "Person", "staff": "Person",
                             "club": "Club", "comp": "Competition", "stadium": "Stadium",
                             "city": "City", "award": "Award", "nation": "Nation"}[k]
                    break
        pb.remove_record(table, uid, db_id=db_id)


def _is_list_or_meta_change(ch: list) -> bool:
    d = {f["tag"]: f for f in ch}
    if d.get("dtty", {}).get("value") == 55:
        return True
    nw = d.get("nwvl")
    if nw and nw.get("type") == TYPE_RECORD and isinstance(nw.get("value"), list):
        if any(isinstance(sf, dict) and sf.get("tag") == "lsop" for sf in nw["value"]):
            return True
    return False


def _dedupe_scalar_changes(changes: list) -> tuple:
    """Keep the last write for duplicate scalar `(dtty, duni, prty)` changes while preserving ADDR/REMR/list ops."""
    last_idx = {}
    for i, ch in enumerate(changes):
        if _is_list_or_meta_change(ch):
            continue
        d = {f["tag"]: f for f in ch}
        dtty = d.get("dtty", {}).get("value")
        duni = d.get("duni", {}).get("value")
        prty = d.get("prty", {}).get("value")
        if isinstance(dtty, int) and isinstance(duni, list) and len(duni) == 2 and isinstance(prty, int):
            last_idx[(dtty, duni[0], duni[1], prty)] = i

    out = []
    removed = 0
    for i, ch in enumerate(changes):
        if _is_list_or_meta_change(ch):
            out.append(ch)
            continue
        d = {f["tag"]: f for f in ch}
        dtty = d.get("dtty", {}).get("value")
        duni = d.get("duni", {}).get("value")
        prty = d.get("prty", {}).get("value")
        key = (dtty, duni[0], duni[1], prty) if (isinstance(dtty, int) and isinstance(duni, list) and len(duni) == 2 and isinstance(prty, int)) else None
        if key is not None and last_idx.get(key) != i:
            removed += 1
            continue
        out.append(ch)
    return out, removed


def merge_db_fmf(fmf_paths: list, out_path: str, title: str,
                 author: str = "FM27AI", description: str = "",
                 mode: str = "afe0", dedupe: bool = False) -> dict:
    """Losslessly merge multiple DB-only .fmf patches into a single .fmf archive.

    When `dedupe=True`, conflicting duplicate scalar `(dtty, duni, prty)` edits are resolved
    using last-file-wins while preserving ADDR, REMR, and list (`lsop`) operations intact.
    """
    if not fmf_paths:
        raise ValueError("Provide at least one .fmf path to merge")
    out_abs = os.path.abspath(out_path)
    if any(os.path.abspath(p) == out_abs for p in fmf_paths):
        raise ValueError(f"Merge output must not be one of the input patches: {out_abs}")
    merged_changes = []
    per_file = []
    for p in fmf_paths:
        bundle = extract_fmf_docs(p)
        dbc = bundle.get("dbc")
        if not dbc:
            raise ValueError(f"No .dbc entry found in {p}")
        meta = {f["tag"]: f for f in dbc.get("meta", [])}
        if meta.get("fles", {}).get("value") or any(k in meta for k in ("rlgr", "ctrl", "inrl")):
            raise ValueError(f"Cannot DB-merge league-rules archive {p}; merge supports DB-only .fmf patches")
        chs = dbc.get("changes", [])
        merged_changes.extend(chs)
        per_file.append({"path": p, "title": bundle.get("title", ""), "changes": len(chs)})

    deduped_count = 0
    if dedupe:
        merged_changes, deduped_count = _dedupe_scalar_changes(merged_changes)

    pb = PatchBuilder(title=title, author=author, description=description or title)
    pb.changes = merged_changes
    magic, comp_mode = fmf_pack._parse_mode(mode)
    res = pb.write_fmf(out_path, magic=magic, comp_mode=comp_mode)
    res["sources"] = per_file
    res["deduped_count"] = deduped_count
    return res


def _lookup_display_label(dtty: int, uid: int, cache: dict) -> str:
    kind = {0: "award", 1: "person", 2: "city", 3: "club", 9: "nation", 10: "nation", 21: "stadium", 25: "comp"}.get(dtty)
    if not kind or not os.path.isfile(fm27_db_index.DEFAULT_SQLITE_PATH):
        return ""
    key = (kind, uid)
    if key in cache:
        return cache[key]
    try:
        det = fm27_db_index.get_entity_detail(kind, uid)
    except Exception:
        det = None
    if not det:
        lbl = ""
    elif kind == "person":
        lbl = det.get("name") or det.get("full_name") or ""
    else:
        en = det.get("short_en") or det.get("name_en") or ""
        zh = det.get("short_zh") or det.get("name_zh") or ""
        lbl = f"{en} / {zh}" if (en and zh and en != zh) else (zh or en)
    cache[key] = lbl
    return lbl


def diff_db_fmf(path_a: str, path_b: str, resolve_names: bool = True) -> dict:
    """Compare two DB `.fmf` patches at the semantic field/change level."""
    ba = extract_fmf_docs(path_a)
    bb = extract_fmf_docs(path_b)
    sc = fm27_schema.load_schema()
    name_cache = {}

    def _entry_summary(ch: list) -> dict:
        d = {f["tag"]: f for f in ch}
        dtty = d.get("dtty", {}).get("value")
        duni = d.get("duni", {}).get("value")
        uid = duni[1] if isinstance(duni, list) and len(duni) == 2 else duni
        pr_raw = d.get("prty", {}).get("value")
        prty = u32_to_fourcc(pr_raw) if isinstance(pr_raw, int) else str(pr_raw)
        nw = d.get("nwvl")
        nw_fmt = _fmt_val(nw["type"], nw["value"], "nwvl") if nw else "null"
        tname = sc["tables"].get(str(dtty), f"table#{dtty}")
        fname = sc["fields"].get(prty, {}).get("name", "")
        entity_name = _lookup_display_label(dtty, uid, name_cache) if (resolve_names and isinstance(uid, int)) else ""
        return {
            "dtty": dtty,
            "table": tname,
            "uid": uid,
            "entity_name": entity_name,
            "prty": prty,
            "field_name": fname,
            "value": nw_fmt,
            "raw_nwvl": nw,
        }

    def _index_changes(changes: list):
        scalars = {}
        others = []
        for ch in changes:
            s = _entry_summary(ch)
            if _is_list_or_meta_change(ch):
                others.append(s)
            else:
                scalars[(s["dtty"], s["uid"], s["prty"])] = s
        return scalars, others

    sa, oa = _index_changes(ba["dbc"]["changes"])
    sb, ob = _index_changes(bb["dbc"]["changes"])

    added, removed, modified = [], [], []
    unchanged = 0
    for k in sorted(set(sa.keys()) | set(sb.keys()), key=lambda x: (x[0] or 0, x[1] or 0, x[2] or "")):
        if k not in sa:
            item = dict(sb[k]); item.pop("raw_nwvl", None)
            added.append(item)
        elif k not in sb:
            item = dict(sa[k]); item.pop("raw_nwvl", None)
            removed.append(item)
        elif sa[k]["raw_nwvl"] != sb[k]["raw_nwvl"]:
            item = dict(sb[k]); item.pop("raw_nwvl", None)
            item["old_value"] = sa[k]["value"]
            item["new_value"] = sb[k]["value"]
            item.pop("value", None)
            modified.append(item)
        else:
            unchanged += 1

    # Compare non-scalar (ADDR/REMR/list) changes by normalized signature
    def _sig(s: dict) -> str:
        return json.dumps([s["dtty"], s["uid"], s["prty"], s["raw_nwvl"]], sort_keys=True, ensure_ascii=False)

    sig_a = [_sig(x) for x in oa]
    sig_b = [_sig(x) for x in ob]
    rem_b = list(sig_b)
    for x, sg in zip(oa, sig_a):
        if sg in rem_b:
            rem_b.remove(sg)
            unchanged += 1
        else:
            item = dict(x); item.pop("raw_nwvl", None)
            removed.append(item)
    rem_a = list(sig_a)
    for x, sg in zip(ob, sig_b):
        if sg in rem_a:
            rem_a.remove(sg)
        else:
            item = dict(x); item.pop("raw_nwvl", None)
            added.append(item)

    return {
        "ok": True,
        "a": {"path": path_a, "title": ba["title"], "changes": len(ba["dbc"]["changes"])},
        "b": {"path": path_b, "title": bb["title"], "changes": len(bb["dbc"]["changes"])},
        "added": added,
        "removed": removed,
        "modified": modified,
        "unchanged_count": unchanged,
    }


def build_from_spec(spec: dict, out_path: str, mode: str = "afe0") -> dict:
    pb = PatchBuilder(
        title=spec["title"],
        author=spec.get("author", "FM27AI"),
        description=spec.get("description", spec["title"]),
        edit_date=spec.get("edit_date"),
    )
    apply_spec_to_builder(pb, spec)
    magic, comp_mode = fmf_pack._parse_mode(mode)
    res = pb.write_fmf(out_path, magic=magic, comp_mode=comp_mode)
    if pb.refs:
        res["refs"] = dict(pb.refs)
    manifest_path = out_path + ".values.json"
    try:
        with open(manifest_path, "w", encoding="utf-8") as f:
            json.dump(
                {"title": spec.get("title", ""), "values": pb.value_manifest},
                f, ensure_ascii=False, indent=2,
            )
        res["values_manifest"] = manifest_path
        res["value_count"] = len(pb.value_manifest)
    except OSError:
        pass
    return res


def pack_from_lossless_json(bundle: dict, out_path: str, mode: str = "afe0") -> dict:
    """Repack a lossless JSON document produced by `export-json` back into a valid .fmf."""
    dbc_bytes = encode_dbc(bundle["dbc"])
    aom_bytes = encode_aom(bundle["aom"])
    title_b = bundle.get("title", bundle["aom"].get("title", "FM27 Patch")).encode("utf-8")
    now_ts = int(datetime.datetime.now().timestamp())
    magic, comp_mode = fmf_pack._parse_mode(mode)
    fmf_bytes = fmf_pack.build_fmf(
        title=title_b,
        top_entries=[(title_b, b".dbc", dbc_bytes, now_ts, now_ts)],
        folder_entries=[(b"_data", [(b"details", b".aom", aom_bytes, now_ts, now_ts)])],
        magic=magic,
        comp_mode=comp_mode,
    )
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "wb") as f:
        f.write(fmf_bytes)
    return {"out_path": out_path, "fmf_size": len(fmf_bytes), "dbc_size": len(dbc_bytes), "aom_size": len(aom_bytes)}


def extract_fmf_docs(fmf_path: str) -> dict:
    """Read an .fmf file and decode its .dbc and details.aom entries."""
    info = fmf_decrypt.parse_archive(fmf_path)
    pl = info["data"][26:info["toff"]]
    enc = info["magic"] == b"afe."
    cm = info["comp_mode"]
    dbc_doc = None
    aom_doc = None
    dbc_name = None
    for name, ext, rel, span, raw, _t1, _t2 in info["top_entries"]:
        if ext == b".dbc":
            pt = fmf_decrypt.decrypt_entry(pl[rel:rel + span], raw, encrypted=enc, comp_mode=cm)
            dbc_doc = parse_dbc(pt)
            dbc_name = (name + ext).decode("utf-8", "replace")
    for fname, items in info["folder_entries"]:
        for name, ext, rel, span, raw, _t1, _t2 in items:
            if ext == b".aom":
                pt = fmf_decrypt.decrypt_entry(pl[rel:rel + span], raw, encrypted=enc, comp_mode=cm)
                aom_doc = parse_aom(pt)
    return {
        "title": info["title"].decode("utf-8", "replace"),
        "magic": info["magic"].decode(),
        "comp_mode": cm,
        "dbc_name": dbc_name,
        "dbc": dbc_doc,
        "aom": aom_doc,
    }


def _fmt_val(t: int, v, tag: str = ""):
    if t == TYPE_NULL:
        return "null"
    if t == TYPE_U32 and tag in ("prty", "id  "):
        return f"{u32_to_fourcc(v)!r}"
    if t == TYPE_DATE and isinstance(v, dict):
        return v.get("iso") or v.get("hex")
    if t == TYPE_RECORD:
        parts = [f"{x['tag']}={_fmt_val(x['type'], x['value'], x['tag'])}" for x in v]
        return "{" + ", ".join(parts) + "}"
    if t == TYPE_LIST:
        return f"list[{len(v)}]"
    return repr(v)


def cmd_inspect(fmf_path: str, limit: int = 30):
    sc = fm27_schema.load_schema()
    bundle = extract_fmf_docs(fmf_path)
    print(f"Archive: {bundle['title']} (magic={bundle['magic']}, comp_mode={bundle['comp_mode']})")
    if bundle["aom"]:
        a = bundle["aom"]
        print(f"AOM: title={a['title']!r} author={a['author']!r} handler={a['handler']!r}")
    dbc = bundle["dbc"]
    if not dbc:
        print("No .dbc entry found.")
        return
    print("Summary:", ", ".join(f"{x['tag']}={_fmt_val(x['type'], x['value'], x['tag'])}" for x in dbc["summary"]))
    print(f"Changes: {len(dbc['changes'])} (showing up to {limit})")
    name_cache = {}
    for i, ch in enumerate(dbc["changes"][:limit]):
        d = {x["tag"]: x for x in ch}
        dt = d.get("dtty", {}).get("value")
        tname = sc["tables"].get(str(dt), f"table#{dt}")
        duni = d.get("duni", {}).get("value")
        uid_val = duni[1] if isinstance(duni, list) and len(duni) == 2 else None
        ent_lbl = _lookup_display_label(dt, uid_val, name_cache) if isinstance(uid_val, int) else ""
        ent_note = f" ({ent_lbl})" if ent_lbl else ""
        pr_raw = d.get("prty", {}).get("value")
        pr_code = u32_to_fourcc(pr_raw) if isinstance(pr_raw, int) else str(pr_raw)
        pr_name = sc["fields"].get(pr_code, {}).get("name", "")
        nw = d.get("nwvl")
        nw_s = _fmt_val(nw["type"], nw["value"], "nwvl") if nw else ""
        od = d.get("odvl")
        od_s = f" (old={_fmt_val(od['type'], od['value'], 'odvl')})" if od else ""
        lbl = f"{pr_code}({pr_name})" if pr_name else pr_code
        print(f"  [{i:4d}] {tname} uid={duni}{ent_note} | {lbl} = {nw_s}{od_s}")


def main():
    ap = argparse.ArgumentParser(description="FM27 .dbc & details.aom codec and patch builder")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_ins = sub.add_parser("inspect", help="Human-readable inspection of an .fmf patch")
    p_ins.add_argument("fmf")
    p_ins.add_argument("--limit", type=int, default=30)

    p_exp = sub.add_parser("export-json", help="Losslessly export .dbc + details.aom to JSON")
    p_exp.add_argument("fmf")
    p_exp.add_argument("out_json")

    p_imp = sub.add_parser("import-json", help="Pack a lossless JSON (from export-json) back into .fmf")
    p_imp.add_argument("in_json")
    p_imp.add_argument("out_fmf")
    p_imp.add_argument("--mode", default="afe0", choices=["afe0", "afe3", "afe4", "fmf0", "fmf3", "fmf4"])

    p_bld = sub.add_parser("build", help="Build a brand-new .fmf patch from a high-level JSON spec")
    p_bld.add_argument("spec_json")
    p_bld.add_argument("out_fmf")
    p_bld.add_argument("--mode", default="afe0", choices=["afe0", "afe3", "afe4", "fmf0", "fmf3", "fmf4"])
    p_bld.add_argument("--verify", action="store_true", help="Verify with FM27Simulator.exe")

    args = ap.parse_args()
    if args.cmd == "inspect":
        cmd_inspect(args.fmf, limit=args.limit)
    elif args.cmd == "export-json":
        bundle = extract_fmf_docs(args.fmf)
        with open(args.out_json, "w", encoding="utf-8") as f:
            json.dump(bundle, f, ensure_ascii=False, indent=2)
        print(f"Exported {args.fmf} -> {args.out_json}")
    elif args.cmd == "import-json":
        with open(args.in_json, encoding="utf-8") as f:
            bundle = json.load(f)
        res = pack_from_lossless_json(bundle, args.out_fmf, mode=args.mode)
        print(f"Packed {res['out_path']} ({res['fmf_size']}B, dbc={res['dbc_size']}B, aom={res['aom_size']}B)")
    elif args.cmd == "build":
        with open(args.spec_json, encoding="utf-8") as f:
            spec = json.load(f)
        res = build_from_spec(spec, args.out_fmf, mode=args.mode)
        print(
            f"Built {res['out_path']} ({res['fmf_size']}B, dbc={res['dbc_size']}B, "
            f"aom={res['aom_size']}B, changes={res['changes']})"
        )
        if args.verify:
            vres = fmf_pack.verify_with_simulator(
                args.out_fmf,
                expected_raw=res["dbc_bytes"],
                expected_details=res["aom_bytes"],
            )
            print(json.dumps(vres, indent=2))
            sys.exit(0 if vres["ok"] else 1)


if __name__ == "__main__":
    main()
