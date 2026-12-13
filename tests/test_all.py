"""End-to-end automated test suite for FM27EDITOR.

Runs cleanly with zero external game dependencies for container/codec/builder tests,
and automatically executes additional DB-index / schema tests when local indexes exist.

Usage:
    python -m unittest discover -s tests -v
"""
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "tools"))

import dbc_codec
import fm27_db_catalog
import fm27_db_index
import fm27_db_verify
import fm27_rules
import fm27_schema
import fm27_ucl_template
import fm27_validate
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

    def test_zero_multi_and_nested_folder_tree_repack(self):
        with tempfile.TemporaryDirectory() as td:
            # 1. Zero-folder and multi-folder archives (regression test for TOC sub_count layout)
            for label, folders in [
                ("zero", []),
                ("two", [
                    (b"alpha", [(b"one", b".txt", b"hello-1", 1700000000, 1700000000)]),
                    (b"beta", [(b"two", b".txt", b"hello-2", 1700000000, 1700000000)]),
                ]),
            ]:
                blob = fmf_pack.build_fmf(
                    title=b"MultiFolder",
                    top_entries=[(b"root", b".bin", b"root-bytes", 1700000000, 1700000000)],
                    folder_entries=folders,
                    magic=b"afe.",
                    comp_mode=0,
                )
                fp = os.path.join(td, f"{label}.fmf")
                with open(fp, "wb") as f:
                    f.write(blob)
                ext = os.path.join(td, f"ext_{label}")
                fmf_decrypt.extract_archive(fp, ext, flat=False, quiet=True)
                with open(os.path.join(ext, "root.bin"), "rb") as f:
                    self.assertEqual(f.read(), b"root-bytes")
                for fname, items in folders:
                    for name, ext_b, plain, _, _ in items:
                        with open(os.path.join(ext, fname.decode(), (name + ext_b).decode()), "rb") as f:
                            self.assertEqual(f.read(), plain)

            # 2. Deeply nested folder tree preserved across repack_fmf with replacement
            tree = {
                "name": b"NestedTree",
                "files": [(b"top", b".dat", b"TOP", 1700000000, 1700000000)],
                "subfolders": [
                    {
                        "name": b"lvl1",
                        "files": [(b"a", b".xml", b"<a/>", 1700000000, 1700000000)],
                        "subfolders": [
                            {
                                "name": b"lvl2",
                                "files": [(b"b", b".xml", b"<b/>", 1700000000, 1700000000)],
                                "subfolders": [],
                            }
                        ],
                    }
                ],
            }
            src_fmf = os.path.join(td, "nested.fmf")
            rep_fmf = os.path.join(td, "nested_repacked.fmf")
            with open(src_fmf, "wb") as f:
                f.write(fmf_pack.build_fmf_from_tree(tree, magic=b"fmf.", comp_mode=3))
            fmf_pack.repack_fmf(
                src_fmf,
                rep_fmf,
                replacements={"lvl1/lvl2/b.xml": b"<b updated='1'/>"},
                magic=b"afe.",
                comp_mode=3,
            )
            ext_rep = os.path.join(td, "ext_nested")
            fmf_decrypt.extract_archive(rep_fmf, ext_rep, flat=False, quiet=True)
            with open(os.path.join(ext_rep, "lvl1", "a.xml"), "rb") as f:
                self.assertEqual(f.read(), b"<a/>")
            with open(os.path.join(ext_rep, "lvl1", "lvl2", "b.xml"), "rb") as f:
                self.assertEqual(f.read(), b"<b updated='1'/>")


class TestDBCCodec(unittest.TestCase):
    def test_compact_signed_int_boundaries(self):
        # Editor 27 real-machine verified rule: 0x11 is SIGNED int8 (-128..127), 0x12 is SIGNED int16
        self.assertEqual(dbc_codec.compact_int_typed(-95), (dbc_codec.TYPE_U8, -95))
        self.assertEqual(dbc_codec.compact_int_typed(-1), (dbc_codec.TYPE_U8, -1))
        self.assertEqual(dbc_codec.compact_int_typed(127), (dbc_codec.TYPE_U8, 127))
        self.assertEqual(dbc_codec.compact_int_typed(128), (dbc_codec.TYPE_U16, 128))
        self.assertEqual(dbc_codec.compact_int_typed(195), (dbc_codec.TYPE_U16, 195))
        self.assertEqual(dbc_codec.compact_int_typed(32767), (dbc_codec.TYPE_U16, 32767))
        self.assertEqual(dbc_codec.compact_int_typed(500000000), (dbc_codec.TYPE_I32, 500000000))

    def test_u8_u16_are_decoded_signed(self):
        fields = [
            {"tag": "i8  ", "type": dbc_codec.TYPE_U8, "flag": 1, "value": -1},
            {"tag": "i8b ", "type": dbc_codec.TYPE_U8, "flag": 1, "value": -128},
            {"tag": "i16 ", "type": dbc_codec.TYPE_U16, "flag": 1, "value": -32768},
            {"tag": "i16b", "type": dbc_codec.TYPE_U16, "flag": 1, "value": 32767},
        ]
        doc = {"summary": fields, "meta": [], "changes": []}
        raw = dbc_codec.encode_dbc_raw(doc)
        parsed = dbc_codec.parse_dbc_raw(raw)
        self.assertEqual([f["value"] for f in parsed["summary"]], [-1, -128, -32768, 32767])
        self.assertEqual(dbc_codec.encode_dbc_raw(parsed), raw)

    def test_encode_dbc_rejects_non_9_byte_header(self):
        doc = {"header_hex": "03016362642e0400", "summary": [], "meta": [], "changes": []}
        with self.assertRaises(ValueError):
            dbc_codec.encode_dbc(doc)

    def test_aom_parse_preserves_raw_bytes(self):
        raw = dbc_codec.encode_aom({
            "header_hex": dbc_codec.AOM_MAGIC.hex(),
            "handler": dbc_codec.DEFAULT_HANDLER,
            "title": "AOM Test",
            "mid26_hex": "00" * 26,
            "author": "tester",
            "tail_hex": "",
        })
        parsed = dbc_codec.parse_aom(raw)
        parsed["title"] = "Changed"
        self.assertEqual(dbc_codec.encode_aom(parsed), raw)

    def test_rule_group_extra_int_types(self):
        fields = [
            {"tag": "id32", "type": dbc_codec.TYPE_ID32_ALT, "flag": 1, "value": 0x12345678},
            {"tag": "id24", "type": dbc_codec.TYPE_U24, "flag": 1, "value": 0x123456},
        ]
        doc = {"summary": fields, "meta": [], "changes": []}
        raw = dbc_codec.encode_dbc_raw(doc)
        parsed = dbc_codec.parse_dbc_raw(raw)
        self.assertEqual([f["value"] for f in parsed["summary"]], [0x12345678, 0x123456])
        self.assertEqual(dbc_codec.encode_dbc_raw(parsed), raw)

    def test_community_type13_int8_lossless_roundtrip(self):
        # Byte-level synthetic replica of FM26-converted/community-editor metadata:
        # comp=11 is 0x13 + one byte; lvdo=-1 is 0x13 ff, not a two-byte int16.
        raw = (
            b"\x00\x00\x00\x00"  # empty summary record
            b"\x01\x00\x00\x00vlvd\x01\x0b\x01\x00\x00\x00"
            b"\x01\x0a\x02\x00\x00\x00pmoc\x01\x13\x0b"
            b"frev\x01\x0b\x02\x00\x00\x00"
            b"\x01\x1a\x06\x00\x00\x0027.0.0"
            b"\x01\x1a\x06\x00\x00\x0027.0.0"
            b"\x01\x00\x00\x00"  # one change
            b"\x01\x00\x00\x00odvl\x01\x13\xff"
        )
        doc = dbc_codec.parse_dbc_raw(raw)
        versioned_comp = doc["meta"][0]["value"][0]["value"]
        self.assertEqual(versioned_comp[0]["value"], 11)
        self.assertEqual([x["value"] for x in versioned_comp[1]["value"]], ["27.0.0", "27.0.0"])
        self.assertEqual(doc["changes"][0][0]["value"], -1)
        self.assertEqual(dbc_codec.encode_dbc_raw(doc), raw)

    def test_community_type13_truncated_value_is_rejected(self):
        truncated = b"\x01\x00\x00\x00odvl\x01\x13"
        with self.assertRaises(struct.error):
            dbc_codec.parse_dbc_raw(truncated)
        with self.assertRaises(struct.error):
            dbc_codec.parse_dbc_raw(truncated + b"\xff")

    def test_community_type14_int16_and_i32_dchc_lossless_roundtrip(self):
        # Daveincid realism dialect: I32 dchc=240 and nati=752 as 0x14 f0 02.
        # The following updy record proves that the 2-byte nati read is aligned.
        raw = (
            b"\x01\x00\x00\x00chcd\x01\x01\xf0\x00\x00\x00"
            b"\x01\x00\x00\x00self\x01\x0b\x01\x00\x00\x00"
            b"\x01\x0a\x02\x00\x00\x00itan\x01\x14\xf0\x02"
            b"ydpu\x01\x0a\x00\x00\x00\x00"
            b"\x00\x00\x00\x00"
        )
        doc = dbc_codec.parse_dbc_raw(raw)
        self.assertEqual((doc["summary"][0]["type"], doc["summary"][0]["value"]), (dbc_codec.TYPE_I32, 240))
        nation_record = doc["meta"][0]["value"][0]["value"]
        self.assertEqual((nation_record[0]["type"], nation_record[0]["value"]), (0x14, 752))
        self.assertEqual(nation_record[1]["tag"], "updy")
        self.assertEqual(dbc_codec.encode_dbc_raw(doc), raw)

    def test_community_i32_dchc_and_type14_truncated_values_are_rejected(self):
        truncated_dchc = b"\x01\x00\x00\x00chcd\x01\x01\xf0\x00\x00"
        with self.assertRaises(struct.error):
            dbc_codec.parse_dbc_raw(truncated_dchc)
        truncated_nati = b"\x01\x00\x00\x00itan\x01\x14\xf0"
        with self.assertRaises(struct.error):
            dbc_codec.parse_dbc_raw(truncated_nati)

    def test_explicit_i16_spec_still_uses_two_byte_type(self):
        value_type, value = dbc_codec._resolve_typed_value("i16", 1000)
        self.assertEqual((value_type, value), (dbc_codec.TYPE_U16, 1000))
        doc = {"summary": [{"tag": "test", "type": value_type, "value": value}], "meta": [], "changes": []}
        raw = dbc_codec.encode_dbc_raw(doc)
        self.assertEqual(raw[10:12], b"\xe8\x03")
        self.assertEqual(dbc_codec.parse_dbc_raw(raw)["summary"][0]["value"], 1000)
        self.assertEqual(dbc_codec._resolve_typed_value("i64", 1000), (dbc_codec.TYPE_U64, 1000))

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

    def test_loans_future_transfers_kits_affiliations_rivals_relations_history_languages(self):
        spec = {
            "title": "Unit Test Extended DB Features",
            "author": "FM27Tester",
            "loans": [
                {
                    "uid": 2000100001,
                    "club_id": 680,
                    "start_date": "2026-07-01",
                    "end_date": "2027-06-30",
                    "wage_pct": 60,
                    "monthly_fee": 150000,
                    "fee_to_buy": 25000000,
                    "can_recall": True,
                    "squad_number": 21,
                },
                {
                    "uid": 2000100002,
                    "club_id": None,  # Cancel existing loan
                },
            ],
            "future_transfers": [
                {
                    "uid": 2000100003,
                    "club_id": 1736,
                    "transfer_date": "2027-01-01",
                    "fee": 12000000,
                    "wage": 85000,
                    "contract_expiry": "2031-06-30",
                    "next_sale_pct": 15,
                }
            ],
            "club_kits": [
                {
                    "club_id": 1736,
                    "kit_slot": "home",
                    "part": "shirt",
                    "kit_style": 12,
                    "fg_color": "#CC0000",
                    "bg_color": "#FFFFFF",
                    "outline_color": "#FFD700",
                    "number_color": "#FFFFFF",
                },
                {
                    "club_id": 1736,
                    "kit_slot": "gk_home",
                    "part": "shirt",
                    "kit_style": 4,
                    "fg_color": "#00AA44",
                    "bg_color": "#002211",
                },
            ],
            "club_affiliations": [
                {
                    "club_id": 1736,
                    "affiliated_club_id": 1737,
                    "is_main_club": True,
                    "type": 2,
                    "yearly_fee": 250000,
                    "players_on_loan": True,
                    "first_option": True,
                    "play_friendlies": True,
                    "start_date": "2026-07-01",
                }
            ],
            "club_rivals": [
                {
                    "club_id": 1736,
                    "rival_club_id": 1738,
                    "level": 95,
                    "no_transfers": True,
                }
            ],
            "person_relations": [
                {"uid": 2000100001, "kind": "favourite_club", "target_id": 1736, "level": 90},
                {"uid": 2000100001, "kind": "disliked_club", "target_id": 1738, "level": 80},
                {"uid": 2000100001, "kind": "favourite_person", "target_id": 2000100003, "level": 85, "permanent": True},
                {"uid": 2000100001, "kind": "disliked_person", "target_id": 2000100002, "level": 60},
            ],
            "playing_history": [
                {
                    "uid": 2000100001,
                    "year": 2025,
                    "club_id": 1736,
                    "comp_id": 130930,
                    "apps": 28,
                    "goals": 14,
                    "on_loan": False,
                    "transfer_fee": 0,
                },
                {
                    "uid": 2000100001,
                    "year": 2024,
                    "club_id": 1737,
                    "comp_id": 130931,
                    "apps": 22,
                    "goals": 9,
                    "on_loan": True,
                },
            ],
            "person_languages": [
                {"uid": 2000100001, "lang_id": 1000002, "proficiency": 20},
                {"uid": 2000100001, "lang_id": 8, "proficiency": 15},
            ],
        }
        with tempfile.TemporaryDirectory() as td:
            out_fmf = os.path.join(td, "extended_db.fmf")
            res = dbc_codec.build_from_spec(spec, out_fmf)
            self.assertGreaterEqual(res["changes"], 30)
            bundle = dbc_codec.extract_fmf_docs(out_fmf)
            # Check specific FourCCs were emitted
            prtys = {
                {f["tag"]: f["value"] for f in ch}.get("prty")
                for ch in bundle["dbc"]["changes"]
            }
            for expected_prty in (
                0x50696F6E,  # Pion
                0x504C636C,  # PLcl
                0x5046636C,  # PFcl
                0x546B6F31,  # Tko1
                0x546B6731,  # Tkg1
                0x4361666C,  # Cafl
                0x43727663,  # Crvc
                0x50667663,  # Pfvc
                0x50647363,  # Pdsc
                0x50667670,  # Pfvp
                0x50647370,  # Pdsp
                0x506C6873,  # Plhs
                0x50456C67,  # PElg
            ):
                self.assertIn(expected_prty, prtys, f"Missing expected prty 0x{expected_prty:08x}")
            # Lossless roundtrip
            raw1 = dbc_codec.encode_dbc_raw(bundle["dbc"])
            raw2 = dbc_codec.encode_dbc_raw(dbc_codec.parse_dbc_raw(raw1))
            self.assertEqual(raw1, raw2)

    def test_string_value_types_color_normalization_and_schema_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            # 1. load_schema on missing path must use BUILTIN_TABLES without writing empty stub JSON
            missing_schema = os.path.join(td, "nonexistent_schema.json")
            sc = fm27_schema.load_schema(missing_schema)
            self.assertFalse(os.path.exists(missing_schema))
            self.assertIn("3", sc["tables"])
            self.assertEqual(sc["tables"]["3"], "Club")

            # 2. String value_type, #RRGGBB 6-char color normalization, table aliases, and club_id/nation_id keys
            spec = {
                "title": "Typed Edits and Relations Test",
                "edits": [
                    {"table": "player", "uid": 2000100001, "field": "PCAB", "value": 185, "value_type": "int"},
                    {"table": "comp", "uid": 130930, "field": "crep", "value": 190, "value_type": "u16"},
                    {"table": "national_team", "uid": 110, "field": "NYRt", "value": 175, "value_type": "i32"},
                    {"table": "Club", "uid": 1736, "field": "Ccol", "color": "#CC0000"},
                    {"table": "Person", "uid": 2000100001, "field": "Pdob", "value": "2005-06-15", "value_type": "date"},
                    {"table": "Club", "uid": 1736, "field": "Cnam", "value": "Renamed FC", "value_type": "string"},
                ],
                "create_players": [
                    {
                        "first_name": "Lin",
                        "second_name": "Yu",
                        "dob": "2008-03-04",
                        "nation_id": 110,
                        "club_id": 1736,
                        "home_grown_clubs": [{"club_id": 1736, "type": 1}],
                        "home_grown_nations": [{"nation_id": 110, "type": 1}],
                        "favourite_clubs": [{"club_id": 1736, "level": 90}],
                        "disliked_clubs": [{"club_id": 1738, "level": 75}],
                    }
                ],
            }
            out_fmf = os.path.join(td, "typed.fmf")
            res = dbc_codec.build_from_spec(spec, out_fmf)
            self.assertGreater(res["changes"], 20)
            bundle = dbc_codec.extract_fmf_docs(out_fmf)
            # Verify 6-char #CC0000 normalized to 8-char 4-byte color 'cc0000ff'
            col_change = next(
                {f["tag"]: f for f in ch}
                for ch in bundle["dbc"]["changes"]
                if {f["tag"]: f["value"] for f in ch}.get("prty") == dbc_codec.fourcc_to_u32("Ccol")
            )
            self.assertEqual(col_change["nwvl"]["type"], dbc_codec.TYPE_COLOR)
            self.assertEqual(col_change["nwvl"]["value"], "cc0000ff")
            raw1 = dbc_codec.encode_dbc_raw(bundle["dbc"])
            self.assertEqual(raw1, dbc_codec.encode_dbc_raw(dbc_codec.parse_dbc_raw(raw1)))

            # Invalid hex color must raise ValueError rather than corrupting binary output
            pb = dbc_codec.PatchBuilder("Bad Color")
            with self.assertRaises(ValueError):
                pb.edit_field("Club", 1736, "Ccol", color="#12345")

    def test_lang_db_nations_parser_both_formats(self):
        def _pstr(s: str) -> bytes:
            b = s.encode("utf-8")
            return len(b).to_bytes(4, "little") + b

        hdr = b"\x03\x01tad.\xae\x0e" + (1).to_bytes(4, "little")
        rec_common = (
            (110).to_bytes(4, "little")
            + _pstr("China PR") + b"\xff"
            + _pstr("China") + b"\xff"
            + _pstr("CHN")
            + _pstr("Chinese") + b"\x00"
        )
        # New FM27 build (with nickname + 1B)
        new_blob = hdr + rec_common + _pstr("Team Dragon") + b"\xff"
        self.assertEqual(fm27_db_index._parse_nations(new_blob)[110], ("China PR", "China", "CHN"))
        # Legacy build (without nickname)
        old_blob = hdr + rec_common
        self.assertEqual(fm27_db_index._parse_nations(old_blob)[110], ("China PR", "China", "CHN"))


