"""Synthetic byte-level tests for pre-FM24 FMF containers and DBC dialects."""
import os
import struct
import sys
import tempfile
import unittest
import zlib

import zstandard as z
from Crypto.Cipher import AES

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "tools"))

import dbc_codec
import fmf_decrypt
import fmf_pack


def _pack_str(value):
    return struct.pack("<I", len(value)) + value


def _sample_doc():
    return {
        "summary": [
            {"tag": "vers", "type": dbc_codec.TYPE_U16, "value": 2773},
            {"tag": "desc", "type": dbc_codec.TYPE_STRING, "value": "legacy"},
        ],
        "meta": [],
        "changes": [
            [
                {"tag": "dtty", "type": dbc_codec.TYPE_U8, "value": 4},
                {"tag": "duni", "type": dbc_codec.TYPE_U32, "value": 123456},
            ]
        ],
    }


def _dbc(layout):
    doc = _sample_doc()
    raw = dbc_codec.encode_dbc_raw(doc)
    if layout == "legacy-zlib":
        return b"\x02\x01cbd.\x05\x00\x00" + zlib.compress(b"\x00" + raw)
    if layout == "legacy-sized-zstd":
        comp = z.ZstdCompressor(level=3, write_checksum=False).compress(raw)
        return b"\x03\x01cbd.\x06\x00\x00" + struct.pack("<I", len(comp)) + comp
    raise AssertionError(layout)


def _archive(layout, files=None, toc_extra=b""):
    """Construct the old container directly, without the production builder."""
    if files is None:
        files = [(b"Legacy", b".dbc", _dbc(layout))]
    key = bytes(range(16))
    iv = bytes(range(16, 32))
    payload = bytearray()
    toc = bytearray(_pack_str(b"Legacy Archive"))
    toc += struct.pack("<I", len(files))
    for name, ext, plain in files:
        ct = AES.new(
            key, AES.MODE_CTR, nonce=b"", initial_value=int.from_bytes(iv, "big")
        ).encrypt(plain)
        chunk = struct.pack("<II", 16, 16) + key + iv + ct
        rel = len(payload)
        payload += chunk
        toc += _pack_str(name) + _pack_str(ext)
        toc += struct.pack("<5Q", rel, len(chunk), len(plain), 1700000000, 1700000000)
    toc += struct.pack("<I", 0)  # no subfolders
    toc += toc_extra
    if layout == "legacy-zlib":
        version = b"\x07\x00\x00"
        trailer_payload = zlib.compress(bytes(toc))
    elif layout == "legacy-sized-zstd":
        version = b"\x08\x00\x00"
        toc_z = z.ZstdCompressor(level=3).compress(bytes(toc))
        trailer_payload = struct.pack("<I", len(toc_z)) + toc_z
    else:
        raise AssertionError(layout)
    header = (
        b"\x02\x01afe." + version
        + struct.pack("<QQB", 17 + len(payload), 17, 0)
    )
    trailer = b"\x02\x01fmf." + version + trailer_payload
    return header + bytes(payload) + trailer


