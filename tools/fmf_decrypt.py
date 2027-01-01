"""Decrypt / extract FM27 and legacy FM .fmf archives (including folders).

Verified entry chunk layout (2026-11-29):
    For encrypted archives (header magic == b"afe."):
        chunk[0:4]   u32 key_len (16)
        chunk[4:8]   u32 iv_len  (16)
        chunk[8:24]  16-byte AES-128 key
        chunk[24:40] 16-byte CTR IV (big-endian counter)
        chunk[40:]   AES-128-CTR ciphertext (length = span - 40)
    There is NO 32-byte MAC trailer. When header[25] == 0x00, span == raw + 40
    and ciphertext decrypts directly to `raw` plaintext bytes.
    When header[25] == 0x03 (e.g. FM Scout archives or official game/editor
    fmf archives), entry data is a single zstd frame (after AES decryption if
    afe.).  When header[25] == 0x04 (official Editor 27 ``fonts.fmf`` /
    ``languages.fmf`` and nested DB archives), an entry is a concatenation of
    zstd frames (4 KiB source chunks, produced by parallel compression)
    optionally followed by a zstd *skippable* metadata frame (magic
    0x184D2A50..0x184D2A5F); the trailing frame decompresses to zero bytes and
    is preserved as opaque metadata.  Both modes decode to exactly the TOC
    ``raw`` length.
    For unencrypted archives (header magic == b"fmf."), chunk holds raw or
    zstd-compressed bytes directly without the 40-byte AES header.

Legacy container families (byte-level RE, 2026-12-13; all 741 pre-FM24
files in the falsobohemio corpus, cross-checked across FM20/21/22/23 folders):
    Common: 26-byte outer header; u64 at 9 gives payload length, so the TOC
    trailer starts at ``toff = 9 + u64(9)``. Payload and TOC records retain the
    FM27 layout, including recursive strings, five u64 file metadata values,
    and the 40-byte AES-128-CTR entry prefix. header[6] is NOT a reliable
    format discriminator (FM21 through FM26 all use 8 in this corpus).
    FM20 (1 file): trailer is 02 01 "fmf." 07 00 00 + zlib(TOC).
    FM21-23 (740 files): trailer is 02 01 "fmf." 08 00 00 followed by one
        or more chunks of ``u32 compressed_frame_size + zstd(frame)``.
        The size includes only the zstd frame, not its four-byte prefix.
    FM24+ community files use the already-supported direct zstd(TOC) form.
    All 741 target archives store entries uncompressed (span = raw + 40 for
    afe.), and all 2,223 entries decrypt to exactly their TOC raw length.
"""
import io
import os
import struct
import sys
import zlib
import zstandard as z
from Crypto.Cipher import AES


def _u32(b, o):
    return struct.unpack_from("<I", b, o)[0]


def _u64(b, o):
    return struct.unpack_from("<Q", b, o)[0]


def _rdstr(b, o):
    n = _u32(b, o)
    return b[o + 4:o + 4 + n], o + 4 + n


def _parse_folder_node(toc, o):
    """Recursively parse an FMF directory tree node."""
    folder_name, o = _rdstr(toc, o)
    file_count = _u32(toc, o); o += 4
    files = []
    for _ in range(file_count):
        name, o = _rdstr(toc, o)
        ext, o = _rdstr(toc, o)
        rel, span, raw, t1, t2 = struct.unpack_from("<5Q", toc, o); o += 40
        files.append((name, ext, rel, span, raw, t1, t2))
    sub_count = _u32(toc, o); o += 4
    subfolders = []
    for _ in range(sub_count):
        sub_node, o = _parse_folder_node(toc, o)
        subfolders.append(sub_node)
    return {"name": folder_name, "files": files, "subfolders": subfolders}, o


def _flatten_tree(node, prefix=b""):
    """Yield (rel_dir_bytes, name, ext, rel, span, raw, t1, t2) recursively."""
    for item in node["files"]:
        yield (prefix, *item)
    for sub in node["subfolders"]:
        sub_prefix = (prefix + b"/" + sub["name"]) if prefix else sub["name"]
        yield from _flatten_tree(sub, sub_prefix)


