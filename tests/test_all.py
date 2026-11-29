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
                {"table": "Competition", "uid": 1301385, "field": "Crpt", "value": 200, "type": "int"},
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

    @unittest.skipUnless(HAS_SQLITE, "Local SQLite entity index not built")
    def test_mcp_find_and_schema_search(self):
        if REPO_ROOT not in sys.path:
            sys.path.insert(0, REPO_ROOT)
        import mcp_server

        f_res = mcp_server.tool_find("club", "曼联", limit=3)
        self.assertTrue(f_res["ok"])
        self.assertGreaterEqual(f_res["count"], 1)

        s_res = mcp_server.tool_search_schema("foreign", scope="rules", limit=5)
        self.assertTrue(s_res["ok"])
        self.assertGreaterEqual(s_res["rule_total"] + s_res["rule_enum_total"], 1)

        s_db = mcp_server.tool_search_schema("finishing", scope="db", entity="player", limit=5)
        self.assertTrue(s_db["ok"])
        self.assertGreaterEqual(s_db["db_total"], 1)


if __name__ == "__main__":
    unittest.main()
