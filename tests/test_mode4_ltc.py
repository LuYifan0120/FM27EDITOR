"""Tests for FM27 comp_mode=4 containers and .ltc language catalogues.

Covers the two formats recovered during the editor.exe reverse-engineering pass
(editor_re/REPORT.md §10.1 / §10.5):
  * comp_mode=4 .fmf entries = concatenated zstd frames + trailing zstd
    skippable metadata frame (no 26-byte prefix).
  * .ltc language catalogues = header + variant string stream + index.
"""
import os
import struct
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "tools"))

import fm27_db_index
import fmf_decrypt
import fmf_pack
import ltc_codec


def _skippable(payload: bytes) -> bytes:
    """Build a zstd skippable frame (magic 0x184D2A5E + u32 size + payload)."""
    return b"\x5e\x2a\x4d\x18" + struct.pack("<I", len(payload)) + payload


def _build_ltc(lang: str, records) -> bytes:
    name_b = lang.encode("utf-8")
    name_block = struct.pack("<I", len(name_b)) + name_b + b"\x00\x00\x00\x00"
    records_bytes = bytearray()
    offsets = []
    first_record_abs = 16 + len(name_block)
    pos = first_record_abs
    for variants in records:
        offsets.append(pos)
        records_bytes.append(len(variants))
        pos += 1
        for text in variants:
            text_b = text.encode("utf-8")
            records_bytes += struct.pack("<I", len(text_b)) + text_b
            pos += 4 + len(text_b)
    area = name_block + bytes(records_bytes)
    strings_area_size = 8 + len(area)
    blob = (
        b"\x03\x01ctl."
        + struct.pack("<H", 16)
        + struct.pack("<I", strings_area_size)
        + b"\x00\x00\x00\x00"
        + area
        + struct.pack("<I", len(records))
    )
    for idx, start in enumerate(offsets):
        blob += struct.pack("<II", 0x10000000 + idx, start - 8)
    blob += b"\x00\x00\x00\x00"
    return blob


class TestCompMode4(unittest.TestCase):
    def test_parse_mode_accepts_mode4(self):
        self.assertEqual(fmf_pack._parse_mode("fmf4"), (b"fmf.", 4))
        self.assertEqual(fmf_pack._parse_mode("afe4"), (b"afe.", 4))

    def test_mode4_build_extract_and_repack_preserves_skippable_tail(self):
        big = bytes(range(256)) * 40  # 10240 bytes -> 3 zstd frames (4096 chunking)
        small = b"hello mode4"
        tail = _skippable(b"opaque-metadata-123")
        tree = {
            "name": b"Mode4Test",
            "files": [
                (b"big", b".bin", big, 1700000000, 1700000000),
                (b"small", b".txt", small, 1700000000, 1700000000),
            ],
            "subfolders": [],
        }
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "m4.fmf")
            with open(src, "wb") as f:
                f.write(fmf_pack.build_fmf_from_tree(
                    tree, magic=b"fmf.", comp_mode=4,
                    entry_tails={b"big.bin": tail},
                ))
            info = fmf_decrypt.parse_archive(src)
            self.assertEqual(info["comp_mode"], 4)
            payload = info["data"][26:info["toff"]]
            chunks = {name + ext: payload[rel:rel + span]
                      for _d, name, ext, rel, span, _raw, _t1, _t2
                      in fmf_decrypt._flatten_tree(info["tree"])}
            self.assertTrue(chunks[b"big.bin"].startswith(b"\x28\xb5\x2f\xfd"))
            self.assertTrue(chunks[b"big.bin"].endswith(tail))
            self.assertEqual(fmf_pack._trailing_skippable_frame(chunks[b"big.bin"]), tail)
            self.assertEqual(fmf_pack._trailing_skippable_frame(chunks[b"small.txt"]), b"")

            ext_dir = os.path.join(td, "ext")
            fmf_decrypt.extract_archive(src, ext_dir, flat=False, quiet=True)
            with open(os.path.join(ext_dir, "big.bin"), "rb") as f:
                self.assertEqual(f.read(), big)
            with open(os.path.join(ext_dir, "small.txt"), "rb") as f:
                self.assertEqual(f.read(), small)

            repacked = os.path.join(td, "repacked.fmf")
            fmf_pack.repack_fmf(
                src, repacked, replacements={"small.txt": b"updated"},
                magic=b"fmf.", comp_mode=4,
            )
            rinfo = fmf_decrypt.parse_archive(repacked)
            rpayload = rinfo["data"][26:rinfo["toff"]]
            rchunks = {name + ext: rpayload[rel:rel + span]
                       for _d, name, ext, rel, span, _raw, _t1, _t2
                       in fmf_decrypt._flatten_tree(rinfo["tree"])}
            self.assertEqual(fmf_pack._trailing_skippable_frame(rchunks[b"big.bin"]), tail)
            rext = os.path.join(td, "rext")
            fmf_decrypt.extract_archive(repacked, rext, flat=False, quiet=True)
            with open(os.path.join(rext, "big.bin"), "rb") as f:
                self.assertEqual(f.read(), big)
            with open(os.path.join(rext, "small.txt"), "rb") as f:
                self.assertEqual(f.read(), b"updated")

    def test_official_editor_mode4_archives_when_installed(self):
        root = fm27_db_index.detect_fm27_paths().get("editor_root")
        if not root:
            self.skipTest("Official Editor 27 not installed")
        for rel in ("shared/data/shared/fonts.fmf", "shared/data/shared/languages.fmf"):
            path = os.path.join(root, rel)
            if not os.path.isfile(path):
                self.skipTest(f"missing official archive: {path}")
            info = fmf_decrypt.parse_archive(path)
            self.assertEqual(info["comp_mode"], 4)
            payload = info["data"][26:info["toff"]]
            entries = list(fmf_decrypt._flatten_tree(info["tree"]))
            self.assertGreater(len(entries), 0)
            ltc_sample = None
            for _d, name, ext, rel_off, span, raw, _t1, _t2 in entries:
                chunk = payload[rel_off:rel_off + span]
                plain = fmf_decrypt.decrypt_entry(
                    chunk, raw, encrypted=False, comp_mode=4
                )
                self.assertEqual(len(plain), raw)
                self.assertTrue(fmf_pack._trailing_skippable_frame(chunk))
                if name == b"english":
                    ltc_sample = plain
            if rel.endswith("languages.fmf"):
                self.assertIsNotNone(ltc_sample)
                parsed = ltc_codec.parse_ltc_bytes(ltc_sample)
                self.assertEqual(parsed["language"], "English")
                self.assertEqual(len(parsed["records"]), len(parsed["index"]))
                self.assertGreater(len(parsed["records"]), 40000)


