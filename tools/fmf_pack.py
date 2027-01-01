"""Pack, repack, and natively verify FM27 .fmf (afe. / fmf.) archives.

Verified 2026-11-29:
- FM27 .fmf entries do NOT have a hidden-key 32-byte MAC trailer.
- Each encrypted (`afe.`) entry chunk is simply:
      u32(16) + u32(16) + random_key(16) + random_iv(16) + AES-128-CTR(data)
  where `data` is the raw entry bytes (`comp_mode=0`, matching official
  Editor 27 output), zstd(raw) (`comp_mode=3`, matching FM Scout archives), or
  concatenated 4 KiB zstd frames + optional trailing zstd skippable metadata
  frame (`comp_mode=4`, official ``fonts.fmf`` / ``languages.fmf``).
- Unencrypted (`fmf.`) archives store raw (or zstd) entry bytes directly.
"""
import argparse
import json
import os
import re
import secrets
import struct
import subprocess
import sys
import tempfile
import zlib
import zstandard as z
from Crypto.Cipher import AES

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fmf_decrypt

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_ENGINE_ROOT = os.environ.get(
    "FM27_ENGINE_ROOT",
    os.path.join(REPO_ROOT, "_research", "tactics_release", "engine"),
)
DEFAULT_SIM_EXE = os.environ.get(
    "FM27_SIM_EXE",
    os.path.join(DEFAULT_ENGINE_ROOT, "fm27_native", "steam_27_1_1", "FM27Simulator.exe"),
)
DEFAULT_GAME_ROOT = os.environ.get(
    "FM27_GAME_ROOT",
    r"C:\Program Files (x86)\Steam\steamapps\common\Football Manager 27",
)
DEFAULT_DLL_SHA256 = "4781439443abfb4b8197de03f1bed5b76063c862d014cfe01c5f54d83c9875ee"


def _pack_str(s: bytes) -> bytes:
    return struct.pack("<I", len(s)) + s


_MODE4_FRAME_CHUNK = 4096
_SKIPPABLE_MAGIC_RE = re.compile(rb"[\x50-\x5f]\x2a\x4d\x18")


def _trailing_skippable_frame(chunk: bytes) -> bytes:
    """Return the trailing zstd skippable metadata frame of a comp_mode=4 entry, if any."""
    for match in _SKIPPABLE_MAGIC_RE.finditer(chunk):
        off = match.start()
        if off + 8 <= len(chunk):
            size = struct.unpack_from("<I", chunk, off + 4)[0]
            if off + 8 + size == len(chunk):
                return chunk[off:]
    return b""


def encode_entry(plain: bytes, encrypted: bool = True, comp_mode: int = 0,
                 key: bytes = None, iv: bytes = None,
                 mode4_tail: bytes = b"") -> bytes:
    """Encode a single entry into its archive payload chunk."""
    if comp_mode == 3:
        body = z.ZstdCompressor(level=3).compress(plain)
    elif comp_mode == 4:
        # Official Editor 27 comp_mode=4: concatenated zstd frames (4 KiB
        # source chunks) optionally followed by an opaque skippable frame.
        cctx = z.ZstdCompressor(level=3)
        if plain:
            body = b"".join(
                cctx.compress(plain[i:i + _MODE4_FRAME_CHUNK])
                for i in range(0, len(plain), _MODE4_FRAME_CHUNK)
            )
        else:
            body = cctx.compress(b"")
        if mode4_tail:
            body += mode4_tail
    elif comp_mode == 0:
        body = plain
    else:
        raise ValueError(f"unsupported comp_mode: {comp_mode}")

    if not encrypted:
        return body

    if key is None:
        key = secrets.token_bytes(16)
    if iv is None:
        iv = secrets.token_bytes(16)
    if len(key) != 16 or len(iv) != 16:
        raise ValueError("AES-128 key and IV must be 16 bytes each")

    ct = AES.new(
        key, AES.MODE_CTR, nonce=b"",
        initial_value=int.from_bytes(iv, "big"),
    ).encrypt(body)
    return struct.pack("<II", 16, 16) + key + iv + ct