def _decode_sized_zstd_frames(data):
    """Decode consecutive ``u32 frame_size + zstd(frame)`` chunks strictly."""
    out = []
    offset = 0
    while offset < len(data):
        if len(data) - offset < 5:
            raise ValueError("truncated sized-zstd chunk header")
        size = _u32(data, offset)
        start = offset + 4
        end = start + size
        if size == 0 or end > len(data):
            raise ValueError(
                f"invalid sized-zstd frame length {size} at offset {offset}"
            )
        frame = data[start:end]
        dec = z.ZstdDecompressor().decompressobj()
        out.append(dec.decompress(frame))
        if not dec.eof or dec.unused_data:
            raise ValueError("sized-zstd frame is truncated or has trailing bytes")
        offset = end
    return b"".join(out)


def _decode_legacy_toc(b, toff):
    """Return (layout, TOC, prefix, compressed_offset) for a legacy trailer.

    Detection deliberately uses frame signatures, not the unreliable version
    byte. Unknown variants fail closed instead of being passed to the FM27
    decoder and potentially being misread.
    """
    if toff < 26 or toff + 9 > len(b) or b[toff:toff + 6] != b"\x02\x01fmf.":
        raise ValueError("invalid or truncated FM archive TOC trailer")
    direct_zstd = b[toff + 9:toff + 13] == b"\x28\xb5\x2f\xfd"
    sized_zstd = b[toff + 13:toff + 17] == b"\x28\xb5\x2f\xfd"
    zlib_head = b[toff + 9:toff + 11]
    is_zlib = (
        len(zlib_head) == 2
        and zlib_head[0] & 0x0F == 8
        and int.from_bytes(zlib_head, "big") % 31 == 0
    )
    try:
        if direct_zstd:
            # This is the original FM27 path; do not alter its decompressor
            # behavior. The same container layout is also used by FM24+.
            toc = z.ZstdDecompressor().stream_reader(
                io.BytesIO(b[toff + 9:]), read_across_frames=True
            ).read()
            return "direct-zstd", toc, b"", toff + 9
        if sized_zstd:
            toc = _decode_sized_zstd_frames(b[toff + 9:])
            return "legacy-sized-zstd", toc, b[toff + 9:toff + 13], toff + 13
        if is_zlib:
            dec = zlib.decompressobj()
            toc = dec.decompress(b[toff + 9:]) + dec.flush()
            if not dec.eof or dec.unused_data:
                raise ValueError("legacy zlib TOC has a truncated frame or trailing data")
            return "legacy-zlib", toc, b"", toff + 9
    except (z.ZstdError, zlib.error) as exc:
        raise ValueError(f"invalid compressed FM archive TOC: {exc}") from exc
    raise ValueError(
        "unsupported FM archive TOC variant: expected direct zstd, "
        "four-byte-prefix zstd, or zlib"
    )


def parse_archive(path):
    """Parse full .fmf container metadata, header flags, and recursive TOC."""
    with open(path, "rb") as f:
        b = f.read()
    if b[:2] != b"\x02\x01" or b[2:6] not in (b"afe.", b"fmf."):
        raise ValueError("not an FM archive")
    if len(b) < 26:
        raise ValueError("truncated FM archive header")
    magic = b[2:6]
    toff = 9 + _u64(b, 9)
    hdr_tail = b[17:26]
    comp_mode = b[25]
    layout, toc, toc_prefix, toc_offset = _decode_legacy_toc(b, toff)
    try:
        root_node, end_o = _parse_folder_node(toc, 0)
    except (IndexError, struct.error) as exc:
        raise ValueError(f"invalid {layout} folder TOC: {exc}") from exc
    if layout.startswith("legacy-") and end_o != len(toc):
        raise ValueError(
            f"invalid {layout} folder TOC: {len(toc) - end_o} unconsumed bytes"
        )
    folder_entries = [
        (sub["name"], sub["files"]) for sub in root_node["subfolders"]
    ]
    return {
        "data": b,
        "magic": magic,
        "toff": toff,
        "hdr_tail": hdr_tail,
        "comp_mode": comp_mode,
        "layout": layout,
        "toc_prefix": toc_prefix,
        "toc_offset": toc_offset,
        "toc_raw": toc,
        "title": root_node["name"],
        "top_entries": root_node["files"],
        "folder_entries": folder_entries,
        "tree": root_node,
    }


def parse_container(path):
    """Backward-compatible wrapper returning (raw_bytes, title, flat_entries)."""
    info = parse_archive(path)
    entries = []
    for rel_dir, name, ext, rel, span, raw, _t1, _t2 in _flatten_tree(info["tree"]):
        full_name = (rel_dir + b"/" + name) if rel_dir else name
        entries.append((full_name, ext, rel, span, raw))
    return info["data"], info["title"], entries


