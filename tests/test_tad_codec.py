"""Tests for the generic FM27 .dat (tad./tadc/summary) container reader."""
import os
import struct
import sys
import unittest
import zstandard as z

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "tools"))

import fm27_db_index
import tad_codec


class TestTadCodec(unittest.TestCase):
    def test_tad_embedded_fmf_and_zstd(self):
        nested = b"\x02\x01fmf." + b"X" * 40
        hdr = b"\x03\x01tad." + b"\xa0\x0f\xae\x0e" + struct.pack("<H", 12)
        info = tad_codec.parse_dat_bytes(hdr + nested)
        self.assertEqual(info["variant"], "tad.")
        self.assertEqual(info["kind"], "nested_fmf")
        self.assertEqual(info["payload"], nested)

        blob = b"hello tad payload" * 100
        comp = z.ZstdCompressor().compress(blob)
        info2 = tad_codec.parse_dat_bytes(hdr + comp)
        self.assertEqual(info2["kind"], "zstd")
        self.assertEqual(info2["payload"], blob)

    def test_tadc_zstd_and_summary_variant(self):
        blob = b"history rows" * 50
        comp = z.ZstdCompressor().compress(blob)
        hdr = b"\x03\x01tadc" + struct.pack("<H", 3)
        info = tad_codec.parse_dat_bytes(hdr + comp)
        self.assertEqual(info["variant"], "tadc")
        self.assertEqual(info["flags"], 3)
        self.assertEqual(info["payload"], blob)

        summary = b"\x03\x01tad." + b"\x03\x00\x06\x00\x00\x00\xff\xff\xff\xff" + b"PAYLOAD"
        sinfo = tad_codec.parse_dat_bytes(summary)
        self.assertEqual(sinfo["variant"], "tad.summary")
        self.assertEqual(sinfo["kind"], "summary")
        self.assertEqual(sinfo["summary_count"], 6)
        self.assertEqual(sinfo["payload_offset"], 12)
        self.assertEqual(sinfo["payload"], b"\xff\xff\xff\xffPAYLOAD")

    def test_corrupt_inputs_raise(self):
        with self.assertRaises(tad_codec.DatFormatError):
            tad_codec.parse_dat_bytes(b"not a dat file")
        with self.assertRaises(tad_codec.DatFormatError):
            tad_codec.parse_dat_bytes(b"\x03\x01tad." + b"\x99\x99" + b"\x00" * 12)

    def test_official_dat_headers_when_installed(self):
        db_dir = fm27_db_index.DEFAULT_DB_DIR
        names = [
            "basic_people_db.dat", "client_db.dat", "lang_db.dat", "lang_db_general.dat",
            "non_pl_hist_dt.dat", "non_pl_hist_id.dat", "non_pl_hist_index.dat",
            "people_db.dat", "pl_hist_dt.dat", "pl_hist_id.dat", "pl_hist_index.dat",
            "server_db.dat", "summary.dat",
        ]
        present = [n for n in names if os.path.isfile(os.path.join(db_dir, n))]
        if not present:
            self.skipTest("official FM27 .dat files not installed")
        for name in present:
            with self.subTest(dat=name):
                info = tad_codec.parse_dat(os.path.join(db_dir, name), max_payload_bytes=0)
                self.assertIn(info["variant"], ("tad.", "tadc", "tad.summary"))
                self.assertIn(info["kind"], ("nested_fmf", "zstd", "zstd-skipped", "summary", "raw"))


if __name__ == "__main__":
    unittest.main()
