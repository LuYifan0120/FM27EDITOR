"""Generate FM27 UCL rule packages from a working `rlgr + fles` template.

FM27 does not have a standalone continental rule group: UCL rules live inside a
nation rule group (`rlgr` + `fles`).  This module clones a verified template and
changes only the package metadata, preserving the template's binary rule data.
"""
import argparse
import copy
import os
import struct
import sys

import dbc_codec

DEFAULT_TEMPLATE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "work", "ai_eval", "_ref_noreg", "ChampionsLeagueNoLimit.fmf",
)


def _patch_aom_metadata(raw: bytes, title: str, author: str = None) -> bytes | None:
    """Replace AOM title (and optionally author), preserving mid26 and unknown binary tail."""
    if len(raw) < 12 or raw[:6] != b"\x03\x01moa.":
        return None
    o = 8
    h_len = struct.unpack_from("<I", raw, o)[0]
    o += 4 + h_len
    if o + 4 > len(raw):
        return None
    t_len = struct.unpack_from("<I", raw, o)[0]
    t_start = o
    o += 4
    if o + t_len > len(raw):
        return None
    o += t_len
    new_title = title.encode("utf-8")
    if author is None:
        return raw[:t_start] + struct.pack("<I", len(new_title)) + new_title + raw[o:]
    if o + 26 + 4 > len(raw):
        return raw[:t_start] + struct.pack("<I", len(new_title)) + new_title + raw[o:]
    mid26 = raw[o:o + 26]
    o += 26
    a_len = struct.unpack_from("<I", raw, o)[0]
    o += 4
    if o + a_len > len(raw):
        return raw[:t_start] + struct.pack("<I", len(new_title)) + new_title + raw[t_start + 4 + t_len:]
    tail = raw[o + a_len:]
    new_author = author.encode("utf-8")
    return (
        raw[:t_start]
        + struct.pack("<I", len(new_title)) + new_title
        + mid26
        + struct.pack("<I", len(new_author)) + new_author
        + tail
    )


def _patch_aom_title(raw: bytes, title: str) -> bytes | None:
    """Replace only the AOM title, preserving the unknown binary tail."""
    return _patch_aom_metadata(raw, title, author=None)


def _fmap(fields):
    return {f["tag"]: f for f in fields}


def _uid(value):
    if isinstance(value, dict):
        value = value.get("value")
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict) and item.get("tag") == "comp":
                val = item.get("value")
                return val[0] if isinstance(val, list) else val
        return value[0] if value and isinstance(value[0], int) else None
    return value


def _find_ucl_record(meta, comp_uid):
    for item in meta["fles"]["value"]:
        d = _fmap(item["value"])
        if d.get("ftye", {}).get("value") == 1 and _uid(d.get("comp", {}).get("value")) == comp_uid:
            return item
    raise ValueError(f"template has no UCL comp record for uid {comp_uid}")


def _rehost(bundle, host_path, comp_uid=1301394):
    """Replace the template's host nation/leagues with another valid package."""
    host = dbc_codec.extract_fmf_docs(host_path)
    tm = _fmap(bundle["dbc"]["meta"])
    hm = _fmap(host["dbc"]["meta"])
    ts = _fmap(bundle["dbc"]["summary"])
    hs = _fmap(host["dbc"]["summary"])
    ucl = copy.deepcopy(_find_ucl_record(tm, comp_uid))
    host_rlgr = copy.deepcopy(hm["rlgr"])
    nation_raw = next(x["value"] for x in host_rlgr["value"] if x["tag"] == "nati")
    nation = _uid(nation_raw)
    tm["rlgr"]["value"] = host_rlgr["value"]
    tm["fles"]["value"] = copy.deepcopy(hm["fles"]["value"]) + [ucl]
    if "rlgr" in ts and "rlgr" in hs:
        ts["rlgr"]["value"] = copy.deepcopy(hs["rlgr"]["value"])
    for change in bundle["dbc"]["changes"]:
        fields = change.get("value", change) if isinstance(change, dict) else change
        if not isinstance(fields, list):
            continue
        for field in fields:
            if not isinstance(field, dict) or field.get("tag") != "nwvl":
                continue
            if field.get("type") != dbc_codec.TYPE_RECORD or not isinstance(field.get("value"), list):
                continue
            if not any(isinstance(p, dict) and p.get("tag") == "Nnat" for p in field["value"]):
                continue
            for part in field["value"]:
                if not isinstance(part, dict):
                    continue
                if part.get("tag") == "Nnat":
                    part["value"] = [nation, nation]
                elif part.get("tag") == "DBID":
                    part["type"], part["value"] = dbc_codec.compact_int_typed(nation)
    return nation


def build_from_template(template_path: str, out_path: str,
                        title: str, author: str = "FM27AI",
                        description: str = None, mode: str = "afe0",
                        host_package: str = None) -> dict:
    """Clone a working UCL template and optionally rebind it to a host package."""
    bundle = dbc_codec.extract_fmf_docs(template_path)
    desc = description or title
    for f in bundle["dbc"]["summary"] + bundle["dbc"]["meta"]:
        if f["tag"] == "desc":
            f["type"] = dbc_codec.TYPE_STRING
            f["value"] = desc
        elif f["tag"] == "auth":
            f["type"] = dbc_codec.TYPE_STRING
            f["value"] = author
    host_nation = None
    if host_package:
        if not os.path.isfile(host_package):
            raise FileNotFoundError(host_package)
        host_nation = _rehost(bundle, host_package)
    bundle["title"] = title
    aom = bundle.get("aom") or {}
    raw = bytes.fromhex(aom["raw_hex"]) if aom.get("raw_hex") else None
    patched = _patch_aom_metadata(raw, title, author=author) if raw else None
    if patched is not None:
        aom["raw_hex"] = patched.hex()
        aom["title"] = title
        aom["author"] = author
    res = dbc_codec.pack_from_lossless_json(bundle, out_path, mode=mode)
    res.update({"title": title, "author": author, "description": desc,
                "template": template_path, "host_nation": host_nation})
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description="Generate FM27 UCL package from a working rlgr+fles template")
    ap.add_argument("template", nargs="?", default=DEFAULT_TEMPLATE)
    ap.add_argument("out")
    ap.add_argument("--title", required=True)
    ap.add_argument("--author", default="FM27AI")
    ap.add_argument("--description", default=None)
    ap.add_argument("--host-package", default=None,
                    help="package containing the host nation rlgr/fles (e.g. cn_pyramid.fmf)")
    ap.add_argument("--mode", default="afe0", choices=["afe0", "afe3", "fmf0", "fmf3"])
    args = ap.parse_args(argv)
    if not os.path.isfile(args.template):
        print(f"fm27: error: template not found: {args.template}", file=sys.stderr)
        return 1
    res = build_from_template(args.template, args.out, args.title,
                              author=args.author, description=args.description,
                              mode=args.mode, host_package=args.host_package)
    print(f"Built {res['out_path']} ({res['fmf_size']}B, dbc={res['dbc_size']}B, aom={res['aom_size']}B)")
    return 0


if __name__ == "__main__":
    sys.exit(main())