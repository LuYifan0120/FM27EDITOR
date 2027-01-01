"""Tests for the FM27 .jsb binary-JSON codec (recovered tag grammar)."""
import os
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "tools"))

import jsb_codec


class TestJSBCodec(unittest.TestCase):
    def test_roundtrip_all_scalar_and_container_forms(self):
        value = {
            "null": None,
            "bools": [False, True],
            "ints": [-8, -7, -1, 0, 7, 8, 2**31 - 1, 2**31, 2**32 - 1, 2**32,
                     -(2**31) - 1, -(2**63)],
            "floats": [0.0, 0.5, 1.0, 2.5, -2.25],
            "strings": ["", "a", "12345678901234", "123456789012345", "中文目录"],
            "empty_obj": {},
            "empty_arr": [],
            "nested": {"obj_15": {f"k{i}": i for i in range(15)},
                       "arr_15": list(range(15))},
        }
        blob = jsb_codec.encode_jsb_bytes(value)
        parsed = jsb_codec.parse_jsb_bytes(blob)
        self.assertEqual(parsed, value)
        self.assertEqual(jsb_codec.encode_jsb_bytes(parsed), blob)
        summary = jsb_codec.summarize_jsb(parsed)
        self.assertEqual(summary["root"], "object")
        self.assertGreater(summary["counts"]["objects"], 2)

    def test_known_compact_wire_bytes(self):
        # Verified grammar: 0x3A = map(2 entries); compact ints 0x82..0xF2;
        # compact doubles 0x17/0x27/0x37 = 0.0/0.5/1.0.
        blob = jsb_codec.encode_jsb_bytes({"k": [-7, 7, 0, 0.5], "s": "ok"})
        self.assertEqual(blob[0], 0x3A)  # map with 2 entries
        self.assertEqual(jsb_codec.parse_jsb_bytes(blob), {"k": [-7, 7, 0, 0.5], "s": "ok"})

    def test_corrupt_inputs_raise(self):
        with self.assertRaises(jsb_codec.JsbFormatError):
            jsb_codec.parse_jsb_bytes(b"\x02\x01\x02")  # truncated int32
        with self.assertRaises(jsb_codec.JsbFormatError):
            jsb_codec.parse_jsb_bytes(b"\x00\x00")  # trailing bytes
        with self.assertRaises(jsb_codec.JsbFormatError):
            jsb_codec.parse_jsb_bytes(b"\x0f")  # unknown type nibble


if __name__ == "__main__":
    unittest.main()
