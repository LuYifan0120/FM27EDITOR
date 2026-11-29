"""End-to-end automated test suite for FM27EDITOR.

Runs cleanly with zero external game dependencies for container/codec/builder tests,
and automatically executes additional DB-index / schema tests when local indexes exist.

Usage:
    python -m unittest discover -s tests -v
"""
import json
import os
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "tools"))

import dbc_codec
import fm27_db_index
import fm27_rules
import fmf_decrypt
import fmf_pack

EXAMPLES_DIR = os.path.join(REPO_ROOT, "examples")
HAS_SQLITE = os.path.exists(fm27_db_index.DEFAULT_SQLITE_PATH)


class TestFMFContainer(unittest.TestCase):
    def test_all_four_pack_modes_and_directory_preservation(self):
        with tempfile.TemporaryDirectory() as td:
            sample_dbc = b"\x03\x01cbd.\x06\x00\x00" + b"payload-demo-" * 40
            sample_aom = dbc_codec.encode_aom({
                "title": "UnitTest Archive",
                "author": "Tester",
            })
            for mode_name in ("afe0", "afe3", "fmf0", "fmf3"):
                magic, cm = fmf_pack._parse_mode(mode_name)
                blob = fmf_pack.build_fmf(
                    title=b"UnitTest Archive",
                    top_entries=[(b"UnitTest Archive", b".dbc", sample_dbc, 1700000000, 1700000000)],
                    folder_entries=[(b"_data", [(b"details", b".aom", sample_aom, 1700000000, 1700000000)])],
                    magic=magic,
                    comp_mode=cm,
                )
                fmf_path = os.path.join(td, f"out_{mode_name}.fmf")
                with open(fmf_path, "wb") as f:
                    f.write(blob)

                # Verify subdirectory preservation (NOT flattened into _data_details.aom!)
                ext_dir = os.path.join(td, f"ext_{mode_name}")
                fmf_decrypt.extract_archive(fmf_path, ext_dir, flat=False, quiet=True)
                with open(os.path.join(ext_dir, "UnitTest Archive.dbc"), "rb") as f:
                    self.assertEqual(f.read(), sample_dbc)
                with open(os.path.join(ext_dir, "_data", "details.aom"), "rb") as f:
                    self.assertEqual(f.read(), sample_aom)


class TestDBCCodec(unittest.TestCase):
    def test_compact_signed_int_boundaries(self):
        # Editor 27 real-machine verified rule: 0x11 is SIGNED int8 (-128..127), 0x12 is SIGNED int16
        self.assertEqual(dbc_codec.compact_int_typed(-95), (dbc_codec.TYPE_U8, (-95) & 0xFF))
        self.assertEqual(dbc_codec.compact_int_typed(-1), (dbc_codec.TYPE_U8, 0xFF))
        self.assertEqual(dbc_codec.compact_int_typed(127), (dbc_codec.TYPE_U8, 127))
        self.assertEqual(dbc_codec.compact_int_typed(128), (dbc_codec.TYPE_U16, 128))
        self.assertEqual(dbc_codec.compact_int_typed(195), (dbc_codec.TYPE_U16, 195))
        self.assertEqual(dbc_codec.compact_int_typed(32767), (dbc_codec.TYPE_U16, 32767))
        self.assertEqual(dbc_codec.compact_int_typed(500000000), (dbc_codec.TYPE_I32, 500000000))

    def test_fm_date_roundtrip_leap_and_common_years(self):
        for iso in ("1900-01-01", "2000-02-29", "2009-08-08", "2024-12-31", "2026-07-01", "2027-05-29"):
            raw = dbc_codec.encode_fm_date(iso)
            dec = dbc_codec.decode_fm_date(raw)
            self.assertEqual(dec["iso"], iso)

    def test_examples_lossless_roundtrip(self):
        for fn in ("test_all_db_features.fmf", "ai_league_rules.fmf", "csl_cross_year.fmf"):
            fp = os.path.join(EXAMPLES_DIR, fn)
            bundle = dbc_codec.extract_fmf_docs(fp)
            raw1 = dbc_codec.encode_dbc_raw(bundle["dbc"])
            doc2 = dbc_codec.parse_dbc_raw(raw1)
            raw2 = dbc_codec.encode_dbc_raw(doc2)
            self.assertEqual(raw1, raw2, f"Lossless .dbc roundtrip failed on {fn}")
            aom1 = dbc_codec.encode_aom(bundle["aom"])
            aom2 = dbc_codec.encode_aom(dbc_codec.parse_aom(aom1))
            self.assertEqual(aom1, aom2, f"Lossless .aom roundtrip failed on {fn}")

    def test_complete_entity_builders_no_db_needed(self):
        pb = dbc_codec.PatchBuilder("Unit Test Complete Entities")
        db_id, uid = pb.create_player(
            first_name="Test", second_name="Striker", dob="2008-05-01",
            nation_id=110, club_id=1736, ca=120, pa=-95,
            ethnicity="东亚", skin_tone=6, hair_colour="黑色", hair_length="短",
            body_type="偏瘦健壮", height=182, birth_city_id=128046,
            second_nations=[796], contract_type="全职", wage=20000,
            squad_number=19, squad_status="一线队",
            positions={"ST": 20, "AMR": 17},
            attributes={"PDfn": 17},
            traits=["推射死角", "反越位"],
        )
        pb.add_player_home_grown(db_id, uid, home_grown_clubs=[{"club_id": 1736, "type": 1}],
                                 home_grown_nations=[{"nation_id": 110, "type": 1}])
        pb.create_staff(first_name="Coach", second_name="Lee", dob="1980-03-10",
                        nation_id=110, club_id=1736, role="主教练", ca=155, pa=170)
        pb.create_stadium(name="AI Arena", city_id=128046, capacity=65000)
        pb.create_club(name="Shanghai AI FC", nation_id=110, city_id=128046, reputation=7500)
        pb.remove_record("Person", 123456)

        with tempfile.TemporaryDirectory() as td:
            out_fmf = os.path.join(td, "entities.fmf")
            res = pb.write_fmf(out_fmf)
            self.assertGreater(res["changes"], 115)
            # Lossless JSON export -> import roundtrip
            bundle = dbc_codec.extract_fmf_docs(out_fmf)
            out_fmf2 = os.path.join(td, "entities_repacked.fmf")
            dbc_codec.pack_from_lossless_json(bundle, out_fmf2)
            b2 = dbc_codec.extract_fmf_docs(out_fmf2)
            self.assertEqual(len(b2["dbc"]["changes"]), len(bundle["dbc"]["changes"]))


