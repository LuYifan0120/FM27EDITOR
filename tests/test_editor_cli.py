"""Tests for the official Editor 27 CLI option catalog / headless wrapper."""
import os
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "tools"))

import fm27_editor_cli


class TestEditorCLI(unittest.TestCase):
    def test_catalog_has_all_79_official_options(self):
        opts = fm27_editor_cli.load_cli_options()
        self.assertEqual(len(opts), 79)
        names = [o["name"] for o in opts]
        self.assertEqual(len(set(names)), 79)
        cat = fm27_editor_cli.option_catalog()
        for expected in ("run_fm_test", "random_seed", "leagues", "validate_leagues",
                         "save_backup_file", "export_fmm_database", "claude_control"):
            self.assertIn(expected, cat)
        self.assertEqual(cat["run_fm_test"].get("code"), "TMFR")

    def test_parse_and_build_argv(self):
        entries, extra = fm27_editor_cli.parse_cli_tokens([
            "run_fm_test", "random_seed=12345", "--save_backup_file", "test_start_date=2026-08-15",
            "--", "--custom-extra=1",
        ])
        self.assertEqual(entries, [
            ("run_fm_test", None),
            ("random_seed", "12345"),
            ("save_backup_file", None),
            ("test_start_date", "2026-08-15"),
        ])
        self.assertEqual(extra, ["--custom-extra=1"])
        argv = fm27_editor_cli.build_editor_argv(entries, extra)
        self.assertEqual(argv, [
            "-run_fm_test", "-random_seed=12345", "-save_backup_file",
            "-test_start_date=2026-08-15", "--custom-extra=1",
        ])

    def test_unknown_option_rejected_with_suggestion(self):
        with self.assertRaisesRegex(ValueError, "closest"):
            fm27_editor_cli.parse_cli_tokens(["run_fm_tst"])

    def test_dry_run_does_not_launch(self):
        res = fm27_editor_cli.run_editor_cli(
            ["run_fm_test", "random_seed=7"], dry_run=True
        )
        self.assertTrue(res["dry_run"])
        self.assertEqual(res["argv"], ["-run_fm_test", "-random_seed=7"])
        self.assertEqual([o["name"] for o in res["options"]], ["run_fm_test", "random_seed"])


if __name__ == "__main__":
    unittest.main()