class TestLegacyContainers(unittest.TestCase):
    def test_sized_zstd_archive_extract_and_lossless_repack(self):
        original = _archive("legacy-sized-zstd")
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "legacy.fmf")
            same = os.path.join(td, "same.fmf")
            changed = os.path.join(td, "changed.fmf")
            out = os.path.join(td, "out")
            with open(src, "wb") as f:
                f.write(original)
            info = fmf_decrypt.parse_archive(src)
            self.assertEqual(info["layout"], "legacy-sized-zstd")
            self.assertEqual(
                info["toc_prefix"],
                struct.pack("<I", len(original) - info["toc_offset"]),
            )
            self.assertEqual(info["comp_mode"], 0)
            self.assertEqual(info["title"], b"Legacy Archive")
            fmf_decrypt.extract_archive(src, out, quiet=True)
            with open(os.path.join(out, "Legacy.dbc"), "rb") as f:
                extracted = f.read()
            doc = dbc_codec.parse_dbc(extracted)
            self.assertEqual(doc["compression"], "legacy-sized-zstd")
            self.assertEqual(
                doc["compression_prefix_hex"],
                struct.pack("<I", len(extracted) - 13).hex(),
            )

            fmf_pack.repack_fmf(src, same)
            with open(same, "rb") as f:
                self.assertEqual(f.read(), original)

            fmf_pack.repack_fmf(
                src, changed, replacements={"Legacy.dbc": b"replacement"}
            )
            changed_info = fmf_decrypt.parse_archive(changed)
            self.assertEqual(changed_info["layout"], "legacy-sized-zstd")
            self.assertEqual(
                struct.unpack("<I", changed_info["toc_prefix"])[0],
                len(changed_info["data"]) - changed_info["toc_offset"],
            )
            payload = changed_info["data"][26:changed_info["toff"]]
            name, ext, rel, span, raw = changed_info["top_entries"][0][:5]
            self.assertEqual((name, ext), (b"Legacy", b".dbc"))
            self.assertEqual(
                fmf_decrypt.decrypt_entry(payload[rel:rel + span], raw), b"replacement"
            )

    def test_zlib_archive_and_schema5_dbc_raw_roundtrip(self):
        original = _archive("legacy-zlib")
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "fm20.fmf")
            same = os.path.join(td, "same.fmf")
            with open(src, "wb") as f:
                f.write(original)
            info = fmf_decrypt.parse_archive(src)
            self.assertEqual(info["layout"], "legacy-zlib")
            self.assertEqual(info["toc_prefix"], b"")
            payload = info["data"][26:info["toff"]]
            _name, _ext, rel, span, raw = info["top_entries"][0][:5]
            dbc = fmf_decrypt.decrypt_entry(payload[rel:rel + span], raw)
            doc = dbc_codec.parse_dbc(dbc)
            self.assertEqual(doc["compression"], "legacy-zlib")
            self.assertEqual(doc["raw_prefix_hex"], "00")
            expected_raw = b"\x00" + dbc_codec.encode_dbc_raw(_sample_doc())
            self.assertEqual(dbc_codec.encode_dbc_raw(doc), expected_raw)
            reparsed = dbc_codec.parse_dbc(dbc_codec.encode_dbc(doc))
            self.assertEqual(dbc_codec.encode_dbc_raw(reparsed), expected_raw)
            fmf_pack.repack_fmf(src, same)
            with open(same, "rb") as f:
                self.assertEqual(f.read(), original)

    def test_multiframe_sized_zstd_dbc_roundtrip(self):
        source = _sample_doc()
        source["summary"][1]["value"] = "x" * 200000
        expected_raw = dbc_codec.encode_dbc_raw(source)
        split = 131072
        chunks = []
        for start in (0, split):
            frame = z.ZstdCompressor(level=3, write_checksum=False).compress(
                expected_raw[start:start + split]
            )
            chunks.append(struct.pack("<I", len(frame)) + frame)
        encoded = b"\x03\x01cbd.\x06\x00\x00" + b"".join(chunks)
        doc = dbc_codec.parse_dbc(encoded)
        self.assertEqual(dbc_codec.encode_dbc_raw(doc), expected_raw)
        # Re-encoding may choose one frame, but the decoded TLV stays exact.
        reparsed = dbc_codec.parse_dbc(dbc_codec.encode_dbc(doc))
        self.assertEqual(dbc_codec.encode_dbc_raw(reparsed), expected_raw)

        bad_size = bytearray(encoded)
        struct.pack_into("<I", bad_size, 9, 1)
        with self.assertRaisesRegex(ValueError, "frame|compressed"):
            dbc_codec.parse_dbc(bytes(bad_size))

    def test_unknown_truncated_and_trailing_variants_fail_closed(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "bad.fmf")
            good = _archive("legacy-sized-zstd")
            unknown = good[:-4] + b"NOPE"
            with open(path, "wb") as f:
                f.write(unknown)
            with self.assertRaisesRegex(ValueError, "invalid compressed"):
                fmf_decrypt.parse_archive(path)

            valid_direct = fmf_pack.build_fmf(
                b"bad", [(b"x", b".bin", b"x", 0, 0)], []
            )
            # Keep the outer structure but replace the TOC frame signature.
            toff = 9 + struct.unpack_from("<Q", valid_direct, 9)[0]
            with open(path, "wb") as f:
                f.write(valid_direct[:toff + 9] + b"unknown-toc")
            with self.assertRaisesRegex(ValueError, "unsupported FM archive TOC"):
                fmf_decrypt.parse_archive(path)

            trailing = _archive("legacy-zlib", toc_extra=b"trailing")
            with open(path, "wb") as f:
                f.write(trailing)
            with self.assertRaisesRegex(ValueError, "unconsumed bytes"):
                fmf_decrypt.parse_archive(path)

        with self.assertRaisesRegex(ValueError, "compression variant"):
            dbc_codec.parse_dbc(b"\x03\x01cbd.\x06\x00\x00NOPE")
        with self.assertRaisesRegex(ValueError, "zero prefix"):
            dbc_codec.parse_dbc_raw(b"\x01\x00\x00\x00", legacy_prefix=True)
        bad_zlib = b"\x02\x01cbd.\x05\x00\x00" + zlib.compress(b"abc") + b"tail"
        with self.assertRaisesRegex(ValueError, "trailing data"):
            dbc_codec.parse_dbc(bad_zlib)

    def test_fm27_four_modes_and_examples_have_no_regression(self):
        with tempfile.TemporaryDirectory() as td:
            for mode in ("afe0", "afe3", "fmf0", "fmf3"):
                magic, comp_mode = fmf_pack._parse_mode(mode)
                blob = fmf_pack.build_fmf(
                    b"FM27", [(b"entry", b".bin", b"payload" * 20, 1, 2)], [],
                    magic=magic, comp_mode=comp_mode,
                )
                path = os.path.join(td, mode + ".fmf")
                with open(path, "wb") as f:
                    f.write(blob)
                info = fmf_decrypt.parse_archive(path)
                self.assertEqual(info["layout"], "direct-zstd")
                self.assertEqual(info["toc_prefix"], b"")
                self.assertEqual(info["comp_mode"], comp_mode)
                payload = info["data"][26:info["toff"]]
                _name, _ext, rel, span, raw = info["top_entries"][0][:5]
                self.assertEqual(
                    fmf_decrypt.decrypt_entry(
                        payload[rel:rel + span], raw,
                        encrypted=magic == b"afe.", comp_mode=comp_mode,
                    ),
                    b"payload" * 20,
                )

        examples = os.path.join(REPO_ROOT, "examples")
        checked = 0
        for filename in sorted(os.listdir(examples)):
            if not filename.endswith(".fmf"):
                continue
            info = fmf_decrypt.parse_archive(os.path.join(examples, filename))
            self.assertEqual(info["layout"], "direct-zstd")
            payload = info["data"][26:info["toff"]]
            for item in fmf_decrypt._flatten_tree(info["tree"]):
                _dir, name, ext, rel, span, raw, _t1, _t2 = item
                if ext != b".dbc":
                    continue
                dbc = fmf_decrypt.decrypt_entry(
                    payload[rel:rel + span], raw,
                    encrypted=info["magic"] == b"afe.", comp_mode=info["comp_mode"],
                )
                self.assertEqual(dbc[:9], dbc_codec.DBC_MAGIC)
                raw_tlv = z.ZstdDecompressor().decompressobj().decompress(dbc[9:])
                self.assertEqual(
                    dbc_codec.encode_dbc_raw(dbc_codec.parse_dbc_raw(raw_tlv)), raw_tlv
                )
                checked += 1
        self.assertEqual(checked, 3)


if __name__ == "__main__":
    unittest.main()
