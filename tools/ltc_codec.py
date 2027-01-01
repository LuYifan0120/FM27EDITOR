"""Reader / validator for FM27 ``.ltc`` language catalogues.

Format recovered from official Editor 27 ``languages.fmf`` (20/20 uploaded
locales verified; ``editor_re/REPORT.md`` §10.5), little-endian::

    0x00  u16 03 01
    0x02  b"ctl."                  ; ".ltc" reversed
    0x06  u16 header_size (16)
    0x08  u32 strings_area_size    ; strings end at 8 + strings_area_size
    0x0c  u32 0
    0x10  u32 name_len + utf-8 language display name + u32 0
          record stream (until strings end):
            u8  variant_count (1..127)
            repeat variant_count: u32 byte_len + utf-8 text
    8 + strings_area_size:
          u32 record_count
          record_count x 8 B index entries: { u32 key_hash, u32 record_offset }
          where the record starts at absolute file offset 8 + record_offset
    tail: u32 0 for most locales; 9 locales (Dutch/French/German/Greek/Italian/
          Polish/Portuguese/Russian/Spanish) instead append extra variant
          sections (see ``parse_ltc_extra``): a sequence of ``u16 section_id``
          headers, each followed by one or more groups
          ``u8 0x01 + u16 pair_count + pair_count * (str, str)`` where each pair
          holds a base word form and its space-suffixed form (e.g.
          ``("Het", "Het ")``; second occurrences carry gender/number variants).
          A trailing ``u16 0`` terminator may appear (Dutch). Raw bytes remain
          available in ``extra``.
"""
import argparse
import json
import os
import struct
import sys

LTC_MAGIC = b"\x03\x01ctl."
LTC_HEADER_SIZE = 16
MAX_VARIANTS = 127


class LtcFormatError(ValueError):
    """Raised when a .ltc file does not match the verified FM27 layout."""


def _u16(b: bytes, o: int) -> int:
    if o + 2 > len(b):
        raise LtcFormatError(f"truncated u16 at offset 0x{o:x}")
    return struct.unpack_from("<H", b, o)[0]


def _u32(b: bytes, o: int) -> int:
    if o + 4 > len(b):
        raise LtcFormatError(f"truncated u32 at offset 0x{o:x}")
    return struct.unpack_from("<I", b, o)[0]


def _read_text(b: bytes, o: int, what: str) -> tuple:
    length = _u32(b, o)
    o += 4
    if o + length > len(b):
        raise LtcFormatError(
            f"truncated {what} at offset 0x{o - 4:x}: declared {length} bytes"
        )
    try:
        text = b[o:o + length].decode("utf-8")
    except UnicodeDecodeError as exc:
        raise LtcFormatError(f"invalid UTF-8 in {what} at offset 0x{o:x}: {exc}") from exc
    return text, o + length


def parse_ltc_bytes(raw: bytes) -> dict:
    """Parse and validate a complete ``.ltc`` payload (lossless read-only view)."""
    if len(raw) < 20 or raw[:6] != LTC_MAGIC:
        raise LtcFormatError("not an FM27 .ltc catalogue (missing 03 01 'ctl.' magic)")
    header_size = _u16(raw, 6)
    if header_size != LTC_HEADER_SIZE:
        raise LtcFormatError(f"unsupported .ltc header size {header_size}, expected 16")
    strings_area_size = _u32(raw, 8)
    reserved = _u32(raw, 12)
    if reserved != 0:
        raise LtcFormatError(f"unexpected non-zero .ltc header field at 0x0c: {reserved}")
    strings_end = 8 + strings_area_size
    if strings_end < 16 or strings_end > len(raw):
        raise LtcFormatError(
            f"invalid .ltc strings area end {strings_end} for {len(raw)}-byte file"
        )

    o = 16
    language, o = _read_text(raw, o, "language name")
    if o + 4 > strings_end:
        raise LtcFormatError("truncated language-name terminator")
    ident = _u32(raw, o)
    o += 4

    records = []
    record_offsets = []
    while o < strings_end:
        record_offsets.append(o)
        count = raw[o]
        o += 1
        if not 1 <= count <= MAX_VARIANTS:
            raise LtcFormatError(
                f"invalid variant_count {count} at offset 0x{o - 1:x}"
            )
        variants = []
        for _ in range(count):
            text, o = _read_text(raw, o, "record variant")
            variants.append(text)
        records.append(variants)
    if o != strings_end:
        raise LtcFormatError(
            f"record stream ended at 0x{o:x}, expected strings end 0x{strings_end:x}"
        )

    record_count = _u32(raw, strings_end)
    if record_count != len(records):
        raise LtcFormatError(
            f"index record_count {record_count} != parsed records {len(records)}"
        )
    index_end = strings_end + 4 + 8 * record_count
    if index_end > len(raw):
        raise LtcFormatError(
            f"truncated .ltc index: needs {index_end} bytes, file has {len(raw)}"
        )

    known_offsets = set(record_offsets)
    index = []
    for k in range(record_count):
        key_hash, rel_off = struct.unpack_from("<II", raw, strings_end + 4 + 8 * k)
        record_start = 8 + rel_off
        if record_start not in known_offsets:
            raise LtcFormatError(
                f"index entry {k} points to 0x{record_start:x}, not a record start"
            )
        index.append((key_hash, rel_off))

    remaining = raw[index_end:]
    trailer = None
    if len(remaining) >= 4 and remaining[:4] == b"\x00\x00\x00\x00":
        trailer = 0
        extra = remaining[4:]
    else:
        extra = remaining

    extra_sections = parse_ltc_extra(extra) if extra else []
    return {
        "language": language,
        "ident": ident,
        "header_size": header_size,
        "strings_area_size": strings_area_size,
        "strings_end": strings_end,
        "records": records,
        "record_offsets": record_offsets,
        "index": index,
        "trailer": trailer,
        "extra": extra,
        "extra_sections": extra_sections,
    }