class TestLeagueRulesAndValidator(unittest.TestCase):
    def test_promotion_playoff_and_sub_divisions_rules(self):
        # 3-tier pyramid:
        #   Tier 0 (CSL 130930): 16 teams, relegates 3
        #   Tier 1 (CL1 130931): 16 teams, auto-promotes 2 + 4-team playoff (+1 = 3!), relegates 2
        #   Tier 2 (CL2 130932): parent chdc with playable North (1002872, 10t, promo 1) + South (1002873, 10t, promo 1)
        spec = {
            "title": "Unit Test Playoff and SubDivisions",
            "nation": 110,
            "season_start": "2026-08-08",
            "season_end": "2027-05-29",
            "season_update_day": "06-20",
            "transfer_windows": [
                {"start": "07-01", "end": "08-31", "deadline_day": True},
                {"start": "01-01", "end": "01-31"},
            ],
            "fixture_rules": [{"max_foreign_starting11": 5, "max_squad_size": 30}],
            "divisions": [
                {
                    "comp": 130930, "level": 0, "teams": 16, "rounds": 2,
                    "relegation_places": 3,
                },
                {
                    "comp": 130931, "level": 1, "teams": 16, "rounds": 2,
                    "promotion_places": 2,
                    "promotion_playoff_teams": 4,
                    "playoff_two_legged_semis": True,
                    "relegation_places": 2,
                },
                {
                    "comp": 130932, "level": 2, "teams": 20, "rounds": 2,
                    "promotion_places": 2,
                    "sub_divisions": [
                        {"comp": 1002872, "teams": 10, "rounds": 2, "promotion_places": 1},
                        {"comp": 1002873, "teams": 10, "rounds": 2, "promotion_places": 1},
                    ],
                },
            ],
        }
        with tempfile.TemporaryDirectory() as td:
            out_fmf = os.path.join(td, "playoff_subdiv.fmf")
            fm27_rules.build_rules_from_spec(spec, out_fmf)
            tres = fm27_rules.test_rules(out_fmf, run_simulator=False)
            self.assertTrue(tres["ok"], f"Playoff/SubDiv rule test failed: {tres['errors']}")
            self.assertEqual(len(tres["errors"]), 0)
            self.assertEqual(len(tres["warnings"]), 0, f"Unexpected warnings: {tres['warnings']}")
            # Verify official Editor 27 promotion playoff layout:
            # Stage 0 uses tppr + prmr(nrpl=2, mnpl=3, mxpl=3); Stage 1 (cup) has no prmr and uses ftac(type=52, lfte=1/6)
            bundle = dbc_codec.extract_fmf_docs(out_fmf)
            fles = {f["tag"]: f for f in bundle["dbc"]["meta"]}["fles"]["value"]
            cl1 = {f["tag"]: f for f in fles[2]["value"]}
            s0 = {f["tag"]: f for f in cl1["stgs"]["value"][0]["value"]}
            s1 = {f["tag"]: f for f in cl1["stgs"]["value"][1]["value"]}
            s0_prmr = {f["tag"]: f["value"] for f in s0["prmr"]["value"]}
            self.assertEqual((s0_prmr["nrpl"], s0_prmr["mnpl"], s0_prmr["mxpl"]), (2, 3, 3))
            self.assertIn("tppr", s0)
            self.assertNotIn("prmr", s1)
            s1_ftac = [{f["tag"]: f["value"] for f in it["value"]} for it in s1["ftac"]["value"]]
            self.assertTrue(any(fa.get("type") == 52 and fa.get("team") == 0 and fa.get("lfte") == 1 for fa in s1_ftac))
            self.assertTrue(any(fa.get("type") == 52 and fa.get("team") == 1 and fa.get("lfte") == 6 for fa in s1_ftac))

            # Parent/child sub-division layout required by Editor 27:
            #   dvlv.nccc on parent, children absent from nation.cmps,
            #   parent ftye=3 + chdc, child prmr.mnpc = total child promotions.
            def _fd(rec):
                return {f["tag"]: f["value"] for f in rec["value"]}

            def _uid(v):
                if isinstance(v, dict):
                    v = v.get("value")
                if isinstance(v, list):
                    for item in v:
                        if isinstance(item, dict) and item.get("tag") == "comp":
                            val = item.get("value")
                            return val[0] if isinstance(val, list) else val
                    if v and isinstance(v[0], int):
                        return v[0]
                return v

            root = _fd(fles[0])
            dvlv = [_fd(it) for it in root["dvlv"]]
            cl2_dvlv = next(d for d in dvlv if _uid(d.get("comp")) == 130932)
            self.assertEqual(cl2_dvlv.get("nccc"), 2)
            cmps_uids = {_uid(_fd(it).get("comp")) for it in root["cmps"]}
            self.assertIn(130932, cmps_uids)
            self.assertNotIn(1002872, cmps_uids)
            self.assertNotIn(1002873, cmps_uids)

            by_uid = {}
            for f in fles[1:]:
                d = _fd(f)
                by_uid[_uid(d.get("comp"))] = d
            parent = by_uid[130932]
            self.assertEqual(parent.get("ftye"), 3)
            self.assertEqual(
                {_uid(_fd(x).get("comp")) for x in parent["chdc"]},
                {1002872, 1002873},
            )
            for kid in (1002872, 1002873):
                kid_s0 = _fd(by_uid[kid]["stgs"][0])
                kid_prmr_raw = kid_s0["prmr"]
                if isinstance(kid_prmr_raw, dict):
                    kid_prmr_raw = kid_prmr_raw["value"]
                kid_prmr = {f["tag"]: f["value"] for f in kid_prmr_raw}
                self.assertEqual(kid_prmr.get("mnpc"), 2)
                self.assertEqual((kid_prmr.get("nrpl"), kid_prmr.get("mnpl"), kid_prmr.get("mxpl")), (1, 1, 1))

            # Lossless roundtrip
            raw1 = dbc_codec.encode_dbc_raw(bundle["dbc"])
            raw2 = dbc_codec.encode_dbc_raw(dbc_codec.parse_dbc_raw(raw1))
            self.assertEqual(raw1, raw2)

    def test_continental_club_and_international_tournaments(self):
        cont_spec = {
            "title": "Unit Test Continental Club Cup",
            "scope": "continent",
            "continent": "Europe",
            "season_start": "2026-09-15",
            "season_end": "2027-05-29",
            "tournaments": [
                {
                    "comp": 1301394,  # UEFA Champions League
                    "teams": 32,
                    "groups": 8,
                    "group_rounds": 2,
                    "knockout_teams": 16,
                    "two_legged_knockout": True,
                }
            ],
        }
        intl_spec = {
            "title": "Unit Test International World Cup",
            "scope": "international",
            "season_start": "2026-06-11",
            "season_end": "2026-07-19",
            "tournaments": [
                {
                    "comp": 1301385,  # FIFA World Cup
                    "teams": 32,
                    "groups": 8,
                    "group_rounds": 1,
                    "knockout_teams": 16,
                    "year_interval": 4,
                    "host_nations": [390, 364, 379],
                    "two_legged_knockout": False,
                }
            ],
            "edits": [
                {"table": "Competition", "uid": 1301385, "field": "crep", "value": 200, "type": "int"},
            ],
        }
        with tempfile.TemporaryDirectory() as td:
            for name, sp in (("cont.fmf", cont_spec), ("intl.fmf", intl_spec)):
                out_fmf = os.path.join(td, name)
                res = fm27_rules.build_rules_from_spec(sp, out_fmf)
                self.assertEqual(res["tournaments"], 1)
                tres = fm27_rules.test_rules(out_fmf, run_simulator=False)
                self.assertTrue(tres["ok"], f"{name} failed rule test: {tres['errors']}")
                self.assertEqual(len(tres["errors"]), 0)
                self.assertEqual(len(tres["warnings"]), 0, f"{name} unexpected warnings: {tres['warnings']}")
                bundle = dbc_codec.extract_fmf_docs(out_fmf)
                meta = {f["tag"]: f for f in bundle["dbc"]["meta"]}
                summary = {f["tag"]: f for f in bundle["dbc"]["summary"]}
                tour = {f["tag"]: f["value"] for f in meta["fles"]["value"][1]["value"]}
                self.assertEqual(tour["bsyr"], 2000)
                self.assertEqual(tour["Cdpc"], [])
                self.assertEqual(tour["styr"], 2026)
                if name == "cont.fmf":
                    self.assertIn("ctrl", summary)
                    ctrl = {f["tag"]: f["value"] for f in meta["ctrl"]["value"]}
                    cnti = {f["tag"]: f["value"] for f in ctrl["cnti"]}
                    self.assertEqual(cnti["cont"], 3)  # Europe
                    self.assertEqual(ctrl["PLgn"], 0)
                    self.assertEqual(ctrl["cpcs"], [])
                else:
                    self.assertIn("inrl", summary)
                    inrl = {f["tag"]: f["value"] for f in meta["inrl"]["value"]}
                    self.assertEqual(inrl["ftye"], 17)
                    self.assertEqual(inrl["Bran"], 1)
                    self.assertNotIn("file", inrl)
                    # Prerequisite `strl` (stadium_rules) must precede `hstn` so official Editor 27 preserves hosts on save
                    tour_tags = [f["tag"] for f in meta["fles"]["value"][1]["value"]]
                    self.assertIn("strl", tour_tags)
                    self.assertEqual(tour["strl"], 9)
                    self.assertLess(tour_tags.index("strl"), tour_tags.index("hstn"))
                    host = {f["tag"]: f["value"] for f in tour["hstn"][0]["value"]}
                    self.assertEqual(host["year"], 2026)
                    self.assertEqual(len(host["natl"]), 3)
                    self.assertEqual(host["nati"][1]["value"], [390, 390])
                raw1 = dbc_codec.encode_dbc_raw(bundle["dbc"])
                raw2 = dbc_codec.encode_dbc_raw(dbc_codec.parse_dbc_raw(raw1))
                self.assertEqual(raw1, raw2)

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

    def test_ucl_template_rehost_and_aom_metadata(self):
        # Build a synthetic rlgr+fles UCL template with nation-ref, club-ref, and scalar DB changes
        host_src = os.path.join(EXAMPLES_DIR, "csl_cross_year.fmf")
        base_bundle = dbc_codec.extract_fmf_docs(host_src)
        meta = {f["tag"]: f for f in base_bundle["dbc"]["meta"]}
        # Change template rlgr nation to 796 (Spain) and append a UCL comp entry (uid=1301394)
        for f in meta["rlgr"]["value"]:
            if f["tag"] == "nati":
                f["value"] = 796
        ucl_rec = {
            "flag": 1,
            "type": dbc_codec.TYPE_RECORD,
            "value": [
                {"tag": "ftye", "type": dbc_codec.TYPE_U8, "value": 1},
                {"tag": "type", "type": dbc_codec.TYPE_U8, "value": 12},
                {"tag": "comp", "type": dbc_codec.TYPE_RECORD, "value": [
                    {"tag": "comp", "type": dbc_codec.TYPE_UID_PAIR, "value": [1301394, 1301394]},
                    {"tag": "DBID", "type": dbc_codec.TYPE_I32, "value": 1301394},
                ]},
                {"tag": "stgs", "type": dbc_codec.TYPE_LIST, "value": []},
            ],
        }
        meta["fles"]["value"].append(ucl_rec)
        # Add 3 different DB change shapes: nation-ref, club-ref, and scalar int
        base_bundle["dbc"]["changes"] = [
            [
                {"tag": "dtty", "type": dbc_codec.TYPE_U8, "value": 1},
                {"tag": "duni", "type": dbc_codec.TYPE_UID_PAIR, "value": [100, 100]},
                {"tag": "prty", "type": dbc_codec.TYPE_U32, "value": dbc_codec.fourcc_to_u32("Pnti")},
                {"tag": "nwvl", "type": dbc_codec.TYPE_RECORD, "value": [
                    {"tag": "Nnat", "type": dbc_codec.TYPE_UID_PAIR, "value": [796, 796]},
                    {"tag": "DBID", "type": dbc_codec.TYPE_U16, "value": 796},
                ]},
            ],
            [
                {"tag": "dtty", "type": dbc_codec.TYPE_U8, "value": 1},
                {"tag": "duni", "type": dbc_codec.TYPE_UID_PAIR, "value": [100, 100]},
                {"tag": "prty", "type": dbc_codec.TYPE_U32, "value": dbc_codec.fourcc_to_u32("Pcti")},
                {"tag": "nwvl", "type": dbc_codec.TYPE_RECORD, "value": [
                    {"tag": "Ttea", "type": dbc_codec.TYPE_UID_PAIR, "value": [1736, 1736]},
                    {"tag": "DBID", "type": dbc_codec.TYPE_U16, "value": 1736},
                ]},
            ],
            [
                {"tag": "dtty", "type": dbc_codec.TYPE_U8, "value": 3},
                {"tag": "duni", "type": dbc_codec.TYPE_UID_PAIR, "value": [1736, 1736]},
                {"tag": "prty", "type": dbc_codec.TYPE_U32, "value": dbc_codec.fourcc_to_u32("Crep")},
                {"tag": "nwvl", "type": dbc_codec.TYPE_U16, "value": 9500},
            ],
        ]
        # Give AOM a custom tail to verify binary tail preservation
        custom_aom = dbc_codec.encode_aom({
            "header_hex": dbc_codec.AOM_MAGIC.hex(),
            "handler": dbc_codec.DEFAULT_HANDLER,
            "title": "Old UCL Template",
            "mid26_hex": "11" * 26,
            "author": "OldAuthor",
            "tail_hex": "deadbeef0102",
        })
        base_bundle["aom"] = dbc_codec.parse_aom(custom_aom)

        with tempfile.TemporaryDirectory() as td:
            tpl_fmf = os.path.join(td, "tpl_ucl.fmf")
            out_fmf = os.path.join(td, "rehosted_ucl.fmf")
            dbc_codec.pack_from_lossless_json(base_bundle, tpl_fmf)
            res = fm27_ucl_template.build_from_template(
                tpl_fmf, out_fmf, title="UCL Rehosted CN", author="NewAuthor", host_package=host_src
            )
            self.assertEqual(res["host_nation"], 110)

            out_bundle = dbc_codec.extract_fmf_docs(out_fmf)
            self.assertEqual(out_bundle["aom"]["title"], "UCL Rehosted CN")
            self.assertEqual(out_bundle["aom"]["author"], "NewAuthor")
            self.assertEqual(out_bundle["aom"]["mid26_hex"], "11" * 26)
            self.assertEqual(out_bundle["aom"]["tail_hex"], "deadbeef0102")

            # Nation change updated to 110; club change & scalar change preserved untouched
            ch0_nw = {f["tag"]: f["value"] for f in out_bundle["dbc"]["changes"][0]}["nwvl"]
            ch1_nw = {f["tag"]: f["value"] for f in out_bundle["dbc"]["changes"][1]}["nwvl"]
            ch2_nw = {f["tag"]: f["value"] for f in out_bundle["dbc"]["changes"][2]}["nwvl"]
            self.assertEqual({p["tag"]: p["value"] for p in ch0_nw}["Nnat"], [110, 110])
            self.assertEqual({p["tag"]: p["value"] for p in ch0_nw}["DBID"], 110)
            self.assertEqual({p["tag"]: p["value"] for p in ch1_nw}["Ttea"], [1736, 1736])
            self.assertEqual({p["tag"]: p["value"] for p in ch1_nw}["DBID"], 1736)
            self.assertEqual(ch2_nw, 9500)

            raw1 = dbc_codec.encode_dbc_raw(out_bundle["dbc"])
            self.assertEqual(raw1, dbc_codec.encode_dbc_raw(dbc_codec.parse_dbc_raw(raw1)))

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


