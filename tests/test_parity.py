"""Tests for the headless parity audit command sections."""
import os
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "tools"))

import fm27_parity


class TestParityAudit(unittest.TestCase):
    def test_core_offline_sections_pass(self):
        self.assertEqual(fm27_parity.check_cli_options()["status"], "pass")
        cc = fm27_parity.check_container_codecs()
        self.assertEqual(cc["status"], "pass")
        self.assertEqual(fm27_parity.check_dat_containers()["status"], "pass")
        self.assertTrue(all(cc["modes"].values()))
        self.assertEqual(fm27_parity.check_jsb_ltc_codecs()["status"], "pass")
        ev = fm27_parity.check_events_catalog()
        self.assertEqual(ev["status"], "pass")
        self.assertEqual(ev["handle_event_keys"], 67)
        self.assertEqual(ev["command_dispatch_keys"], 206)

    def test_optional_extracted_schema_sections(self):
        db = fm27_parity.check_db_fields()
        self.assertIn(db["status"], ("pass", "skipped"))
        if db["status"] == "pass":
            self.assertEqual(db["missing_count"], 0)
            self.assertGreaterEqual(db["official_top_level_fields"], 1700)
        rules = fm27_parity.check_rule_fields()
        self.assertIn(rules["status"], ("pass", "skipped"))
        if rules["status"] == "pass":
            self.assertEqual(rules["failure_count"], 0)
            self.assertGreaterEqual(rules["official_xml_fields"], 1400)


if __name__ == "__main__":
    unittest.main()
