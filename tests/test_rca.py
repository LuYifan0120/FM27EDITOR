"""Offline unit tests for tools/fm27_rca.py verified against official Editor 27 oracle values."""
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS_DIR = os.path.join(REPO_ROOT, "tools")
for _p in (REPO_ROOT, TOOLS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import dbc_codec
import fm27_db_index
import fm27_rca
import mcp_server


def _make_positions(overrides):
    pos = [1] * 15
    pos[1] = 0
    for k, v in overrides.items():
        pos[k] = v
    return pos


def _make_attrs(base_val, overrides=None):
    attrs = [base_val] * 54
    for k, v in (overrides or {}).items():
        attrs[k] = v
    return attrs


def _asymm_profile():
    prof = [30 + ((i * 13) % 65) for i in range(54)]
    prof[24] = 100  # PDlf
    prof[25] = 65   # PDri
    return prof


class TestFM27RCA(unittest.TestCase):
    def test_uniform_scales_st_match_editor_oracle(self):
        expected = {
            5: 1, 25: 1, 45: 59, 50: 79, 55: 99,
            65: 139, 70: 159, 75: 179, 85: 200, 95: 200, 100: 200,
        }
        pos = _make_positions({12: 20})
        for val, oracle in expected.items():
            got = fm27_rca.calculate_position_rca(pos, _make_attrs(val), 12, ca_hint=100, mode=0)
            self.assertEqual(got, oracle, f"uniform={val}")

    def test_all_14_positions_asymmetric_profile_oracle(self):
        expected = {
            0: 108, 2: 115, 3: 108, 4: 115, 5: 115,
            6: 113, 7: 109, 8: 113, 9: 116, 10: 116,
            11: 116, 12: 117, 13: 114, 14: 114,
        }
        prof = _asymm_profile()
        for pid, oracle in expected.items():
            got = fm27_rca.calculate_position_rca(_make_positions({pid: 20}), prof, pid, ca_hint=120, mode=0)
            self.assertEqual(got, oracle, f"pos_id={pid}")
        # Inactive Sweeper slot (1) returns 0
        self.assertEqual(fm27_rca.calculate_position_rca(_make_positions({1: 20}), prof, 1, ca_hint=120), 0)

    def test_dual_foot_variants_match_oracle(self):
        cases = [
            (100, 100, 12, 169), (100, 100, 7, 168),
            (100, 1, 12, 133),   (100, 1, 7, 135),
            (1, 100, 12, 133),   (1, 100, 7, 135),
            (80, 60, 12, 159),   (60, 80, 7, 159),
            (50, 50, 12, 148),   (50, 50, 7, 149),
            (95, 95, 12, 174),   (95, 95, 7, 173),
            (100, 50, 12, 153),  (100, 50, 7, 153),
        ]
        for lf, rf, pid, oracle in cases:
            attrs = _make_attrs(70, {24: lf, 25: rf})
            got = fm27_rca.calculate_position_rca(_make_positions({pid: 20}), attrs, pid, ca_hint=120, mode=0)
            self.assertEqual(got, oracle, f"foot=({lf},{rf}) pos={pid}")

    def test_versatility_penalties_and_combined_pos255_oracle(self):
        prof = _asymm_profile()
        self.assertEqual(fm27_rca.calculate_position_rca(_make_positions({12: 20}), prof, 255, ca_hint=120), 117)
        self.assertEqual(fm27_rca.calculate_position_rca(_make_positions({12: 20, 9: 20}), prof, 255, ca_hint=120), 117)
        self.assertEqual(
            fm27_rca.calculate_position_rca(_make_positions({5: 20, 7: 20, 10: 18, 6: 16}), prof, 7, ca_hint=120),
            113,
        )
        self.assertEqual(fm27_rca.calculate_position_rca([20] * 15, prof, 12, ca_hint=120), 150)
        self.assertEqual(fm27_rca.calculate_position_rca([15] * 15, prof, 12, ca_hint=120), 144)

    def test_position_rating_caps_cahint_and_spikes_oracle(self):
        caps = {1: 2, 5: 48, 10: 159, 14: 187, 15: 191, 16: 195, 17: 197, 18: 199, 20: 199}
        for pr, oracle in caps.items():
            got = fm27_rca.calculate_position_rca(_make_positions({12: pr}), _make_attrs(80), 12, ca_hint=120, mode=0)
            self.assertEqual(got, oracle, f"pos_rating={pr}")
        self.assertEqual(fm27_rca.calculate_position_rca(_make_positions({12: 20}), _make_attrs(80), 12, ca_hint=5), 10)
        self.assertEqual(fm27_rca.calculate_position_rca(_make_positions({12: 20}), _make_attrs(80), 12, ca_hint=11), 199)
        self.assertEqual(fm27_rca.calculate_position_rca(_make_positions({12: 12}), _make_attrs(80), 12, ca_hint=120, mode=1), 199)

        spike_hi = _make_attrs(40, {2: 100, 17: 100, 34: 100, 38: 100, 3: 100, 5: 100})
        spike_lo = _make_attrs(85, {2: 10, 17: 10, 34: 10, 38: 10, 9: 10, 10: 10})
        self.assertEqual(fm27_rca.calculate_position_rca(_make_positions({12: 20}), spike_hi, 12, ca_hint=100), 119)
        self.assertEqual(fm27_rca.calculate_position_rca(_make_positions({12: 20}), spike_lo, 12, ca_hint=100), 131)

    def test_high_level_api_aliases_and_mcp_tool(self):
        res = fm27_rca.calculate_player_rca(
            positions={"中锋": 20},
            attributes={"射门": 16, "finishing": 17, "Pacc": 15, "decisions": 15},
            ca=120,
            default_attr=12,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["best_position"], "ST")
        self.assertGreater(res["rca"], 90)
        self.assertEqual(res["ca_minus_rca"], 120 - res["rca"])

        mcp_res = mcp_server.tool_calculate_rca(
            positions={"ST": 20},
            attributes={"PDfn": 15, "PDac": 15},
            default_attr=10,
            ca=100,
        )
        self.assertTrue(mcp_res["ok"])
        self.assertEqual(mcp_res["best_position"], "ST")
        self.assertIn("ST", mcp_res["positions_rca"])

    def test_fmf_and_cli_integration(self):
        with tempfile.TemporaryDirectory() as tmp:
            pb = dbc_codec.PatchBuilder(title="RCA Test", author="Test")
            pb.create_player(
                first_name="Test",
                second_name="Striker",
                dob="2005-05-05",
                nation_id=110,
                ca=145,
                pa=170,
                positions={"ST": 20, "AMR": 15},
            )
            fmf_path = os.path.join(tmp, "player.fmf")
            pb.write_fmf(fmf_path)

            fmf_res = fm27_rca.calculate_fmf_players_rca(fmf_path)
            self.assertTrue(fmf_res["ok"])
            self.assertEqual(fmf_res["player_count"], 1)
            p0 = fmf_res["players"][0]
            self.assertEqual(p0.get("name"), "Test Striker")
            self.assertEqual(p0["best_position"], "ST")
            self.assertEqual(p0["ca"], 145)
            # Generated striker attrs around CA=145 are calibrated directly against FM27 RCA
            self.assertLessEqual(abs(p0["rca"] - 145), 3, f"unexpected RCA {p0['rca']}")

            # Pure contract/loan edits on dtty==1 without attributes/positions/CA do not emit fake RCA entries
            pb_loan = dbc_codec.PatchBuilder(title="Loan Only", author="Test")
            pb_loan.loan_player(person_uid=99999991, loaning_club_id=679, start_date="2026-07-01", end_date="2027-06-30")
            loan_fmf = os.path.join(tmp, "loan.fmf")
            pb_loan.write_fmf(loan_fmf)
            loan_res = fm27_rca.calculate_fmf_players_rca(loan_fmf)
            self.assertEqual(loan_res["player_count"], 0)

            # DB patch JSON --spec with create_players + create_staff + personality/rep keys
            spec_path = os.path.join(tmp, "patch_spec.json")
            with open(spec_path, "w", encoding="utf-8") as wf:
                json.dump({
                    "create_players": [{
                        "first_name": "Wonder", "second_name": "Kid",
                        "ca": 140, "positions": {"ST": 20},
                        "attributes": {"PDfn": 17, "Pada": 12, "PCRP": 140},
                    }],
                    "create_staff": [{
                        "name": "Master Coach", "ca": 150,
                        "roles": {"Coach": 20},
                        "attributes": {"NDca": 18, "NDtc": 17, "NcrI": 7000},
                    }],
                }, wf)
            spec_proc = subprocess.run(
                [sys.executable, os.path.join(REPO_ROOT, "fm27.py"), "rca", "--spec", spec_path, "--default-attr", "13"],
                capture_output=True, text=True, check=True,
            )
            spec_out = json.loads(spec_proc.stdout)
            self.assertEqual(spec_out["player_count"], 1)
            self.assertEqual(spec_out["players"][0]["name"], "Wonder Kid")
            self.assertEqual(spec_out["staff_count"], 1)
            self.assertEqual(spec_out["staff"][0]["name"], "Master Coach")

            # Verify CLI invocation
            proc = subprocess.run(
                [sys.executable, os.path.join(REPO_ROOT, "fm27.py"), "rca",
                 "--pos", "ST=20", "--attr", "PDfn=16", "--attr", "Ppac=15",
                 "--default-attr", "13", "--ca", "130", "--json"],
                capture_output=True, text=True, check=True,
            )
            cli_out = json.loads(proc.stdout)
            self.assertTrue(cli_out["ok"])
            self.assertEqual(cli_out["best_position"], "ST")
            self.assertEqual(cli_out["ca"], 130)

    def test_staff_uniform_and_roles_match_editor_oracle(self):
        jobs_mgr = [20] + [1] * 15
        mgr_oracle = {1: 1, 5: 33, 8: 73, 10: 99, 12: 126, 14: 152, 15: 166, 17: 192, 18: 200, 20: 200}
        for v, oracle in mgr_oracle.items():
            got = fm27_rca.calculate_staff_role_rca([v] * 52, jobs_mgr, 0, ca_hint=100, raw_mode=1, job_cap=1)
            self.assertEqual(got, oracle, f"staff_unif={v}")

        prof = [5 + ((i * 7) % 16) for i in range(52)]
        all20 = [20] * 16
        role_oracle = {
            0: 130, 1: 127, 2: 134, 3: 114, 4: 135, 5: 139, 6: 141, 7: 129,
            8: 129, 9: 0, 10: 108, 11: 120, 12: 124, 13: 118, 14: 128, 15: 111,
        }
        for rid, oracle in role_oracle.items():
            got = fm27_rca.calculate_staff_role_rca(prof, all20, rid, ca_hint=120, raw_mode=1, job_cap=1)
            self.assertEqual(got, oracle, f"role_id={rid}")

        # Job rating penalties for Manager (job_byte=0) and Coach (job_byte=2)
        mgr_caps = {1: 7, 5: 33, 10: 65, 15: 98, 17: 111, 19: 124, 20: 130}
        coach_caps = {1: 7, 5: 34, 10: 67, 15: 101, 17: 114, 19: 127, 20: 134}
        for jr, oracle in mgr_caps.items():
            jobs = [jr] + [1] * 15
            self.assertEqual(fm27_rca.calculate_staff_role_rca(prof, jobs, 0, 120, 1, 1), oracle)
        for jr, oracle in coach_caps.items():
            jobs = [1, 1, jr] + [1] * 13
            self.assertEqual(fm27_rca.calculate_staff_role_rca(prof, jobs, 2, 120, 1, 1), oracle)

        # raw_mode=0 & job_cap=0 edge cases
        raw_attrs = [65] * 48 + [13, 13, 13, 13]
        self.assertEqual(fm27_rca.calculate_staff_role_rca(raw_attrs, all20, 0, 120, raw_mode=0, job_cap=1), 120)
        self.assertEqual(fm27_rca.calculate_staff_role_rca(prof, [5] + [1] * 15, 0, 120, raw_mode=1, job_cap=0), 130)

    def test_staff_high_level_cli_and_mcp(self):
        res = fm27_rca.calculate_staff_rca(
            roles={"主教练": 20, "PPco": 16},
            attributes={"评判球员能力": 17, "NDja": 17, "NDmm": 16, "NDca": 15, "NDtc": 16},
            default_attr=12,
            ca=145,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["kind"], "staff")
        self.assertEqual(res["best_role"], "Manager")
        self.assertEqual(res["ca_minus_rca"], 145 - res["rca"])

        mcp_res = mcp_server.tool_calculate_rca(
            kind="staff",
            roles={"Coach": 20},
            attributes={"NDca": 18, "NDdf": 18, "NDtc": 17},
            default_attr=12,
        )
        self.assertTrue(mcp_res["ok"])
        self.assertEqual(mcp_res["best_role"], "Coach")

        proc = subprocess.run(
            [sys.executable, os.path.join(REPO_ROOT, "fm27.py"), "rca",
             "--staff", "--role", "Manager=20", "--attr", "NDja=17", "--default-attr", "13", "--ca", "140", "--json"],
            capture_output=True, text=True, check=True,
        )
        cli_out = json.loads(proc.stdout)
        self.assertTrue(cli_out["ok"])
        self.assertEqual(cli_out["kind"], "staff")
        self.assertEqual(cli_out["best_role"], "Manager")

    def test_synthetic_people_db_slice_parser(self):
        anchor = fm27_db_index._PEOPLE_ANCHOR

        # 1) psty=2 Player (with negative sentinel values 0xfe/0xff preserved safely)
        ridx2, uid2 = 77, 123456
        pos15 = [0] * 15
        pos15[1] = 1
        pos15[12] = 20
        atr54 = [12] * 54
        atr54[2] = 17  # Finishing
        atr54[27] = 254  # -2 random template sentinel
        atr54[30] = 255  # -1 random template sentinel
        buf_p2 = bytearray(b"\xaa" * 20)
        buf_p2 += struct.pack("<III", 0x11223344, 0x11223344, ridx2)
        buf_p2.append(2)  # psty
        buf_p2 += b"\x00" * 6
        buf_p2 += struct.pack("<HH", 145, 165)  # CA=145, PA=165
        buf_p2 += b"\x00" * 20
        buf_p2 += bytes(pos15) + bytes(atr54)
        buf_p2 += b"\x00" * 20 + anchor + b"\x00" * 16
        idx2 = len(buf_p2)
        buf_p2 += struct.pack("<III", ridx2, uid2, uid2)

        parsed2 = fm27_db_index.parse_people_record_slice(bytes(buf_p2), idx2, ridx2, 2)
        self.assertIsNotNone(parsed2)
        self.assertEqual(parsed2["player"]["ca"], 145)
        self.assertEqual(parsed2["player"]["pa"], 165)
        self.assertEqual(parsed2["player"]["positions"], pos15)
        self.assertEqual(parsed2["player"]["attributes"], atr54)

        # 2) psty=1 NonPlayer with N=2 7B preference blocks + flag=1 15-byte jobs_db
        ridx1, uid1 = 88, 223344
        np52 = [10] * 52
        np52[30] = 18  # People Management
        jdb = [0] * 15
        jdb[0] = 20  # Manager
        jdb[8] = 15  # Director of Football -> jobs16[9]
        buf_p1 = bytearray(b"\xbb" * 20)
        buf_p1 += struct.pack("<III", 0x55667788, 0x55667788, ridx1)
        buf_p1.append(1)  # psty
        buf_p1.append(2)  # N=2
        buf_p1 += b"\x00" * (1 + 2 * 7 + 6)
        buf_p1 += struct.pack("<HH", 155, 170)  # ca_np=155, pa_np=170
        buf_p1 += b"\x00" * 9 + bytes([12]) + bytes(np52) + b"\x00" * 10
        buf_p1 += bytes([1]) + bytes(jdb) + b"\x00\x00\x00\x00" + b"\x01\x00\x6c\x07" * 3 + b"\x00"
        buf_p1 += anchor + b"\x00" * 16
        idx1 = len(buf_p1)
        buf_p1 += struct.pack("<III", ridx1, uid1, uid1)

        parsed1 = fm27_db_index.parse_people_record_slice(bytes(buf_p1), idx1, ridx1, 1)
        self.assertIsNotNone(parsed1)
        self.assertEqual(parsed1["non_player"]["ca"], 155)
        self.assertEqual(parsed1["non_player"]["attributes"], np52)
        self.assertEqual(parsed1["non_player"]["jobs_16"][0], 20)
        self.assertEqual(parsed1["non_player"]["jobs_16"][9], 15)

        # 3) psty=3 Dual Player+NonPlayer where an earlier noise ff*7 00 00 precedes real NonPlayer block
        ridx3, uid3 = 99, 334455
        buf_p3 = bytearray(b"\xcc" * 20)
        buf_p3 += struct.pack("<III", 0x99AABBCC, 0x99AABBCC, ridx3)
        buf_p3.append(3)
        buf_p3 += b"\x00" * 6 + struct.pack("<HH", 75, 110) + b"\x00" * 20
        buf_p3 += bytes(pos15) + bytes(atr54)
        buf_p3 += fm27_db_index._NP_PSTY3_MARKER + b"\x7f" * 40  # decoys without tag 0x0c at +28
        buf_p3 += fm27_db_index._NP_PSTY3_MARKER + b"\x00" * 6 + struct.pack("<HH", 95, 120)
        buf_p3 += b"\x00" * 9 + bytes([12]) + bytes(np52) + b"\x00" * 10
        buf_p3 += bytes([1]) + bytes(jdb) + b"\x00\x00\x00\x00" + b"\x01\x00\x6c\x07" * 3 + b"\x00"
        buf_p3 += anchor + b"\x00" * 16
        idx3 = len(buf_p3)
        buf_p3 += struct.pack("<III", ridx3, uid3, uid3)

        parsed3 = fm27_db_index.parse_people_record_slice(bytes(buf_p3), idx3, ridx3, 3)
        self.assertIsNotNone(parsed3)
        self.assertEqual(parsed3["player"]["ca"], 75)
        self.assertEqual(parsed3["non_player"]["ca"], 95)
        self.assertEqual(parsed3["non_player"]["jobs_16"][9], 15)
        self.assertIsNone(fm27_db_index.parse_people_record_slice(bytes(buf_p3), 5, ridx3, 2))

    @unittest.skipUnless(
        os.path.isfile(os.path.join(fm27_db_index.DEFAULT_DB_DIR, "people_db.dat"))
        and os.path.isfile(fm27_db_index.DEFAULT_SQLITE_PATH),
        "requires local 2700_fm people_db.dat and built SQLite entity index",
    )
    def test_real_2700_fm_people_db_parity_and_fmf_overlay(self):
        # Exact oracle parity for real 2700_fm players, specialist staff, and dual-role psty=3
        expectations = [
            (85139014, "person", 190, "AML"),  # Kylian Mbappe
            (29179241, "person", 187, "ST"),   # Erling Haaland
            (18026122, "person", 181, "GK"),   # Thibaut Courtois
            (67217524, "person", 180, "DM"),   # Rodri
            (12769,    "staff",  160, "Director of Football"),  # Monchi
            (1120,     "staff",  200, "Manager"),               # Pep Guardiola
            (6701089,  "staff",  173, "Manager"),               # Mikel Arteta
        ]
        for uid, kind, expected_rca, expected_best in expectations:
            r = fm27_rca.calculate_db_person_rca(uid, kind=kind)
            self.assertEqual(r["base_source"], "2700_fm")
            self.assertEqual(r["rca"], expected_rca, f"uid={uid}")
            best_key = "best_role" if r.get("kind") == "staff" else "best_position"
            self.assertEqual(r[best_key], expected_best, f"uid={uid}")

        dual = fm27_rca.calculate_db_person_rca(103409)  # psty=3 player+staff
        self.assertEqual(dual["rca"], 54)
        self.assertEqual(dual["staff"]["rca"], 108)

        # Partial .fmf patch editing ONLY 1 attribute on Mbappe must overlay onto 2700_fm base
        with tempfile.TemporaryDirectory() as tmp:
            pb = dbc_codec.PatchBuilder(title="Mbappe 1-Field Overlay", author="Test")
            pb.edit_player(85139014, attributes={"PDfn": 20}, ca=195)
            fmf_path = os.path.join(tmp, "mbappe_edit.fmf")
            pb.write_fmf(fmf_path)

            res = fm27_rca.calculate_fmf_players_rca(fmf_path)
            self.assertEqual(res["player_count"], 1)
            p0 = res["players"][0]
            self.assertEqual(p0["base_source"], "2700_fm")
            self.assertEqual(p0["ca"], 195)
            self.assertEqual(p0["positions"]["AML"], 18)
            self.assertEqual(p0["positions"]["ST"], 20)
            self.assertGreaterEqual(p0["rca"], 190)

        mcp_res = mcp_server.tool_calculate_rca(person=18026122)
        self.assertTrue(mcp_res["ok"])
        self.assertEqual(mcp_res["rca"], 181)
        self.assertEqual(mcp_res["base_source"], "2700_fm")

    def test_generated_player_attrs_and_non_rca_fields_calibration(self):
        for pos_code, pos_lbl in [("Pace", "ST"), ("Pdce", "DC"), ("Pmce", "MC"), ("Pgoa", "GK")]:
            for ca in (80, 120, 145, 175, 195):
                attrs = dbc_codec.PatchBuilder._generate_realistic_attrs(ca, {pos_code: 20}, {"PDfn": 15} if pos_lbl == "ST" else {})
                res = fm27_rca.calculate_player_rca(positions={pos_lbl: 20}, attributes=attrs, ca=ca, default_attr=10)
                self.assertLessEqual(abs(res["rca"] - ca), 3, f"{pos_lbl} ca={ca} -> rca={res['rca']}")


if __name__ == "__main__":
    unittest.main()