def parse_ltc_extra(data: bytes) -> list:
    """Decode the trailing variant sections appended by 9 locales.

    Layout (LE): sequence of sections, each started by a ``u16 section_id`` and
    containing groups ``u8 0x01, u16 pair_count, pair_count * 2 x (u32 len +
    UTF-8)``.  A trailing all-zero ``u16 0`` terminator/padding is allowed.
    """
    sections = []
    o = 0
    n = len(data)
    while o < n:
        if not any(data[o:]):
            break  # trailing zero terminator/padding
        if not sections or data[o] != 0x01:
            if o + 2 > n:
                raise LtcFormatError(f"truncated .ltc extra section id at 0x{o:x}")
            section_id = struct.unpack_from("<H", data, o)[0]
            o += 2
            sections.append({"section_id": section_id, "groups": []})
            if o >= n:
                raise LtcFormatError("truncated .ltc extra section body")
        kind = data[o]
        if kind != 0x01:
            raise LtcFormatError(f"unexpected .ltc extra group kind {kind:#x} at 0x{o:x}")
        o += 1
        if o + 2 > n:
            raise LtcFormatError(f"truncated .ltc extra group count at 0x{o:x}")
        pair_count = struct.unpack_from("<H", data, o)[0]
        o += 2
        pairs = []
        for _ in range(pair_count):
            pair = []
            for _ in range(2):
                if o + 4 > n:
                    raise LtcFormatError(f"truncated .ltc extra string header at 0x{o:x}")
                length = struct.unpack_from("<I", data, o)[0]
                o += 4
                if o + length > n:
                    raise LtcFormatError(f"truncated .ltc extra string at 0x{o:x}")
                try:
                    pair.append(data[o:o + length].decode("utf-8"))
                except UnicodeDecodeError as exc:
                    raise LtcFormatError(f"invalid UTF-8 in .ltc extra at 0x{o:x}: {exc}") from exc
                o += length
            pairs.append(pair)
        sections[-1]["groups"].append(pairs)
    return sections


def parse_ltc(path: str) -> dict:
    """Parse a ``.ltc`` file from disk."""
    with open(path, "rb") as f:
        return parse_ltc_bytes(f.read())


def records_by_index(parsed: dict) -> list:
    """Return records in index order (each record is a list of string variants)."""
    by_offset = {
        off: rec for off, rec in zip(parsed["record_offsets"], parsed["records"])
    }
    return [by_offset[8 + rel_off] for _h, rel_off in parsed["index"]]


def summarize_ltc(parsed: dict) -> dict:
    """Compact JSON-serialisable summary of a parsed ``.ltc`` catalogue."""
    histogram = {}
    for variants in parsed["records"]:
        n = len(variants)
        histogram[str(n)] = histogram.get(str(n), 0) + 1
    return {
        "language": parsed["language"],
        "ident": parsed["ident"],
        "strings_area_size": parsed["strings_area_size"],
        "record_count": len(parsed["records"]),
        "index_entries": len(parsed["index"]),
        "variant_histogram": histogram,
        "trailer": parsed["trailer"],
        "extra_bytes": len(parsed["extra"]),
        "extra_head_hex": parsed["extra"][:32].hex(),
        "extra_section_count": len(parsed.get("extra_sections") or []),
        "extra_group_count": sum(len(s["groups"]) for s in (parsed.get("extra_sections") or [])),
        "extra_pair_count": sum(
            len(g) for s in (parsed.get("extra_sections") or []) for g in s["groups"]
        ),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="Inspect an FM27 .ltc language catalogue")
    ap.add_argument("ltc", help="Path to .ltc file")
    ap.add_argument("--json", dest="out_json", default=None, help="Write summary JSON here")
    ap.add_argument("--limit", type=int, default=5, help="Print this many leading records")
    args = ap.parse_args(argv)
    parsed = parse_ltc(args.ltc)
    summary = summarize_ltc(parsed)
    if args.out_json:
        os.makedirs(os.path.dirname(os.path.abspath(args.out_json)), exist_ok=True)
        with open(args.out_json, "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)
    print(
        f"{os.path.basename(args.ltc)}: language={parsed['language']!r} "
        f"records={len(parsed['records'])} index={len(parsed['index'])} "
        f"extra={len(parsed['extra'])}B trailer={parsed['trailer']}"
    )
    print("  variants:", summary["variant_histogram"])
    for variants in parsed["records"][:max(0, args.limit)]:
        print("  -", " | ".join(v.replace("\n", "\\n") for v in variants)[:160])
    return summary


if __name__ == "__main__":
    main()