class TestLTCCodec(unittest.TestCase):
    def test_roundtrip_synthetic(self):
        records = [("Hello",), ("One", "Many"), ("Singular", "Dual", "Plural")]
        blob = _build_ltc("Testish", records)
        parsed = ltc_codec.parse_ltc_bytes(blob)
        self.assertEqual(parsed["language"], "Testish")
        self.assertEqual([tuple(r) for r in parsed["records"]], records)
        self.assertEqual(len(parsed["index"]), 3)
        self.assertEqual(ltc_codec.records_by_index(parsed),
                         [list(r) for r in records])
        summary = ltc_codec.summarize_ltc(parsed)
        self.assertEqual(summary["record_count"], 3)
        self.assertEqual(summary["variant_histogram"], {"1": 1, "2": 1, "3": 1})
        self.assertEqual(summary["trailer"], 0)
        self.assertEqual(summary["extra_bytes"], 0)

    def test_extra_section_preserved_and_decoded(self):
        def _extra_pair(a, b):
            aa, bb = a.encode("utf-8"), b.encode("utf-8")
            return struct.pack("<I", len(aa)) + aa + struct.pack("<I", len(bb)) + bb

        extra = (
            struct.pack("<H", 7)
            + b"\x01" + struct.pack("<H", 2)
            + _extra_pair("Het", "Het ")
            + _extra_pair("In het", "In het ")
            + struct.pack("<H", 7)
            + b"\x01" + struct.pack("<H", 1)
            + _extra_pair("de", "de ")
            + b"\x00\x00"  # trailing terminator
        )
        blob = _build_ltc("Extraish", [("Only",)])[:-4] + extra
        parsed = ltc_codec.parse_ltc_bytes(blob)
        self.assertIsNone(parsed["trailer"])
        self.assertEqual(parsed["extra"], extra)
        self.assertEqual(len(parsed["extra_sections"]), 2)
        self.assertEqual(parsed["extra_sections"][0]["section_id"], 7)
        self.assertEqual(parsed["extra_sections"][0]["groups"][0],
                         [["Het", "Het "], ["In het", "In het "]])
        self.assertEqual(parsed["extra_sections"][1]["groups"][0], [["de", "de "]])
        summary = ltc_codec.summarize_ltc(parsed)
        self.assertEqual(summary["extra_section_count"], 2)
        self.assertEqual(summary["extra_pair_count"], 3)

    def test_corrupt_extra_section_raises(self):
        blob = _build_ltc("BadExtra", [("Only",)])[:-4] + b"\x07\x00\x01\x09\x00junk"
        with self.assertRaises(ltc_codec.LtcFormatError):
            ltc_codec.parse_ltc_bytes(blob)

    def test_corrupt_inputs_raise(self):
        good = _build_ltc("Good", [("x",)])
        with self.assertRaises(ltc_codec.LtcFormatError):
            ltc_codec.parse_ltc_bytes(b"not an ltc")
        with self.assertRaises(ltc_codec.LtcFormatError):
            ltc_codec.parse_ltc_bytes(good[:40])
        bad_index = bytearray(good)
        bad_index[-12:-4] = struct.pack("<II", 1, 0xFFFF)  # offset points nowhere
        with self.assertRaises(ltc_codec.LtcFormatError):
            ltc_codec.parse_ltc_bytes(bytes(bad_index))

    def test_real_ltc_files_when_editor_installed(self):
        root = fm27_db_index.detect_fm27_paths().get("editor_root")
        path = os.path.join(root, "shared/data/shared/languages.fmf") if root else None
        if not path or not os.path.isfile(path):
            self.skipTest("Official Editor 27 languages.fmf not installed")
        info = fmf_decrypt.parse_archive(path)
        payload = info["data"][26:info["toff"]]
        for _d, name, ext, rel, span, raw, _t1, _t2 in fmf_decrypt._flatten_tree(info["tree"]):
            if name != b"chinese":
                continue
            plain = fmf_decrypt.decrypt_entry(
                payload[rel:rel + span], raw, encrypted=False, comp_mode=4
            )
            parsed = ltc_codec.parse_ltc_bytes(plain)
            summary = ltc_codec.summarize_ltc(parsed)
            self.assertEqual(summary["record_count"], summary["index_entries"])
            self.assertGreater(summary["record_count"], 40000)
            self.assertIn("2", summary["variant_histogram"])
            return
        self.fail("chinese.ltc not found in languages.fmf")


if __name__ == "__main__":
    unittest.main()
