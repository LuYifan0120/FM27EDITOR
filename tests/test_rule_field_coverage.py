"""Offline coverage tests for the 82 official rule fields missing from presets."""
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
import fm27_editor_verify
import fm27_rules
import fm27_validate


_FIELD_GROUPS = {
    "record": ("AFav", "AFgf", "AFoc", "AFpp", "rbfd"),
    "string": ("SubF", "file", "MVFD", "text"),
    "boolean": ("vwon", "Bktm", "Cstd"),
    "list": (
        "AttV", "JXml", "MLsC", "MgaM", "MtaM", "PciL", "RmSL",
        "SmSL", "XTvm", "crgt", "ecCp", "g19p", "nclp",
    ),
    "database_record_list": ("derb",),
    "database_record_unique_id": ("Ttea", "city", "rsid", "tea2", "spdi"),
    "enum": ("NaST", "rsty"),
    "cash": (
        "AcQf", "AmaO", "AtPM", "CSuA", "D21i", "D24i", "JXmv",
        "MgaV", "MsCv", "MtaV", "PciV", "RmSV", "SmSV", "XTvv", "YDhs",
    ),
    "integer": (
        "OvEY", "OvSY", "AttP", "MlsY", "NtGB", "spps", "agps", "bdps",
        "donp", "doth", "dpps", "dtwp", "etbp", "ettp", "ftww", "high",
        "mMQp", "nCcP", "pts1", "pts2", "pts3", "pts4", "pts5", "sSCw",
        "scww", "ETlp", "ETtw", "rpri", "SfSR", "t037", "t038", "t039",
        "t040", "info",
    ),
}

EXPECTED_TYPES = {
    tag: value_type
    for value_type, tags in _FIELD_GROUPS.items()
    for tag in tags
}

# Blank labels and labels already claimed by a different official tag cannot be
# mapped unambiguously: Position/posn, Points/pots and Priority/prio already exist;
# year and team are themselves valid FourCC tags distinct from MlsY and Ttea.
UNMAPPED_AMBIGUOUS = {
    "AttP", "MlsY", "Ttea", "g19p", "nclp", "rpri", "crgt", "pts1", "pts2", "pts3", "pts4", "pts5",
}


def _sample_value(value_type):
    if value_type in (
        "integer", "enum", "multiple_enum", "month", "time", "day_of_week",
        "year", "short_distance", "attribute", "unique_id", "button", "id",
    ):
        return 195
    if value_type == "cash":
        return 5_212_500
    if value_type == "boolean":
        return True
    if value_type in ("date", "date_fields", "relative_date", "fixture_date"):
        return "2026-08-01"
    if value_type in ("string", "file", "label", "string_and_sort_order"):
        return "synthetic"
    if value_type in ("color", "colour", "colours_example"):
        return "#FF0000"
    if value_type in ("real", "float", "f32"):
        return 1.5
    if value_type == "null":
        return None
    if value_type in ("list", "database_record_list", "record"):
        return []
    if value_type == "database_record_unique_id":
        return 1_000_001
    raise AssertionError(value_type)


def _walk_fields(value, seen):
    if isinstance(value, dict):
        if isinstance(value.get("tag"), str):
            seen[value["tag"]] = value
        for child in value.values():
            _walk_fields(child, seen)
    elif isinstance(value, list):
        for child in value:
            _walk_fields(child, seen)


def _financial_spec_values():
    return {
        "attendance_prize_money": [
            {"position": 0, "amount": 250_000},
            {"position": 1, "amount": 125_000},
        ],
        "extra_tv_money": {
            "last_year": [{"position": 0, "amount": 3_000_000}],
            "year_before_last": [{"position": 1, "amount": 2_000_000}],
        },
        "continental_money": {
            "support_amount": 4_000_000,
            "support_allocation_type": 116,
            "qualification_allocation_money": 1_500_000,
            "outside_playoffs_allocation_money": 750_000,
        },
    }


