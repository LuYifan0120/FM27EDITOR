import contextlib
import copy
import io
import json
import os
import struct
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock


REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS_DIR = os.path.join(REPO_ROOT, "tools")
for path in (REPO_ROOT, TOOLS_DIR):
    if path not in sys.path:
        sys.path.insert(0, path)

import dbc_codec
import fm27
import fm27_editor_re_verify
import fmf_pack
import fmf_shortlist
import mcp_server


def make_slf(name="候选名单", db_id=0x371EC9, uids=(2002042673, 2002042830, 42), trailer=b"\x00"):
    name_raw = name.encode("utf-8") if isinstance(name, str) else name
    return (
        fmf_shortlist.SLF_MAGIC
        + struct.pack("<II", db_id, len(name_raw))
        + name_raw
        + struct.pack("<I", len(uids))
        + b"".join(struct.pack("<I", uid) for uid in uids)
        + trailer
    )


def write_shortlist_fmf(path, handler=fmf_shortlist.SHORTLIST_HANDLER):
    slf_raw = make_slf()
    aom_raw = dbc_codec.encode_aom({
        "handler": handler,
        "title": "Synthetic Shortlist",
        "author": "Unit Test",
        "mid26_hex": "00" * 10 + "ff" * 16,
        "tail_hex": "02000100",
    })
    image_raw = b"\x03\x01test-image\x00\xff"
    archive = fmf_pack.build_fmf(
        title=b"Synthetic Shortlist",
        top_entries=[
            (b"image", b".img", image_raw, 123, 456),
            (b"Synthetic Shortlist", b".slf", slf_raw, 789, 101112),
        ],
        folder_entries=[
            (b"_data", [(b"details", b".aom", aom_raw, 131415, 161718)]),
        ],
        magic=b"afe.",
        comp_mode=3,
        hdr_u64=0x22,
    )
    with open(path, "wb") as f:
        f.write(archive)
    return slf_raw, aom_raw, image_raw


class SlfCodecTests(unittest.TestCase):
    def test_parse_and_lossless_encode(self):
        raw = make_slf(db_id=0x49B59E, uids=(0, 1, 0xFFFFFFFF, 2002042641), trailer=b"\x01")
        doc = fmf_shortlist.parse_slf(raw)
        self.assertEqual(doc["db_id"], 0x49B59E)
        self.assertEqual(doc["name"], "候选名单")
        self.assertEqual(doc["uids"], [0, 1, 0xFFFFFFFF, 2002042641])
        self.assertEqual(doc["trailer_hex"], "01")
        self.assertEqual(fmf_shortlist.encode_slf(doc), raw)

    def test_empty_list_and_non_utf8_name_roundtrip(self):
        empty = make_slf(name="", uids=())
        self.assertEqual(fmf_shortlist.encode_slf(fmf_shortlist.parse_slf(empty)), empty)
        self.assertEqual(fmf_shortlist.parse_slf(empty)["uids"], [])

        raw = make_slf(name=b"\xff\xfe", uids=(7,))
        doc = fmf_shortlist.parse_slf(raw)
        self.assertEqual(doc["name_raw_hex"], "fffe")
        self.assertEqual(fmf_shortlist.encode_slf(doc), raw)

    def test_malformed_slf_is_rejected(self):
        raw = make_slf()
        bad_magic = b"\x03\x01cbd." + raw[6:]
        bad_count = bytearray(raw)
        struct.pack_into("<I", bad_count, 17 + len("候选名单".encode("utf-8")), 999)
        bad_name = bytearray(raw)
        struct.pack_into("<I", bad_name, 13, 10000)
        cases = {
            "empty": b"",
            "bad_magic": bad_magic,
            "truncated_header": raw[:16],
            "truncated_name": bytes(bad_name),
            "truncated_uid": raw[:-2],
            "missing_trailer": raw[:-1],
            "extra_trailing_byte": raw + b"\x00",
            "count_overflow": bytes(bad_count),
        }
        for label, value in cases.items():
            with self.subTest(label=label):
                with self.assertRaises(ValueError):
                    fmf_shortlist.parse_slf(value)

    def test_invalid_encode_values_are_rejected(self):
        base = fmf_shortlist.parse_slf(make_slf())
        for uid in (-1, 0x100000000, True, "42"):
            with self.subTest(uid=uid):
                doc = copy.deepcopy(base)
                doc["uids"] = [uid]
                with self.assertRaises((ValueError, struct.error)):
                    fmf_shortlist.encode_slf(doc)
        with self.assertRaises(ValueError):
            fmf_shortlist.encode_slf({**base, "trailer_hex": "0000"})
        with self.assertRaises(ValueError):
            fmf_shortlist.encode_slf({**base, "header_hex": "00" * 9})


