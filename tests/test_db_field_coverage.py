import os
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS_DIR = os.path.join(REPO_ROOT, "tools")
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import dbc_codec
import fm27_db_catalog
import fm27_db_catalog_data
import fm27_db_verify
import fm27_editor_re_verify
import fm27_schema
import fm27_validate


class TestDBFieldCoverage(unittest.TestCase):
    def test_all_22_tables_and_all_schema_rows_resolve_offline(self):
        missing = os.path.join(REPO_ROOT, "work", "schema", "__missing_offline__.json")
        with mock.patch.object(fm27_schema, "SCHEMA_JSON_PATH", missing), \
             mock.patch.object(fm27_schema, "has_extracted_xmls", return_value=False), \
             mock.patch.object(fm27_schema, "_resolve_xml_root", return_value=os.path.join(REPO_ROOT, "work", "__missing_xml__")):
            sc = fm27_schema.load_schema(missing)
            self.assertEqual(len(sc["tables"]), 22)
            for k, name in fm27_schema.BUILTIN_TABLES.items():
                self.assertEqual(sc["tables"][k], name)
            self.assertGreaterEqual(len(sc["fields"]), 1600)

        for code, dtty, _kind, _name, _mn, _mx, _cat in fm27_db_catalog_data.SCHEMA_FIELD_ROWS:
            info = fm27_db_catalog.get_field_info(code, dtty=dtty)
            self.assertIsNotNone(info, f"Missing offline catalog entry for ({dtty}, {code})")
            self.assertEqual(info["dtty"], dtty)
            self.assertIn(dtty, fm27_db_catalog.get_field_dttys(code))

    def test_multi_table_fourcc_disambiguation_and_float_coercion(self):
        # Cnam is valid on City(2), Club(3), Continent(5) - NOT Nation(10)
        self.assertEqual(set(fm27_db_catalog.get_field_dttys("Cnam")), {2, 3, 5})
        spec = {
            "title": "Multi-Table & Float Test",
            "edits": [
                {"city": 128046, "field": "Cnam", "value": "Shanghai Test"},
                {"city": 128046, "field": "Cnti", "value": 110},
                {"city": 128046, "field": "Clat", "value": 31.23},
                {"continent": 100, "field": "Cnam", "value": "Asia Test"},
                {"currency": 1, "field": "Cexr", "value": 1.25},
                {"club": 680, "field": "Cnam", "value": "Club Test"},
            ],
        }
        vres = fm27_validate.validate_spec(spec, check_db=False)
        self.assertTrue(vres["ok"], vres["errors"])

        with tempfile.TemporaryDirectory() as td:
            out_fmf = os.path.join(td, "multi_table.fmf")
            dbc_codec.build_from_spec(spec, out_fmf)
            dres = fm27_db_verify.verify_db_patch(out_fmf, check_db_uids=False, run_simulator=False)
            self.assertTrue(dres["ok"], dres["errors"])

            bundle = dbc_codec.extract_fmf_docs(out_fmf)
            clat = next(
                {f["tag"]: f for f in ch}
                for ch in bundle["dbc"]["changes"]
                if {f["tag"]: f["value"] for f in ch}.get("prty") == dbc_codec.fourcc_to_u32("Clat")
            )
            self.assertEqual(clat["nwvl"]["type"], dbc_codec.TYPE_F32)
            self.assertAlmostEqual(clat["nwvl"]["value"], 31.23, places=4)

        # Invalid table for Cnam (Nation dtty=10) must be rejected by validate_spec, PatchBuilder, and verify_db_patch
        bad_spec = {"title": "Bad Table", "edits": [{"nation": 110, "field": "Cnam", "value": "Invalid"}]}
        bad_v = fm27_validate.validate_spec(bad_spec, check_db=False)
        self.assertFalse(bad_v["ok"])
        with self.assertRaises(ValueError):
            dbc_codec.PatchBuilder("Bad").edit_field("Nation", 110, "Cnam", value="Invalid")

        pb_raw = dbc_codec.PatchBuilder("Bad Raw")
        pb_raw.add_raw_change(10, 110, 110, "Cnam", dbc_codec.TYPE_STRING, "Invalid")
        with tempfile.TemporaryDirectory() as td:
            bad_fmf = os.path.join(td, "bad_cnam.fmf")
            pb_raw.write_fmf(bad_fmf)
            bad_d = fm27_db_verify.verify_db_patch(bad_fmf, check_db_uids=False, run_simulator=False)
            self.assertFalse(bad_d["ok"])

        # Out-of-bounds float on Clat (-90..90) must be rejected
        bad_float = fm27_validate.validate_spec(
            {"title": "Bad Lat", "edits": [{"city": 128046, "field": "Clat", "value": 95.0}]},
            check_db=False,
        )
        self.assertFalse(bad_float["ok"])
        with self.assertRaises(ValueError):
            dbc_codec.PatchBuilder("Bad Lat").edit_field("City", 128046, "Clat", value=95.0)

    def test_all_ref_targets_encode_verified_subtags(self):
        # Verify all 16 schema ref:* types encode exact editor.exe-verified subtags
        cases = [
            ("City", 128046, "Cwea", 1, "wthr"),
            ("City", 128046, "Clri", 1, "lcrg"),
            ("Nation", 110, "Ncur", 1, "curr"),
            ("Nation", 110, "Nrgi", 1, "regi"),
            ("Nation", 110, "Nftc", 110, "Nnat"),
            ("Award", 1, "AWci", 1, "cont"),
            ("Award", 1, "AWni", 110, "Nnat"),
            ("Award", 1, "AWmi", 130931, "comp"),
            ("Person", 2000100001, "Octi", 128046, "city"),
            ("Person", 2000100001, "Pmlc", 680, "Ttea"),
            ("Person", 2000100001, "Pagt", 19, "Pers"),
            ("Person", 2000100001, "dfln", 1, "lang"),
            ("Club", 680, "C2si", 600, "stad"),
            ("Person", 2000100001, "PLAS", 1, "stgn"),
            ("Person", 2000100001, "Jcem", 1, "MedS"),
            ("Derby", 1, "Dtm1", 680, "Ttea"),
        ]
        pb = dbc_codec.PatchBuilder("All Ref Subtags")
        for table, uid, code, ref_id, expected_tag in cases:
            pb.edit_field(table, uid, code, value=ref_id)
            rec = {f["tag"]: f for f in pb.changes[-1]}
            self.assertEqual(rec["nwvl"]["type"], dbc_codec.TYPE_RECORD)
            sub_tags = [x["tag"] for x in rec["nwvl"]["value"]]
            self.assertIn(expected_tag, sub_tags, f"Missing subtag {expected_tag} for {code}: {sub_tags}")
        pb.edit_field("Agreement", 1, "AGna", value="EU Rule Test")
        self.assertEqual({f["tag"]: f for f in pb.changes[-1]}["nwvl"]["type"], dbc_codec.TYPE_STRING)

        with tempfile.TemporaryDirectory() as td:
            fmf_path = os.path.join(td, "all_refs.fmf")
            pb.write_fmf(fmf_path)
            dres = fm27_db_verify.verify_db_patch(fmf_path, check_db_uids=False, run_simulator=False)
            self.assertTrue(dres["ok"], dres["errors"])

    def test_meta_ops_multiset_catches_missing_addr_or_remr(self):
        spec = {
            "title": "Multi ADDR + REMR",
            "create_stadiums": [{"ref": "st1", "name": "Test Ground"}],
            "create_clubs": [{"ref": "cl1", "name": "Test Club", "stadium": "$st1"}],
            "create_players": [{"first_name": "Ali", "second_name": "V", "dob": "2008-01-01", "club": "$cl1"}],
            "create_staff": [{"first_name": "Bob", "second_name": "M", "dob": "1980-01-01", "club": "$cl1"}],
            "remove_records": [{"table": "City", "uid": 128046}, {"table": "Stadium", "uid": 1}],
        }
        pb = dbc_codec.PatchBuilder(spec["title"])
        dbc_codec.apply_spec_to_builder(pb, spec)
        meta_entries = [m for m in pb.value_manifest if m.get("kind") == "meta_op"]
        self.assertEqual(len(meta_entries), 6)  # 4 ADDR + 2 REMR
        with tempfile.TemporaryDirectory() as td:
            fmf_path = os.path.join(td, "multi_meta.fmf")
            pb.write_fmf(fmf_path)
            bundle = dbc_codec.extract_fmf_docs(fmf_path)

            rep_ok = fm27_editor_re_verify.compare_patch_values(bundle, bundle, expected_values=pb.value_manifest)
            self.assertTrue(rep_ok["ok"])
            self.assertEqual(rep_ok["meta_checked"], 6)
            self.assertEqual(rep_ok["meta_matched"], 6)
            self.assertEqual(rep_ok["meta_missing_count"], 0)

            broken_bundle = dbc_codec.extract_fmf_docs(fmf_path)
            first_addr_idx = next(
                i for i, ch in enumerate(broken_bundle["dbc"]["changes"])
                if {f["tag"]: f["value"] for f in ch}.get("prty") == dbc_codec.fourcc_to_u32("ADDR")
            )
            broken_bundle["dbc"]["changes"].pop(first_addr_idx)
            rep_bad = fm27_editor_re_verify.compare_patch_values(bundle, broken_bundle, expected_values=pb.value_manifest)
            self.assertFalse(rep_bad["ok"])
            self.assertEqual(rep_bad["meta_missing_count"], 1)
            self.assertEqual(rep_bad["meta_missing"][0]["op"], "ADDR")

    def test_editor_saved_0x0d_float_roundtrip_comparison(self):
        # Editor 27 serializes float32 DB fields on Save Editor Data as TLV type 0x0d [b2, b1, b0, b3]
        pb = dbc_codec.PatchBuilder("Saved 0x0d Float")
        pb.edit_field("City", 128046, "Clat", value=31.23)
        pb.edit_field("Currency", 1, "Cexr", value=1.25)

        pb_saved = dbc_codec.PatchBuilder("Saved Copy")
        pb_saved.add_raw_change(2, 128046, 128046, "Clat", dbc_codec.TYPE_COLOR, "f9d70a41")
        pb_saved.add_raw_change(41, 1, 1, "Cexr", dbc_codec.TYPE_COLOR, "a000003f")

        with tempfile.TemporaryDirectory() as td:
            in_fmf = os.path.join(td, "in.fmf")
            sv_fmf = os.path.join(td, "sv.fmf")
            pb.write_fmf(in_fmf)
            pb_saved.write_fmf(sv_fmf)
            self.assertTrue(fm27_db_verify.verify_db_patch(sv_fmf, check_db_uids=False)["ok"])
            in_b = dbc_codec.extract_fmf_docs(in_fmf)
            sv_b = dbc_codec.extract_fmf_docs(sv_fmf)
            rep = fm27_editor_re_verify.compare_patch_values(in_b, sv_b, expected_values=pb.value_manifest)
            self.assertTrue(rep["ok"], rep)
            self.assertEqual(rep["matched"], 2)

    def test_official_top_level_schema_fields_resolve_offline(self):
        import json
        schema_path = os.path.join(REPO_ROOT, "work", "schema", "fm27_schema.json")
        if not os.path.isfile(schema_path):
            self.skipTest("official fm27_schema.json not extracted locally")
        with open(schema_path, encoding="utf-8") as f:
            fields = json.load(f)["fields"]
        missing = []
        for code, info in fields.items():
            if not info.get("top_level") or info.get("dtty") is None:
                continue
            if info.get("type") == "button":
                continue
            if fm27_db_catalog.get_field_info(code, dtty=info["dtty"]) is None:
                missing.append((info["dtty"], code))
        self.assertEqual(missing, [], f"missing offline catalog coverage: {missing[:20]}")
        # Official read-only/debug flags from the XML schema are preserved.
        self.assertTrue(fm27_db_catalog.get_field_info("CLat", dtty=3).get("read_only"))
        self.assertTrue(fm27_db_catalog.get_field_info("cwed", dtty=10).get("debug_only"))

    def test_generic_create_records_for_any_table_and_person_type(self):
        spec = {
            "title": "Generic Create Records",
            "create_records": [
                {"table": "City", "ref": "city_one",
                 "fields": {"Cnam": "Testopolis", "Cnti": 110, "Clat": 31.5, "Clon": 121.25}},
                {"table": "Region", "ref": "region_one",
                 "fields": {"Rnam": "Test Region", "Rcti": 1}},
                {"table": "Person", "person_type": "player",
                 "fields": {"Pfna": "Test", "Psna": "Player", "Pdob": "2000-01-02"}},
            ],
        }
        vres = fm27_validate.validate_spec(spec, check_db=False)
        self.assertTrue(vres["ok"], vres["errors"])
        bad = {"title": "Bad Create", "create_records": [
            {"table": "City", "fields": {"Pdob": "2000-01-01"}},
        ]}
        bres = fm27_validate.validate_spec(bad, check_db=False)
        self.assertFalse(bres["ok"])

        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "create_records.fmf")
            dbc_codec.build_from_spec(spec, out)
            dres = fm27_db_verify.verify_db_patch(out, check_db_uids=False, run_simulator=False)
            self.assertTrue(dres["ok"], dres["errors"])
            bundle = dbc_codec.extract_fmf_docs(out)
            addr_dttys = []
            for ch in bundle["dbc"]["changes"]:
                rec = {f["tag"]: f for f in ch}
                if rec.get("prty", {}).get("value") == dbc_codec.fourcc_to_u32("ADDR"):
                    nw = {f["tag"]: f["value"] for f in rec["nwvl"]["value"]}
                    addr_dttys.append(nw["dtty"])
                    if nw["dtty"] == 1:
                        self.assertIn(2, [x["value"] for x in rec["nwvl"]["value"]
                                          if x["tag"] == "dcty"])
            self.assertEqual(addr_dttys, [2, 19, 1])

        pb = dbc_codec.PatchBuilder("Direct Create Record")
        db_id, uid = pb.create_record("Nation", fields={"Nnam": "Testland"}, uid=123456, db_id=654321)
        self.assertEqual((db_id, uid), (654321, 123456))
        first_change = {f["tag"]: f for f in pb.changes[0]}
        self.assertEqual(first_change["prty"]["value"], dbc_codec.fourcc_to_u32("ADDR"))

    def test_raw_changes_supports_any_tlv_type(self):
        spec = {
            "title": "Raw TLV Escape Hatch",
            "raw_changes": [
                {"table": "City", "uid": 128046, "field": "Clat",
                 "value_type": "f32", "value": 12.5},
                {"table": "Person", "uid": 2000100001, "field": "Pdob",
                 "value_type": "date", "value": "2001-02-03"},
                {"table": "Person", "uid": 2000100001, "field": "PNRs",
                 "nwvl": {"type": "record", "value": [
                     {"tag": "lsop", "type": "u8", "value": 0},
                 ]}},
                {"table": "Person", "uid": 2000100001, "field": "Pfna",
                 "value_type": "string", "value": "Raw",
                 "extra_fields": [{"tag": "ISLF", "type": "bool", "value": True}]},
            ],
        }
        vres = fm27_validate.validate_spec(spec, check_db=False)
        self.assertTrue(vres["ok"], vres["errors"])
        bad = {"title": "Bad Raw", "raw_changes": [
            {"table": "City", "uid": 128046, "field": "Clat", "value_type": "bogus", "value": 1},
        ]}
        self.assertFalse(fm27_validate.validate_spec(bad, check_db=False)["ok"])
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "raw_changes.fmf")
            dbc_codec.build_from_spec(spec, out)
            dres = fm27_db_verify.verify_db_patch(out, check_db_uids=False, run_simulator=False)
            self.assertTrue(dres["ok"], dres["errors"])
            bundle = dbc_codec.extract_fmf_docs(out)
            by_prty = {}
            for ch in bundle["dbc"]["changes"]:
                rec = {f["tag"]: f for f in ch}
                by_prty[dbc_codec.u32_to_fourcc(rec["prty"]["value"])] = rec
            self.assertEqual(by_prty["Clat"]["nwvl"]["type"], dbc_codec.TYPE_F32)
            self.assertAlmostEqual(by_prty["Clat"]["nwvl"]["value"], 12.5, places=5)
            self.assertEqual(by_prty["Pdob"]["nwvl"]["type"], dbc_codec.TYPE_DATE)
            self.assertEqual(by_prty["Pdob"]["nwvl"]["value"]["iso"], "2001-02-03")
            self.assertEqual(by_prty["PNRs"]["nwvl"]["type"], dbc_codec.TYPE_RECORD)
            lsop = {f["tag"]: f["value"] for f in by_prty["PNRs"]["nwvl"]["value"]}
            self.assertEqual(lsop["lsop"], 0)
            self.assertEqual(by_prty["Pfna"]["nwvl"]["value"], "Raw")
            self.assertIn("ISLF", by_prty["Pfna"])
            self.assertTrue(by_prty["Pfna"]["ISLF"]["value"])

    def test_title_with_colon_or_slash_writes_safe_dbc_entry_and_inspects(self):
        title = "2026 Super League: East / West?"
        pb = dbc_codec.PatchBuilder(title)
        pb.edit_field("Club", 680, "Crep", value=9000)
        with tempfile.TemporaryDirectory() as td:
            out_fmf = os.path.join(td, "colon_title.fmf")
            pb.write_fmf(out_fmf)
            stem, ext = fm27_editor_re_verify._inspect_fmf_inner_payload(out_fmf)
            self.assertEqual(ext, ".dbc")
            self.assertNotIn(":", stem)
            self.assertNotIn("/", stem)
            self.assertTrue(fm27_db_verify.verify_db_patch(out_fmf, check_db_uids=False)["ok"])


if __name__ == "__main__":
    unittest.main()
