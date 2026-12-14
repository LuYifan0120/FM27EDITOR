"""Comprehensive offline + roundtrip tests for 100% League & Advanced Rules coverage."""
import json
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "tools"))

import dbc_codec
import fm27_rules
import fm27_validate
import fmf_decrypt


def _walk_tags(val, out: dict):
    if isinstance(val, dict):
        if isinstance(val.get("tag"), str):
            out[val["tag"]] = val
        for child in val.values():
            _walk_tags(child, out)
    elif isinstance(val, list):
        for child in val:
            _walk_tags(child, out)


class TestAdvancedRules100Pct(unittest.TestCase):
    def test_full_catalog_and_recursive_encoding_offline(self):
        old_fields = fm27_rules._RAW_RULE_SCHEMA_FIELDS
        old_enums = fm27_rules._RAW_RULE_SCHEMA_ENUMS
        old_map = fm27_rules._RULE_UI_TAG_MAP
        try:
            fm27_rules._RAW_RULE_SCHEMA_FIELDS = None
            fm27_rules._RAW_RULE_SCHEMA_ENUMS = None
            fm27_rules._RULE_UI_TAG_MAP = None
            with mock.patch.object(fm27_rules, "load_rules_schema", return_value={}):
                self.assertGreaterEqual(len(fm27_rules._BUILTIN_RULE_FIELDS), 3440)
                ui_map = fm27_rules._rule_ui_tag_map()
                self.assertGreaterEqual(len(ui_map), 2970)

                # Recursive record/list/id/date_fields encoding offline
                f_rec = fm27_rules.encode_raw_rule_field("AFav", {"index": 1, "type": 0, "year": 3})
                self.assertEqual(f_rec["tag"], "AFav")
                self.assertEqual(f_rec["type"], dbc_codec.TYPE_RECORD)
                self.assertEqual({x["tag"]: x["value"] for x in f_rec["value"]}, {"indx": 1, "type": 0, "year": 3})

                f_id = fm27_rules.encode_raw_rule_field("BKst", "leag")
                self.assertEqual(f_id["type"], dbc_codec.TYPE_U32)
                self.assertEqual(f_id["value"], dbc_codec.fourcc_to_u32("leag"))

                f_df = fm27_rules.encode_raw_rule_field("COdt", {"day": 15, "month": 7, "year": 2026})
                self.assertEqual(f_df["type"], dbc_codec.TYPE_RECORD)
                df_map = {x["tag"]: x["value"] for x in f_df["value"]}
                self.assertEqual((df_map["dyom"], df_map["mont"], df_map["year"]), (15, 7, 26))

                # Verify 100% of extracted XML long UI names (when schema file exists)
                if os.path.isfile(fm27_rules.RULE_SCHEMA_JSON):
                    with open(fm27_rules.RULE_SCHEMA_JSON, encoding="utf-8") as f:
                        sc = json.load(f)
                    long_names = [
                        re.sub(r"_+", "_", re.sub(r"[^a-z0-9]+", "_", k.lower())).strip("_")
                        for k in sc.get("fields", {})
                        if len(k) > 4
                    ]
                    long_names = [k for k in long_names if k]
                    missing = [k for k in long_names if k not in ui_map]
                    self.assertEqual(missing, [], f"Unmapped long UI names: {missing[:10]}")
        finally:
            fm27_rules._RAW_RULE_SCHEMA_FIELDS = old_fields
            fm27_rules._RAW_RULE_SCHEMA_ENUMS = old_enums
            fm27_rules._RULE_UI_TAG_MAP = old_map

    def test_safe_fmf_stem_sanitizes_unsafe_chars_in_rule_builders(self):
        with tempfile.TemporaryDirectory() as td:
            out_l = os.path.join(td, "league_unsafe.fmf")
            rb = fm27_rules.LeagueRuleBuilder(title="CSL: Test / 2026?", nation="China")
            rb.add_division(comp="Chinese Super League", level=0, teams=16, rounds=2)
            rb.write_fmf(out_l, magic=b"afe.", comp_mode=0)
            entries_l = [
                e[0].decode("utf-8", "replace") + e[1].decode("utf-8", "replace")
                for e in fmf_decrypt.parse_archive(out_l)["top_entries"]
            ]
            self.assertIn("CSL_ Test _ 2026_.dbc", entries_l)

            out_t = os.path.join(td, "tour_unsafe.fmf")
            tb = fm27_rules.TournamentRuleBuilder(title="Cup: A/B*2026", scope="international")
            tb.add_tournament(comp="FIFA World Cup", teams=48, groups=12, knockout_teams=32)
            tb.write_fmf(out_t, magic=b"afe.", comp_mode=0)
            entries_t = [
                e[0].decode("utf-8", "replace") + e[1].decode("utf-8", "replace")
                for e in fmf_decrypt.parse_archive(out_t)["top_entries"]
            ]
            self.assertIn("Cup_ A_B_2026.dbc", entries_t)

    def test_nation_transfer_loan_workpermit_discipline_and_reserves_roundtrip(self):
        spec = {
            "title": "China Advanced Rules Nation Test",
            "nation": "China",
            "season_start": "2026-03-01",
            "season_end": "2026-11-25",
            "season_update_day": "01-10",
            "preseason_preparation_days": 45,
            "preseason_max_days_for_friendlies": 30,
            "late_preseason_preparation_days": 21,
            "discipline": {
                "name": "China Custom Discipline",
                "yellow_limit": 4,
                "yellow_ban": 1,
                "red_ban": 2,
                "red_card_rule": 1,
                "ban_scope": 3,
                "serious_red_ban_scope": 4,
                "suspended_for_serious_red": True,
            },
            "transfer_rules": {
                "use_bosman_rules": True,
                "transfer_ban_days": 180,
                "free_transfers_until_june": True,
                "national_transfer_fee_limit": False,
                "non_eu_players": 4,
                "loan_players_counted_as_bought": 2,
            },
            "loan_rules": [
                {"type": 2, "subtype": 1, "value": 8, "player_type": 0},
                {"type": 0, "expiry_days": 4096, "player_type": 1},
            ],
            "work_permit_rules": {"id": 2003529837},
            "transfer_windows": [
                {
                    "start": "01-15", "end": "02-28", "deadline_day": True,
                    "window_type": 1, "min_level": 0, "max_level": 1,
                    "squad_selection_window": True, "start_year": 26,
                }
            ],
            "reserve_leagues": {
                "enabled": True,
                "reserve_type": 6,
                "non_optional_reserves": [0],
                "leagues": [
                    {
                        "reserve_team_type": 0, "type": 2,
                        "start_date": "03-10", "end_date": "11-10",
                        "number_dates": 20, "teams": 16,
                        "match_days_ratio": 1, "match_day": {"day_of_week": 1, "time": 1500},
                    }
                ],
            },
            "divisions": [
                {
                    "comp": "Chinese Super League", "level": 0, "teams": 16,
                    "rounds": 2, "relegation_places": 2,
                },
                {
                    "comp": "中甲", "level": 1, "teams": 16,
                    "rounds": 2, "promotion_places": 2, "lower_comp": 130932,
                },
            ],
        }
        val = fm27_validate.validate_spec(spec, check_db=True)
        self.assertTrue(val["ok"], val["errors"])

        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "nation_adv.fmf")
            fm27_rules.build_rules_from_spec(spec, out, mode="afe0")
            rep = fm27_rules.test_rules(out, run_simulator=False)
            self.assertTrue(rep["ok"], rep["errors"])

            root_rec = {
                f["tag"]: f for f in dbc_codec.extract_fmf_docs(out)["dbc"]["meta"]
                if f["tag"] == "fles"
            }["fles"]["value"][0]["value"]
            rm = {f["tag"]: f["value"] for f in root_rec}
            self.assertEqual(rm["pspd"], 45)
            self.assertEqual(rm["pmdf"], 30)
            self.assertEqual(rm["Lpsd"], 21)
            trrl = {f["tag"]: f["value"] for f in rm["trrl"]}
            self.assertEqual(trrl["tbnd"], 180)
            self.assertTrue(trrl["frtj"])
            self.assertEqual(trrl["cnem"], 4)
            self.assertEqual(trrl["lpcr"], 2)
            self.assertEqual(len(rm["lnrl"]), 2)
            self.assertEqual({f["tag"]: f["value"] for f in rm["wkpm"]}["id  "], 2003529837)
            self.assertEqual(rm["rsno"][0]["value"], 0)
            rsv0 = {f["tag"]: f["value"] for f in rm["rsvl"][0]["value"]}
            self.assertEqual(rsv0["nmdt"], 20)
            tw0 = {f["tag"]: f["value"] for f in rm["trwi"][0]["value"]}
            self.assertTrue(tw0["Ufss"])
            self.assertEqual(tw0["styr"], 26)

    def test_advanced_comps_multistage_and_overrides_ops(self):
        spec = {
            "title": "China Multistage Advanced Comp Test",
            "nation": "China",
            "season_start": "2026-03-01",
            "season_end": "2026-11-25",
            "season_update_day": "01-10",
            "fixture_rules": [{"subs_used": 5, "subs_bench": 9}],
            "advanced_comps": [
                {
                    "comp": "Chinese Super League",
                    "type": 1,
                    "level": 0,
                    "teams": 16,
                    "stages": [
                        {
                            "stage_id": "leag",
                            "index": 0,
                            "type": 1,
                            "teams": 16,
                            "rounds_count": 2,
                            "points_win": 3,
                            "points_draw": 1,
                            "points_loss": 0,
                            "tiebreakers": ["gd", "gf"],
                            "team_sources": [{"id": 1, "comp": "Chinese Super League", "max_teams": 16}],
                            "schedule": {
                                "start_date": "2026-03-07",
                                "end_date": "2026-10-31",
                                "time": 1935,
                                "match_days": [{"day": 7, "time": 1935}],
                            },
                            "qualification_rules": [
                                {"id": 2, "fate_stage": 1, "top_position": 0, "bottom_position": 3}
                            ],
                        },
                        {
                            "stage_id": "chpl",
                            "index": 1,
                            "type": 0,
                            "teams": 4,
                            "requirements": [{"stage_index": 0}],
                            "team_sources": [{"id": 2, "stage_index": 0}],
                            "knockout": {
                                "teams": 4,
                                "start_date": "2026-11-05",
                                "end_date": "2026-11-22",
                                "two_legged_semis": True,
                            },
                            "stage_fates": [
                                {"type": 52, "stage_name_id": 20, "team": 0, "league_fate": 1, "set_on_reserve": False, "stage_index": 0},
                            ],
                        },
                    ],
                }
            ],
            "advanced_overrides": [
                {
                    "path": "fles[0]",
                    "op": "set",
                    "tag": "overridden_start_year",
                    "value": 2026,
                },
                {
                    "path": "fles[0]",
                    "op": "set",
                    "tag": "preseason_preparation_days",
                    "value": 35,
                },
                {
                    "path": "fles[comp=Chinese Super League].stgs[0]",
                    "op": "set",
                    "tag": "points_for_win",
                    "value": 4,
                },
                {
                    "path": "fles[comp=Chinese Super League].stgs[0].qurl",
                    "op": "append",
                    "value": {"id": 1, "topp": 4, "btpl": 7},
                },
                {
                    "path": "fles[0]",
                    "op": "set",
                    "tag": "OvEY",
                    "value": 2030,
                },
                {
                    "path": "fles[0]",
                    "op": "remove",
                    "tag": "OvEY",
                },
            ],
        }
        val = fm27_validate.validate_spec(spec, check_db=True)
        self.assertTrue(val["ok"], val["errors"])

        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "multistage.fmf")
            fm27_rules.build_rules_from_spec(spec, out, mode="afe0")
            rep = fm27_rules.test_rules(out, run_simulator=False)
            self.assertTrue(rep["ok"], rep["errors"])

            fles = {
                f["tag"]: f for f in dbc_codec.extract_fmf_docs(out)["dbc"]["meta"]
                if f["tag"] == "fles"
            }["fles"]["value"]
            root_tags = {f["tag"]: f["value"] for f in fles[0]["value"]}
            self.assertEqual(root_tags["OvSY"], 2026)
            self.assertEqual(root_tags["pspd"], 35)
            self.assertNotIn("OvEY", root_tags)

            csl_rec = {f["tag"]: f["value"] for f in fles[1]["value"]}
            self.assertEqual(len(csl_rec["stgs"]), 2)
            st0 = {f["tag"]: f["value"] for f in csl_rec["stgs"][0]["value"]}
            self.assertEqual(st0["pwin"], 4)
            self.assertEqual(len(st0["qurl"]), 2)
            self.assertEqual({f["tag"]: f["value"] for f in st0["qurl"][1]["value"]}["topp"], 4)

    def test_base_fmf_clone_patch_and_validation_rejects_bad_advanced_specs(self):
        base_spec = {
            "title": "Base China FMF",
            "nation": "China",
            "season_start": "2026-03-01",
            "season_end": "2026-11-25",
            "divisions": [
                {"comp": "Chinese Super League", "level": 0, "teams": 16, "rounds": 2},
            ],
        }
        with tempfile.TemporaryDirectory() as td:
            base_fmf = os.path.join(td, "base.fmf")
            out_fmf = os.path.join(td, "patched.fmf")
            fm27_rules.build_rules_from_spec(base_spec, base_fmf, mode="afe0")

            patch_spec = {
                "title": "Patched From Base FMF",
                "base_fmf": base_fmf,
                "edit_clubs": [{"club": "Shanghai Port", "reputation": 6650}],
                "advanced_overrides": [
                    {
                        "path": "fles[comp=Chinese Super League].stgs[0]",
                        "op": "set",
                        "tag": "points_for_win",
                        "value": 4,
                    },
                    {
                        "path": "fles[0].fixture_rules[0]",
                        "op": "set",
                        "tag": "max_subs",
                        "value": 6,
                    },
                ],
            }
            val = fm27_validate.validate_spec(patch_spec, check_db=True)
            self.assertTrue(val["ok"], val["errors"])
            res = fm27_rules.build_rules_from_spec(patch_spec, out_fmf, mode="afe0")
            self.assertGreaterEqual(res["changes"], 1)
            rep = fm27_rules.test_rules(out_fmf, run_simulator=False)
            self.assertTrue(rep["ok"], rep["errors"])

            meta = {f["tag"]: f for f in dbc_codec.extract_fmf_docs(out_fmf)["dbc"]["meta"]}
            fles = meta["fles"]["value"]
            fx0 = {f["tag"]: f["value"] for f in fles[0]["value"]}[
                "fxrl"
            ][0]["value"]
            self.assertEqual({f["tag"]: f["value"] for f in fx0}["SBmx"], 6)
            st0 = {f["tag"]: f["value"] for f in {f["tag"]: f["value"] for f in fles[1]["value"]}["stgs"][0]["value"]}
            self.assertEqual(st0["pwin"], 4)

        # Invalid specs must fail closed in validate_spec
        bad = {
            "title": "Bad Advanced Spec",
            "nation": "China",
            "advanced_comps": [{
                "comp": "Chinese Super League",
                "stages": [{"type": 1, "requirements": [{"stage_index": 99}]}],
            }],
            "advanced_overrides": [{"path": "fles[0]", "op": "bogus", "tag": "OvSY", "value": 2026}],
        }
        bval = fm27_validate.validate_spec(bad, check_db=False)
        self.assertFalse(bval["ok"])
        self.assertGreaterEqual(len(bval["errors"]), 2)

    def test_afpp_and_afoc_build_runnable_multistage_rules(self):
        spec = {
            "title": "China AFpp AFoc Runnable Test",
            "nation": "China",
            "season_start": "2026-03-01",
            "season_end": "2026-11-25",
            "season_update_day": "01-10",
            "divisions": [
                {
                    "comp": "Chinese Super League",
                    "level": 0,
                    "teams": 16,
                    "rounds": 2,
                    "relegation_places": 3,
                    "opening_closing": {
                        "index": 0,
                        "comp_1": "Chinese Super League",
                        "comp_2": "中甲",
                        "start_date": "2026-03-01",
                        "end_date": "2026-11-25",
                    },
                },
                {
                    "comp": "中甲",
                    "level": 1,
                    "teams": 16,
                    "rounds": 2,
                    "promotion_places": 2,
                    "promotion_playoffs": {
                        "index": 0,
                        "teams": 4,
                        "number_promoted_teams": 1,
                        "semi_final_legs": 2,
                        "final_legs": 1,
                    },
                },
            ],
        }
        val = fm27_validate.validate_spec(spec, check_db=True)
        self.assertTrue(val["ok"], val["errors"])
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "afpp_afoc.fmf")
            fm27_rules.build_rules_from_spec(spec, out, mode="afe0")
            rep = fm27_rules.test_rules(out, run_simulator=False)
            self.assertTrue(rep["ok"], rep["errors"])
            fles = {f["tag"]: f for f in dbc_codec.extract_fmf_docs(out)["dbc"]["meta"]}["fles"]["value"]
            stgs0 = {f["tag"]: f["value"] for f in fles[1]["value"]}["stgs"]
            stgs1 = {f["tag"]: f["value"] for f in fles[2]["value"]}["stgs"]
            self.assertEqual(len(stgs0), 2)
            self.assertEqual({f["tag"]: f["value"] for f in stgs0[1]["value"]}["id  "], dbc_codec.fourcc_to_u32("lge2"))
            self.assertEqual(len(stgs1), 2)
            self.assertEqual({f["tag"]: f["value"] for f in stgs1[1]["value"]}["id  "], dbc_codec.fourcc_to_u32("chpl"))

    def test_european_thirdparty_holiday_noise_filter_strict_on_patched_comps(self):
        import fm27_editor_re_verify as rv

        spec = {
            "title": "EU Filter Test",
            "nation": "China",
            "divisions": [{"comp": "Chinese Super League", "level": 0, "teams": 16, "rounds": 2}],
        }
        with tempfile.TemporaryDirectory() as td:
            fmf_path = os.path.join(td, "patch.fmf")
            fm27_rules.build_rules_from_spec(spec, fmf_path, mode="afe0")

            def _res(comp_err):
                return {
                    "ok": False, "mode": "rules", "offline_ok": True, "load_ok": True,
                    "test_rules_ok": False, "activated_leagues": ["GER-0"], "division_count": 1,
                    "db_changes": 0, "test_branch": "tsan_all", "value_report": None,
                    "comp_errors_raw": comp_err, "rule_error_count": 0, "log_error_count": 0,
                    "tester_err_count": 0, "editor_messages": [], "elapsed_sec": 1.0,
                }

            base_noise = "Comp ID 1301394, UCL (male), Club A on holiday for match on 7/7/2026"
            diff_seed_noise = "Comp ID 1301394, UCL (male), Club B on holiday for match on 8/7/2026"
            with mock.patch.object(rv, "verify_with_editor_re", side_effect=[_res(base_noise), _res(diff_seed_noise)]):
                ok_res = rv.verify_with_baseline_diff(fmf_path, fmf_path)
            self.assertTrue(ok_res["ok"], ok_res)

            # Untouched comp ID non-holiday error must STILL fail
            non_holiday = "Comp ID 1301394, UCL (male), Fixture schedule broken"
            with mock.patch.object(rv, "verify_with_editor_re", side_effect=[_res(base_noise), _res(non_holiday)]):
                bad1 = rv.verify_with_baseline_diff(fmf_path, fmf_path)
            self.assertFalse(bad1["ok"])

            # Holiday error inside a comp that IS in the patch (130931) must NEVER be filtered
            patched_err = "Comp ID 130931, CSL (male), Club C on holiday for match on 9/7/2026"
            with mock.patch.object(rv, "verify_with_editor_re", side_effect=[_res(base_noise + "\n" + patched_err), _res(patched_err.replace("Club C", "Club D"))]):
                bad2 = rv.verify_with_baseline_diff(fmf_path, fmf_path)
            self.assertFalse(bad2["ok"])

            # Stochastic Friendly date range 1/1/1900 diagnostic from baseline comp passes even across random clubs
            fr_base = "Comp ID 22, Bundesliga (male), Friendly date range for 2026 Bundesliga (1/8/2026) doesnt match with start of season (15/8/2026) (checking Bayern). Last preseason fixture date is 1/1/1900"
            fr_patch = fr_base.replace("checking Bayern", "checking Dortmund")
            with mock.patch.object(rv, "verify_with_editor_re", side_effect=[_res(fr_base), _res(fr_patch)]):
                ok_fr = rv.verify_with_baseline_diff(fmf_path, fmf_path)
            self.assertTrue(ok_fr["ok"], ok_fr)

            # Friendly date range on a Comp ID NOT failing in baseline MUST still fail strictly
            fr_new_comp = fr_base.replace("Comp ID 22,", "Comp ID 23,")
            with mock.patch.object(rv, "verify_with_editor_re", side_effect=[_res(fr_base), _res(fr_new_comp)]):
                bad3 = rv.verify_with_baseline_diff(fmf_path, fmf_path)
            self.assertFalse(bad3["ok"])

    def test_afav_and_afgf_build_runnable_rules_and_group_stage_conservation(self):
        spec = {
            "title": "China AFav AFgf Unit Test",
            "nation": "China",
            "season_start": "2026-03-01",
            "season_end": "2026-11-25",
            "season_update_day": "01-10",
            "divisions": [
                {
                    "comp": "Chinese Super League",
                    "level": 0,
                    "teams": 16,
                    "rounds": 2,
                    "relegation_places": 2,
                    "average_points": {"index": 0, "type": 0, "years": 2},
                },
                {
                    "comp": "中甲",
                    "level": 1,
                    "teams": 16,
                    "rounds": 2,
                    "promotion_places": 2,
                    "relegation_places": 2,
                    "lower_comp": "中乙",
                    "fixture_schedule_across_groups": {
                        "index": 0,
                        "groups": [{"group_index": 0, "other_group_index": 1, "number_rounds": 1}],
                    },
                },
            ],
        }
        val = fm27_validate.validate_spec(spec, check_db=True)
        self.assertTrue(val["ok"], val["errors"])
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "afav_afgf.fmf")
            fm27_rules.build_rules_from_spec(spec, out, mode="afe0")
            rep = fm27_rules.test_rules(out, run_simulator=False)
            self.assertTrue(rep["ok"], rep["errors"])
            fles = {f["tag"]: f for f in dbc_codec.extract_fmf_docs(out)["dbc"]["meta"]}["fles"]["value"]
            c0 = {f["tag"]: f["value"] for f in fles[1]["value"]}
            c1 = {f["tag"]: f["value"] for f in fles[2]["value"]}
            self.assertIn("avpt", c0)
            self.assertEqual(len(c0["stgs"]), 2)
            self.assertEqual({f["tag"]: f["value"] for f in c0["stgs"][1]["value"]}["type"], 8)
            st1 = {f["tag"]: f["value"] for f in c1["stgs"][0]["value"]}
            self.assertEqual(st1["type"], 2)
            self.assertEqual(st1["ngps"], 2)
            self.assertIn("gcfp", st1)
            prmr = {f["tag"]: f["value"] for f in st1["prmr"]}
            self.assertEqual(prmr["nrpl"], 1)
            self.assertEqual(prmr["mnpl"], 2)

        bad_spec = dict(spec)
        bad_spec["divisions"] = [dict(spec["divisions"][0], relegation_places=3), dict(spec["divisions"][1], promotion_places=3)]
        bval = fm27_validate.validate_spec(bad_spec, check_db=False)
        self.assertFalse(bval["ok"])

    def test_dynamic_mntm_and_group_stage_split_offline_validation(self):
        spec = {
            "title": "Dynamic Group Split Offline Test",
            "nation": "China",
            "season_start": "2026-03-01",
            "season_end": "2026-11-25",
            "season_update_day": "01-10",
            "advanced_comps": [
                {
                    "comp": "Chinese Super League",
                    "type": 1,
                    "level": 0,
                    "teams": 16,
                    "stages": [
                        {
                            "stage_id": "grpu",
                            "index": 0,
                            "type": 2,
                            "teams": 16,
                            "num_groups": 2,
                            "rounds_count": 2,
                            "team_sources": [{"id": 1}],
                            "schedule": {"start_date": "2026-03-01", "end_date": "2026-09-01"},
                            "extra_fields": [
                                {"tag": "tppr", "value_type": "record", "value": [
                                    fm27_rules._cint("nrpl", 3),
                                    fm27_rules._cint("stag", 1),
                                    fm27_rules._fld("nmsn", dbc_codec.TYPE_RECORD, fm27_rules._stgn_ref(170)),
                                ]},
                            ],
                        },
                        {
                            "stage_id": "plup",
                            "index": 1,
                            "type": 1,
                            "rounds_count": 1,
                            "requirements": [{"stage_index": 0}],
                            "team_sources": [{"id": 2, "stage_index": 0, "stage_name_id": 170}],
                            "schedule": {"start_date": "2026-09-05", "end_date": "2026-11-20"},
                            "extra_fields": [
                                {"tag": "mntm", "value_type": "integer", "value": 4},
                            ],
                        },
                    ],
                }
            ],
        }
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "dyn_grp.fmf")
            fm27_rules.build_rules_from_spec(spec, out, mode="afe0")
            rep = fm27_rules.test_rules(out, run_simulator=False)
            self.assertTrue(rep["ok"], rep["errors"])

    def test_validate_spec_rule_uid_guard_and_type8_and_open_close_avpt(self):
        import fm27_db_index
        bad_spec = {
            "title": "Bad Comp UID",
            "nation": "China",
            "divisions": [{"comp": 131127, "level": 0, "teams": 16, "rounds": 2}],
        }
        with mock.patch("os.path.isfile", return_value=True), \
             mock.patch.object(fm27_db_index, "check_name_resolution", side_effect=[
                 {"status": "exact", "uid": 110, "candidates": []},
                 {"status": "uid_missing", "uid": 131127, "candidates": []},
             ]):
            bv = fm27_validate.validate_spec(bad_spec, check_db=True, sqlite_path="fake.sqlite")
        self.assertFalse(bv["ok"])
        self.assertTrue(any("131127" in e["message"] for e in bv["errors"]))

        oc_av_spec = {
            "title": "OpenClose AVPT Index2",
            "nation": "China",
            "season_start": "2026-03-01",
            "season_end": "2026-11-25",
            "season_update_day": "01-10",
            "divisions": [
                {
                    "comp": "Chinese Super League",
                    "level": 0,
                    "teams": 16,
                    "rounds": 2,
                    "relegation_places": 2,
                    "opening_closing": {
                        "index": 0,
                        "comp_1": "Chinese Super League",
                        "comp_2": "中甲",
                        "start_date": "2026-03-01",
                        "end_date": "2026-11-25",
                    },
                    "average_points": {"index": 0, "type": 1, "years": 3},
                },
                {
                    "comp": "中甲",
                    "level": 1,
                    "teams": 16,
                    "rounds": 2,
                    "promotion_places": 2,
                    "relegation_places": 0,
                },
            ],
            "advanced_comps": [
                {
                    "comp": "Chinese Super League",
                    "type": 1,
                    "level": 0,
                    "teams": 16,
                    "stages": [{"stage_id": "avgr", "index": 0, "type": 8}],
                }
            ],
        }
        v_t8 = fm27_validate.validate_spec({"title": "T8", "nation": "China", "advanced_comps": oc_av_spec["advanced_comps"]}, check_db=False)
        self.assertTrue(v_t8["ok"], v_t8["errors"])

        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "oc_av.fmf")
            # Build division-only part to inspect avpt.ind2 auto-wiring cleanly
            oc_only = {k: v for k, v in oc_av_spec.items() if k != "advanced_comps"}
            fm27_rules.build_rules_from_spec(oc_only, out, mode="afe0")
            fles = {f["tag"]: f for f in dbc_codec.extract_fmf_docs(out)["dbc"]["meta"]}["fles"]["value"]
            c0 = {f["tag"]: f["value"] for f in fles[1]["value"]}
            avpt = {f["tag"]: f["value"] for f in c0["avpt"]}
            self.assertEqual(avpt["ind2"], 1)

    def test_db_verify_allows_official_lsop4_and_rejects_invalid_lsop(self):
        import fm27_db_verify
        with tempfile.TemporaryDirectory() as td:
            pb = dbc_codec.PatchBuilder(title="lsop test")
            pb.add_club_kit(1000, kit_slot="third", part="shirt", fg_color="ffffffff")
            pb.changes = [pb.changes[0]]
            lsop_fld = None
            for f in pb.changes[0]:
                if f.get("tag") == "nwvl":
                    for sub in f["value"]:
                        if sub.get("tag") == "lsop":
                            lsop_fld = sub
                            sub["value"] = 4
            assert lsop_fld is not None

            p_ok = os.path.join(td, "lsop4.fmf")
            pb.write_fmf(p_ok, magic=b"afe.", comp_mode=0)
            r_ok = fm27_db_verify.verify_db_patch(p_ok, check_db_uids=False)
            self.assertTrue(r_ok["ok"], r_ok["errors"])

            lsop_fld["value"] = 9
            p_bad = os.path.join(td, "lsop9.fmf")
            pb.write_fmf(p_bad, magic=b"afe.", comp_mode=0)
            r_bad = fm27_db_verify.verify_db_patch(p_bad, check_db_uids=False)
            self.assertFalse(r_bad["ok"])


if __name__ == "__main__":
    unittest.main()