class ShortlistArchiveTests(unittest.TestCase):
    def test_archive_json_roundtrip_preserves_all_entries(self):
        with tempfile.TemporaryDirectory() as td:
            source = os.path.join(td, "source.fmf")
            restored = os.path.join(td, "restored.fmf")
            slf_raw, aom_raw, image_raw = write_shortlist_fmf(source)
            self.assertTrue(fmf_shortlist.is_shortlist_fmf(source))

            bundle = fmf_shortlist.extract_shortlist_fmf(source)
            self.assertEqual(bundle["kind"], "shortlist")
            self.assertEqual(bundle["handler"], fmf_shortlist.SHORTLIST_HANDLER)
            self.assertEqual(len(bundle["slf"]["uids"]), 3)
            self.assertEqual(fmf_shortlist.encode_slf(bundle["slf"]), slf_raw)

            result = fmf_shortlist.pack_shortlist_fmf(bundle, restored)
            self.assertEqual(result["players"], 3)
            restored_bundle = fmf_shortlist.extract_shortlist_fmf(restored)
            self.assertEqual(restored_bundle, bundle)
            self.assertEqual(fmf_shortlist.encode_slf(restored_bundle["slf"]), slf_raw)
            self.assertEqual(dbc_codec.encode_aom(restored_bundle["aom"]), aom_raw)
            image = next(
                f for f in restored_bundle["container"]["tree"]["files"]
                if bytes.fromhex(f["ext_hex"]) == b".img"
            )
            self.assertEqual(bytes.fromhex(image["plain_hex"]), image_raw)

    def test_json_edits_reencode_slf_instead_of_replaying_raw(self):
        with tempfile.TemporaryDirectory() as td:
            source = os.path.join(td, "source.fmf")
            restored = os.path.join(td, "restored.fmf")
            write_shortlist_fmf(source)
            bundle = fmf_shortlist.extract_shortlist_fmf(source)
            bundle["slf"]["name"] = "Edited"
            bundle["slf"]["uids"] = [11, 22]
            fmf_shortlist.pack_shortlist_fmf(bundle, restored, mode="fmf3")
            restored_bundle = fmf_shortlist.extract_shortlist_fmf(restored)
            self.assertEqual(restored_bundle["slf"]["name"], "Edited")
            self.assertEqual(restored_bundle["slf"]["uids"], [11, 22])
            self.assertEqual(restored_bundle["magic"], "fmf.")
            self.assertEqual(restored_bundle["comp_mode"], 3)

            bad_bundle = copy.deepcopy(bundle)
            bad_bundle["slf_path_hex"] = b"missing.slf".hex()
            with self.assertRaises(ValueError):
                fmf_shortlist.pack_shortlist_fmf(bad_bundle, restored)

    def test_wrong_handler_does_not_route_to_shortlist(self):
        with tempfile.TemporaryDirectory() as td:
            source = os.path.join(td, "wrong.fmf")
            write_shortlist_fmf(source, handler=dbc_codec.DEFAULT_HANDLER)
            self.assertFalse(fmf_shortlist.is_shortlist_fmf(source))
            with self.assertRaises(ValueError):
                fmf_shortlist.extract_shortlist_fmf(source)

    def test_cli_and_mcp_shortlist_routes(self):
        with tempfile.TemporaryDirectory() as td:
            source = os.path.join(td, "source.fmf")
            dump = os.path.join(td, "shortlist.json")
            restored = os.path.join(td, "restored.fmf")
            write_shortlist_fmf(source)

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                fm27.cmd_inspect(SimpleNamespace(fmf=source, limit=2))
            self.assertIn("players=3", stdout.getvalue())
            self.assertIn("unique_id=2002042673", stdout.getvalue())
            self.assertNotIn("unique_id=42", stdout.getvalue())

            with contextlib.redirect_stdout(io.StringIO()):
                fm27.cmd_export_json(SimpleNamespace(fmf=source, out_json=dump))
            with open(dump, encoding="utf-8") as f:
                exported = json.load(f)
            self.assertEqual(exported["handler"], fmf_shortlist.SHORTLIST_HANDLER)
            self.assertEqual(exported["kind"], "shortlist")

            with contextlib.redirect_stdout(io.StringIO()):
                fm27.cmd_import_json(SimpleNamespace(in_json=dump, out_fmf=restored, mode="afe3"))
            self.assertEqual(fmf_shortlist.extract_shortlist_fmf(restored), exported)

            inspected = mcp_server.tool_inspect_fmf(source, limit=1)
            self.assertTrue(inspected["ok"])
            self.assertEqual(inspected["kind"], "shortlist")
            self.assertEqual(inspected["total_players"], 3)
            self.assertEqual(inspected["sample_uids"], [2002042673])
            self.assertTrue(inspected["truncated"])

            mcp_dump = os.path.join(td, "mcp.json")
            mcp_restored = os.path.join(td, "mcp.fmf")
            ex = mcp_server.tool_roundtrip_json("export", source, mcp_dump)
            im = mcp_server.tool_roundtrip_json("import", mcp_dump, mcp_restored, mode="afe3")
            self.assertTrue(ex["ok"] and im["ok"])
            self.assertEqual(ex["players"], 3)
            self.assertEqual(fmf_shortlist.extract_shortlist_fmf(mcp_restored), exported)