def decrypt_entry(chunk, raw, encrypted=True, comp_mode=0):
    """Decrypt (and optionally zstd-decompress) a single archive entry chunk."""
    if encrypted:
        klen, ivlen = struct.unpack_from("<II", chunk, 0)
        key = chunk[8:8 + klen]
        iv = chunk[8 + klen:8 + klen + ivlen]
        ct = chunk[8 + klen + ivlen:]
        plain = AES.new(
            key, AES.MODE_CTR, nonce=b"",
            initial_value=int.from_bytes(iv, "big"),
        ).decrypt(ct)
    else:
        plain = chunk

    if comp_mode == 3:
        plain = z.ZstdDecompressor().decompressobj().decompress(plain)
    elif comp_mode == 4:
        # Concatenated zstd frames + optional trailing skippable metadata
        # frame (ignored by the decoder, zero output bytes).
        try:
            plain = z.ZstdDecompressor().stream_reader(
                io.BytesIO(plain), read_across_frames=True
            ).read()
        except z.ZstdError as exc:
            raise ValueError(f"invalid multi-frame zstd entry: {exc}") from exc
    elif comp_mode != 0:
        raise ValueError(f"unsupported container compression mode: {comp_mode}")

    if len(plain) != raw:
        raise ValueError(f"decoded length mismatch: got {len(plain)}, expected {raw}")
    return plain


def _safe_rel_path(rel_dir_bytes: bytes, name_bytes: bytes, ext_bytes: bytes, flat: bool = False) -> str:
    """Build a safe relative output path, preserving archive subdirectories unless flat=True."""
    rel_dir = rel_dir_bytes.decode("utf-8", "replace")
    fname = (name_bytes + ext_bytes).decode("utf-8", "replace")
    if flat:
        full = f"{rel_dir}/{fname}" if rel_dir else fname
        return full.replace("\\", "_").replace("/", "_")
    parts = [p for p in rel_dir.replace("\\", "/").split("/") if p and p not in (".", "..")]
    safe_fname = fname.replace("\\", "_").replace("/", "_")
    return os.path.join(*parts, safe_fname) if parts else safe_fname


def extract_archive(path: str, outdir: str, flat: bool = False, quiet: bool = False) -> list:
    """Extract all entries of an .fmf archive to `outdir`, preserving folder structure."""
    os.makedirs(outdir, exist_ok=True)
    info = parse_archive(path)
    b = info["data"]
    payload = b[26:info["toff"]]
    encrypted = info["magic"] == b"afe."
    comp_mode = info["comp_mode"]
    if not quiet:
        print(
            f"title: {info['title'].decode('utf-8', 'replace')} "
            f"(magic={info['magic'].decode()}, comp_mode={comp_mode})"
        )
    written = []
    out_abs = os.path.abspath(outdir)
    for rel_dir, name, ext, rel, span, raw, _t1, _t2 in _flatten_tree(info["tree"]):
        chunk = payload[rel:rel + span]
        plain = decrypt_entry(chunk, raw, encrypted=encrypted, comp_mode=comp_mode)
        rel_out = _safe_rel_path(rel_dir, name, ext, flat=flat)
        out = os.path.abspath(os.path.join(out_abs, rel_out))
        if not (out == out_abs or out.startswith(out_abs + os.sep)):
            raise ValueError(f"Unsafe archive entry path: {rel_out!r}")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with open(out, "wb") as f:
            f.write(plain)
        written.append(out)
        if not quiet:
            full_name = (rel_dir + b"/" + name) if rel_dir else name
            print(
                f"{full_name.decode('utf-8', 'replace')}{ext.decode('utf-8', 'replace')}: "
                f"span={span} raw={raw} plaintext={len(plain)} -> {out}"
            )
    return written


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Decrypt and extract FM27 .fmf (afe./fmf.) archives")
    ap.add_argument("archive", help="Path to .fmf archive")
    ap.add_argument("outdir", help="Destination directory")
    ap.add_argument("--flat", action="store_true", help="Flatten subdirectories into '_' filenames")
    ap.add_argument("--quiet", action="store_true", help="Suppress per-file output")
    args = ap.parse_args(argv)
    extract_archive(args.archive, args.outdir, flat=args.flat, quiet=args.quiet)


if __name__ == "__main__":
    main()
