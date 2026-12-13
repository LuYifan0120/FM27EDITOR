"""FM27 player shortlist (.slf) codec and lossless .fmf JSON round-trip.

The shortlist payload is not a .dbc record stream.  Its verified layout is::

    9 bytes   03 01 "fls." 02 00 01 (preserved as header_hex)
    u32       database id shared by every player unique id
    u32       UTF-8 name byte length
    bytes     shortlist name
    u32       player count
    count*u32 player unique ids, in list order
    u8        trailer flag (zero in the verified FM27 samples)

Thus a player UID pair is ``(db_id, unique_id)``; db_id occurs once in the
header, not once per player.  The container keeps its usual FM27 format.
"""
import os
import struct

import dbc_codec
import fmf_decrypt
import fmf_pack


SHORTLIST_HANDLER = "PLAYER_SHORTLIST_TYPE_HANDLER"
SLF_MAGIC = b"\x03\x01fls.\x02\x00\x01"


def _u32(raw, offset, what):
    if offset < 0 or offset + 4 > len(raw):
        raise ValueError(f"Truncated .slf while reading {what} at offset {offset}")
    return struct.unpack_from("<I", raw, offset)[0]


def parse_slf(raw):
    """Parse an uncompressed .slf payload into a JSON-serializable dict."""
    if not isinstance(raw, (bytes, bytearray)):
        raise TypeError(".slf input must be bytes")
    raw = bytes(raw)
    if len(raw) < 22 or raw[:6] != b"\x03\x01fls.":
        raise ValueError("Invalid .slf magic header")

    db_id = _u32(raw, 9, "database id")
    name_len = _u32(raw, 13, "name length")
    name_start = 17
    count_pos = name_start + name_len
    if count_pos + 4 > len(raw):
        raise ValueError("Truncated .slf shortlist name")
    name_raw = raw[name_start:count_pos]
    count = _u32(raw, count_pos, "player count")
    uids_pos = count_pos + 4
    expected_len = uids_pos + count * 4 + 1
    if len(raw) != expected_len:
        if len(raw) < expected_len:
            raise ValueError(
                f"Truncated .slf UID list: got {len(raw)} bytes, expected {expected_len}"
            )
        raise ValueError(f"Unconsumed {len(raw) - expected_len} bytes at end of .slf")

    uids = [struct.unpack_from("<I", raw, uids_pos + i * 4)[0] for i in range(count)]
    try:
        name = name_raw.decode("utf-8")
        name_raw_hex = None
    except UnicodeDecodeError:
        name = name_raw.decode("utf-8", "replace")
        name_raw_hex = name_raw.hex()

    doc = {
        "header_hex": raw[:9].hex(),
        "db_id": db_id,
        "name": name,
        "uids": uids,
        "trailer_hex": raw[-1:].hex(),
    }
    if name_raw_hex is not None:
        doc["name_raw_hex"] = name_raw_hex
    return doc


def encode_slf(doc):
    """Encode a parsed shortlist back to its exact uncompressed .slf bytes."""
    header = bytes.fromhex(doc.get("header_hex", SLF_MAGIC.hex()))
    if len(header) != 9 or header[:6] != b"\x03\x01fls.":
        raise ValueError(".slf header must be 9 bytes with the fls. magic")
    if "name_raw_hex" in doc:
        name_raw = bytes.fromhex(doc["name_raw_hex"])
    else:
        name = doc.get("name", "")
        if not isinstance(name, str):
            raise ValueError("Shortlist name must be a string")
        name_raw = name.encode("utf-8")
    uids = doc.get("uids", [])
    trailer = bytes.fromhex(doc.get("trailer_hex", "00"))
    if len(trailer) != 1:
        raise ValueError(".slf trailer must be exactly one byte")

    out = bytearray(header)
    out += struct.pack("<I", doc["db_id"])
    out += struct.pack("<I", len(name_raw)) + name_raw
    out += struct.pack("<I", len(uids))
    for uid in uids:
        if not isinstance(uid, int) or isinstance(uid, bool) or not 0 <= uid <= 0xFFFFFFFF:
            raise ValueError(f"Shortlist UID must be an unsigned 32-bit integer, got {uid!r}")
        out += struct.pack("<I", uid)
    out += trailer
    return bytes(out)