class ShortlistReVerifyTests(unittest.TestCase):
    def test_inner_payload_inspector_accepts_slf(self):
        with tempfile.TemporaryDirectory() as td:
            source = os.path.join(td, "source.fmf")
            write_shortlist_fmf(source)
            self.assertEqual(
                fm27_editor_re_verify._inspect_fmf_inner_payload(source),
                ("Synthetic Shortlist", ".slf"),
            )

    def test_skip_offline_shortlist_reaches_mocked_frida_load(self):
        with tempfile.TemporaryDirectory() as td:
            source = os.path.join(td, "source.fmf")
            editor_exe = os.path.join(td, "editor.exe")
            write_shortlist_fmf(source)
            with open(editor_exe, "wb") as f:
                f.write(b"mock executable; never launched")

            captured = {}
            payload = {
                "event": "re_verify_done",
                "on_lodc_ret": 1,
                "load_succeeded": True,
                "db_changes": 0,
                "has_rules_in_editor": False,
                "division_count": 0,
                "test_branch": "skipped",
                "test_call_ret": 0,
                "tester_err_vec_count": 0,
                "load_modal_boxes": [],
                "test_modal_boxes": [],
                "rule_test_errors": [],
                "save_ret": 0,
                "save_error": "",
            }

            def fake_frida_run(_exe, agent_js, _timeout):
                config_json = agent_js.split("const CONFIG = ", 1)[1].split(";\n", 1)[0]
                captured.update(json.loads(config_json))
                return payload, 0, False

            with (
                mock.patch.object(fm27_editor_re_verify, "_require_windows", return_value=None),
                mock.patch.dict(sys.modules, {"frida": mock.Mock()}),
                mock.patch.object(
                    fm27_editor_re_verify.fm27_db_index,
                    "detect_fm27_paths",
                    return_value={"editor_exe": editor_exe, "editor_root": td},
                ),
                mock.patch.object(
                    fm27_editor_re_verify.fm27_editor_verify,
                    "check_fm_processes",
                    return_value={"fm27_running": False, "editor_running": False},
                ),
                mock.patch.object(fm27_editor_re_verify, "_editor_appdata_dir", return_value=None),
                mock.patch.object(
                    fm27_editor_re_verify.dbc_codec,
                    "extract_fmf_docs",
                    side_effect=AssertionError("shortlist must not use the DBC parser"),
                ) as dbc_extract,
                mock.patch.object(
                    fm27_editor_re_verify.fm27_db_verify, "verify_db_patch"
                ) as offline_db,
                mock.patch.object(fm27_editor_re_verify.fm27_rules, "test_rules") as offline_rules,
                mock.patch.object(
                    fm27_editor_re_verify,
                    "_run_editor_frida_once",
                    side_effect=fake_frida_run,
                ) as frida_run,
            ):
                result = fm27_editor_re_verify.verify_with_editor_re(
                    source,
                    run_rules_test=False,
                    skip_offline=True,
                )

            self.assertTrue(result["ok"], result)
            self.assertTrue(result["load_ok"])
            self.assertIsNone(result["test_rules_ok"])
            self.assertEqual(result["mode"], "db_only")
            self.assertEqual(captured["inner_stem"], "Synthetic Shortlist")
            self.assertEqual(captured["inner_ext"], ".slf")
            self.assertTrue(captured["allow_empty_patch"])
            self.assertFalse(captured["run_rules_test"])
            self.assertEqual(frida_run.call_count, 1)
            dbc_extract.assert_not_called()
            offline_db.assert_not_called()
            offline_rules.assert_not_called()

    def test_offline_enabled_shortlist_reaches_mocked_frida_load(self):
        with tempfile.TemporaryDirectory() as td:
            source = os.path.join(td, "source.fmf")
            editor_exe = os.path.join(td, "editor.exe")
            write_shortlist_fmf(source)
            with open(editor_exe, "wb") as f:
                f.write(b"mock executable; never launched")

            payload = {
                "event": "re_verify_done",
                "on_lodc_ret": 1,
                "load_succeeded": True,
                "db_changes": 0,
                "has_rules_in_editor": False,
                "division_count": 0,
                "test_branch": "skipped",
                "test_call_ret": 0,
                "tester_err_vec_count": 0,
                "load_modal_boxes": [],
                "test_modal_boxes": [],
                "rule_test_errors": [],
                "save_ret": 0,
                "save_error": "",
            }

            with (
                mock.patch.object(fm27_editor_re_verify, "_require_windows", return_value=None),
                mock.patch.dict(sys.modules, {"frida": mock.Mock()}),
                mock.patch.object(
                    fm27_editor_re_verify.fm27_db_index,
                    "detect_fm27_paths",
                    return_value={"editor_exe": editor_exe, "editor_root": td},
                ),
                mock.patch.object(
                    fm27_editor_re_verify.fm27_editor_verify,
                    "check_fm_processes",
                    return_value={"fm27_running": False, "editor_running": False},
                ),
                mock.patch.object(fm27_editor_re_verify, "_editor_appdata_dir", return_value=None),
                mock.patch.object(
                    fm27_editor_re_verify.fm27_db_verify,
                    "verify_db_patch",
                    side_effect=AssertionError("shortlist must not run DBC verifier"),
                ),
                mock.patch.object(
                    fm27_editor_re_verify,
                    "_run_editor_frida_once",
                    return_value=(payload, 0, False),
                ) as frida_run,
            ):
                result = fm27_editor_re_verify.verify_with_editor_re(
                    source,
                    run_rules_test=False,
                    skip_offline=False,
                )

            self.assertTrue(result["ok"], result)
            self.assertTrue(result["offline_ok"])
            self.assertEqual(frida_run.call_count, 1)


if __name__ == "__main__":
    unittest.main()