def _encode_tree_node(node: dict, payload: bytearray, toc: bytearray,
                      encrypted: bool, comp_mode: int, entry_secrets=None,
                      entry_tails=None, prefix: bytes = b""):
    """Recursively encode a folder tree node `{name, files, subfolders}` into payload & TOC."""
    toc += _pack_str(node["name"])
    files = node.get("files", [])
    toc += struct.pack("<I", len(files))
    for name, ext, plain, t1, t2 in files:
        rel = len(payload)
        rel_path = (prefix + b"/" + name + ext) if prefix else (name + ext)
        key, iv = (entry_secrets or {}).get(rel_path, (None, None))
        mode4_tail = (entry_tails or {}).get(rel_path, b"")
        chunk = encode_entry(
            plain, encrypted=encrypted, comp_mode=comp_mode, key=key, iv=iv,
            mode4_tail=mode4_tail,
        )
        payload += chunk
        toc += _pack_str(name) + _pack_str(ext) + struct.pack(
            "<5Q", rel, len(chunk), len(plain), t1, t2
        )
    subfolders = node.get("subfolders", [])
    toc += struct.pack("<I", len(subfolders))
    for sub in subfolders:
        sub_prefix = (prefix + b"/" + sub["name"]) if prefix else sub["name"]
        _encode_tree_node(
            sub, payload, toc, encrypted=encrypted, comp_mode=comp_mode,
            entry_secrets=entry_secrets, entry_tails=entry_tails,
            prefix=sub_prefix,
        )


def build_fmf_from_tree(root_node: dict, magic: bytes = b"afe.", comp_mode: int = 0,
                        hdr_u64: int = 0x11, layout: str = "direct-zstd",
                        entry_secrets=None, entry_tails=None) -> bytes:
    """Build an FM27 or reverse-engineered legacy .fmf from a folder tree.

    ``entry_secrets`` maps relative file paths to their original (key, IV),
    allowing deterministic legacy repacks. ``entry_tails`` maps relative file
    paths to opaque comp_mode=4 trailing zstd skippable frames preserved from
    an official archive. Neither affects the FM27 default.
    """
    if magic not in (b"afe.", b"fmf."):
        raise ValueError(f"magic must be b'afe.' or b'fmf.', got {magic!r}")
    if layout not in ("direct-zstd", "legacy-sized-zstd", "legacy-zlib"):
        raise ValueError(f"unsupported FMF TOC layout: {layout!r}")
    encrypted = magic == b"afe."

    payload = bytearray()
    toc = bytearray()
    _encode_tree_node(
        root_node, payload, toc, encrypted=encrypted, comp_mode=comp_mode,
        entry_secrets=entry_secrets, entry_tails=entry_tails,
    )

    if layout == "legacy-zlib":
        toc_z = zlib.compress(bytes(toc))
        version = b"\x07\x00\x00"
    else:
        toc_z = z.ZstdCompressor(level=3).compress(bytes(toc))
        version = b"\x08\x00\x00"
    if layout == "legacy-sized-zstd":
        toc_z = struct.pack("<I", len(toc_z)) + toc_z
    hdr = (
        b"\x02\x01" + magic + version
        + struct.pack("<QQB", 17 + len(payload), hdr_u64, comp_mode)
    )
    assert len(hdr) == 26
    trailer = b"\x02\x01fmf." + version + toc_z
    return hdr + bytes(payload) + trailer


def build_fmf(title: bytes, top_entries, folder_entries,
              magic: bytes = b"afe.", comp_mode: int = 0,
              hdr_u64: int = 0x11, entry_tails=None) -> bytes:
    """Build a complete FM27 .fmf container.

    top_entries:    [(name_bytes, ext_bytes, plain_bytes, t1, t2), ...]
    folder_entries: [(folder_name_bytes, [(name, ext, plain, t1, t2), ...]), ...]
    """
    root_node = {
        "name": title,
        "files": list(top_entries),
        "subfolders": [
            {"name": fname, "files": list(items), "subfolders": []}
            for fname, items in folder_entries
        ],
    }
    return build_fmf_from_tree(
        root_node, magic=magic, comp_mode=comp_mode, hdr_u64=hdr_u64,
        entry_tails=entry_tails,
    )


