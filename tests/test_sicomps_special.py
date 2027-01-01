"""Read-only tests for the special layouts in Editor 27 sicomps/comps.dbc."""
import os
import sys
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "tools"))

import dbc_codec
import fm27_editor_verify

SICOMPS_PATH = fm27_editor_verify.get_sicomps_path()
HAS_SICOMPS = bool(SICOMPS_PATH and os.path.isfile(SICOMPS_PATH))
MEMBER_HEADER = b"\x03\x01cbd.\x05\x00"


def _field(tag, value_type, value):
    return {"tag": tag, "type": value_type, "value": value}


def _fixture_row(home, away, year, hhmm, weekday, day, month, round_index, opaque20=0):
    row = bytearray()
    row += home.to_bytes(4, "little")
    row += away.to_bytes(4, "little")
    row += year.to_bytes(2, "little")
    row += hhmm.to_bytes(2, "little")
    row += bytes([weekday, day, month])
    row += b"\xff" * 5
    row += bytes([opaque20, round_index, 1])
    row += b"\xff\xff"
    assert len(row) == 25
    return bytes(row)


def _fixture_member():
    """Synthetic 0x09 fixture table; all IDs and rows are invented."""
    rows = [
        _fixture_row(1000001, 1000002, 2030, 1430, 4, 2, 1, 3),
        _fixture_row(1000003, 1000004, 2030, 0, 2, 4, 2, 5),
    ]
    out = bytearray(MEMBER_HEADER)
    out.append(0x09)
    out += (77).to_bytes(4, "little")
    out += len(rows).to_bytes(4, "little")
    for row in rows:
        out += row
    return bytes(out)


def _start_date_member():
    """Synthetic nested Nstd/stdr TLV plus the private 0x0c string type."""
    rule = [
        _field("type", dbc_codec.TYPE_U8, 1),
        _field("comp", dbc_codec.TYPE_I32, 1000001),
        _field("nati", dbc_codec.TYPE_U8, 42),
        _field("date", dbc_codec.TYPE_DATE, {"iso": "2030-03-04", "extra": 0}),
        _field("styo", dbc_codec.TYPE_U8, 255),
    ]
    nstd = [
        _field("id  ", dbc_codec.TYPE_U32, 1234),
        _field("stdr", dbc_codec.TYPE_LIST, [
            {"flag": 1, "type": dbc_codec.TYPE_RECORD, "value": rule},
        ]),
    ]
    out = bytearray(MEMBER_HEADER)
    out += bytes.fromhex("08ae0e") + b"\x01\x00"  # hdr3, field flag, null key
    out += (2).to_bytes(4, "little")
    out += b"Nstd"[::-1] + b"\x01" + bytes([dbc_codec.TYPE_RECORD])
    dbc_codec._write_record(out, nstd)
    out += b"lold"[::-1] + b"\x01\x0c"
    encoded = "synthetic-string".encode("utf-8")
    out += len(encoded).to_bytes(4, "little") + encoded
    return bytes(out)


class TestSyntheticSicompsLayouts(unittest.TestCase):
    def test_fixed_width_fixture_table(self):
        raw = _fixture_member()
        parsed = fm27_editor_verify._parse_sicomps_member(raw)
        self.assertEqual(parsed["layout"], "fixtures_fixed25")
        self.assertEqual(parsed["fixture_set_id"], 77)
        self.assertEqual(parsed["fixture_count"], 2)
        self.assertEqual(parsed["parsed_bytes"], len(raw))

        summary = fm27_editor_verify._summarize_sicomps_member(parsed)
        first = summary["fixtures"][0]
        self.assertEqual(first["team_uids"], [1000001, 1000002])
        self.assertEqual(first["date"]["iso"], "2030-01-02")
        self.assertEqual((first["date"]["year"], first["date"]["month"], first["date"]["day"]),
                         (2030, 1, 2))
        self.assertEqual(first["time"], "14:30")
        self.assertEqual(first["time_hhmm"], 1430)
        self.assertEqual(first["weekday"], 4)
        self.assertEqual(first["weekday_name"], "Wednesday")
        self.assertEqual(first["round"], 3)
        self.assertEqual(first["round_index"], 3)
        self.assertEqual(first["raw_hex"], raw[17:42].hex())
        second = summary["fixtures"][1]
        self.assertIsNone(second["time"])
        self.assertEqual(second["weekday_name"], "Monday")
        self.assertEqual(second["round_index"], 5)
        self.assertEqual(summary["stages"], [])  # Existing non-JSON CLI summary contract.

    def test_nested_start_dates_and_private_string(self):
        raw = _start_date_member()
        parsed = fm27_editor_verify._parse_sicomps_member(raw)
        self.assertEqual(parsed["parsed_bytes"], len(raw))
        summary = fm27_editor_verify._summarize_sicomps_member(parsed)
        self.assertEqual(summary["layout"], "nation_start_dates_tlv")
        self.assertEqual(summary["start_date_rule_count"], 1)
        rule = summary["start_date_rules"][0]
        self.assertEqual(rule["comp_uid"], 1000001)
        self.assertEqual(rule["nation_uid"], 42)
        self.assertEqual(rule["date"]["iso"], "2030-03-04")
        self.assertEqual(rule["raw_record"][-1]["tag"], "styo")
        self.assertEqual(summary["raw_fields"][-1]["value"], "synthetic-string")

    def test_truncated_special_layouts_fail_cleanly(self):
        fixture = bytearray(_fixture_member())
        fixture[13:17] = (3).to_bytes(4, "little")  # Declares three rows, contains two.
        with self.assertRaisesRegex(ValueError, "fixture table"):
            fm27_editor_verify._parse_sicomps_member(bytes(fixture))

        truncated_string = bytearray(MEMBER_HEADER)
        truncated_string += b"\x08\x00\x00\x01\x00"
        truncated_string += (1).to_bytes(4, "little")
        truncated_string += b"lold"[::-1] + b"\x01\x0c"
        truncated_string += (100).to_bytes(4, "little") + b"short"
        with self.assertRaisesRegex(ValueError, "Truncated sicomps"):
            fm27_editor_verify._parse_sicomps_member(bytes(truncated_string))

    def test_member_failure_does_not_abort_audit_or_inspection(self):
        members = [
            ("first.dbc", _fixture_member()),
            ("broken.dbc", b"not-a-dbc"),
            ("last.dbc", _start_date_member()),
        ]
        with mock.patch.object(fm27_editor_verify, "_read_sicomps_members", return_value=members):
            report = fm27_editor_verify.audit_official_comps(sicomps_path=__file__)
            inspected = fm27_editor_verify.inspect_official_comp("broken", sicomps_path=__file__)
        self.assertFalse(report["ok"])
        self.assertEqual(report["total_files"], 3)
        self.assertEqual(report["parseable_files"], 2)
        self.assertEqual(report["unparseable_files"], 1)
        self.assertEqual(report["errors"][0]["file"], "broken.dbc")
        self.assertFalse(inspected["ok"])
        self.assertIn("Cannot parse", inspected["error"])