class TestLeagueRulesAndValidator(unittest.TestCase):
    def test_example_rule_files_pass_rule_tester(self):
        for fn in ("ai_league_rules.fmf", "csl_cross_year.fmf"):
            fp = os.path.join(EXAMPLES_DIR, fn)
            res = fm27_rules.test_rules(fp, run_simulator=False)
            self.assertTrue(res["ok"], f"Rule tester failed on {fn}: {res['errors']}")
            self.assertEqual(len(res["errors"]), 0)

    def test_rule_tester_catches_broken_rules(self):
        bundle = dbc_codec.extract_fmf_docs(os.path.join(EXAMPLES_DIR, "ai_league_rules.fmf"))
        doc = bundle["dbc"]
        fles = {f["tag"]: f for f in doc["meta"]}["fles"]["value"]
        # Deliberately remove tems + invert stage type + break promotion balance
        csl_s0 = {f["tag"]: f for f in fles[1]["value"]}["stgs"]["value"][0]["value"]
        csl_s0[:] = [f for f in csl_s0 if f["tag"] != "tems"]
        for f in csl_s0:
            if f["tag"] == "type":
                f["value"] = 0
        cl1_s0 = {f["tag"]: f for f in fles[2]["value"]}["stgs"]["value"][0]["value"]
        for f in cl1_s0:
            if f["tag"] == "prmr":
                for pf in f["value"]:
                    if pf["tag"] == "nrpl":
                        pf["value"] = 0

        with tempfile.TemporaryDirectory() as td:
            broken = os.path.join(td, "broken.fmf")
            dbc_codec.pack_from_lossless_json(bundle, broken)
            res = fm27_rules.test_rules(broken, run_simulator=False)
            self.assertFalse(res["ok"])
            self.assertGreaterEqual(len(res["errors"]), 3)

    @unittest.skipUnless(HAS_SQLITE, "Local SQLite entity index not built")
    def test_rebuild_all_example_specs_from_json(self):
        with tempfile.TemporaryDirectory() as td:
            # 1. DB spec
            with open(os.path.join(EXAMPLES_DIR, "test_all_db_features.json"), encoding="utf-8") as f:
                db_spec = json.load(f)
            db_out = os.path.join(td, "db.fmf")
            r_db = dbc_codec.build_from_spec(db_spec, db_out)
            self.assertGreater(r_db["changes"], 100)

            # 2. Both league rule specs
            for spec_fn in ("ai_league_rules_spec.json", "csl_cross_year_spec.json"):
                with open(os.path.join(EXAMPLES_DIR, spec_fn), encoding="utf-8") as f:
                    spec = json.load(f)
                out_fmf = os.path.join(td, spec_fn.replace(".json", ".fmf"))
                fm27_rules.build_rules_from_spec(spec, out_fmf)
                tres = fm27_rules.test_rules(out_fmf, run_simulator=False)
                self.assertTrue(tres["ok"], f"{spec_fn} failed rule test: {tres['errors']}")


if __name__ == "__main__":
    unittest.main()