def repack_fmf(in_path: str, out_path: str, replacements: dict = None,
               magic: bytes = b"afe.", comp_mode: int = 0,
               rename_jpg_to_image: bool = False) -> dict:
    """Decrypt all entries of `in_path`, apply optional replacements, and write `out_path`.

    Preserves arbitrary recursive folder trees. `replacements` maps entry relative path
    (e.g. '_data/details.aom', 'nested/dir/foo.xml', or 'foo.dbc') -> new bytes.
    """
    replacements = replacements or {}
    info = fmf_decrypt.parse_archive(in_path)
    b = info["data"]
    payload = b[26:info["toff"]]
    src_enc = info["magic"] == b"afe."
    src_mode = info["comp_mode"]

    top_out_summary = []
    folder_out_summary = []
    entry_secrets = {}
    entry_tails = {}

    def _convert_node(node: dict, prefix: bytes = b"") -> dict:
        out_files = []
        for name, ext, rel, span, raw, t1, t2 in node["files"]:
            rel_path_b = (prefix + b"/" + name + ext) if prefix else (name + ext)
            key_name = rel_path_b.decode("utf-8", "replace")
            chunk = payload[rel:rel + span]
            if key_name in replacements:
                pt = replacements[key_name]
            else:
                pt = fmf_decrypt.decrypt_entry(
                    chunk, raw, encrypted=src_enc, comp_mode=src_mode
                )
            out_name = b"image" if (not prefix and rename_jpg_to_image and ext == b".jpg") else name
            out_files.append((out_name, ext, pt, t1, t2))
            out_rel_path = (prefix + b"/" + out_name + ext) if prefix else (out_name + ext)
            if src_enc:
                klen, ivlen = struct.unpack_from("<II", chunk, 0)
                entry_secrets[out_rel_path] = (
                    chunk[8:8 + klen], chunk[8 + klen:8 + klen + ivlen]
                )
            if src_mode == 4 and not src_enc:
                # Preserve the official trailing zstd skippable metadata frame
                # verbatim so repacked mode-4 entries stay metadata-equivalent.
                tail = _trailing_skippable_frame(chunk)
                if tail:
                    entry_tails[out_rel_path] = tail
            if not prefix:
                top_out_summary.append((out_name + ext, pt))
            else:
                folder_out_summary.append((prefix + b"/" + out_name + ext, pt))
        out_subs = []
        for sub in node["subfolders"]:
            sub_prefix = (prefix + b"/" + sub["name"]) if prefix else sub["name"]
            out_subs.append(_convert_node(sub, sub_prefix))
        return {"name": node["name"], "files": out_files, "subfolders": out_subs}

    out_tree = _convert_node(info["tree"])
    preserve_legacy = (
        info.get("layout", "direct-zstd").startswith("legacy-")
        and magic == info["magic"]
        and comp_mode == src_mode
    )
    if preserve_legacy and not replacements and not rename_jpg_to_image:
        # Reuse the original compressed TOC and AES chunks. Some old zstd/zlib
        # producer settings are not reproducible by the local codec version;
        # retaining them is what guarantees byte-for-byte container round-trip.
        out_bytes = b
    elif preserve_legacy:
        out_bytes = build_fmf_from_tree(
            out_tree, magic=magic, comp_mode=comp_mode,
            hdr_u64=struct.unpack("<Q", info["hdr_tail"][:8])[0],
            layout=info["layout"], entry_secrets=entry_secrets,
            entry_tails=entry_tails,
        )
    else:
        out_bytes = build_fmf_from_tree(
            out_tree, magic=magic, comp_mode=comp_mode,
            entry_tails=entry_tails if comp_mode == 4 else None,
        )
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "wb") as f:
        f.write(out_bytes)
    return {
        "out_path": out_path,
        "size": len(out_bytes),
        "top_entries": top_out_summary,
        "folder_entries": folder_out_summary,
    }