class TestAIIntegrationAndMCP(unittest.TestCase):
    def test_json_schemas_and_skill_exist_and_cover_examples(self):
        if REPO_ROOT not in sys.path:
            sys.path.insert(0, REPO_ROOT)
        import mcp_server

        skill_md = os.path.join(REPO_ROOT, "skills", "fm27-editor", "SKILL.md")
        self.assertTrue(os.path.isfile(skill_md))
        self.assertTrue(os.path.isfile(os.path.join(REPO_ROOT, "CLAUDE.md")))

        db_sc = mcp_server.tool_get_json_schema("db_patch")
        rl_sc = mcp_server.tool_get_json_schema("league_rules")
        self.assertTrue(db_sc["ok"] and rl_sc["ok"])
        db_props = set(db_sc["schema"]["properties"].keys())
        rl_props = set(rl_sc["schema"]["properties"].keys())

        with open(os.path.join(EXAMPLES_DIR, "test_all_db_features.json"), encoding="utf-8") as f:
            ex_db = json.load(f)
        self.assertTrue(set(ex_db.keys()).issubset(db_props), f"Undocumented DB keys: {set(ex_db.keys()) - db_props}")

        for fn in ("ai_league_rules_spec.json", "csl_cross_year_spec.json"):
            with open(os.path.join(EXAMPLES_DIR, fn), encoding="utf-8") as f:
                ex_rl = json.load(f)
            self.assertTrue(set(ex_rl.keys()).issubset(rl_props), f"Undocumented rule keys in {fn}: {set(ex_rl.keys()) - rl_props}")

    def test_mcp_tool_handlers_end_to_end(self):
        if REPO_ROOT not in sys.path:
            sys.path.insert(0, REPO_ROOT)
        import mcp_server

        doc = mcp_server.tool_doctor()
        self.assertTrue(doc["ok"])
        self.assertIn("dependencies", doc)

        with tempfile.TemporaryDirectory() as td:
            # 1. Build DB patch via MCP handler
            db_fmf = os.path.join(td, "mcp_db.fmf")
            db_res = mcp_server.tool_build_fmf(
                out_fmf=db_fmf,
                spec={
                    "title": "MCP Unit DB Patch",
                    "edits": [{"table": "Club", "uid": 1736, "field": "Crep", "value": 9000}],
                },
                run_test=True,
                run_simulator=False,
            )
            self.assertTrue(db_res["ok"])
            self.assertEqual(db_res["build"]["kind"], "db_patch")
            self.assertTrue(db_res["test"]["lossless_roundtrip"])

            # 2. Inspect + roundtrip JSON export/import via MCP handlers
            ins = mcp_server.tool_inspect_fmf(db_fmf)
            self.assertTrue(ins["ok"])
            self.assertEqual(ins["total_changes"], 1)

            dump_json = os.path.join(td, "dump.json")
            repacked_fmf = os.path.join(td, "repacked.fmf")
            ex = mcp_server.tool_roundtrip_json("export", db_fmf, dump_json)
            im = mcp_server.tool_roundtrip_json("import", dump_json, repacked_fmf)
            self.assertTrue(ex["ok"] and im["ok"])
            self.assertTrue(mcp_server.tool_test_fmf(repacked_fmf)["ok"])

            # 3. Build International tournament via MCP handler
            intl_fmf = os.path.join(td, "mcp_intl.fmf")
            intl_res = mcp_server.tool_build_fmf(
                out_fmf=intl_fmf,
                spec={
                    "title": "MCP International Cup",
                    "scope": "international",
                    "season_start": "2026-06-11",
                    "season_end": "2026-07-19",
                    "tournaments": [{"comp": 1301385, "teams": 16, "groups": 4, "group_rounds": 1, "knockout_teams": 8}],
                },
                run_test=True,
                run_simulator=False,
            )
            self.assertTrue(intl_res["ok"])
            self.assertEqual(intl_res["build"]["kind"], "rules")
            intl_ins = mcp_server.tool_inspect_fmf(intl_fmf)
            self.assertTrue(intl_ins["has_inrl"])
            self.assertFalse(intl_ins["has_rlgr"])

    def test_spec_validator_mcp_enum_search_and_cli_commands(self):
        if REPO_ROOT not in sys.path:
            sys.path.insert(0, REPO_ROOT)
        import mcp_server

        # 1. All 3 built-in example specs pass schema/semantic validation with 0 errors
        for fn in ("test_all_db_features.json", "ai_league_rules_spec.json", "csl_cross_year_spec.json"):
            res = mcp_server.tool_validate_spec(spec_path=os.path.join(EXAMPLES_DIR, fn), check_db=False)
            self.assertTrue(res["ok"], f"Example spec {fn} failed validation: {res['errors']}")
            self.assertEqual(res["warnings"], [], f"Unexpected warnings in {fn}: {res['warnings']}")
            res_db = mcp_server.tool_validate_spec(spec_path=os.path.join(EXAMPLES_DIR, fn), check_db=True)
            self.assertTrue(res_db["ok"], f"Example spec {fn} failed live DB validation: {res_db['errors']}")

        # 2. Negative validation catches common AI/user mistakes before build
        bad_db = {
            "title": "",
            "typo_key": 123,
            "edits": [{"uid": 1, "field": "BAD_LEN", "value_type": "bogus", "color": "#123"}],
            "create_players": [{"first_name": "A", "second_name": "B", "dob": "2026-02-30", "ca": 250, "pa": -200}],
        }
        v_db = fm27_validate.validate_spec(bad_db)
        self.assertFalse(v_db["ok"])
        self.assertGreaterEqual(len(v_db["errors"]), 6)
        self.assertEqual(len(v_db["warnings"]), 2)

        bad_rules = {
            "title": "Broken Rules",
            "nation": 110,
            "season_start": "2027-06-01",
            "season_end": "2026-08-01",
            "ignored_dates": [{"start": "12-20", "end": "02-10"}],
            "divisions": [
                {"comp": 130930, "level": 0, "teams": 16, "relegation_places": 3},
                {"comp": 130931, "level": 1, "teams": 16, "promotion_places": 1},
            ],
        }
        v_rl = fm27_validate.validate_spec(bad_rules)
        self.assertFalse(v_rl["ok"])
        msgs = " | ".join(e["message"] for e in v_rl["errors"])
        self.assertIn("Cross-New-Year", msgs)
        self.assertIn("Promotion/relegation mismatch", msgs)

        # 3. Verify mcp_server.tool_search_schema matches human-readable enum names (not only codes)
        orig_loader = fm27_rules.load_rules_schema
        try:
            fm27_rules.load_rules_schema = lambda path=fm27_rules.RULE_SCHEMA_JSON: {
                "fields": {},
                "enums": {"sqsr": {"17": "Maximum Foreign Players In Match Squad"}},
            }
            s_res = mcp_server.tool_search_schema("foreign", scope="rules", limit=5)
            self.assertTrue(s_res["ok"])
            self.assertEqual(s_res["rule_enum_total"], 1)
            self.assertEqual(s_res["rule_enums"][0]["matches"][0]["code"], "17")
        finally:
            fm27_rules.load_rules_schema = orig_loader

        # 4. Unified CLI end-to-end (validate, export-json, import-json, test --no-sim)
        cli = os.path.join(REPO_ROOT, "fm27.py")
        with tempfile.TemporaryDirectory() as td:
            p_val = subprocess.run(
                [sys.executable, "-W", "error::ResourceWarning", cli, "validate",
                 os.path.join(EXAMPLES_DIR, "csl_cross_year_spec.json"), "--json"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_val.returncode, 0, p_val.stderr)
            self.assertTrue(json.loads(p_val.stdout)["ok"])

            dump_json = os.path.join(td, "csl_dump.json")
            repacked_fmf = os.path.join(td, "csl_repacked.fmf")
            p_exp = subprocess.run(
                [sys.executable, "-W", "error::ResourceWarning", cli, "export-json",
                 os.path.join(EXAMPLES_DIR, "csl_cross_year.fmf"), dump_json],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_exp.returncode, 0, p_exp.stderr)
            p_imp = subprocess.run(
                [sys.executable, "-W", "error::ResourceWarning", cli, "import-json",
                 dump_json, repacked_fmf, "--mode", "afe3"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_imp.returncode, 0, p_imp.stderr)
            p_tst = subprocess.run(
                [sys.executable, "-W", "error::ResourceWarning", cli, "test", repacked_fmf, "--no-sim", "--json"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_tst.returncode, 0, p_tst.stderr)
            self.assertTrue(json.loads(p_tst.stdout)["offline"]["ok"])

    @unittest.skipUnless(HAS_SQLITE, "Local SQLite entity index not built")
    def test_mcp_find_and_schema_search(self):
        if REPO_ROOT not in sys.path:
            sys.path.insert(0, REPO_ROOT)
        import mcp_server

        f_res = mcp_server.tool_find("club", "曼联", limit=3)
        self.assertTrue(f_res["ok"])
        self.assertGreaterEqual(f_res["count"], 1)

        if fm27_rules.is_full_rules_schema(fm27_rules.load_rules_schema()):
            s_res = mcp_server.tool_search_schema("foreign", scope="rules", limit=5)
            self.assertTrue(s_res["ok"])
            self.assertGreaterEqual(s_res["rule_total"] + s_res["rule_enum_total"], 1)

        if fm27_schema.is_full_schema(fm27_schema.load_schema()):
            s_db = mcp_server.tool_search_schema("finishing", scope="db", entity="player", limit=5)
            self.assertTrue(s_db["ok"])
            self.assertGreaterEqual(s_db["db_total"], 1)


class TestDBPatchVerifierAndCatalog(unittest.TestCase):
    def test_builtin_catalog_and_compiler_guards(self):
        # Built-in catalog exposes core player/club/comp/stadium fields offline without Editor 27
        sc = fm27_schema.load_schema()
        self.assertGreaterEqual(len(sc["fields"]), 130)
        self.assertIn("PDfn", sc["fields"])
        self.assertIn("Ctlv", sc["fields"])
        self.assertIn("NYRt", sc["fields"])
        self.assertEqual(sc["fields"]["NYRt"]["dtty"], 9)

        pb = dbc_codec.PatchBuilder("Compiler Guards Test")
        # 1. Table mismatch guard
        with self.assertRaises(ValueError):
            pb.edit_field("Club", 680, "PCAB", value=195)
        # 2. Case-typo guard
        with self.assertRaises(ValueError):
            pb.edit_field("Person", 2000100001, "pcab", value=180)
        # 3. Range bound guard
        with self.assertRaises(ValueError):
            pb.edit_field("Person", 2000100001, "PCAB", value=250)
        with self.assertRaises(ValueError):
            pb.edit_field("Person", 2000100001, "PDfn", value=25)
        # 4. Auto-coercion for date / color / ref passed via `value`
        pb.edit_field("Person", 2000100001, "Pcex", value="2030-06-30")
        pb.edit_field("Club", 680, "Ccol", value="#AA1122")
        pb.edit_field("Person", 2000100001, "Pcti", value=680)
        ch_types = [
            (dbc_codec.u32_to_fourcc({f["tag"]: f["value"] for f in ch}["prty"]),
             {f["tag"]: f["type"] for f in ch}["nwvl"])
            for ch in pb.changes
        ]
        self.assertEqual(ch_types, [
            ("Pcex", dbc_codec.TYPE_DATE),
            ("Ccol", dbc_codec.TYPE_COLOR),
            ("Pcti", dbc_codec.TYPE_RECORD),
        ])

        # 5. Auto-routing nation NYRt -> National Team (dtty=9), FIFA/ZH positions, optional nation, collision-free UIDs
        spec = {
            "title": "Auto-Route and Position Aliases",
            "edits": [
                {"nation": 110, "field": "NYRt", "value": 170},
            ],
            "transfers": [
                {
                    "uid": 2000100001, "club_id": 680, "join_date": "2026-07-01",
                    "contract_signed": "2026-07-01", "contract_expiry": "2030-06-30",
                    "contract_type": "全职", "wage": 90000, "squad_number": 10, "cancel_loan": True,
                }
            ],
            "create_players": [
                {
                    "first_name": "Alex", "second_name": "Chen", "dob": "2008-01-02",
                    "positions": {"CB": 20, "CDM": 16, "中前卫": 14},
                    "home_grown_clubs": [{"club_id": 680, "type": 2}],
                },
                {
                    "first_name": "Default", "second_name": "Striker", "dob": "2008-04-05",
                },
            ],
            "create_staff": [{"first_name": "Coach", "second_name": "NoNat", "dob": "1982-05-05"}],
            "create_clubs": [{"name": "NoNat FC"}],
        }
        pb2 = dbc_codec.PatchBuilder(spec["title"])
        dbc_codec.apply_spec_to_builder(pb2, spec)
        # NYRt edit must have been routed to National Team (dtty=9), not Nation (10)
        nyrt_ch = next(
            {f["tag"]: f["value"] for f in ch}
            for ch in pb2.changes
            if {f["tag"]: f["value"] for f in ch}.get("prty") == dbc_codec.fourcc_to_u32("NYRt")
        )
        self.assertEqual(nyrt_ch["dtty"], 9)
        # All newly allocated UIDs must be >= 2002200001 (above FM27 2700_fm max UID) and unique
        addr_uids = [
            {f["tag"]: f["value"] for f in {f["tag"]: f["value"] for f in ch}["nwvl"]}["duni"][1]
            for ch in pb2.changes
            if {f["tag"]: f["value"] for f in ch}.get("prty") == dbc_codec.fourcc_to_u32("ADDR")
        ]
        self.assertEqual(len(addr_uids), 4)
        self.assertEqual(len(set(addr_uids)), 4)
        self.assertTrue(all(u >= 2002200001 for u in addr_uids))
        # Phgc must emit hgty=2 explicitly
        phgc_sub_ids = [
            dbc_codec.u32_to_fourcc({f["tag"]: f["value"] for f in {f["tag"]: f["value"] for f in ch}["nwvl"]}["id  "])
            for ch in pb2.changes
            if {f["tag"]: f["value"] for f in ch}.get("prty") == dbc_codec.fourcc_to_u32("Phgc")
            and {f["tag"]: f["value"] for f in {f["tag"]: f["value"] for f in ch}["nwvl"]}.get("lsop") == 1
        ]
        self.assertIn("hgty", phgc_sub_ids)
        # Unknown position must raise ValueError
        with self.assertRaises(ValueError):
            pb2.create_player("Bad", "Pos", "2008-01-01", positions={"QUARTERBACK": 20})

    def test_10_point_db_verifier_positive_and_negative(self):
        if REPO_ROOT not in sys.path:
            sys.path.insert(0, REPO_ROOT)
        import mcp_server

        # 1. Built-in example DB patch passes all 10 semantic checks (including SQLite UIDs if available)
        ex_res = fm27_db_verify.verify_db_patch(
            os.path.join(EXAMPLES_DIR, "test_all_db_features.fmf"),
            check_db_uids=HAS_SQLITE,
            run_simulator=False,
        )
        self.assertTrue(ex_res["ok"], f"Example DB patch failed 10-point verifier: {ex_res['errors']}")
        self.assertEqual(ex_res["errors"], [])
        self.assertEqual(ex_res["warnings"], [])

        # 2. Negative test: intentionally corrupt .dbc records and ensure 10-point verifier catches every defect
        bad_changes = [
            # Wrong table: NYRt on Nation(10) instead of National Team(9)
            [
                {"tag": "dtty", "type": dbc_codec.TYPE_U8, "value": 10},
                {"tag": "duni", "type": dbc_codec.TYPE_UID_PAIR, "value": [110, 110]},
                {"tag": "prty", "type": dbc_codec.TYPE_U32, "value": dbc_codec.fourcc_to_u32("NYRt")},
                {"tag": "nwvl", "type": dbc_codec.TYPE_U16, "value": 180},
            ],
            # Signed U8 overflow on positive field PCAB (-61 instead of 195)
            [
                {"tag": "dtty", "type": dbc_codec.TYPE_U8, "value": 1},
                {"tag": "duni", "type": dbc_codec.TYPE_UID_PAIR, "value": [2000100001, 2000100001]},
                {"tag": "prty", "type": dbc_codec.TYPE_U32, "value": dbc_codec.fourcc_to_u32("PCAB")},
                {"tag": "nwvl", "type": dbc_codec.TYPE_U8, "value": -61},
            ],
            # Wrong binary type: string instead of TYPE_DATE for Pcex
            [
                {"tag": "dtty", "type": dbc_codec.TYPE_U8, "value": 1},
                {"tag": "duni", "type": dbc_codec.TYPE_UID_PAIR, "value": [2000100001, 2000100001]},
                {"tag": "prty", "type": dbc_codec.TYPE_U32, "value": dbc_codec.fourcc_to_u32("Pcex")},
                {"tag": "nwvl", "type": dbc_codec.TYPE_STRING, "value": "2030-06-30"},
            ],
            # Wrong binary type: int instead of TYPE_RECORD(Ttea) for Pcti
            [
                {"tag": "dtty", "type": dbc_codec.TYPE_U8, "value": 1},
                {"tag": "duni", "type": dbc_codec.TYPE_UID_PAIR, "value": [2000100001, 2000100001]},
                {"tag": "prty", "type": dbc_codec.TYPE_U32, "value": dbc_codec.fourcc_to_u32("Pcti")},
                {"tag": "nwvl", "type": dbc_codec.TYPE_U16, "value": 680},
            ],
            # Out of range: PDfn=25 (>20) + contradictory duplicate edit on PDfn
            [
                {"tag": "dtty", "type": dbc_codec.TYPE_U8, "value": 1},
                {"tag": "duni", "type": dbc_codec.TYPE_UID_PAIR, "value": [2000100001, 2000100001]},
                {"tag": "prty", "type": dbc_codec.TYPE_U32, "value": dbc_codec.fourcc_to_u32("PDfn")},
                {"tag": "nwvl", "type": dbc_codec.TYPE_U8, "value": 25},
            ],
            [
                {"tag": "dtty", "type": dbc_codec.TYPE_U8, "value": 1},
                {"tag": "duni", "type": dbc_codec.TYPE_UID_PAIR, "value": [2000100001, 2000100001]},
                {"tag": "prty", "type": dbc_codec.TYPE_U32, "value": dbc_codec.fourcc_to_u32("PDfn")},
                {"tag": "nwvl", "type": dbc_codec.TYPE_U8, "value": 18},
            ],
        ]
        bad_bundle = {
            "title": "Broken DB Patch",
            "dbc": {
                "header_hex": dbc_codec.DBC_MAGIC.hex(),
                "summary": [
                    {"tag": "dchc", "type": dbc_codec.TYPE_U64, "value": 999},  # wrong count!
                    {"tag": "desc", "type": dbc_codec.TYPE_STRING, "value": "Broken"},
                    {"tag": "auth", "type": dbc_codec.TYPE_STRING, "value": "Tester"},
                ],
                "meta": [
                    {"tag": "EdDt", "type": dbc_codec.TYPE_DATE, "value": {"iso": "2026-12-12", "extra": 0}},
                    {"tag": "svvs", "type": dbc_codec.TYPE_STRING, "value": "2700"},
                ],
                "changes": bad_changes,
            },
            "aom": {
                "header_hex": dbc_codec.AOM_MAGIC.hex(),
                "handler": dbc_codec.DEFAULT_HANDLER,
                "title": "Broken DB Patch",
                "mid26_hex": "00" * 26,
                "author": "Tester",
                "tail_hex": "00000100",
            },
        }
        with tempfile.TemporaryDirectory() as td:
            bad_fmf = os.path.join(td, "bad_db.fmf")
            dbc_codec.pack_from_lossless_json(bad_bundle, bad_fmf)
            vres = fm27_db_verify.verify_db_patch(bad_fmf, check_db_uids=False, run_simulator=False)
            self.assertFalse(vres["ok"])
            self.assertGreaterEqual(len(vres["errors"]), 6)
            self.assertGreaterEqual(len(vres["warnings"]), 1)

            # 3. MCP tool_build_fmf rejects invalid DB spec before writing any file
            blocked_fmf = os.path.join(td, "should_not_exist.fmf")
            mcp_bad = mcp_server.tool_build_fmf(
                out_fmf=blocked_fmf,
                spec={
                    "title": "Invalid Spec",
                    "edits": [{"table": "Club", "uid": 680, "field": "PCAB", "value": 250}],
                },
                run_test=True,
                check_db_uids=False,
            )
            self.assertFalse(mcp_bad["ok"])
            self.assertFalse(os.path.exists(blocked_fmf))
            self.assertGreaterEqual(len(mcp_bad["validation"]["errors"]), 2)

        # 4. Live SQLite UID checks catch hallucinated UIDs (when local SQLite exists)
        if HAS_SQLITE:
            with tempfile.TemporaryDirectory() as td:
                ghost_fmf = os.path.join(td, "ghost_uid.fmf")
                pb_g = dbc_codec.PatchBuilder("Ghost UID")
                pb_g.edit_field("Club", 999999999, "Crep", value=8000)
                pb_g.write_fmf(ghost_fmf)
                gres = fm27_db_verify.verify_db_patch(ghost_fmf, check_db_uids=True, run_simulator=False)
                self.assertFalse(gres["ok"])
                self.assertTrue(any("999999999" in e["message"] for e in gres["errors"]))

    def test_symbolic_ref_multi_entity_patch_and_full_15_section_validation(self):
        # 1. Interconnected multi-entity patch using $ref across stadiums, clubs, players, staff, kits, rivals, edits
        spec = {
            "title": "AI Dream Club Full Creation",
            "author": "FM27AI",
            "create_stadiums": [
                {"ref": "star_arena", "name": "Shanghai Star Arena", "city_id": 128046, "capacity": 65000},
            ],
            "create_clubs": [
                {
                    "ref": "star_fc",
                    "name": "Shanghai Star FC",
                    "short_name": "SH Star",
                    "nation_id": 110,
                    "city_id": 128046,
                    "stadium": "$star_arena",
                    "comp_id": 130931,
                    "reputation": 7200,
                    "balance": 80000000,
                    "transfer_budget": 40000000,
                    "facilities": {"Ctlv": 18, "Cyfb": 18},
                }
            ],
            "create_players": [
                {
                    "ref": "wk_striker",
                    "first_name": "Hao",
                    "second_name": "Lin",
                    "dob": "2008-06-18",
                    "nation_id": 110,
                    "club": "$star_fc",
                    "ca": 125,
                    "pa": -95,
                    "positions": {"CF": 20, "LW": 16},
                    "home_grown_clubs": [{"club": "$star_fc", "type": 1}],
                    "favourite_clubs": [{"club": "$star_fc", "level": 95}],
                }
            ],
            "create_staff": [
                {
                    "ref": "head_coach",
                    "first_name": "Ming",
                    "second_name": "Xu",
                    "dob": "1979-02-14",
                    "nation_id": 110,
                    "club": "$star_fc",
                    "role": "主教练",
                    "ca": 150,
                    "pa": 170,
                }
            ],
            "club_kits": [
                {"club": "$star_fc", "kit_slot": "home", "part": "shirt", "fg_color": "#0044CC", "bg_color": "#FFFFFF"},
                {"club": "$star_fc", "kit_slot": "away", "part": "shirt", "fg_color": "#FFD700", "bg_color": "#111111"},
            ],
            "club_rivals": [
                {"club": "$star_fc", "rival_club_id": 23292170, "level": 90, "no_transfers": True},
            ],
            "club_affiliations": [
                {"club": "$star_fc", "affiliated_club_id": 414, "type": 16, "play_friendlies": True},
            ],
            "edits": [
                {"club": "$star_fc", "field": "Ccol", "value": "#0044CC"},
                {"player": "$wk_striker", "field": "Pwei", "value": 74},
            ],
        }
        v_res = fm27_validate.validate_spec(spec, check_db=HAS_SQLITE)
        self.assertTrue(v_res["ok"], f"$ref spec failed validation: {v_res['errors']}")
        self.assertEqual(v_res["warnings"], [], f"Unexpected warnings: {v_res['warnings']}")

        with tempfile.TemporaryDirectory() as td:
            out_fmf = os.path.join(td, "dream_club.fmf")
            bres = dbc_codec.build_from_spec(spec, out_fmf)
            self.assertIn("refs", bres)
            self.assertEqual(set(bres["refs"].keys()), {"star_arena", "star_fc", "wk_striker", "head_coach"})
            dres = fm27_db_verify.verify_db_patch(out_fmf, check_db_uids=HAS_SQLITE, run_simulator=False)
            self.assertTrue(dres["ok"], f"$ref patch failed 10-point DB verifier: {dres['errors']}")
            self.assertEqual(dres["errors"], [])
            self.assertEqual(dres["warnings"], [])

        # 2. Validation catches unresolved $ref, duplicate ref, and common field typos (e.g. 'CA' -> 'PCAB')
        bad_ref_spec = {
            "title": "Bad Refs",
            "create_clubs": [{"ref": "dup", "name": "A"}, {"ref": "dup", "name": "B"}],
            "edits": [
                {"club": "$missing_club", "field": "CA", "value": 180},
            ],
            "club_kits": [{"club": "$missing_kit_club", "fg_color": "#FFFFFF", "bg_color": "#000000"}],
        }
        vb = fm27_validate.validate_spec(bad_ref_spec, check_db=False)
        self.assertFalse(vb["ok"])
        joined = " | ".join(e["message"] for e in vb["errors"])
        self.assertIn("Duplicate local ref", joined)
        self.assertIn("$missing_club", joined)
        self.assertIn("PCAB", joined)
        self.assertIn("$missing_kit_club", joined)

    @unittest.skipUnless(HAS_SQLITE, "Local SQLite entity index not built")
    def test_accent_insensitive_search_and_canonical_aliases(self):
        # Diacritic-insensitive superstar lookups
        mbappe = fm27_db_index.lookup_entity("player", "Mbappe", limit=3)
        self.assertTrue(mbappe and mbappe[0]["uid"] == 85139014, f"Expected Kylian Mbappé #1, got {mbappe}")
        vini = fm27_db_index.lookup_entity("player", "Vinicius", limit=3)
        self.assertTrue(vini and vini[0]["uid"] == 19302146, f"Expected Vinícius Júnior #1, got {vini}")
        modric = fm27_db_index.lookup_entity("player", "Modric", limit=3)
        self.assertTrue(modric and modric[0]["uid"] == 653054, f"Expected Luka Modrić #1, got {modric}")

        # Canonical EN/ZH club & competition aliases (including unlicensed FM27 R. Madrid / A. Madrid)
        for kind, query, expected_uid in [
            ("club", "皇马", 1736),
            ("club", "Real Madrid", 1736),
            ("club", "马竞", 1687),
            ("club", "Atletico Madrid", 1687),
            ("club", "巴萨", 1708),
            ("club", "曼联", 680),
            ("club", "曼城", 679),
            ("club", "拜仁", 915),
            ("club", "大巴黎", 868),
            ("club", "国米", 1135),
            ("comp", "英超", 11),
            ("comp", "西甲", 67),
            ("comp", "欧冠", 1301394),
            ("comp", "中超", 130931),
            ("comp", "中甲", 131126),
        ]:
            self.assertEqual(
                fm27_db_index.resolve_uid(kind, query),
                expected_uid,
                f"Alias {kind}:{query!r} resolved to wrong UID",
            )
            chk = fm27_db_index.check_name_resolution(kind, query)
            self.assertEqual(chk["status"], "exact", f"Canonical alias {query!r} should resolve as exact")

        # Staff search filters to psty IN (1, 3)
        staff_hits = fm27_db_index.lookup_entity("staff", "Guardiola", limit=5)
        self.assertTrue(staff_hits and all(h["psty"] in (1, 3) for h in staff_hits))
        # Chinese canonical person aliases
        self.assertEqual(fm27_db_index.resolve_uid("player", "姆巴佩"), 85139014)
        self.assertEqual(fm27_db_index.resolve_uid("player", "哈兰德"), 29179241)
        self.assertEqual(fm27_db_index.resolve_uid("player", "武磊"), 1016974)
        self.assertEqual(fm27_db_index.resolve_uid("staff", "瓜迪奥拉"), 1120)

    def test_declarative_edit_players_edit_clubs_and_cross_field_checks(self):
        # 1. High-level edit_players & edit_clubs with EN/ZH attrs, positions, traits, facilities.all
        spec = {
            "title": "High-Level Declarative DB Patch",
            "edit_players": [
                {
                    "uid": 85139014,
                    "ca": 195,
                    "pa": 199,
                    "wage": 350000,
                    "join_date": "2024-07-01",
                    "contract_expiry": "2030-06-30",
                    "positions": {"LW": 20, "中锋": 20},
                    "attributes": {"finishing": 20, "速度": 20, "off_the_ball": 19, "PDcp": 19},
                    "traits": ["推射死角", "反越位"],
                    "remove_traits": ["避免使用逆足"],
                    "home_grown_clubs": [{"club_id": 1736, "type": 1}],
                }
            ],
            "edit_clubs": [
                {
                    "uid": 1736,
                    "reputation": 9900,
                    "balance": 600000000,
                    "transfer_budget": 350000000,
                    "color": "#FFFFFF",
                    "facilities": {"all": 20},
                }
            ],
            "create_players": [
                {
                    "first_name": "Zhe",
                    "second_name": "Wang",
                    "dob": "2009-03-15",
                    "nation_id": 110,
                    "club_id": 1736,
                    "ca": 120,
                    "pa": -95,
                    "positions": {"CAM": 20},
                    "attributes": {"射门": 16, "passing": 18, "vision": 18},
                }
            ],
        }
        v_ok = fm27_validate.validate_spec(spec, check_db=HAS_SQLITE)
        self.assertTrue(v_ok["ok"], f"Declarative spec failed validation: {v_ok['errors']}")
        self.assertEqual(v_ok["warnings"], [], f"Unexpected warnings: {v_ok['warnings']}")

        with tempfile.TemporaryDirectory() as td:
            out_fmf = os.path.join(td, "declarative.fmf")
            dbc_codec.build_from_spec(spec, out_fmf)
            dres = fm27_db_verify.verify_db_patch(out_fmf, check_db_uids=HAS_SQLITE, run_simulator=False)
            self.assertTrue(dres["ok"], f"Declarative patch failed 11-point verifier: {dres['errors']}")
            self.assertEqual(dres["errors"], [])
            self.assertEqual(dres["warnings"], [])

        # 2. Cross-field validation catches CA > PA, stadium seating > capacity, inverted loan/contract dates
        bad_cross = {
            "title": "Cross-Field Errors",
            "edit_players": [
                {"uid": 85139014, "ca": 190, "pa": 160, "join_date": "2028-07-01", "contract_expiry": "2026-06-30"}
            ],
            "loans": [
                {"uid": 85139014, "club_id": 680, "start_date": "2027-07-01", "end_date": "2026-06-30"}
            ],
            "create_stadiums": [
                {"name": "Impossible Arena", "capacity": 40000, "seating": 50000, "expansion": 30000}
            ],
        }
        vb = fm27_validate.validate_spec(bad_cross, check_db=False)
        self.assertFalse(vb["ok"])
        self.assertGreaterEqual(len(vb["errors"]), 5)

        # 3. 11-point binary DB verifier also catches CA > PA, stadium seating > capacity, and inverted dates directly on .fmf
        pb_bad = dbc_codec.PatchBuilder("Binary Cross-Field Broken")
        pb_bad.edit_field("Person", 85139014, "PCAB", value=190)
        pb_bad.edit_field("Person", 85139014, "PPAB", value=160)
        pb_bad.edit_field("Person", 85139014, "PLsd", date="2027-07-01")
        pb_bad.edit_field("Person", 85139014, "PLed", date="2026-06-30")
        pb_bad.edit_field("Person", 85139014, "Pion", value=True)
        pb_bad.edit_field("Stadium", 1000, "Scpy", value=40000)
        pb_bad.edit_field("Stadium", 1000, "Sscy", value=45000)
        pb_bad.edit_field("Stadium", 1000, "Secy", value=35000)
        with tempfile.TemporaryDirectory() as td:
            bad_fmf = os.path.join(td, "cross_bad.fmf")
            pb_bad.write_fmf(bad_fmf)
            cres = fm27_db_verify.verify_db_patch(bad_fmf, check_db_uids=False, run_simulator=False)
            self.assertFalse(cres["ok"])
            self.assertGreaterEqual(len(cres["errors"]), 4)
            self.assertGreaterEqual(len(cres["warnings"]), 1)

    def test_squad_info_merge_and_dry_run_cli(self):
        if REPO_ROOT not in sys.path:
            sys.path.insert(0, REPO_ROOT)
        import mcp_server

        cli = os.path.join(REPO_ROOT, "fm27.py")
        with tempfile.TemporaryDirectory() as td:
            # 1. Merge two independent DB .fmf patches and verify combined output
            p1 = os.path.join(td, "part1.fmf")
            p2 = os.path.join(td, "part2.fmf")
            merged = os.path.join(td, "merged.fmf")
            dbc_codec.build_from_spec(
                {"title": "Part 1", "edit_players": [{"uid": 85139014, "ca": 195, "pa": 199}]},
                p1,
            )
            dbc_codec.build_from_spec(
                {"title": "Part 2", "edit_clubs": [{"uid": 1736, "balance": 500000000, "facilities": {"training": 20}}]},
                p2,
            )
            mres = mcp_server.tool_merge_db_fmf(
                [p1, p2], merged, title="Merged Patch", check_db_uids=HAS_SQLITE
            )
            self.assertTrue(mres["ok"], f"Merged patch failed verifier: {mres}")
            self.assertEqual(mres["merge"]["changes"], 4)

            # 2. Dry-run CLI builds & verifies without writing output file
            spec_file = os.path.join(td, "dry_spec.json")
            dry_out = os.path.join(td, "never_written.fmf")
            with open(spec_file, "w", encoding="utf-8") as f:
                json.dump({"title": "Dry Run Test", "edit_clubs": [{"uid": 1736, "reputation": 9800}]}, f)
            p_dry = subprocess.run(
                [sys.executable, "-W", "error::ResourceWarning", cli, "build", spec_file, dry_out, "--dry-run"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_dry.returncode, 0, p_dry.stderr)
            self.assertFalse(os.path.exists(dry_out))

            # 3. Live SQLite squad & info queries via MCP & CLI
            if HAS_SQLITE:
                sq = mcp_server.tool_club_squad("曼联", include_staff=True, limit=25)
                self.assertTrue(sq["ok"])
                self.assertEqual(sq["club"]["uid"], 680)
                self.assertGreaterEqual(sq["count"], 10)

                inf = mcp_server.tool_entity_info("player", "姆巴佩")
                self.assertTrue(inf["ok"])
                self.assertEqual(inf["entity"]["uid"], 85139014)

                p_sq = subprocess.run(
                    [sys.executable, "-W", "error::ResourceWarning", cli, "squad", "皇马", "--limit", "5"],
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(p_sq.returncode, 0, p_sq.stderr)
                self.assertIn("uid=1736", p_sq.stdout)

    def test_all_declarative_editors_and_bulk_squad_edits(self):
        spec = {
            "title": "All Declarative Editors Test",
            "edit_staff": [
                {
                    "uid": 1120,
                    "ca": 195,
                    "pa": 200,
                    "role": "主教练",
                    "wage": 250000,
                    "join_date": "2024-07-01",
                    "contract_expiry": "2029-06-30",
                }
            ],
            "edit_stadiums": [
                {"uid": 1000, "capacity": 85000, "seating": 85000, "expansion": 95000},
            ],
            "edit_comps": [
                {"uid": 130931, "reputation": 175},
            ],
            "edit_nations": [
                {"uid": 110, "short_name": "China", "youth_rating": 175, "reputation": 8200},
            ],
        }
        if HAS_SQLITE:
            spec["bulk_squad_edits"] = [
                {
                    "club": "曼联",
                    "min_birth_year": 2004,
                    "max_ca": 150,
                    "ca_delta": 5,
                    "pa_min": 165,
                    "contract_expiry": "2030-06-30",
                    "attributes": {"determination": 17},
                }
            ]
        v_res = fm27_validate.validate_spec(spec, check_db=HAS_SQLITE)
        self.assertTrue(v_res["ok"], f"Declarative all-entity spec failed validation: {v_res['errors']}")
        self.assertEqual(v_res["warnings"], [], f"Unexpected warnings: {v_res['warnings']}")

        with tempfile.TemporaryDirectory() as td:
            out_fmf = os.path.join(td, "all_decl.fmf")
            bres = dbc_codec.build_from_spec(spec, out_fmf)
            self.assertGreaterEqual(bres["changes"], 12)
            bundle = dbc_codec.extract_fmf_docs(out_fmf)
            # Verify edit_nations routed Nsna -> dtty=10 and NYRt/Nrep -> dtty=9 automatically
            prty_dtty = {
                dbc_codec.u32_to_fourcc({f["tag"]: f["value"] for f in ch}["prty"]): {f["tag"]: f["value"] for f in ch}["dtty"]
                for ch in bundle["dbc"]["changes"]
            }
            self.assertEqual(prty_dtty["Nsna"], 10)
            self.assertEqual(prty_dtty["NYRt"], 9)
            self.assertEqual(prty_dtty["Nrep"], 9)
            self.assertEqual(prty_dtty["crep"], 25)
            dres = fm27_db_verify.verify_db_patch(out_fmf, check_db_uids=HAS_SQLITE, run_simulator=False)
            self.assertTrue(dres["ok"], f"All-entity patch failed 11-point verifier: {dres['errors']}")
            self.assertEqual(dres["errors"], [])
            self.assertEqual(dres["warnings"], [])

    def test_cli_json_is_single_object(self):
        cli = os.path.join(REPO_ROOT, "fm27.py")
        ex = os.path.join(REPO_ROOT, "examples", "test_all_db_features.fmf")
        proc = subprocess.run(
            [sys.executable, "-I", cli, "test", ex, "--json", "--no-sim"],
            cwd=REPO_ROOT, capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertIn("offline", data)
        self.assertTrue(data["offline"]["ok"])

    def test_merge_rejects_output_as_input(self):
        p = os.path.join(REPO_ROOT, "examples", "test_all_db_features.fmf")
        with self.assertRaises(ValueError):
            dbc_codec.merge_db_fmf([p], p, title="x")

    def test_merge_dedupe_and_diff_db_fmf(self):
        if REPO_ROOT not in sys.path:
            sys.path.insert(0, REPO_ROOT)
        import mcp_server

        cli = os.path.join(REPO_ROOT, "fm27.py")
        with tempfile.TemporaryDirectory() as td:
            a_fmf = os.path.join(td, "a.fmf")
            b_fmf = os.path.join(td, "b.fmf")
            m_keep = os.path.join(td, "m_keep.fmf")
            m_dedupe = os.path.join(td, "m_dedupe.fmf")

            dbc_codec.build_from_spec(
                {
                    "title": "Patch A",
                    "edit_players": [{"uid": 85139014, "ca": 193, "pa": 199}],
                    "edit_clubs": [{"uid": 1736, "reputation": 9500}],
                },
                a_fmf,
            )
            dbc_codec.build_from_spec(
                {
                    "title": "Patch B",
                    "edit_players": [{"uid": 85139014, "ca": 196, "pa": 199}],
                    "edit_clubs": [{"uid": 680, "balance": 500000000}],
                },
                b_fmf,
            )

            # Merge without dedupe keeps both PCAB edits (triggers duplicate warning)
            r_keep = mcp_server.tool_merge_db_fmf(
                [a_fmf, b_fmf], m_keep, title="Keep", dedupe=False, check_db_uids=HAS_SQLITE
            )
            self.assertTrue(r_keep["ok"])
            self.assertEqual(r_keep["merge"]["changes"], 6)
            self.assertGreaterEqual(len(r_keep["test"]["warnings"]), 1)

            # Merge with dedupe collapses duplicate PCAB & PPAB cleanly (last-write-wins: PCAB=196, 0 warnings)
            r_dd = mcp_server.tool_merge_db_fmf(
                [a_fmf, b_fmf], m_dedupe, title="Deduped", dedupe=True, check_db_uids=HAS_SQLITE
            )
            self.assertTrue(r_dd["ok"])
            self.assertEqual(r_dd["merge"]["deduped_count"], 2)
            self.assertEqual(r_dd["merge"]["changes"], 4)
            self.assertEqual(r_dd["test"]["warnings"], [])

            # Diff A vs B via MCP & CLI
            d_mcp = mcp_server.tool_diff_db_fmf(a_fmf, b_fmf, resolve_names=HAS_SQLITE)
            self.assertTrue(d_mcp["ok"])
            self.assertEqual(d_mcp["unchanged_count"], 1)  # PPAB=199
            self.assertEqual(len(d_mcp["modified"]), 1)    # PCAB: 193 -> 196
            self.assertEqual(len(d_mcp["added"]), 1)       # Club 680 Ccba
            self.assertEqual(len(d_mcp["removed"]), 1)     # Club 1736 Crep

            p_diff = subprocess.run(
                [sys.executable, "-W", "error::ResourceWarning", cli, "diff", a_fmf, b_fmf, "--json"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_diff.returncode, 0, p_diff.stderr)
            d_cli = json.loads(p_diff.stdout)
            self.assertEqual(len(d_cli["modified"]), 1)


class TestAdvancedLeagueRulesAndPresets(unittest.TestCase):
    def test_relegation_playoff_custom_points_deductions_and_rich_sqsr(self):
        spec = {
            "title": "Bundesliga Relegation Playoff & Rich Rules",
            "scope": "nation",
            "nation": 771,
            "season_start": "2026-08-15",
            "season_end": "2027-05-28",
            "season_update_day": "06-20",
            "discipline": {"yellow_limit": 5, "yellow_ban": 1, "red_ban": 1},
            "transfer_windows": [
                {"start": "07-01", "end": "08-31", "deadline_day": True},
                {"start": "01-01", "end": "01-31", "deadline_day": True},
            ],
            "fixture_rules": [
                {
                    "subs_used": 5,
                    "subs_bench": 9,
                    "max_foreign_starting11": 5,
                    "max_foreign_match": 6,
                    "max_foreign_squad": 8,
                    "max_foreign_gks_squad": 0,
                    "max_loan_match": 5,
                    "min_u21_match": 2,
                    "min_u23_first11": 1,
                    "min_homegrown_club": 4,
                    "min_homegrown_squad": 8,
                    "max_squad_size": 30,
                    "annual_wage_cap": 50000000,
                    "foreign_wage_cap": 15000000,
                }
            ],
            "divisions": [
                {
                    "comp": 22,
                    "level": 0,
                    "teams": 18,
                    "rounds": 2,
                    "relegation_places": 2,
                    "relegation_playoff_places": 1,
                    "relegation_playoff_two_legged": True,
                    "points_win": 4,
                    "points_draw": 1,
                    "points_loss": 0,
                    "admin_points_deduction": 9,
                    "points_deductions": [{"club": 915, "points": 6, "year": 2026}],
                    "win_prize_money": 500000,
                    "draw_prize_money": 200000,
                    "appearance_money": 5000000,
                    "tiebreakers": ["gd", "gf", "胜负关系"],
                },
                {
                    "comp": 23,
                    "level": 1,
                    "teams": 18,
                    "rounds": 2,
                    "promotion_places": 2,
                    "relegation_places": 2,
                    "lower_comp": 35010926,
                    "tiebreakers": ["gd", "gf", "h2h"],
                },
            ],
        }
        vres = fm27_validate.validate_spec(spec, check_db=False)
        self.assertTrue(vres["ok"], f"Spec validation failed: {vres['errors']}")
        with tempfile.TemporaryDirectory() as td:
            out_fmf = os.path.join(td, "rele_po.fmf")
            fm27_rules.build_rules_from_spec(spec, out_fmf)
            tres = fm27_rules.test_rules(out_fmf, run_simulator=False)
            self.assertTrue(tres["ok"], f"Rule tester failed: {tres['errors']}")

            bundle = dbc_codec.extract_fmf_docs(out_fmf)
            meta = {f["tag"]: f for f in bundle["dbc"]["meta"]}
            fles = meta["fles"]["value"]
            root_m = {f["tag"]: f for f in fles[0]["value"]}
            # Verify fixed yellow_limit=5 -> DcSq=3 (5_10_15)
            accm = {f["tag"]: f for f in {f["tag"]: f for f in root_m["dsrl"]["value"][0]["value"]}["accm"]["value"]}
            self.assertEqual(accm["sequ"]["value"], 3)

            # Verify fixed cmty directions: max rules = -1, min rules = +1!
            fx0 = {f["tag"]: f for f in root_m["fxrl"]["value"][0]["value"]}
            match_sq = {
                {x["tag"]: x["value"] for x in item["value"]}["type"]: {x["tag"]: x["value"] for x in item["value"]}["cmty"]
                for item in fx0["sqsr"]["value"]
            }
            self.assertEqual(match_sq[398], -1)  # max_foreign_starting11 <=
            self.assertEqual(match_sq[16], 1)    # min_u21_match >=
            self.assertEqual(match_sq[122], 1)   # min_u23_first11 >=
            self.assertEqual(match_sq[62], -1)   # max_loan_match <=

            sdtr0 = {f["tag"]: f for f in {f["tag"]: f for f in fx0["snrp"]["value"]}["sdtr"]["value"][0]["value"]}
            reg_sq = {
                {x["tag"]: x["value"] for x in item["value"]}["type"]: {x["tag"]: x["value"] for x in item["value"]}["cmty"]
                for item in sdtr0["sqsr"]["value"]
            }
            self.assertEqual(reg_sq[40], -1)   # max_foreign_gks_squad <=
            self.assertEqual(reg_sq[38], 1)    # min_homegrown_club >=
            self.assertEqual(reg_sq[39], 1)    # min_homegrown_squad >=
            self.assertEqual(reg_sq[0], -1)    # annual_wage_cap <=
            self.assertEqual(reg_sq[93], -1)   # foreign_wage_cap <=

            # Verify Bundesliga Stage 0 custom points/deductions/prize + official rele/vsdp wiring
            div0 = {f["tag"]: f for f in fles[1]["value"]}
            div1 = {f["tag"]: f for f in fles[2]["value"]}
            stgs0 = div0["stgs"]["value"]
            self.assertEqual(len(stgs0), 2)
            s0 = {f["tag"]: f for f in stgs0[0]["value"]}
            self.assertEqual(s0["pwin"]["value"], 4)
            self.assertEqual(s0["pdad"]["value"], 9)
            self.assertEqual(len(s0["ptsd"]["value"]), 1)
            self.assertIn("lwpz", s0)
            self.assertIn("drpz", s0)
            self.assertIn("apmn", s0)
            # Stage 0 btpr.id, btpr.nmsn.id, and leag.ftac(type=17)
            btpr0 = {f["tag"]: f for f in s0["btpr"]["value"]}
            self.assertEqual(btpr0["id  "]["value"], dbc_codec.fourcc_to_u32("btpr"))
            btpr0_nmsn = {f["tag"]: f for f in btpr0["nmsn"]["value"]}
            self.assertEqual(btpr0_nmsn["id  "]["value"], dbc_codec.fourcc_to_u32("nmsn"))
            s0_ftac0 = {f["tag"]: f["value"] for f in s0["ftac"]["value"][0]["value"]}
            self.assertEqual(s0_ftac0["type"], 17)
            self.assertEqual((s0_ftac0["tppl"], s0_ftac0["pplc"], s0_ftac0["bppu"], s0_ftac0["nwpt"]), (1, 2, 1, 1))
            # Stage 1 'rele': advs, srnd.drrl, rnds without stnm + iqum/tvty, ftac[0..1].stag TYPE_I32
            s1 = {f["tag"]: f for f in stgs0[1]["value"]}
            self.assertEqual(s1["id  "]["value"], fm27_rules.LeagueRuleBuilder.STAGE_ID_RELE)
            self.assertEqual(len(s1["ftac"]["value"]), 4)
            self.assertIn("advs", s1)
            advs0 = {f["tag"]: f["value"] for f in s1["advs"]["value"][0]["value"]}
            self.assertEqual(advs0["indx"], 1)
            srnd1 = {f["tag"]: f["value"] for f in s1["srnd"]["value"]}
            self.assertEqual(srnd1["drrl"], 67108864)
            rnd1 = {f["tag"]: f["value"] for f in s1["rnds"]["value"][0]["value"]}
            self.assertNotIn("stnm", rnd1)
            self.assertIs(rnd1["iqum"], False)
            self.assertEqual(rnd1["tvty"], 1)
            for fi in (0, 1):
                fa_stag = {f["tag"]: f for f in s1["ftac"]["value"][fi]["value"]}["stag"]
                self.assertEqual(fa_stag["type"], dbc_codec.TYPE_I32)
            # Lower division virtual stage dependency (`vsdp`) pointing to upper division rele stage
            self.assertIn("vsdp", div1)
            vsdp0 = {f["tag"]: f["value"] for f in div1["vsdp"]["value"][0]["value"]}
            self.assertEqual(vsdp0["indx"], 1)
            self.assertEqual(vsdp0["id  "], 1061109567)

            # Lossless roundtrip
            raw1 = dbc_codec.encode_dbc_raw(bundle["dbc"])
            raw2 = dbc_codec.encode_dbc_raw(dbc_codec.parse_dbc_raw(raw1))
            self.assertEqual(raw1, raw2)

    def test_staggered_cup_entry_and_third_place_playoff(self):
        spec = {
            "title": "Staggered Entry FA Cup + 3rd Place Playoff",
            "scope": "nation",
            "nation": 110,
            "season_start": "2026-03-01",
            "season_end": "2026-11-25",
            "season_update_day": "12-15",
            "divisions": [
                {"comp": 130931, "level": 0, "teams": 16, "rounds": 2, "relegation_places": 2},
                {"comp": 131126, "level": 1, "teams": 16, "rounds": 2, "promotion_places": 2, "relegation_places": 2},
                {"comp": 130932, "level": 2, "teams": 16, "rounds": 2, "promotion_places": 2, "relegation_places": 0},
            ],
            "cups": [
                {
                    "comp": 135941,
                    "teams": 48,
                    "two_legged_quarters": True,
                    "two_legged_semis": True,
                    "third_place_playoff": True,
                    "entry_rounds": [
                        {"teams": 32, "new_teams": 32, "source_divisions": [130932, 131126]},
                        {"teams": 32, "new_teams": 16, "source_divisions": [130931]},
                    ],
                }
            ],
        }
        vres = fm27_validate.validate_spec(spec, check_db=False)
        self.assertTrue(vres["ok"], f"Staggered cup spec failed validation: {vres['errors']}")
        with tempfile.TemporaryDirectory() as td:
            out_fmf = os.path.join(td, "staggered_cup.fmf")
            fm27_rules.build_rules_from_spec(spec, out_fmf)
            tres = fm27_rules.test_rules(out_fmf, run_simulator=False)
            self.assertTrue(tres["ok"], f"Staggered cup failed rule tester: {tres['errors']}")

            bundle = dbc_codec.extract_fmf_docs(out_fmf)
            fles = {f["tag"]: f for f in bundle["dbc"]["meta"]}["fles"]["value"]
            cup_m = {f["tag"]: f for f in fles[-1]["value"]}
            rnds = {f["tag"]: f for f in cup_m["stgs"]["value"][0]["value"]}["rnds"]["value"]
            # R1(32,new=32), R2(32,new=16), R16(16), QF(8,2leg), SF(4,2leg), 3rd(2,stnm=19), Final(2,stnm=20) -> 7 rounds
            self.assertEqual(len(rnds), 7)
            r_nmxt = [{f["tag"]: f["value"] for f in r["value"]}["nmxt"] for r in rnds]
            self.assertEqual(r_nmxt, [32, 16, 0, 0, 0, 0, 0])
            sf = {f["tag"]: f["value"] for f in rnds[4]["value"]}
            third = {f["tag"]: f["value"] for f in rnds[5]["value"]}
            self.assertEqual(sf["nrdw"], 6)
            self.assertEqual(sf["nrdl"], 5)
            self.assertEqual(fm27_rules._extract_uid({f["tag"]: f for f in rnds[5]["value"]}["stnm"]), 19)
            self.assertEqual(third["ntms"], 2)

        # Negative test: broken entry_rounds conservation caught by validate_spec
        bad = json.loads(json.dumps(spec))
        bad["cups"][0]["entry_rounds"][1]["teams"] = 24  # 16 + 16 != 24
        bad_v = fm27_validate.validate_spec(bad, check_db=False)
        self.assertFalse(bad_v["ok"])

    def test_swiss_league_phase_ucl_format_and_cftp_verifier(self):
        spec = {
            "title": "UCL 36-Team Swiss League Phase",
            "scope": "continent",
            "continent": "Europe",
            "season_start": "2026-09-15",
            "season_end": "2027-05-30",
            "tournaments": [
                {
                    "comp": 1301394,
                    "format": "league_phase",
                    "teams": 36,
                    "league_phase_matches": 8,
                    "direct_knockout_teams": 8,
                    "playoff_knockout_teams": 16,
                    "two_legged_knockout": True,
                    "win_prize_money": 2100000,
                    "draw_prize_money": 700000,
                    "appearance_money": 18620000,
                    "tiebreakers": ["gd", "gf", "away_goals", "wins"],
                }
            ],
        }
        vres = fm27_validate.validate_spec(spec, check_db=False)
        self.assertTrue(vres["ok"], f"Swiss spec failed validation: {vres['errors']}")
        with tempfile.TemporaryDirectory() as td:
            out_fmf = os.path.join(td, "ucl_swiss.fmf")
            fm27_rules.build_rules_from_spec(spec, out_fmf)
            tres = fm27_rules.test_rules(out_fmf, run_simulator=False)
            self.assertTrue(tres["ok"], f"UCL Swiss failed rule tester: {tres['errors']}")

            bundle = dbc_codec.extract_fmf_docs(out_fmf)
            fles = {f["tag"]: f for f in bundle["dbc"]["meta"]}["fles"]["value"]
            tour_m = {f["tag"]: f for f in fles[1]["value"]}
            st0 = {f["tag"]: f for f in tour_m["stgs"]["value"][0]["value"]}
            cftp = st0["cftp"]["value"]
            self.assertEqual(len(cftp), 8)
            # Verify every team 1..36 plays 4 home + 4 away against 8 distinct opponents
            home_c = {t: 0 for t in range(1, 37)}
            away_c = {t: 0 for t in range(1, 37)}
            opps = {t: set() for t in range(1, 37)}
            for md in cftp:
                row = {int(f["tag"][1:]): int(f["value"]) for f in md["value"]}
                self.assertEqual(len(row), 36)
                for a, v in row.items():
                    b = abs(v)
                    self.assertNotEqual(a, b)
                    self.assertEqual(row[b], -a if v > 0 else a)
                    opps[a].add(b)
                    if v > 0:
                        home_c[a] += 1
                    else:
                        away_c[a] += 1
            for t in range(1, 37):
                self.assertEqual(home_c[t], 4)
                self.assertEqual(away_c[t], 4)
                self.assertEqual(len(opps[t]), 8)

            # Negative test: corrupt cftp asymmetry -> rule tester must catch it!
            st0["cftp"]["value"][0]["value"][0]["value"] = 2
            st0["cftp"]["value"][0]["value"][1]["value"] = 1  # both positive = asymmetric!
            bad_fmf = os.path.join(td, "bad_swiss.fmf")
            dbc_codec.pack_from_lossless_json(bundle, bad_fmf)
            bad_res = fm27_rules.test_rules(bad_fmf, run_simulator=False)
            self.assertFalse(bad_res["ok"])
            self.assertTrue(any("cftp" in e["message"] for e in bad_res["errors"]))

    def test_all_six_presets_validate_build_and_pass_rule_tester(self):
        import fm27_editor_verify

        presets = fm27_editor_verify.list_presets()
        self.assertGreaterEqual(len(presets), 6)
        with tempfile.TemporaryDirectory() as td:
            for p_info in presets:
                name = p_info["name"]
                spec = fm27_editor_verify.generate_preset(name)
                vres = fm27_validate.validate_spec(spec, check_db=False)
                self.assertTrue(vres["ok"], f"Preset {name!r} failed validate_spec: {vres['errors']}")
                out_fmf = os.path.join(td, f"preset_{name}.fmf")
                fm27_rules.build_rules_from_spec(spec, out_fmf)
                tres = fm27_rules.test_rules(out_fmf, run_simulator=False)
                self.assertTrue(tres["ok"], f"Preset {name!r} failed test_rules: {tres['errors']}")
                bundle = dbc_codec.extract_fmf_docs(out_fmf)
                if name == "world_cup":
                    wc_meta = {f["tag"]: f for f in bundle["dbc"]["meta"]}
                    wc_tour = {f["tag"]: f["value"] for f in wc_meta["fles"]["value"][1]["value"]}
                    self.assertEqual(wc_tour.get("strl"), 9)
                    self.assertTrue(wc_tour.get("hstn"))
                elif name == "relegation_playoff":
                    self.assertEqual(spec["nation"], 110)
                    self.assertEqual([d["comp"] for d in spec["divisions"]], [130931, 131126])
                    self.assertEqual(spec["divisions"][1]["lower_comp"], 130932)
                    rp_meta = {f["tag"]: f for f in bundle["dbc"]["meta"]}
                    rp_lo = {f["tag"]: f["value"] for f in rp_meta["fles"]["value"][2]["value"]}
                    self.assertIn("vsdp", rp_lo)
                raw1 = dbc_codec.encode_dbc_raw(bundle["dbc"])
                raw2 = dbc_codec.encode_dbc_raw(dbc_codec.parse_dbc_raw(raw1))
                self.assertEqual(raw1, raw2, f"Preset {name!r} failed lossless roundtrip")

    def test_diff_comp_error_lines(self):
        """_diff_comp_error_lines: multiset diff with zero-width/whitespace normalization."""
        import fm27_editor_re_verify

        diff = fm27_editor_re_verify._diff_comp_error_lines

        # Identical text -> everything is noise, nothing new
        noise, new = diff("Line 1\nLine 2\nLine 3", "Line 1\nLine 2\nLine 3")
        self.assertEqual(noise, ["Line 1", "Line 2", "Line 3"])
        self.assertEqual(new, [])

        # Order-independence (shuffled identical multiset)
        noise, new = diff("Line 1\nLine 2\nLine 3", "Line 3\nLine 1\nLine 2")
        self.assertEqual(sorted(noise), ["Line 1", "Line 2", "Line 3"])
        self.assertEqual(new, [])

        # Lines newly added in the actual run are detected
        noise, new = diff("Line 1\nLine 2", "Line 1\nLine 2\nLine 3\nLine 4")
        self.assertEqual(noise, ["Line 1", "Line 2"])
        self.assertEqual(new, ["Line 3", "Line 4"])

        # Baseline-only lines (noise that disappeared) are tolerated
        noise, new = diff("Line 1\nLine 2\nLine 3", "Line 1\nLine 3")
        self.assertEqual(noise, ["Line 1", "Line 3"])
        self.assertEqual(new, [])

        # Duplicates are counted as a multiset
        noise, new = diff("Line 1\nLine 1\nLine 2", "Line 1\nLine 1\nLine 1\nLine 2\nLine 3")
        self.assertEqual(noise, ["Line 1", "Line 1", "Line 2"])
        self.assertEqual(new, ["Line 1", "Line 3"])

        # Whitespace normalization
        noise, new = diff("Line 1 \n  Line 2\t\nLine 3", "Line 1\nLine 2\nLine 3")
        self.assertEqual(noise, ["Line 1", "Line 2", "Line 3"])
        self.assertEqual(new, [])

        # Zero-width character (U+200B) removal
        noise, new = diff("Line 1\u200b\nLine 2", "Line 1\nLine 2")
        self.assertEqual(noise, ["Line 1", "Line 2"])
        self.assertEqual(new, [])

        # Empty/whitespace-only lines are discarded
        noise, new = diff("\nLine 1\n\nLine 2\n  \nLine 3\n", "Line 1\nLine 2\nLine 3\nLine 4")
        self.assertEqual(noise, ["Line 1", "Line 2", "Line 3"])
        self.assertEqual(new, ["Line 4"])

        # Empty texts
        self.assertEqual(diff("", ""), ([], []))
        noise, new = diff("Line 1", "")
        self.assertEqual(noise, [])
        self.assertEqual(new, [])

    def _mocked_rules_result(self, **overrides):
        """Fake verify_with_editor_re rules-test result for hermetic baseline-diff tests."""
        res = {
            "ok": False,
            "mode": "rules",
            "offline_ok": True,
            "load_ok": True,
            "test_rules_ok": False,
            "activated_leagues": ["Germany Test random seed"],
            "division_count": 2,
            "db_changes": 0,
            "test_branch": "rules_test",
            "value_report": None,
            "comp_errors_raw": "",
            "rule_error_count": 0,
            "log_error_count": 0,
            "tester_err_count": 0,
            "editor_messages": ["Leagues activated: Germany"],
            "elapsed_sec": 1.0,
        }
        res.update(overrides)
        return res

    def test_verify_with_baseline_diff_mocked(self):
        """Hermetic verdict-logic tests for verify_with_baseline_diff (Editor calls mocked)."""
        import fm27_editor_re_verify
        from unittest import mock

        mod = fm27_editor_re_verify
        noise = "\n".join(f"ERROR: club {i} on holiday" for i in range(300))

        # 1. Baseline fails only from comp noise (expected noise state) -> accepted;
        #    actual produces exactly the same noise -> ok, no new error lines.
        baseline_res = self._mocked_rules_result(comp_errors_raw=noise, error=noise.splitlines()[0])
        actual_res = self._mocked_rules_result(comp_errors_raw=noise)
        with mock.patch.object(mod, "verify_with_editor_re", side_effect=[baseline_res, actual_res]) as m:
            res = mod.verify_with_baseline_diff("real.fmf", "baseline.fmf")
        self.assertEqual(m.call_count, 2)
        self.assertTrue(res["ok"])
        self.assertTrue(res["test_rules_ok"])
        self.assertNotIn("error", res)
        bd = res["baseline_diff"]
        self.assertEqual(bd["new_error_lines"], [])
        self.assertEqual(bd["baseline_noise_count"], 300)
        self.assertEqual(len(bd["baseline_noise_lines"]), 25)
        self.assertTrue(bd["ok"])

        # 2. Actual noise shuffled + zero-width chars + trailing spaces -> still all noise.
        lines = noise.splitlines()
        zw_actual = "\n".join(
            ln.replace("club", "clu\u200bb") + (" " if i % 7 == 0 else "")
            for i, ln in enumerate(reversed(lines))
        )
        actual_res = self._mocked_rules_result(comp_errors_raw=zw_actual)
        with mock.patch.object(mod, "verify_with_editor_re", side_effect=[baseline_res, actual_res]):
            res = mod.verify_with_baseline_diff("real.fmf", "baseline.fmf")
        self.assertTrue(res["ok"])
        self.assertEqual(res["baseline_diff"]["new_error_lines"], [])

        # 3. Actual = baseline noise + one genuinely new line -> fails, line identified.
        actual_res = self._mocked_rules_result(comp_errors_raw=noise + "\nERROR: brand new problem")
        with mock.patch.object(mod, "verify_with_editor_re", side_effect=[baseline_res, actual_res]):
            res = mod.verify_with_baseline_diff("real.fmf", "baseline.fmf")
        self.assertFalse(res["ok"])
        self.assertFalse(res["test_rules_ok"])
        self.assertEqual(res["baseline_diff"]["new_error_lines"], ["ERROR: brand new problem"])
        self.assertFalse(res["baseline_diff"]["ok"])
        self.assertIn("New comp errors beyond the activation baseline", res["error"])

        # 4. Actual has rule errors -> failure propagates (the diff cannot mask it).
        actual_res = self._mocked_rules_result(
            comp_errors_raw=noise, rule_error_count=2, error="rule err: broken rele"
        )
        with mock.patch.object(mod, "verify_with_editor_re", side_effect=[baseline_res, actual_res]):
            res = mod.verify_with_baseline_diff("real.fmf", "baseline.fmf")
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "rule err: broken rele")
        self.assertFalse(res["baseline_diff"]["ok"])

        # 4b. Editor log errors are structured failures too; an empty line diff
        # must never mask them (covered by the real invalid-vsdp-UID regression).
        actual_res = self._mocked_rules_result(
            comp_errors_raw=noise, log_error_count=1, error="ERROR: broken vsdp UID"
        )
        with mock.patch.object(mod, "verify_with_editor_re", side_effect=[baseline_res, actual_res]):
            res = mod.verify_with_baseline_diff("real.fmf", "baseline.fmf")
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "ERROR: broken vsdp UID")
        self.assertEqual(res["baseline_diff"]["new_error_lines"], [])
        self.assertFalse(res["baseline_diff"]["ok"])

        # 5. Actual value comparison fails -> propagates even with a clean noise diff.
        actual_res = self._mocked_rules_result(
            comp_errors_raw=noise,
            value_report={"ok": False, "checked": 10, "error": "mismatch"},
            error="Official Editor 27 saved values differ from the input patch.",
        )
        with mock.patch.object(mod, "verify_with_editor_re", side_effect=[baseline_res, actual_res]):
            res = mod.verify_with_baseline_diff("real.fmf", "baseline.fmf", save_after_load=True)
        self.assertFalse(res["ok"])
        self.assertIn("saved values differ", res["error"])

        # 6. Baseline load failure -> rejected immediately (real run never happens).
        baseline_bad = self._mocked_rules_result(load_ok=False, error="load dialog")
        with mock.patch.object(mod, "verify_with_editor_re", side_effect=[baseline_bad]) as m:
            res = mod.verify_with_baseline_diff("real.fmf", "baseline.fmf")
        self.assertEqual(m.call_count, 1)
        self.assertFalse(res["ok"])
        self.assertIn("Baseline verification invalid", res["error"])

        # 7. Baseline with rule errors -> rejected.
        baseline_bad = self._mocked_rules_result(comp_errors_raw=noise, rule_error_count=3)
        with mock.patch.object(mod, "verify_with_editor_re", side_effect=[baseline_bad]) as m:
            res = mod.verify_with_baseline_diff("real.fmf", "baseline.fmf")
        self.assertEqual(m.call_count, 1)
        self.assertFalse(res["ok"])
        self.assertIn("Baseline verification invalid", res["error"])

        # 8. save_after_load / expected_values pass-through to the real run only.
        actual_res = self._mocked_rules_result(comp_errors_raw=noise, value_report={"ok": True, "checked": 10})
        ev = [{"path": "x", "value": 1}]
        with mock.patch.object(mod, "verify_with_editor_re", side_effect=[baseline_res, actual_res]) as m:
            res = mod.verify_with_baseline_diff(
                "real.fmf", "baseline.fmf", save_after_load=True, expected_values=ev
            )
        self.assertTrue(res["ok"])
        first_call, second_call = m.call_args_list
        self.assertFalse(first_call.kwargs["save_after_load"])
        self.assertIsNone(first_call.kwargs["expected_values"])
        self.assertTrue(second_call.kwargs["save_after_load"])
        self.assertEqual(second_call.kwargs["expected_values"], ev)

    def test_mcp_tool_re_verify_fmf_baseline_routing(self):
        """MCP tool_re_verify_fmf routes to baseline diff only when baseline_fmf given (mocked)."""
        import mcp_server
        import fm27_editor_re_verify
        from unittest import mock

        if REPO_ROOT not in sys.path:
            sys.path.insert(0, REPO_ROOT)
        fake = {"ok": True}
        with mock.patch.object(fm27_editor_re_verify, "verify_with_editor_re", return_value=fake) as m1, \
             mock.patch.object(fm27_editor_re_verify, "verify_with_baseline_diff", return_value=fake) as m2:
            res = mcp_server.tool_re_verify_fmf("x.fmf")
            self.assertEqual(res, fake)
            m1.assert_called_once()
            m2.assert_not_called()
            self.assertTrue(m1.call_args.kwargs["run_rules_test"])
            self.assertFalse(m1.call_args.kwargs["save_after_load"])

            res = mcp_server.tool_re_verify_fmf("x.fmf", baseline_fmf="b.fmf", verify_values=True)
            self.assertEqual(res, fake)
            m2.assert_called_once()
            self.assertEqual(m2.call_args.args[0], "x.fmf")
            self.assertEqual(m2.call_args.args[1], "b.fmf")
            self.assertTrue(m2.call_args.kwargs["save_after_load"])

    def test_activation_baseline_spec(self):
        """activation_baseline_spec: minimal, generic, offline-valid for Germany & China."""
        import fm27_editor_verify

        if not os.path.isdir(fm27_editor_verify.BASIC_COMPS_DIR):
            self.skipTest("official basic_comps not extracted (run fm27.py init)")
        for uid in (771, 110):
            spec = fm27_editor_verify.activation_baseline_spec(uid)
            self.assertEqual(spec["nation"], uid)
            self.assertEqual(spec["scope"], "nation")
            # Minimal & generic: no tested-feature fields may leak into the baseline
            self.assertNotIn("fixture_rules", spec)
            self.assertNotIn("cups", spec)
            self.assertNotIn("super_cups", spec)
            self.assertNotIn("tournaments", spec)
            for d in spec["divisions"]:
                for forbidden in (
                    "relegation_playoff_places",
                    "relegation_playoff_two_legged",
                    "admin_points_deduction",
                    "tiebreakers",
                ):
                    self.assertNotIn(forbidden, d)
            self.assertGreaterEqual(len(spec["divisions"]), 1)
            if len(spec["divisions"]) >= 2:
                div0, div1 = spec["divisions"][0], spec["divisions"][1]
                self.assertEqual(div1["level"], 1)
                self.assertEqual(div1["promotion_places"], 2)
                self.assertEqual(div1["relegation_places"], 2)
                # level 0->1 conservation must hold for the spec to be valid
                self.assertEqual(div0.get("relegation_places"), div1["promotion_places"])
            # Team counts/comp UIDs come from the official basic_comps baseline (no hardcoding)
            baseline = fm27_editor_verify.get_nation_baseline(uid)
            reqs = baseline["required_teams"]
            self.assertEqual(spec["divisions"][0]["comp"], reqs[0]["comp_uid"])
            self.assertEqual(spec["divisions"][0]["teams"], reqs[0]["min_teams"])
            if len(spec["divisions"]) >= 2:
                self.assertEqual(spec["divisions"][1]["comp"], reqs[1]["comp_uid"])
                self.assertEqual(spec["divisions"][1]["teams"], reqs[1]["min_teams"])
                if len(reqs) >= 3:
                    self.assertEqual(spec["divisions"][1]["lower_comp"], reqs[2]["comp_uid"])

            vres = fm27_validate.validate_spec(spec, check_db=False)
            self.assertTrue(vres["ok"], f"Baseline {uid} failed validate_spec: {vres['errors']}")
            with tempfile.TemporaryDirectory() as td:
                fmf = os.path.join(td, f"baseline_{uid}.fmf")
                fm27_rules.build_rules_from_spec(spec, fmf)
                tres = fm27_rules.test_rules(fmf, run_simulator=False)
                self.assertTrue(tres["ok"], f"Baseline {uid} failed test_rules: {tres['errors']}")
                bundle = dbc_codec.extract_fmf_docs(fmf)
                raw1 = dbc_codec.encode_dbc_raw(bundle["dbc"])
                raw2 = dbc_codec.encode_dbc_raw(dbc_codec.parse_dbc_raw(raw1))
                self.assertEqual(raw1, raw2, f"Baseline {uid} failed lossless roundtrip")

    def test_official_inspector_and_editor_bridge_cli_and_mcp(self):
        if REPO_ROOT not in sys.path:
            sys.path.insert(0, REPO_ROOT)
        import fm27_editor_verify
        import mcp_server

        # Presets via MCP & CLI always work offline (no Editor 27 required)
        p_list = mcp_server.tool_rule_preset()
        self.assertTrue(p_list["ok"])
        self.assertGreaterEqual(len(p_list["presets"]), 6)
        p_ucl = mcp_server.tool_rule_preset("ucl_swiss")
        self.assertTrue(p_ucl["ok"])
        self.assertEqual(p_ucl["spec"]["tournaments"][0]["format"], "league_phase")

        cli = os.path.join(REPO_ROOT, "fm27.py")
        cp = subprocess.run(
            [sys.executable, "-W", "error::ResourceWarning", cli, "preset", "--list"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIn("ucl_swiss", cp.stdout)
        self.assertIn("relegation_playoff", cp.stdout)

        procs = fm27_editor_verify.check_fm_processes()
        self.assertIn("fm27_running", procs)

        # Official sicomps & basic_comps inspection (runs automatically when Editor 27 is installed locally)
        if fm27_editor_verify.get_sicomps_path():
            s_res = mcp_server.tool_official_comp("comp_ger_first_1437", mode="inspect")
            self.assertTrue(s_res["ok"], s_res)
            self.assertEqual(s_res["summary"]["stages"][1]["id"], "rele")
        if os.path.isdir(fm27_editor_verify.BASIC_COMPS_DIR):
            b_res = mcp_server.tool_official_comp("chn", mode="baseline")
            self.assertTrue(b_res["ok"], b_res)
            self.assertEqual(b_res["nation_uid"], 110)


    def test_raw_rule_field_encoder_and_overrides(self):
        import fm27_rules

        f = fm27_rules.encode_raw_rule_field("OvSY", 2025)
        self.assertEqual(f["value"], 2025)
        self.assertTrue(fm27_rules.encode_raw_rule_field("vwon", True)["value"])
        d = fm27_rules.encode_raw_rule_field("end_date", "2026-01-01")
        self.assertEqual(d["tag"], "endt")
        self.assertEqual(d["value"]["iso"], "2026-01-01")
        self.assertEqual(fm27_rules.encode_raw_rule_field("priority", 1)["tag"], "prio")
        with self.assertRaises(ValueError):
            fm27_rules.encode_raw_rule_field("not_a_field", 1)

        meta = [{"tag": "fles", "type": 11, "value": [
            {"flag": 1, "type": 10, "value": [{"tag": "ftye", "type": 17, "value": 4}]}
        ]}]
        fm27_rules.apply_advanced_overrides(
            meta, [{"path": "fles[0]", "tag": "OvSY", "value": 2025}]
        )
        rec = meta[0]["value"][0]["value"]
        self.assertTrue(any(x.get("tag") == "OvSY" and x.get("value") == 2025 for x in rec))

    def test_rules_coverage_report(self):
        import fm27_rules

        cov = fm27_rules.rules_coverage()
        self.assertGreater(cov["feature_field_count"], 0)
        self.assertGreater(cov["tag4_count"], 0)
        self.assertIn("pyramid", cov["built"])
        self.assertIsInstance(cov["missing_4char"], list)
        self.assertEqual(cov["long_ui_mapped_count"], cov["long_ui_count"])


    def test_entity_extra_fields_and_root_overrides(self):
        import tempfile
        import fm27_editor_verify
        import fm27_rules

        spec = fm27_editor_verify.generate_preset("pyramid")
        spec["overridden_start_year"] = 2025
        spec["divisions"][0]["extra_fields"] = [{"tag": "colour", "value": "#FF0000"}]
        for fr in spec.get("fixture_rules") or []:
            fr["max_subs"] = 7
            fr["period"] = 2
            fr["priority"] = 1
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "entity_extras.fmf")
            fm27_rules.build_rules_from_spec(spec, out, mode="afe0")
            bundle = dbc_codec.extract_fmf_docs(out)
            seen = []

            def walk(x):
                if isinstance(x, dict):
                    if x.get("tag") in ("OvSY", "colr", "SBmx", "perd", "prio"):
                        seen.append((x.get("tag"), x.get("value")))
                    for v in x.values():
                        walk(v)
                elif isinstance(x, list):
                    for v in x:
                        walk(v)

            walk(bundle["dbc"]["meta"])
            self.assertIn(("OvSY", 2025), seen)
            self.assertTrue(any(t == "colr" for t, _ in seen))
            self.assertTrue(any(t == "SBmx" and v == 7 for t, v in seen))
            self.assertTrue(fm27_rules.test_rules(out, run_simulator=False)["ok"])


    def test_advanced_feature_records(self):
        import tempfile
        import fm27_editor_verify
        import fm27_rules

        spec = fm27_editor_verify.generate_preset("split")
        d0 = spec["divisions"][0]
        d0["average_points"] = {"index": 0, "type": 0, "years": 2}
        d0["promotion_playoffs"] = {
            "index": 0, "number_promoted_teams": 2,
            "semi_final_legs": 2, "final_legs": 1,
        }
        d0["opening_closing"] = {
            "index": 0,
            "comp_1": spec["divisions"][0]["comp"],
            "comp_2": spec["divisions"][1]["comp"],
            "start_date": spec["season_start"],
            "end_date": spec["season_end"],
        }
        d0["fixture_schedule_across_groups"] = {
            "index": 0, "number_matches": 2,
            "groups": [{"group_index": 0, "other_group_index": 1,
                        "number_teams": 4, "number_rounds": 1}],
        }
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "advanced_features.fmf")
            fm27_rules.build_rules_from_spec(spec, out, mode="afe0")
            bundle = dbc_codec.extract_fmf_docs(out)
            tags = set()

            def walk(x):
                if isinstance(x, dict):
                    if isinstance(x.get("tag"), str):
                        tags.add(x["tag"])
                    for v in x.values():
                        walk(v)
                elif isinstance(x, list):
                    for v in x:
                        walk(v)

            walk(bundle["dbc"]["meta"])
            for tag in ("AFav", "AFpp", "AFoc", "AFgf", "indx", "gcfp", "gpid", "goid"):
                self.assertIn(tag, tags)
            self.assertTrue(fm27_rules.test_rules(out, run_simulator=False)["ok"])


    def test_offline_rule_field_fallback(self):
        """Test that rule fields work in offline mode when schema is not available."""
        import fm27_rules
        import unittest.mock

        # Save original function to restore later
        original_load_rules_schema = fm27_rules.load_rules_schema
        original_fields = fm27_rules._RAW_RULE_SCHEMA_FIELDS

        try:
            # Mock load_rules_schema to return empty schema (simulate no schema file)
            with unittest.mock.patch('fm27_rules.load_rules_schema') as mock_load:
                mock_load.return_value = {}

                # Clear the cached schema fields
                fm27_rules._RAW_RULE_SCHEMA_FIELDS = None

                # Test the builtin fields work correctly
                f1 = fm27_rules.encode_raw_rule_field("OvSY", 2025)
                self.assertEqual(f1["tag"], "OvSY")
                self.assertEqual(f1["value"], 2025)

                f2 = fm27_rules.encode_raw_rule_field("OvEY", 2030)
                self.assertEqual(f2["tag"], "OvEY")
                self.assertEqual(f2["value"], 2030)

                f3 = fm27_rules.encode_raw_rule_field("vwon", True)
                self.assertEqual(f3["tag"], "vwon")
                self.assertTrue(f3["value"])

                # Test that invalid field still raises ValueError
                with self.assertRaises(ValueError):
                    fm27_rules.encode_raw_rule_field("not_a_field", 1)

                # Test that rules_coverage works in offline mode
                coverage = fm27_rules.rules_coverage()

                self.assertEqual(coverage["schema_source"], "builtin")
                self.assertGreater(coverage["feature_field_count"], 0)

        finally:
            # Restore original values
            fm27_rules.load_rules_schema = original_load_rules_schema
            fm27_rules._RAW_RULE_SCHEMA_FIELDS = original_fields

class TestEditorReVerifyModule(unittest.TestCase):
    """Offline & structural unit tests for pure-RE verifier tools/fm27_editor_re_verify.py."""

    def test_zero_gui_automation_and_inner_payload_inspection(self):
        import fm27_editor_re_verify

        src_path = os.path.join(REPO_ROOT, "tools", "fm27_editor_re_verify.py")
        with open(src_path, "r", encoding="utf-8") as f:
            src = f.read()
        # Strip module docstring comments when checking executable statements
        code_body = src.split('"""', 2)[-1]
        for forbidden in ("SendMessageW", "PostMessageW", "WM_LBUTTONDOWN", "SetCursorPos", "mouse_event", "RapidOCR", "BitBlt"):
            self.assertNotIn(forbidden, code_body, f"GUI automation primitive {forbidden!r} must not appear in fm27_editor_re_verify.py")

        stem, ext = fm27_editor_re_verify._inspect_fmf_inner_payload(
            os.path.join(REPO_ROOT, "examples", "csl_cross_year.fmf")
        )
        self.assertTrue(len(stem) > 0)
        self.assertEqual(ext, ".dbc")

        stem2, ext2 = fm27_editor_re_verify._inspect_fmf_inner_payload(
            os.path.join(REPO_ROOT, "examples", "ai_league_rules.fmf")
        )
        self.assertTrue(len(stem2) > 0)
        self.assertEqual(ext2, ".dbc")

    def test_missing_file_and_offline_fast_fail_schema(self):
        import fm27_editor_re_verify

        required_keys = {"ok", "load_ok", "test_rules_ok", "activated_leagues", "editor_messages", "elapsed_sec"}

        missing = fm27_editor_re_verify.verify_with_editor_re(
            os.path.join(REPO_ROOT, "examples", "__nonexistent__.fmf")
        )
        if sys.platform == "win32":
            self.assertTrue(required_keys.issubset(missing.keys()))
            self.assertFalse(missing["ok"])
            self.assertFalse(missing["load_ok"])
            self.assertIn("not found", missing["error"].lower())

        # Corrupt a rule package (remove required stage 'tems') -> offline fast-fail without launching Editor 27
        csl_path = os.path.join(REPO_ROOT, "examples", "ai_league_rules.fmf")
        bundle = dbc_codec.extract_fmf_docs(csl_path)
        fles = {f["tag"]: f for f in bundle["dbc"]["meta"]}["fles"]["value"]
        s0 = {f["tag"]: f for f in fles[1]["value"]}["stgs"]["value"][0]["value"]
        s0[:] = [f for f in s0 if f["tag"] != "tems"]
        with tempfile.TemporaryDirectory() as td:
            bad_fmf = os.path.join(td, "bad_offline.fmf")
            dbc_codec.pack_from_lossless_json(bundle, bad_fmf)
            res = fm27_editor_re_verify.verify_with_editor_re(bad_fmf)
            if sys.platform == "win32":
                self.assertTrue(required_keys.issubset(res.keys()))
                self.assertFalse(res["ok"])
                self.assertFalse(res["load_ok"])
                self.assertFalse(res["test_rules_ok"])
                self.assertFalse(res.get("offline_ok", True))
                self.assertTrue(any("[offline-rules]" in m for m in res["editor_messages"]))

    def test_preferences_backup_and_restore(self):
        import fm27_editor_re_verify

        with tempfile.TemporaryDirectory() as appdata_sim:
            prefs_v2 = os.path.join(appdata_sim, "Preferences", "version 2")
            os.makedirs(prefs_v2)
            p_xml = os.path.join(prefs_v2, "last_save_folder_v2.xml")
            with open(p_xml, "w", encoding="utf-8") as f:
                f.write("<orig/>")
            bak = fm27_editor_re_verify._backup_preferences(appdata_sim)
            self.assertIsNotNone(bak)
            # Mutate + add extra file
            with open(p_xml, "w", encoding="utf-8") as f:
                f.write("<mutated/>")
            extra_xml = os.path.join(prefs_v2, "extra_temp.xml")
            with open(extra_xml, "w", encoding="utf-8") as f:
                f.write("<extra/>")
            fm27_editor_re_verify._restore_preferences(bak)
            with open(p_xml, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "<orig/>")
            self.assertFalse(os.path.exists(extra_xml))

    def test_value_manifest_records_pre_encoding_value(self):
        import dbc_codec

        pb = dbc_codec.PatchBuilder("manifest-test")
        pb.add_raw_change(1, 123, 123, "PCAB", dbc_codec.TYPE_U8, 196)
        self.assertEqual(
            pb.value_manifest[-1],
            {"dtty": 1, "duni": [123, 123], "prty": "PCAB", "kind": "scalar", "value": 196},
        )

    def test_value_comparator_detects_signed_truncation(self):
        import fm27_editor_re_verify

        prty = int.from_bytes(b"PCAB", "big")

        def chg(v):
            return [
                {"tag": "dtty", "type": 17, "value": 1},
                {"tag": "duni", "type": 15, "value": [123, 123]},
                {"tag": "prty", "type": 2, "value": prty},
                {"tag": "nwvl", "type": 17, "value": v},
            ]

        bundle = {"dbc": {"changes": [chg(-60)]}}
        bad = [{"dtty": 1, "duni": [123, 123], "prty": "PCAB", "value": 196}]
        rep = fm27_editor_re_verify.compare_patch_values(bundle, bundle, expected_values=bad)
        self.assertFalse(rep["ok"])
        self.assertEqual(rep["mismatched_count"], 1)
        self.assertEqual(rep["mismatched"][0]["actual"], -60)

        good = [{"dtty": 1, "duni": [123, 123], "prty": "PCAB", "value": -60}]
        rep2 = fm27_editor_re_verify.compare_patch_values(bundle, bundle, expected_values=good)
        self.assertTrue(rep2["ok"])
        self.assertEqual(rep2["matched"], 1)

    def test_list_value_comparator(self):
        import fm27_editor_re_verify

        def change(list_tag, field, value, val_type=17):
            return [
                {"tag": "dtty", "type": 17, "value": 3},
                {"tag": "duni", "type": 15, "value": [680, 680]},
                {"tag": "prty", "type": 2, "value": int.from_bytes(list_tag.encode(), "big")},
                {"tag": "nwvl", "type": 10, "value": [
                    {"tag": "id  ", "type": 2, "value": int.from_bytes(field.encode(), "big")},
                    {"tag": "valu", "type": val_type, "value": value},
                    {"tag": "lsop", "type": 17, "value": 1},
                ]},
            ]

        bundle = {"dbc": {"changes": [change("Tko1", "ksfg", "cc0000ff", 13)]}}
        manifest = [{
            "dtty": 3, "duni": [680, 680], "prty": "Tko1", "kind": "list",
            "field_prty": "ksfg", "field_kind": "color", "value": "cc0000ff",
        }]
        rep = fm27_editor_re_verify.compare_patch_values(bundle, bundle, expected_values=manifest)
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["list_matched"], 1)

        bad = dict(manifest[0], value="00ff00ff")
        rep2 = fm27_editor_re_verify.compare_patch_values(bundle, bundle, expected_values=[bad])
        self.assertFalse(rep2["ok"])
        self.assertEqual(rep2["list_missing_count"], 1)

    def test_rule_value_comparator(self):
        import fm27_editor_re_verify

        def meta(ftye_type, ftye_val):
            return {"fles": {"tag": "fles", "type": 11, "value": [
                {"tag": "ftye", "type": ftye_type, "value": ftye_val},
                {"tag": "name", "type": 26, "value": "X"},
            ]}}

        rep = fm27_editor_re_verify.compare_rule_values(meta(17, 4), meta(2, 4), ["fles"])
        self.assertTrue(rep["ok"])
        self.assertGreater(rep["matched"], 0)

        rep2 = fm27_editor_re_verify.compare_rule_values(meta(17, 4), meta(2, 5), ["fles"])
        self.assertFalse(rep2["ok"])
        self.assertEqual(rep2["mismatched_count"], 1)

        saved_extra = meta(2, 4)
        saved_extra["fles"]["value"].append({"tag": "extra", "type": 3, "value": True})
        rep3 = fm27_editor_re_verify.compare_rule_values(meta(17, 4), saved_extra, ["fles"])
        self.assertTrue(rep3["ok"])
        self.assertEqual(rep3["extra_count"], 1)
        reordered = meta(2, 4)
        reordered["fles"]["value"].reverse()
        rep4 = fm27_editor_re_verify.compare_rule_values(meta(17, 4), reordered, ["fles"])
        self.assertTrue(rep4["ok"])
        self.assertEqual(rep4["mismatched_count"], 0)

    def test_mcp_tool_missing_file(self):
        import mcp_server

        res = mcp_server.tool_re_verify_fmf(
            os.path.join(REPO_ROOT, "examples", "__nonexistent__.fmf")
        )
        self.assertFalse(res["ok"])
        self.assertIn("not found", res["error"].lower())


if __name__ == "__main__":
    unittest.main()