@unittest.skipUnless(HAS_SICOMPS, "Editor 27 sicomps/comps.dbc not installed")
class TestOfficialSicompsLayouts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Decrypt the official archive once. Tests contain no copied official bytes.
        cls.members = fm27_editor_verify._read_sicomps_members(SICOMPS_PATH)

    def setUp(self):
        patcher = mock.patch.object(
            fm27_editor_verify, "_read_sicomps_members", return_value=self.members
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_all_1347_members_parse_and_summarize(self):
        report = fm27_editor_verify.audit_official_comps(sicomps_path=SICOMPS_PATH)
        self.assertEqual(report["total_files"], 1347, report["errors"])
        self.assertEqual(report["parseable_files"], 1347, report["errors"])
        self.assertEqual(report["unparseable_files"], 0, report["errors"])
        self.assertEqual(report["layout_counts"].get("competition_tlv"), 1276)
        self.assertEqual(report["layout_counts"].get("fixtures_fixed25"), 68)
        self.assertEqual(report["layout_counts"].get("nation_start_dates_tlv"), 3)
        self.assertTrue(report["ok"])

    def test_all_16724_fixture_rows_decode_valid_date_time_and_weekday(self):
        import datetime
        checked = 0
        for name, raw in self.members:
            if not name.startswith("fixtures_"):
                continue
            parsed = fm27_editor_verify._parse_sicomps_member(raw)
            for row in parsed["fixtures"]:
                dt = row["date"]
                self.assertIsNotNone(dt["iso"], (name, row["index"]))
                self.assertGreaterEqual(dt["year"], 2000)
                self.assertTrue(1 <= dt["month"] <= 12)
                self.assertTrue(1 <= dt["day"] <= 31)
                if row["time_hhmm"]:
                    self.assertIsNotNone(row["time"])
                    self.assertTrue(0 <= row["time_hhmm"] // 100 <= 23)
                    self.assertTrue(0 <= row["time_hhmm"] % 100 <= 59)
                if row["weekday"]:
                    d = datetime.date(dt["year"], dt["month"], dt["day"])
                    expected = (d.weekday() + 1) % 7 + 1  # 1=Sunday .. 7=Saturday
                    self.assertEqual(row["weekday"], expected, (name, row["index"], row["weekday_name"]))
                checked += 1
        self.assertEqual(checked, 16724)

    def test_all_71_special_members_inspect_without_exception(self):
        special_names = [f"fixtures_{index}" for index in range(68)]
        special_names += [
            "nation_start_dates_0",
            "nation_start_dates_fmm_0",
            "nation_start_dates_fmt_0",
        ]
        for name in special_names:
            with self.subTest(member=name):
                result = fm27_editor_verify.inspect_official_comp(name, sicomps_path=SICOMPS_PATH)
                self.assertTrue(result["ok"], result)
                self.assertEqual(result["parsed_bytes"], result["total_bytes"])
                self.assertIn(result["layout"], ("fixtures_fixed25", "nation_start_dates_tlv"))
                if result["layout"] == "fixtures_fixed25":
                    self.assertIn("raw_hex", result["summary"]["fixtures"][0])
                else:
                    self.assertGreater(result["summary"]["start_date_rule_count"], 0)
                    self.assertIn("raw_fields", result["summary"])

    def test_existing_competition_inspection_unchanged(self):
        result = fm27_editor_verify.inspect_official_comp(
            "comp_ger_first_1437", sicomps_path=SICOMPS_PATH
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["layout"], "competition_tlv")
        self.assertEqual(result["summary"]["stages"][1]["id"], "rele")
        self.assertEqual(result["parsed_bytes"], result["total_bytes"])

    @unittest.skipUnless(
        os.path.isdir(fm27_editor_verify.BASIC_COMPS_DIR),
        "Official basic_comps XML not extracted",
    )
    def test_existing_china_baseline_unchanged(self):
        by_name = fm27_editor_verify.get_nation_baseline("chn")
        by_uid = fm27_editor_verify.get_nation_baseline(110)
        self.assertTrue(by_name["ok"], by_name)
        self.assertEqual(by_name, by_uid)
        self.assertEqual(by_name["nation_uid"], 110)
        self.assertTrue(by_name["required_teams"])


if __name__ == "__main__":
    unittest.main()