def _archive_entries(info):
    payload = info["data"][26:info["toff"]]
    encrypted = info["magic"] == b"afe."
    comp_mode = info["comp_mode"]
    for rel_dir, name, ext, rel, span, raw, _t1, _t2 in fmf_decrypt._flatten_tree(info["tree"]):
        path = (rel_dir + b"/" + name + ext) if rel_dir else (name + ext)
        plain = fmf_decrypt.decrypt_entry(
            payload[rel:rel + span], raw, encrypted=encrypted, comp_mode=comp_mode
        )
        yield path, name, ext, plain


def _find_aom(info):
    for path, _name, ext, plain in _archive_entries(info):
        if ext == b".aom":
            yield path, dbc_codec.parse_aom(plain)


def is_shortlist_fmf(fmf_path):
    """Return whether an archive's details.aom declares the shortlist handler."""
    info = fmf_decrypt.parse_archive(fmf_path)
    return any(aom["handler"] == SHORTLIST_HANDLER for _path, aom in _find_aom(info))


def is_shortlist_bundle(bundle):
    """Identify JSON produced by :func:`extract_shortlist_fmf`."""
    return isinstance(bundle, dict) and (
        bundle.get("kind") == "shortlist"
        or bundle.get("handler") == SHORTLIST_HANDLER
    )


def _export_node(node, plain_by_path, prefix=b""):
    files = []
    for name, ext, _rel, _span, _raw, t1, t2 in node["files"]:
        path = (prefix + b"/" + name + ext) if prefix else (name + ext)
        files.append({
            "name_hex": name.hex(),
            "ext_hex": ext.hex(),
            "plain_hex": plain_by_path[path].hex(),
            "t1": t1,
            "t2": t2,
        })
    subfolders = []
    for sub in node["subfolders"]:
        sub_prefix = (prefix + b"/" + sub["name"]) if prefix else sub["name"]
        subfolders.append(_export_node(sub, plain_by_path, sub_prefix))
    return {
        "name_hex": node["name"].hex(),
        "files": files,
        "subfolders": subfolders,
    }


def extract_shortlist_fmf(fmf_path):
    """Decode .slf, details.aom, and every container entry losslessly."""
    info = fmf_decrypt.parse_archive(fmf_path)
    entries = list(_archive_entries(info))
    plain_by_path = {path: plain for path, _name, _ext, plain in entries}
    slf_items = [(path, plain) for path, _name, ext, plain in entries if ext == b".slf"]
    aom_items = [(path, dbc_codec.parse_aom(plain)) for path, _name, ext, plain in entries if ext == b".aom"]
    if len(slf_items) != 1:
        raise ValueError(f"Expected exactly one .slf entry, found {len(slf_items)}")
    if len(aom_items) != 1:
        raise ValueError(f"Expected exactly one details.aom entry, found {len(aom_items)}")
    slf_path, slf_raw = slf_items[0]
    aom_path, aom = aom_items[0]
    if aom["handler"] != SHORTLIST_HANDLER:
        raise ValueError(f"Not a player shortlist handler: {aom['handler']!r}")

    return {
        "kind": "shortlist",
        "handler": SHORTLIST_HANDLER,
        "title": info["title"].decode("utf-8", "replace"),
        "magic": info["magic"].decode(),
        "comp_mode": info["comp_mode"],
        "slf_name": slf_path.decode("utf-8", "replace"),
        "slf_path_hex": slf_path.hex(),
        "slf": parse_slf(slf_raw),
        "aom_path_hex": aom_path.hex(),
        "aom": aom,
        "container": {
            "hdr_u64": struct.unpack_from("<Q", info["data"], 17)[0],
            "tree": _export_node(info["tree"], plain_by_path),
        },
    }


