"""Decrypt / extract FM27 .fmf (afe. and fmf.) archives (including recursive folders).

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
    fmf archives), entry data is zstd-compressed (after AES decryption if afe.).
    For unencrypted archives (header magic == b"fmf."), chunk holds raw or
    zstd-compressed bytes directly without the 40-byte AES header.
"""
import io
import os
import struct
import sys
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


def parse_archive(path):
    """Parse full .fmf container metadata, header flags, and recursive TOC."""
    b = open(path, "rb").read()
    if b[:2] != b"\x02\x01" or b[2:6] not in (b"afe.", b"fmf."):
        raise ValueError("not an FM archive")
    magic = b[2:6]
    toff = 9 + _u64(b, 9)
    hdr_tail = b[17:26]
    comp_mode = b[25]
    toc = z.ZstdDecompressor().stream_reader(
        io.BytesIO(b[toff + 9:]), read_across_frames=True
    ).read()
    root_node, _end_o = _parse_folder_node(toc, 0)
    folder_entries = [
        (sub["name"], sub["files"]) for sub in root_node["subfolders"]
    ]
    return {
        "data": b,
        "magic": magic,
        "toff": toff,
        "hdr_tail": hdr_tail,
        "comp_mode": comp_mode,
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
    elif comp_mode != 0:
        raise ValueError(f"unsupported container compression mode: {comp_mode}")

    if len(plain) != raw:
        raise ValueError(f"decoded length mismatch: got {len(plain)}, expected {raw}")
    return plain


def main(path, outdir):
    os.makedirs(outdir, exist_ok=True)
    info = parse_archive(path)
    b = info["data"]
    payload = b[26:info["toff"]]
    encrypted = info["magic"] == b"afe."
    comp_mode = info["comp_mode"]
    print(
        f"title: {info['title'].decode('utf-8', 'replace')} "
        f"(magic={info['magic'].decode()}, comp_mode={comp_mode})"
    )
    for rel_dir, name, ext, rel, span, raw, _t1, _t2 in _flatten_tree(info["tree"]):
        chunk = payload[rel:rel + span]
        plain = decrypt_entry(chunk, raw, encrypted=encrypted, comp_mode=comp_mode)
        full_name = (rel_dir + b"/" + name) if rel_dir else name
        safe = full_name.decode("utf-8", "replace").replace("/", "_")
        out = os.path.join(outdir, f"{safe}{ext.decode('utf-8', 'replace')}")
        with open(out, "wb") as f:
            f.write(plain)
        print(
            f"{full_name.decode('utf-8', 'replace')}{ext.decode('utf-8', 'replace')}: "
            f"span={span} raw={raw} plaintext={len(plain)} -> {out}"
        )


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