class TestRuleFieldCoverage(unittest.TestCase):
    def setUp(self):
        self._old_fields = fm27_rules._RAW_RULE_SCHEMA_FIELDS
        self._old_ui_map = fm27_rules._RULE_UI_TAG_MAP
        self._old_ui_extracted_path = fm27_rules.RULE_UI_EXTRACTED_MAP_JSON
        fm27_rules._RAW_RULE_SCHEMA_FIELDS = None
        fm27_rules._RULE_UI_TAG_MAP = None
        fm27_rules.RULE_UI_EXTRACTED_MAP_JSON = ""
        self._schema_patch = mock.patch.object(fm27_rules, "load_rules_schema", return_value={})
        self._schema_patch.start()

    def tearDown(self):
        self._schema_patch.stop()
        fm27_rules.RULE_UI_EXTRACTED_MAP_JSON = self._old_ui_extracted_path
        fm27_rules._RAW_RULE_SCHEMA_FIELDS = self._old_fields
        fm27_rules._RULE_UI_TAG_MAP = self._old_ui_map

    def test_all_82_fields_encode_and_dbc_roundtrip_offline(self):
        self.assertEqual(len(EXPECTED_TYPES), 82)
        self.assertEqual(set(EXPECTED_TYPES) & UNMAPPED_AMBIGUOUS, UNMAPPED_AMBIGUOUS)
        encoded = []
        for tag, expected_type in EXPECTED_TYPES.items():
            with self.subTest(tag=tag):
                info = fm27_rules._BUILTIN_RULE_FIELDS[tag]
                self.assertEqual(info["type"], expected_type)
                self.assertTrue(info["source"].endswith(".xml"))
                field = fm27_rules.encode_raw_rule_field(tag, _sample_value(expected_type))
                self.assertEqual(field["tag"], tag)
                encoded.append(field)
                if expected_type in ("integer", "enum", "cash"):
                    self.assertEqual(field["type"], dbc_codec.TYPE_U16 if expected_type != "cash" else dbc_codec.TYPE_I32)
                elif expected_type == "boolean":
                    self.assertEqual(field["type"], dbc_codec.TYPE_BOOL)
                elif expected_type == "string":
                    self.assertEqual(field["type"], dbc_codec.TYPE_STRING)
                elif expected_type == "record":
                    self.assertEqual(field["type"], dbc_codec.TYPE_RECORD)
                elif expected_type in ("list", "database_record_list"):
                    self.assertEqual(field["type"], dbc_codec.TYPE_LIST)
                else:
                    self.assertEqual(field["type"], dbc_codec.TYPE_RECORD)
                    self.assertTrue(any(
                        child.get("type") == dbc_codec.TYPE_UID_PAIR for child in field["value"]
                    ))

        doc = {"summary": encoded, "meta": [], "changes": []}
        raw = dbc_codec.encode_dbc_raw(doc)
        parsed = dbc_codec.parse_dbc_raw(raw)
        self.assertEqual([field["tag"] for field in parsed["summary"]], list(EXPECTED_TYPES))
        self.assertEqual(dbc_codec.encode_dbc_raw(parsed), raw)

    def test_unambiguous_official_long_names_resolve_offline(self):
        self.assertEqual(len(UNMAPPED_AMBIGUOUS), 12)
        ui_map = fm27_rules._rule_ui_tag_map()
        for tag in EXPECTED_TYPES:
            with self.subTest(tag=tag):
                name = fm27_rules._BUILTIN_RULE_FIELDS[tag]["name"]
                normalized = re.sub(r"_+", "_", re.sub(r"[^a-z0-9]+", "_", name.lower())).strip("_")
                if tag in UNMAPPED_AMBIGUOUS:
                    continue
                self.assertEqual(ui_map.get(normalized), tag)
                resolved_tag, info = fm27_rules.resolve_rule_field(normalized)
                self.assertEqual(resolved_tag, tag)
                self.assertEqual(info["type"], EXPECTED_TYPES[tag])

    def test_every_long_ui_name_and_mapping_tag_encodes_offline(self):
        ui_map = fm27_rules._rule_ui_tag_map()
        self.assertGreaterEqual(len(ui_map), 2900)
        for name, expected_tag in ui_map.items():
            with self.subTest(name=name, tag=expected_tag):
                self.assertIn(expected_tag, fm27_rules._BUILTIN_RULE_FIELDS)
                tag, info = fm27_rules.resolve_rule_field(name)
                self.assertEqual(tag, expected_tag)
                field = fm27_rules.encode_raw_rule_field(name, _sample_value(info["type"]))
                self.assertEqual(field["tag"], expected_tag)
        self.assertEqual(fm27_rules.resolve_rule_field("end_date")[1]["type"], "date")
        self.assertEqual(fm27_rules.resolve_rule_field("priority")[1]["type"], "enum")
        self.assertEqual(fm27_rules.resolve_rule_field("team_2")[1]["type"], "enum")
        self.assertEqual(fm27_rules.resolve_rule_field("tea2")[1]["type"], "database_record_unique_id")
        for tag, expected_type in (("prio", "integer"), ("SBmx", "integer"), ("perd", "integer"), ("colr", "colour")):
            self.assertEqual(fm27_rules.resolve_rule_field(tag)[1]["type"], expected_type)

    def test_every_preset_and_example_emitted_tag_encodes_offline(self):
        coverage = fm27_rules.rules_coverage()
        emitted = set(coverage["emitted_tags"])
        for filename in ("ai_league_rules.fmf", "csl_cross_year.fmf"):
            path = os.path.join(REPO_ROOT, "examples", filename)
            bundle = dbc_codec.extract_fmf_docs(path)
            seen = {}
            _walk_fields(bundle["dbc"]["meta"], seen)
            emitted.update(seen)
        self.assertGreaterEqual(len(emitted), 288)
        self.assertFalse(emitted - set(fm27_rules._BUILTIN_RULE_FIELDS))
        for tag in sorted(emitted):
            with self.subTest(tag=tag):
                info = fm27_rules._BUILTIN_RULE_FIELDS[tag]
                field = fm27_rules.encode_raw_rule_field(tag, _sample_value(info["type"]))
                self.assertEqual(field["tag"], tag)

    def test_coverage_distinguishes_supported_from_emitted(self):
        synthetic_schema = {
            "fields": {
                tag: dict(fm27_rules._BUILTIN_RULE_FIELDS[tag])
                for tag in EXPECTED_TYPES
            }
        }
        self._schema_patch.stop()
        self._schema_patch = mock.patch.object(
            fm27_rules, "load_rules_schema", return_value=synthetic_schema
        )
        self._schema_patch.start()
        fm27_rules._RAW_RULE_SCHEMA_FIELDS = None
        coverage = fm27_rules.rules_coverage()
        self.assertEqual(coverage["feature_field_count"], 82)
        self.assertEqual(coverage["missing_4char_count"], 82)
        self.assertEqual(coverage["supported_4char_count"], 82)
        self.assertEqual(coverage["unsupported_4char_count"], 0)
        self.assertEqual(coverage["unemitted_supported_4char_count"], 82)
        self.assertEqual(coverage["missing_offline_supported_4char_count"], 82)
        self.assertEqual(coverage["missing_offline_unsupported_4char"], [])
        self.assertTrue(all(item["supported"] for item in coverage["supported_4char"]))
        self.assertTrue(all(not item["emitted"] for item in coverage["supported_4char"]))

    def test_division_financial_spec_validate_build_and_test_rules(self):
        spec = fm27_editor_verify.generate_preset("pyramid")
        division = spec["divisions"][0]
        division.update(_financial_spec_values())
        division["mls_rules"] = {
            "salary_cap": [{"year": 2026, "amount": 5_212_500}],
            "general_allocation_money": [{"year": 2026, "amount": 2_000_000}],
            "targeted_allocation_money": [{"year": 2026, "amount": 1_500_000}],
            "maximum_player_cap_impact": [{"year": 2026, "amount": 612_500}],
            "senior_minimum_salary": [{"year": 2026, "amount": 89_716}],
            "reserve_minimum_salary": [{"year": 2026, "amount": 71_401}],
            "young_designated_player_full_season_under_21": 150_000,
            "young_designated_player_full_season_under_24": 200_000,
            "young_designated_player_half_season": 100_000,
            "transfer_percentages": {
                "default": 10,
                "academy_graduates_and_reserve_contract": 5,
                "designated_players": 15,
                "bought_down_designated_player": 12,
                "drafted_with_1_year_in_mls": 25,
                "drafted_with_2_years_in_mls": 20,
                "drafted_with_3_plus_years_in_mls": 15,
            },
        }
        validation = fm27_validate.validate_spec(spec, check_db=False)
        self.assertTrue(validation["ok"], validation["errors"])
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "financial_fields.fmf")
            fm27_rules.build_rules_from_spec(spec, out, mode="afe0")
            report = fm27_rules.test_rules(out, run_simulator=False)
            self.assertTrue(report["ok"], report["errors"])
            seen = {}
            _walk_fields(dbc_codec.extract_fmf_docs(out)["dbc"]["meta"], seen)

        self.assertTrue(fm27_rules._FIRST_CLASS_FINANCIAL_TAGS <= set(seen))
        salary_items = seen["MLsC"]["value"]
        salary_record = {field["tag"]: field for field in salary_items[0]["value"]}
        self.assertEqual(salary_record["MlsY"]["value"], 2026)
        self.assertEqual(salary_record["MsCv"]["value"], 5_212_500)
        self.assertEqual(salary_record["MsCv"]["type"], dbc_codec.TYPE_I32)
        attendance_record = {
            field["tag"]: field for field in seen["AttV"]["value"][0]["value"]
        }
        self.assertEqual(attendance_record["AttP"]["value"], 0)
        self.assertEqual(attendance_record["AtPM"]["value"], 250_000)

    def test_tournament_financial_spec_validate_build_and_test_rules(self):
        spec = fm27_editor_verify.generate_preset("ucl_swiss")
        spec["tournaments"][0].update(_financial_spec_values())
        validation = fm27_validate.validate_spec(spec, check_db=False)
        self.assertTrue(validation["ok"], validation["errors"])
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "tournament_financial_fields.fmf")
            fm27_rules.build_rules_from_spec(spec, out, mode="afe0")
            report = fm27_rules.test_rules(out, run_simulator=False)
            self.assertTrue(report["ok"], report["errors"])
            seen = {}
            _walk_fields(dbc_codec.extract_fmf_docs(out)["dbc"]["meta"], seen)
        for tag in ("AttV", "AttP", "AtPM", "XTvm", "XTvv", "JXml", "JXmv", "CSuA", "NaST", "AcQf", "AmaO"):
            self.assertIn(tag, seen)

    def test_financial_spec_schema_declares_new_fields(self):
        path = os.path.join(REPO_ROOT, "schemas", "league_rules.schema.json")
        with open(path, encoding="utf-8") as f:
            schema = json.load(f)
        for definition in ("year_amount", "position_amount", "extra_tv_money", "continental_money", "mls_rules"):
            self.assertIn(definition, schema["$defs"])
        division_props = schema["properties"]["divisions"]["items"]["properties"]
        tournament_props = schema["properties"]["tournaments"]["items"]["properties"]
        for key in ("attendance_prize_money", "extra_tv_money", "continental_money"):
            self.assertIn(key, division_props)
            self.assertIn(key, tournament_props)
        self.assertIn("mls_rules", division_props)

    def test_invalid_raw_and_financial_values_are_rejected(self):
        for tag, value in (
            ("MLsC", {}),
            ("AFav", {}),
            ("AcQf", "not-an-integer"),
            ("NaST", "named-enum"),
        ):
            with self.subTest(raw_tag=tag), self.assertRaises(ValueError):
                fm27_rules.encode_raw_rule_field(tag, value)

        invalid_kwargs = (
            {"attendance_prize_money": "not-a-list"},
            {"attendance_prize_money": [{"position": 0, "amount": -1}]},
            {"extra_tv_money": {"last_year": [
                {"position": 0, "amount": 1}, {"position": 0, "amount": 2},
            ]}},
            {"continental_money": {"support_amount": -1}},
            {"mls_rules": {"salary_cap": [{"year": 2026, "amount": "bad"}]}},
            {"mls_rules": {"salary_cap": [
                {"year": 2026, "amount": 1}, {"year": 2026, "amount": 2},
            ]}},
            {"mls_rules": {"transfer_percentages": {"default": 101}}},
            {"mls_rules": {"salary_cap": [{"year": True, "amount": 1}]}},
            {"mls_rules": {"unknown_financial_rule": 1}},
        )
        for kwargs in invalid_kwargs:
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                fm27_rules._competition_financial_extras(**kwargs)

    def test_every_official_xml_rule_field_encodes_offline(self):
        import glob
        import xml.etree.ElementTree as ET
        root = fm27_rules.RULE_XML_ROOT
        if not os.path.isdir(root):
            self.skipTest("official rule XMLs not extracted locally")
        seen = {}
        for path in glob.glob(os.path.join(root, "**", "*.xml"), recursive=True):
            if "database test" in path:
                continue
            tree = ET.parse(path).getroot()
            for rec in tree.iter("record"):
                f_el = rec.find("flags[@id='field']")
                if f_el is None:
                    continue
                value = f_el.attrib.get("value")
                t_el = rec.find("flags[@id='type']")
                typ = t_el.attrib.get("value", "") if t_el is not None else ""
                if value and value not in seen:
                    seen[value] = (typ, os.path.relpath(path, root))
        self.assertGreater(len(seen), 1000)
        for value, (typ, src) in seen.items():
            if not typ:
                typ = fm27_rules.resolve_rule_field(value)[1].get("type", "integer")
            with self.subTest(field=value, type=typ, source=src):
                field = fm27_rules.encode_raw_rule_field(
                    value, _sample_value(typ), value_type=typ
                )
                self.assertIsInstance(field, dict)
                self.assertEqual(len(field["tag"]), 4)

    def test_extracted_ui_map_does_not_hijack_known_fourcc_or_curated_map(self):
        with tempfile.TemporaryDirectory() as td:
            extracted_map = os.path.join(td, "ui_field_tag_map.json")
            with open(extracted_map, "w", encoding="utf-8") as f:
                json.dump({
                    "high": "hgrk",
                    "folder": "fold",
                    "description": "desc",
                    "percentage": "Per%",
                    "help": "hlPe",
                }, f)
            fm27_rules.RULE_UI_EXTRACTED_MAP_JSON = extracted_map
            fm27_rules._RULE_UI_TAG_MAP = None

            # Curated fm27_rule_field_map.json must win over extracted UI aliases
            self.assertEqual(fm27_rules.resolve_rule_field("folder")[0], "SubF")
            self.assertEqual(fm27_rules.resolve_rule_field("description")[0], "text")
            self.assertEqual(fm27_rules.resolve_rule_field("percentage")[0], "info")
            # Known 4-char FourCC must not be hijacked by extracted UI words
            self.assertEqual(fm27_rules.resolve_rule_field("high")[0], "high")
            self.assertEqual(fm27_rules.encode_raw_rule_field("high", 1)["tag"], "high")
            # Non-FourCC extra entries from extracted map still work
            self.assertEqual(fm27_rules.resolve_rule_field("help")[0], "hlPe")


if __name__ == "__main__":
    unittest.main()
