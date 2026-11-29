"""Lossless FM27 .dbc & details.aom codec, inspector, and high-level AI patch builder.

Binary .dbc format (verified 100% lossless across all 6 real FM27 editor data files):
    9-byte header: 03 01 "cbd." + u16 schema (0x0006) + 00
    followed by a standard zstd frame containing:
        rec1:        Record (summary metadata: dchc, desc, auth, vers, beta, ...)
        rec2:        Record (editor metadata & optional rule_group: EdBr, EdDt, svvs, ...)
        u32 count:   number of db_changes records
        changes:     `count` Records (each with dtty, duni, prty, nwvl, vers, [rdui], [odvl], ...)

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
    0x11: u8 (1B)
    0x12: u16 (2B LE)
    0x13: i16 (2B LE)
    0x14: i64 (8B LE)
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
import zstandard as z

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fmf_decrypt
import fmf_pack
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
TYPE_I16 = 0x13
TYPE_I64 = 0x14
TYPE_ID32 = 0x15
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
    if t == TYPE_I16:
        return r.i16()
    if t == TYPE_I64:
        return r.i64()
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
    elif t == TYPE_I16:
        out += struct.pack("<h", val)
    elif t == TYPE_I64:
        out += struct.pack("<q", val)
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


def parse_dbc_raw(raw_bytes: bytes) -> dict:
    """Parse uncompressed .dbc TLV payload into a lossless JSON-serializable dict."""
    r = _Reader(raw_bytes)
    summary = _read_record(r)
    header_meta = _read_record(r)
    count = r.u32()
    changes = [_read_record(r) for _ in range(count)]
    if r.rem() != 0:
        raise ValueError(f"Unconsumed {r.rem()} bytes at end of .dbc")
    return {
        "summary": summary,
        "meta": header_meta,
        "changes": changes,
    }


def encode_dbc_raw(doc: dict) -> bytes:
    """Encode lossless .dbc dict back into exact uncompressed TLV bytes."""
    out = bytearray()
    _write_record(out, doc["summary"])
    _write_record(out, doc["meta"])
    changes = doc["changes"]
    out += struct.pack("<I", len(changes))
    for ch in changes:
        _write_record(out, ch)
    return bytes(out)


def parse_dbc(dbc_bytes: bytes) -> dict:
    """Parse full .dbc file (9-byte header + zstd frame)."""
    if len(dbc_bytes) < 13 or dbc_bytes[:6] != b"\x03\x01cbd.":
        raise ValueError("Invalid .dbc magic header")
    hdr9 = dbc_bytes[:9]
    raw = z.ZstdDecompressor().decompressobj().decompress(dbc_bytes[9:])
    doc = parse_dbc_raw(raw)
    doc["header_hex"] = hdr9.hex()
    return doc


def encode_dbc(doc: dict, zstd_level: int = 3) -> bytes:
    """Encode .dbc dict into 9-byte header + zstd-compressed bytes."""
    hdr9 = bytes.fromhex(doc["header_hex"]) if "header_hex" in doc else DBC_MAGIC
    if len(hdr9) != 9:
        raise ValueError(f".dbc header must be 9 bytes, got {len(hdr9)}")
    raw = encode_dbc_raw(doc)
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


def _ref_record(ref_tag: str, target_id: int) -> dict:
    db_t, db_v = compact_int_typed(target_id)
    return _fld("nwvl", TYPE_RECORD, [
        _fld(ref_tag, TYPE_UID_PAIR, [target_id, target_id]),
        _fld("DBID", db_t, db_v),
    ])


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
            v.lower(): int(k) for k, v in self.schema["tables"].items()
            if k.lstrip("-").isdigit()
        }
        self._next_new_db_id = 2002200001

    def resolve_table(self, table) -> int:
        if isinstance(table, int):
            return table
        key = str(table).strip().lower()
        if key.isdigit():
            return int(key)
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

    def _lookup_old_person(self, uid: int):
        try:
            import sqlite3
            if not os.path.exists(fm27_db_index.DEFAULT_SQLITE_PATH):
                return None
            conn = sqlite3.connect(fm27_db_index.DEFAULT_SQLITE_PATH)
            row = conn.execute(
                "SELECT ca, pa, club_uid, nation_uid FROM people WHERE uid = ?", (uid,)
            ).fetchone()
            conn.close()
            return row
        except Exception:
            return None

    def edit_field(self, table, uid: int, field_code: str, value=None,
                   db_id: int = None, value_type: int = None,
                   club_id: int = None, nation_id: int = None,
                   comp_id: int = None, cont_id: int = None,
                   city_id: int = None, stadium_id: int = None,
                   award_id: int = None,
                   date: str = None, color: str = None,
                   old_value=None):
        """Edit a single property on an existing database record (with valid odvl)."""
        dtty = self.resolve_table(table)
        if db_id is None:
            db_id = uid

        od_t, od_v = None, None
        old_p = self._lookup_old_person(uid) if (dtty == 1 and old_value is None) else None

        if club_id is not None:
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
        elif date is not None:
            nw_t, nw_v = TYPE_DATE, {"iso": date, "extra": 0}
            od_t, od_v = TYPE_DATE, {"iso": "1900-01-01", "extra": 0}
        elif color is not None:
            nw_t, nw_v = TYPE_COLOR, color.lstrip("#")
            od_t, od_v = TYPE_NULL, None
        elif value is None:
            nw_t, nw_v = TYPE_NULL, None
            if dtty == 1 and field_code == "Pcti" and old_p and old_p[2]:
                od_t, od_v = TYPE_RECORD, [_fld("Ttea", TYPE_UID_PAIR, [old_p[2], old_p[2]])]
            else:
                od_t, od_v = TYPE_NULL, None
        elif value_type is not None:
            nw_t, nw_v = value_type, value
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

    def transfer_player(self, person_uid: int, club_id=None,
                        contract_expiry: str = None, join_date: str = None,
                        club_job: int = None):
        """Transfer an existing player to `club_id` (or None for free agent)."""
        if club_id is None:
            self.edit_field("Person", person_uid, "Pcti", value=None)
        else:
            self.edit_field("Person", person_uid, "Pcti", club_id=club_id)
        if club_job is not None:
            self.edit_field("Person", person_uid, "PCJO", value=club_job)
        if join_date is not None:
            self.edit_field("Person", person_uid, "Pcjd", date=join_date)
        if contract_expiry is not None:
            self.edit_field("Person", person_uid, "Pcex", date=contract_expiry)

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
        "GK": "Pgoa", "DL": "Pdls", "DC": "Pdce", "DR": "Pdrs",
        "WBL": "Pwbl", "DM": "Pdmc", "WBR": "Pwbr",
        "ML": "Pmls", "MC": "Pmce", "MR": "Pmrs",
        "AML": "Paml", "AMC": "Pamc", "AMR": "Pamr", "ST": "Pace",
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

        def _hex8(c: str) -> str:
            h = c.lstrip("#").lower()
            return (h + "ff") if len(h) == 6 else h

        updates = [
            ("ktpr", TYPE_U8, part_enum),
            ("kits", *compact_int_typed(int(kit_style))),
            ("ksfg", TYPE_COLOR, _hex8(fg_color)),
            ("ksbg", TYPE_COLOR, _hex8(bg_color)),
        ]
        if outline_color:
            updates.append(("ksou", TYPE_COLOR, _hex8(outline_color)))
        if number_color and part_enum not in (3, 5):
            updates.append(("nmcl", TYPE_COLOR, _hex8(number_color)))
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
                      nation_id: int, club_id: int = None,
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
        if db_id is None:
            db_id = self._next_new_db_id
            self._next_new_db_id += 1
        if uid is None:
            uid = secrets.randbelow(0x70000000) + 0x01000000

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
        raw_attrs = dict(attributes or {})
        pos_map = {}
        for k, v in (positions or {}).items():
            code = self._POS_ALIAS.get(str(k).upper(), k)
            pos_map[code] = int(v)
        for code in list(raw_attrs.keys()):
            if code in self._ALL_POS_CODES:
                pos_map[code] = int(raw_attrs.pop(code))
        if auto_fill and pos_map:
            for code in self._ALL_POS_CODES:
                _set_int(code, pos_map.get(code, 1), od=0)
        else:
            for code, val in pos_map.items():
                _set_int(code, val, od=0)

        # 7. Attributes (auto-complete all 36 outfield + 8 personality + 5 hidden + rep if auto_fill)
        if left_foot is not None:
            raw_attrs["PDlf"] = int(left_foot)
        if right_foot is not None:
            raw_attrs["PDri"] = int(right_foot)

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
            hgty = hc.get("type", 1) if isinstance(hc, dict) else 1
            self._emit_list_add_ref(
                1, db_id, uid, "Phgc", "club", "Ttea", cid,
                default_olvl_fields=[_fld("hgty", TYPE_U8, hgty), _fld("club", TYPE_NULL, None)],
            )
        for hn in (home_grown_nations or []):
            nid = hn["nation_id"] if isinstance(hn, dict) else int(hn)
            hgty = hn.get("type", 1) if isinstance(hn, dict) else 1
            self._emit_list_add_ref(
                1, db_id, uid, "Phgn", "nati", "Nnat", nid,
                default_olvl_fields=[_fld("hgty", TYPE_U8, hgty), _fld("nati", TYPE_NULL, None)],
            )

    def create_staff(self, first_name: str, second_name: str, dob: str,
                     nation_id: int, club_id: int = None,
                     role: str = "manager", ca: int = 130, pa: int = 150,
                     wage: int = None, join_date: str = None, contract_expiry: str = None,
                     attributes: dict = None, db_id: int = None, uid: int = None) -> tuple:
        """Create a new Non-Player / Staff record (Manager, Coach, Scout, DoF, Physio)."""
        if db_id is None:
            db_id = self._next_new_db_id
            self._next_new_db_id += 1
        if uid is None:
            uid = secrets.randbelow(0x70000000) + 0x01000000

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

    def create_club(self, name: str, nation_id: int, short_name: str = None,
                    city_id: int = None, stadium_id: int = None, comp_id: int = None,
                    reputation: int = 5000, balance: int = 10000000, transfer_budget: int = 5000000,
                    facilities: dict = None, db_id: int = None, uid: int = None) -> tuple:
        """Create a brand-new Club record (dtty=3)."""
        if db_id is None:
            db_id = self._next_new_db_id
            self._next_new_db_id += 1
        if uid is None:
            uid = secrets.randbelow(0x70000000) + 0x01000000

        self.add_raw_change(
            55, 1, 1, "ADDR", TYPE_RECORD,
            [_fld("dtty", TYPE_U8, 3), _fld("duni", TYPE_UID_PAIR, [db_id, uid])],
            extra_fields=[_fld("ISCF", TYPE_BOOL, True), _fld("DBCI", TYPE_I32, _rand_rdui())],
        )
        self.add_raw_change(3, db_id, uid, "Cnam", TYPE_STRING, name, odvl_type=TYPE_STRING, odvl_val="")
        self.add_raw_change(3, db_id, uid, "Csna", TYPE_STRING, short_name or name, odvl_type=TYPE_STRING, odvl_val="")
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
            t, v = compact_int_typed(int(val))
            self.add_raw_change(3, db_id, uid, code, t, v, odvl_type=TYPE_U8, odvl_val=0)
        return db_id, uid

    def create_stadium(self, name: str, city_id: int = None,
                       capacity: int = 30000, seating: int = None, expansion: int = None,
                       db_id: int = None, uid: int = None) -> tuple:
        """Create a brand-new Stadium record (dtty=21)."""
        if db_id is None:
            db_id = self._next_new_db_id
            self._next_new_db_id += 1
        if uid is None:
            uid = secrets.randbelow(0x70000000) + 0x01000000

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
        dbc_bytes = encode_dbc(self.build_dbc_doc())
        aom_bytes = encode_aom(self.build_aom_doc())
        title_b = self.title.encode("utf-8")
        now_ts = int(datetime.datetime.now().timestamp())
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
        return {
            "out_path": out_path,
            "fmf_size": len(fmf_bytes),
            "dbc_size": len(dbc_bytes),
            "aom_size": len(aom_bytes),
            "changes": len(self.changes),
            "dbc_bytes": dbc_bytes,
            "aom_bytes": aom_bytes,
        }


def _opt_resolve(kind: str, val):
    if val is None:
        return None
    return fm27_db_index.resolve_uid(kind, val)


def apply_spec_to_builder(pb: PatchBuilder, spec: dict):
    """Apply all DB sections of a JSON spec (`edits`, `transfers`, `create_players`,
    `create_staff`, `create_clubs`, `create_stadiums`, `remove_records`) onto `pb`."""
    for ed in spec.get("edits", []):
        table = ed.get("table", "Person")
        uid = ed.get("uid")
        if uid is None:
            for k, kind in [("player", "player"), ("person", "person"), ("staff", "staff"),
                            ("club", "club"), ("nation", "nation"), ("comp", "comp"),
                            ("city", "city"), ("stadium", "stadium"), ("award", "award")]:
                if k in ed:
                    c_hint = _opt_resolve("club", ed.get("player_club")) if k in ("player", "person", "staff") else None
                    uid = fm27_db_index.resolve_uid(kind, ed[k], club_uid=c_hint)
                    if "table" not in ed:
                        table = {"player": "Person", "person": "Person", "staff": "Person",
                                 "club": "Club", "nation": "Nation", "comp": "Competition",
                                 "city": "City", "stadium": "Stadium", "award": "Award"}[k]
                    break
        if uid is None:
            raise ValueError(f"Edit entry missing 'uid' or entity name: {ed!r}")
        pb.edit_field(
            table=table,
            uid=uid,
            field_code=ed["field"],
            value=ed.get("value"),
            db_id=ed.get("db_id"),
            value_type=ed.get("value_type"),
            club_id=_opt_resolve("club", ed.get("club_id", ed.get("club_name"))),
            nation_id=_opt_resolve("nation", ed.get("nation_id", ed.get("nation_name"))),
            comp_id=_opt_resolve("comp", ed.get("comp_id", ed.get("comp_name"))),
            cont_id=ed.get("cont_id"),
            city_id=_opt_resolve("city", ed.get("city_id", ed.get("city_name"))),
            stadium_id=_opt_resolve("stadium", ed.get("stadium_id", ed.get("stadium_name"))),
            award_id=_opt_resolve("award", ed.get("award_id", ed.get("award_name"))),
            date=ed.get("date"),
            color=ed.get("color"),
        )
    for tr in spec.get("transfers", []):
        c_hint = _opt_resolve("club", tr.get("from_club"))
        p_uid = tr["uid"] if "uid" in tr else fm27_db_index.resolve_uid("player", tr["player"], club_uid=c_hint)
        c_raw = tr.get("club_id", tr.get("club"))
        c_uid = _opt_resolve("club", c_raw)
        pb.transfer_player(
            person_uid=p_uid,
            club_id=c_uid,
            contract_expiry=tr.get("contract_expiry"),
            join_date=tr.get("join_date"),
            club_job=tr.get("club_job"),
        )
    for cp in spec.get("create_players", []):
        nat_uid = _opt_resolve("nation", cp.get("nation_id", cp.get("nation")))
        club_uid = _opt_resolve("club", cp.get("club_id", cp.get("club")))
        birth_city_uid = _opt_resolve("city", cp.get("birth_city_id", cp.get("birth_city")))
        sec_nats = [_opt_resolve("nation", sn) for sn in (cp.get("second_nations") or []) if sn is not None]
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
        hg_clubs = [
            {"club_id": _opt_resolve("club", x["club"] if isinstance(x, dict) else x),
             "type": x.get("type", 1) if isinstance(x, dict) else 1}
            for x in (cp.get("home_grown_clubs") or [])
        ]
        hg_nations = [
            {"nation_id": _opt_resolve("nation", x["nation"] if isinstance(x, dict) else x),
             "type": x.get("type", 1) if isinstance(x, dict) else 1}
            for x in (cp.get("home_grown_nations") or [])
        ]
        if hg_clubs or hg_nations:
            pb.add_player_home_grown(db_id, uid, home_grown_clubs=hg_clubs, home_grown_nations=hg_nations)
        for fc in (cp.get("favourite_clubs") or []):
            cid = _opt_resolve("club", fc["club"] if isinstance(fc, dict) else fc)
            pb.add_person_relation(uid, "favourite_club", cid,
                                   level=fc.get("level", 85) if isinstance(fc, dict) else 85, db_id=db_id)
        for dc in (cp.get("disliked_clubs") or []):
            cid = _opt_resolve("club", dc["club"] if isinstance(dc, dict) else dc)
            pb.add_person_relation(uid, "disliked_club", cid,
                                   level=dc.get("level", 85) if isinstance(dc, dict) else 85, db_id=db_id)
        for ph in (cp.get("playing_history") or []):
            pb.add_playing_history(
                uid, year=ph["year"],
                club_id=_opt_resolve("club", ph.get("club_id", ph.get("club"))),
                comp_id=_opt_resolve("comp", ph.get("comp_id", ph.get("comp"))),
                apps=ph.get("apps", 0), goals=ph.get("goals", 0),
                on_loan=ph.get("on_loan", False), transfer_fee=ph.get("transfer_fee"),
                db_id=db_id,
            )
    for ln in spec.get("loans", []):
        c_hint = _opt_resolve("club", ln.get("from_club"))
        p_uid = ln["uid"] if "uid" in ln else fm27_db_index.resolve_uid("player", ln["player"], club_uid=c_hint)
        pb.loan_player(
            person_uid=p_uid,
            loaning_club_id=_opt_resolve("club", ln.get("club_id", ln.get("club"))),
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
        )
    for ft in spec.get("future_transfers", []):
        c_hint = _opt_resolve("club", ft.get("from_club"))
        p_uid = ft["uid"] if "uid" in ft else fm27_db_index.resolve_uid("player", ft["player"], club_uid=c_hint)
        pb.add_future_transfer(
            person_uid=p_uid,
            dest_club_id=_opt_resolve("club", ft.get("club_id", ft.get("club"))),
            transfer_date=ft["transfer_date"],
            fee=ft.get("fee"),
            wage=ft.get("wage"),
            contract_expiry=ft.get("contract_expiry"),
            contract_type=ft.get("contract_type"),
            next_sale_pct=ft.get("next_sale_pct"),
            release_clause=ft.get("release_clause"),
        )
    for kt in spec.get("club_kits", []):
        pb.add_club_kit(
            club_uid=_opt_resolve("club", kt.get("club_id", kt.get("club"))),
            kit_slot=kt.get("kit_slot", "home"),
            part=kt.get("part", "shirt"),
            fg_color=kt.get("fg_color", "ffffffff"),
            bg_color=kt.get("bg_color", "ff0000ff"),
            outline_color=kt.get("outline_color"),
            number_color=kt.get("number_color"),
            kit_style=kt.get("kit_style", 0),
            back_style=kt.get("back_style", 0),
            alt_number=kt.get("alt_number", 1),
        )
    for af in spec.get("club_affiliations", []):
        pb.add_club_affiliation(
            club_uid=_opt_resolve("club", af.get("club_id", af.get("club"))),
            affiliated_club_id=_opt_resolve("club", af.get("affiliated_club_id", af.get("affiliated_club"))),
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
        )
    for rv in spec.get("club_rivals", []):
        pb.add_club_rival(
            club_uid=_opt_resolve("club", rv.get("club_id", rv.get("club"))),
            rival_club_id=_opt_resolve("club", rv.get("rival_club_id", rv.get("rival_club"))),
            level=rv.get("level", 80),
            no_transfers=rv.get("no_transfers", False),
        )
    for pr in spec.get("person_relations", []):
        p_uid = pr["uid"] if "uid" in pr else fm27_db_index.resolve_uid("person", pr["person"])
        kind = pr["kind"]
        tgt_kind = "club" if "club" in kind else "person"
        t_uid = _opt_resolve(tgt_kind, pr.get("target_id", pr.get("target")))
        pb.add_person_relation(p_uid, kind, t_uid, level=pr.get("level", 80), permanent=pr.get("permanent", False))
    for ph in spec.get("playing_history", []):
        p_uid = ph["uid"] if "uid" in ph else fm27_db_index.resolve_uid("player", ph["player"])
        pb.add_playing_history(
            p_uid, year=ph["year"],
            club_id=_opt_resolve("club", ph.get("club_id", ph.get("club"))),
            comp_id=_opt_resolve("comp", ph.get("comp_id", ph.get("comp"))),
            apps=ph.get("apps", 0), goals=ph.get("goals", 0),
            on_loan=ph.get("on_loan", False), transfer_fee=ph.get("transfer_fee"),
        )
    for lg in spec.get("person_languages", []):
        p_uid = lg["uid"] if "uid" in lg else fm27_db_index.resolve_uid("person", lg["person"])
        pb.add_person_language(p_uid, lang_id=int(lg["lang_id"]), proficiency=lg.get("proficiency", 10))
    for cs in spec.get("create_staff", []):
        pb.create_staff(
            first_name=cs["first_name"],
            second_name=cs["second_name"],
            dob=cs["dob"],
            nation_id=_opt_resolve("nation", cs.get("nation_id", cs.get("nation"))),
            club_id=_opt_resolve("club", cs.get("club_id", cs.get("club"))),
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
    for st in spec.get("create_stadiums", []):
        pb.create_stadium(
            name=st["name"],
            city_id=_opt_resolve("city", st.get("city_id", st.get("city"))),
            capacity=st.get("capacity", 30000),
            seating=st.get("seating"),
            expansion=st.get("expansion"),
            db_id=st.get("db_id"),
            uid=st.get("uid"),
        )
    for cl in spec.get("create_clubs", []):
        pb.create_club(
            name=cl["name"],
            short_name=cl.get("short_name"),
            nation_id=_opt_resolve("nation", cl.get("nation_id", cl.get("nation"))),
            city_id=_opt_resolve("city", cl.get("city_id", cl.get("city"))),
            stadium_id=_opt_resolve("stadium", cl.get("stadium_id", cl.get("stadium"))),
            comp_id=_opt_resolve("comp", cl.get("comp_id", cl.get("comp"))),
            reputation=cl.get("reputation", 5000),
            balance=cl.get("balance", 10000000),
            transfer_budget=cl.get("transfer_budget", 5000000),
            facilities=cl.get("facilities"),
            db_id=cl.get("db_id"),
            uid=cl.get("uid"),
        )
    for rm in spec.get("remove_records", []):
        table = rm.get("table", "Person")
        uid = rm.get("uid")
        if uid is None:
            for k, kind in [("player", "player"), ("person", "person"), ("club", "club"),
                            ("comp", "comp"), ("stadium", "stadium")]:
                if k in rm:
                    uid = fm27_db_index.resolve_uid(kind, rm[k])
                    table = {"player": "Person", "person": "Person", "club": "Club",
                             "comp": "Competition", "stadium": "Stadium"}[k]
                    break
        pb.remove_record(table, uid, db_id=rm.get("db_id"))


def build_from_spec(spec: dict, out_path: str, mode: str = "afe0") -> dict:
    pb = PatchBuilder(
        title=spec["title"],
        author=spec.get("author", "FM27AI"),
        description=spec.get("description", spec["title"]),
        edit_date=spec.get("edit_date"),
    )
    apply_spec_to_builder(pb, spec)
    magic, comp_mode = fmf_pack._parse_mode(mode)
    return pb.write_fmf(out_path, magic=magic, comp_mode=comp_mode)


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
    for i, ch in enumerate(dbc["changes"][:limit]):
        d = {x["tag"]: x for x in ch}
        dt = d.get("dtty", {}).get("value")
        tname = sc["tables"].get(str(dt), f"table#{dt}")
        duni = d.get("duni", {}).get("value")
        pr_raw = d.get("prty", {}).get("value")
        pr_code = u32_to_fourcc(pr_raw) if isinstance(pr_raw, int) else str(pr_raw)
        pr_name = sc["fields"].get(pr_code, {}).get("name", "")
        nw = d.get("nwvl")
        nw_s = _fmt_val(nw["type"], nw["value"], "nwvl") if nw else ""
        od = d.get("odvl")
        od_s = f" (old={_fmt_val(od['type'], od['value'], 'odvl')})" if od else ""
        lbl = f"{pr_code}({pr_name})" if pr_name else pr_code
        print(f"  [{i:4d}] {tname} uid={duni} | {lbl} = {nw_s}{od_s}")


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
    p_imp.add_argument("--mode", default="afe0", choices=["afe0", "afe3", "fmf0", "fmf3"])

    p_bld = sub.add_parser("build", help="Build a brand-new .fmf patch from a high-level JSON spec")
    p_bld.add_argument("spec_json")
    p_bld.add_argument("out_fmf")
    p_bld.add_argument("--mode", default="afe0", choices=["afe0", "afe3", "fmf0", "fmf3"])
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
        bundle = json.load(open(args.in_json, encoding="utf-8"))
        res = pack_from_lossless_json(bundle, args.out_fmf, mode=args.mode)
        print(f"Packed {res['out_path']} ({res['fmf_size']}B, dbc={res['dbc_size']}B, aom={res['aom_size']}B)")
    elif args.cmd == "build":
        spec = json.load(open(args.spec_json, encoding="utf-8"))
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