def verify_with_simulator(fmf_path: str, expected_raw: bytes = None,
                          expected_details: bytes = None,
                          sim_exe: str = DEFAULT_SIM_EXE) -> dict:
    """Run FM27Simulator.exe on `fmf_path` and verify native acceptance and decryption.

    If the optional external FM27Simulator.exe or local game install is unavailable,
    returns `ok=True, skipped=True` so standalone repo users are never blocked.
    """
    if not sim_exe or not os.path.exists(sim_exe):
        return {
            "ok": True,
            "skipped": True,
            "reason": f"FM27Simulator.exe not found at {sim_exe}",
        }
    if not os.path.exists(DEFAULT_GAME_ROOT):
        return {
            "ok": True,
            "skipped": True,
            "reason": f"FM27 game root not found at {DEFAULT_GAME_ROOT}",
        }
    with tempfile.TemporaryDirectory(prefix="fm27_verify_") as td:
        out_jsonl = os.path.join(td, "sim.jsonl")
        out_raw = os.path.join(td, "raw.bin")
        out_det = os.path.join(td, "details.bin")
        env = {k: v for k, v in os.environ.items() if not k.startswith("FM27_")}
        env.update({
            "FM27_IMPORT_FMF": os.path.abspath(fmf_path),
            "FM27_FMF_AUDIT": "1",
            "FM27_GAME_ROOT": DEFAULT_GAME_ROOT,
            "FM27_EXPECTED_DLL_SHA256": DEFAULT_DLL_SHA256,
            "FM27_ENGINE_ROOT": DEFAULT_ENGINE_ROOT,
            "FM27_FMF_RAW_ENTRY": out_raw,
            "FM27_FMF_DETAILS": out_det,
        })
        proc = subprocess.run(
            [sim_exe, "--output", out_jsonl],
            cwd=os.path.dirname(sim_exe),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        events = []
        if os.path.exists(out_jsonl):
            with open(out_jsonl, encoding="utf-8", errors="replace") as jf:
                for line in jf:
                    line = line.strip()
                    if line:
                        try:
                            events.append(json.loads(line))
                        except json.JSONDecodeError:
                            pass
        fmf_events = [e for e in events if str(e.get("event", "")).startswith("native_fmf_")]
        fmf_open = any(
            e.get("event") == "native_fmf_archive_open" and e.get("folder") is True
            for e in events
        )
        steam_no_pipe = any(
            e.get("event") == "steam_session_cleanup" and e.get("pipe_before") == 0 and e.get("user_before") == 0
            for e in events
        )
        if proc.returncode == 82 and not fmf_events and steam_no_pipe:
            return {
                "ok": True,
                "skipped": True,
                "exit_code": 82,
                "reason": "Steam client is not running (FM27Simulator exit 82 before opening .fmf)",
            }

        raw_bytes = None
        if os.path.exists(out_raw):
            with open(out_raw, "rb") as rf:
                raw_bytes = rf.read()
        det_bytes = None
        if os.path.exists(out_det):
            with open(out_det, "rb") as df:
                det_bytes = df.read()

        ok = fmf_open and proc.returncode != 87
        if expected_raw is not None:
            ok = ok and (raw_bytes == expected_raw)
        if expected_details is not None:
            ok = ok and (det_bytes == expected_details)

        return {
            "ok": ok,
            "exit_code": proc.returncode,
            "fmf_open": fmf_open,
            "raw_len": len(raw_bytes) if raw_bytes is not None else None,
            "det_len": len(det_bytes) if det_bytes is not None else None,
            "raw_match": (raw_bytes == expected_raw) if expected_raw is not None else None,
            "det_match": (det_bytes == expected_details) if expected_details is not None else None,
            "fmf_events": fmf_events,
        }


def _parse_mode(mode_str: str):
    mapping = {
        "afe0": (b"afe.", 0),
        "afe3": (b"afe.", 3),
        "afe4": (b"afe.", 4),
        "fmf0": (b"fmf.", 0),
        "fmf3": (b"fmf.", 3),
        "fmf4": (b"fmf.", 4),
    }
    if mode_str not in mapping:
        raise ValueError(f"unknown mode {mode_str!r}, choose from {list(mapping)}")
    return mapping[mode_str]


def main():
    ap = argparse.ArgumentParser(description="FM27 .fmf packer and native verifier")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_rep = sub.add_parser("repack", help="Repack an existing .fmf with optional replacements")
    p_rep.add_argument("input", help="Source .fmf path")
    p_rep.add_argument("output", help="Destination .fmf path")
    p_rep.add_argument("--mode", default="afe0", choices=["afe0", "afe3", "afe4", "fmf0", "fmf3", "fmf4"])
    p_rep.add_argument("--replace", action="append", default=[],
                       help="Replace entry: entry_name=local_file (e.g. _data/details.aom=new.aom)")
    p_rep.add_argument("--rename-jpg", action="store_true",
                       help="Rename .jpg entry to 'image' so FM27Simulator dumps the .dbc")
    p_rep.add_argument("--verify", action="store_true", help="Verify output with FM27Simulator")

    p_ver = sub.add_parser("verify", help="Verify an .fmf with FM27Simulator")
    p_ver.add_argument("input", help="Path to .fmf file")

    args = ap.parse_args()
    if args.cmd == "repack":
        repls = {}
        for item in args.replace:
            k, v = item.split("=", 1)
            with open(v, "rb") as rf:
                repls[k] = rf.read()
        magic, comp_mode = _parse_mode(args.mode)
        res = repack_fmf(
            args.input, args.output, replacements=repls,
            magic=magic, comp_mode=comp_mode, rename_jpg_to_image=args.rename_jpg,
        )
        print(f"Wrote {res['out_path']} ({res['size']} bytes, mode={args.mode})")
        if args.verify:
            exp_det = next(
                (pt for name, pt in res["folder_entries"] if name == b"_data/details.aom"),
                None,
            )
            exp_raw = None
            if args.rename_jpg:
                exp_raw = next(
                    (pt for name, pt in res["top_entries"] if name.endswith(b".dbc")),
                    None,
                )
            vres = verify_with_simulator(args.output, expected_raw=exp_raw, expected_details=exp_det)
            print(json.dumps(vres, indent=2))
            sys.exit(0 if vres["ok"] else 1)
    elif args.cmd == "verify":
        vres = verify_with_simulator(args.input)
        print(json.dumps(vres, indent=2))
        sys.exit(0 if vres["ok"] else 1)


if __name__ == "__main__":
    main()
