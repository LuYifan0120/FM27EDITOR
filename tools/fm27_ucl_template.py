"""Generate FM27 UCL rule packages from a working `rlgr + fles` template.

FM27 does not have a standalone continental rule group: UCL rules live inside a
nation rule group (`rlgr` + `fles`).  This module clones a verified template and
changes only the package metadata, preserving the template's binary rule data.
"""
import argparse
import os
import struct
import sys

import dbc_codec

DEFAULT_TEMPLATE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "work", "ai_eval", "_ref_noreg", "ChampionsLeagueNoLimit.fmf",
)


def _patch_aom_title(raw: bytes, title: str) -> bytes | None:
    """Replace only the AOM title, preserving the unknown binary tail."""
    if len(raw) < 8 or raw[:6] != b"\x03\x01moa.":
        return None
    o = 8
    h_len = struct.unpack_from("<I", raw, o)[0]
    o += 4 + h_len
    if o + 4 > len(raw):
        return None
    t_len = struct.unpack_from("<I", raw, o)[0]
    o += 4
    if o + t_len > len(raw):
        return None
    new = title.encode("utf-8")
    return raw[:o - 4] + struct.pack("<I", len(new)) + new + raw[o + t_len:]


def build_from_template(template_path: str, out_path: str,
                        title: str, author: str = "FM27AI",
                        description: str = None, mode: str = "afe0") -> dict:
    """Clone a working UCL template and replace its package metadata."""
    bundle = dbc_codec.extract_fmf_docs(template_path)
    desc = description or title
    for f in bundle["dbc"]["summary"] + bundle["dbc"]["meta"]:
        if f["tag"] == "desc":
            f["type"] = dbc_codec.TYPE_STRING
            f["value"] = desc
        elif f["tag"] == "auth":
            f["type"] = dbc_codec.TYPE_STRING
            f["value"] = author
    bundle["title"] = title
    aom = bundle.get("aom") or {}
    raw = bytes.fromhex(aom["raw_hex"]) if aom.get("raw_hex") else None
    patched = _patch_aom_title(raw, title) if raw else None
    if patched is not None:
        aom["raw_hex"] = patched.hex()
        aom["title"] = title
        aom["author"] = author
    res = dbc_codec.pack_from_lossless_json(bundle, out_path, mode=mode)
    res.update({"title": title, "author": author, "description": desc,
                "template": template_path})
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description="Generate FM27 UCL package from a working rlgr+fles template")
    ap.add_argument("template", nargs="?", default=DEFAULT_TEMPLATE)
    ap.add_argument("out")
    ap.add_argument("--title", required=True)
    ap.add_argument("--author", default="FM27AI")
    ap.add_argument("--description", default=None)
    ap.add_argument("--mode", default="afe0", choices=["afe0", "afe3", "fmf0", "fmf3"])
    args = ap.parse_args(argv)
    if not os.path.isfile(args.template):
        print(f"fm27: error: template not found: {args.template}", file=sys.stderr)
        return 1
    res = build_from_template(args.template, args.out, args.title,
                              author=args.author, description=args.description,
                              mode=args.mode)
    print(f"Built {res['out_path']} ({res['fmf_size']}B, dbc={res['dbc_size']}B, aom={res['aom_size']}B)")
    return 0


if __name__ == "__main__":
    sys.exit(main())