def _import_node(node, replacements, prefix=b"", replaced=None):
    if replaced is None:
        replaced = set()
    files = []
    for item in node["files"]:
        name = bytes.fromhex(item["name_hex"])
        ext = bytes.fromhex(item["ext_hex"])
        path = (prefix + b"/" + name + ext) if prefix else (name + ext)
        if path in replacements:
            plain = replacements[path]
            replaced.add(path)
        else:
            plain = bytes.fromhex(item["plain_hex"])
        files.append((name, ext, plain, item["t1"], item["t2"]))
    subfolders = []
    for sub in node["subfolders"]:
        sub_name = bytes.fromhex(sub["name_hex"])
        sub_prefix = (prefix + b"/" + sub_name) if prefix else sub_name
        subfolders.append(_import_node(sub, replacements, sub_prefix, replaced))
    return {
        "name": bytes.fromhex(node["name_hex"]),
        "files": files,
        "subfolders": subfolders,
    }


def pack_shortlist_fmf(bundle, out_path, mode=None):
    """Pack a shortlist JSON export, preserving all original container entries."""
    if not is_shortlist_bundle(bundle):
        raise ValueError("JSON is not a PLAYER_SHORTLIST_TYPE_HANDLER shortlist")
    if bundle.get("handler") != SHORTLIST_HANDLER:
        raise ValueError(f"Unsupported shortlist handler: {bundle.get('handler')!r}")
    slf_bytes = encode_slf(bundle["slf"])
    aom_bytes = dbc_codec.encode_aom(bundle["aom"])
    replacements = {
        bytes.fromhex(bundle["slf_path_hex"]): slf_bytes,
        bytes.fromhex(bundle["aom_path_hex"]): aom_bytes,
    }
    replaced = set()
    tree = _import_node(bundle["container"]["tree"], replacements, replaced=replaced)
    missing = set(replacements) - replaced
    if missing:
        names = ", ".join(sorted(path.decode("utf-8", "replace") for path in missing))
        raise ValueError(f"Shortlist container entries not found: {names}")
    if "title" in bundle:
        tree["name"] = bundle["title"].encode("utf-8")

    if mode is None:
        magic = bundle["magic"].encode("ascii")
        comp_mode = bundle["comp_mode"]
    else:
        magic, comp_mode = fmf_pack._parse_mode(mode)
    fmf_bytes = fmf_pack.build_fmf_from_tree(
        tree,
        magic=magic,
        comp_mode=comp_mode,
        hdr_u64=bundle["container"].get("hdr_u64", 0x11),
    )
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "wb") as f:
        f.write(fmf_bytes)
    return {
        "out_path": out_path,
        "fmf_size": len(fmf_bytes),
        "slf_size": len(slf_bytes),
        "aom_size": len(aom_bytes),
        "players": len(bundle["slf"]["uids"]),
    }


def inspect_shortlist_fmf(fmf_path, limit=30):
    """Return a bounded UID summary suitable for CLI and MCP callers."""
    bundle = extract_shortlist_fmf(fmf_path)
    uids = bundle["slf"]["uids"]
    shown = max(0, limit)
    return {
        "ok": True,
        "kind": "shortlist",
        "handler": bundle["handler"],
        "title": bundle["title"],
        "author": bundle["aom"].get("author", ""),
        "name": bundle["slf"]["name"],
        "db_id": bundle["slf"]["db_id"],
        "total_players": len(uids),
        "sample_uids": uids[:shown],
        "truncated": len(uids) > shown,
    }


def cmd_inspect(fmf_path, limit=30):
    """Print shortlist metadata and up to ``limit`` player unique ids."""
    summary = inspect_shortlist_fmf(fmf_path, limit=limit)
    print(f"Archive: {summary['title']}")
    print(
        f"AOM: title={summary['title']!r} author={summary['author']!r} "
        f"handler={summary['handler']!r}"
    )
    print(
        f"Shortlist: {summary['name']!r}, db_id={summary['db_id']}, "
        f"players={summary['total_players']}"
    )
    print(f"UIDs (showing {len(summary['sample_uids'])} of {summary['total_players']}):")
    for index, uid in enumerate(summary["sample_uids"]):
        print(f"  [{index:4d}] db_id={summary['db_id']} unique_id={uid}")
