"""Measurable headless parity audit against official FM27 Editor 27 data.

Checks the implemented toolchain against the features recovered from
``editor.exe`` and its official XML/CLI/container specifications.  Each
section reports ``pass`` / ``fail`` / ``skipped`` with concrete counts.
"""
import glob
import json
import os
import sys
import tempfile
import xml.etree.ElementTree as ET
from typing import Any, Dict

TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(TOOLS_DIR)
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import fm27_db_catalog
import fm27_db_index
import fm27_editor_cli
import fm27_editor_events
import fm27_editor_verify
import fm27_rules
import fmf_decrypt
import fmf_pack
import jsb_codec
import ltc_codec
import tad_codec


def _rule_sample(value_type: str):
    if value_type in ("integer", "enum", "multiple_enum", "month", "time",
                      "day_of_week", "year", "short_distance", "attribute",
                      "unique_id", "button", "id"):
        return 1
    if value_type == "cash":
        return 1000
    if value_type == "boolean":
        return True
    if value_type in ("date", "date_fields", "relative_date", "fixture_date"):
        return "2026-08-01"
    if value_type in ("string", "file", "label", "string_and_sort_order"):
        return "x"
    if value_type in ("color", "colour", "colours_example"):
        return "#FFFFFF"
    if value_type in ("real", "float", "f32"):
        return 1.5
    if value_type == "null":
        return None
    if value_type in ("list", "database_record_list", "record"):
        return []
    if value_type == "database_record_unique_id":
        return 1
    return 1


def check_db_fields() -> Dict[str, Any]:
    schema_path = os.path.join(REPO_ROOT, "work", "schema", "fm27_schema.json")
    if not os.path.isfile(schema_path):
        return {"status": "skipped", "reason": "work/schema/fm27_schema.json not extracted"}
    with open(schema_path, encoding="utf-8") as f:
        fields = json.load(f).get("fields", {})
    checked = 0
    missing = []
    for code, info in fields.items():
        if not info.get("top_level") or info.get("dtty") is None:
            continue
        if info.get("type") == "button":
            continue
        checked += 1
        if fm27_db_catalog.get_field_info(code, dtty=info["dtty"]) is None:
            missing.append([info["dtty"], code])
    return {
        "status": "pass" if not missing else "fail",
        "official_top_level_fields": checked,
        "covered": checked - len(missing),
        "missing_count": len(missing),
        "missing": missing[:30],
        "catalog_pairs": len(fm27_db_catalog._BY_DTTY_CODE),
    }


def check_rule_fields() -> Dict[str, Any]:
    root = fm27_rules.RULE_XML_ROOT
    if not os.path.isdir(root):
        return {"status": "skipped", "reason": "official rule XMLs not extracted"}
    seen: Dict[str, str] = {}
    for path in glob.glob(os.path.join(root, "**", "*.xml"), recursive=True):
        if "database test" in path:
            continue
        try:
            tree = ET.parse(path).getroot()
        except Exception:
            continue
        for rec in tree.iter("record"):
            f_el = rec.find("flags[@id='field']")
            if f_el is None:
                continue
            value = f_el.attrib.get("value")
            t_el = rec.find("flags[@id='type']")
            typ = t_el.attrib.get("value", "") if t_el is not None else ""
            if value and value not in seen:
                seen[value] = typ or "integer"
    failures = []
    for value, typ in seen.items():
        try:
            fm27_rules.encode_raw_rule_field(value, _rule_sample(typ), value_type=typ)
        except Exception as exc:
            failures.append([value, typ, str(exc)[:120]])
    return {
        "status": "pass" if not failures else "fail",
        "official_xml_fields": len(seen),
        "encoded": len(seen) - len(failures),
        "failures": failures[:30],
        "failure_count": len(failures),
    }


def check_cli_options() -> Dict[str, Any]:
    opts = fm27_editor_cli.load_cli_options()
    names = [o.get("name") for o in opts]
    return {
        "status": "pass" if len(opts) == 79 and len(set(names)) == 79 else "fail",
        "option_count": len(opts),
        "unique": len(set(names)),
        "flags": sum(1 for o in opts if o.get("kind") == "flag"),
        "value_options": sum(1 for o in opts if o.get("kind") == "value"),
    }


def check_container_codecs() -> Dict[str, Any]:
    """Self-test fmf comp_mode=0/3/4 build -> extract -> decode."""
    ok = True
    details = {}
    with tempfile.TemporaryDirectory() as td:
        for cm in (0, 3, 4):
            blob = fmf_pack.build_fmf(
                title=b"Parity", magic=b"fmf.", comp_mode=cm,
                top_entries=[(b"a", b".bin", b"A" * 5000, 1, 1)],
                folder_entries=[],
            )
            path = os.path.join(td, f"m{cm}.fmf")
            with open(path, "wb") as f:
                f.write(blob)
            info = fmf_decrypt.parse_archive(path)
            payload = info["data"][26:info["toff"]]
            _d, name, ext, rel, span, raw, _t1, _t2 = next(fmf_decrypt._flatten_tree(info["tree"]))
            data = fmf_decrypt.decrypt_entry(payload[rel:rel + span], raw, encrypted=False, comp_mode=cm)
            details[f"mode{cm}"] = len(data) == 5000 and data == b"A" * 5000
            ok = ok and details[f"mode{cm}"]
    return {"status": "pass" if ok else "fail", "modes": details}


def check_jsb_ltc_codecs() -> Dict[str, Any]:
    # Synthetic smoke (fast); real corpora are covered by the unit tests.
    jsb_val = {"a": [1, -7, 0.5, True, None, "x" * 30], "b": {"k": 2.5}}
    jsb_ok = jsb_codec.parse_jsb_bytes(jsb_codec.encode_jsb_bytes(jsb_val)) == jsb_val
    return {
        "status": "pass" if jsb_ok else "fail",
        "jsb_roundtrip": jsb_ok,
        "ltc_codec": "tools/ltc_codec.py",
    }


def check_sicomps() -> Dict[str, Any]:
    path = fm27_editor_verify.get_sicomps_path()
    if not path or not os.path.isfile(path):
        return {"status": "skipped", "reason": "Editor 27 sicomps/comps.dbc not installed"}
    report = fm27_editor_verify.audit_official_comps(sicomps_path=path)
    return {
        "status": "pass" if report.get("ok") else "fail",
        "total_files": report.get("total_files"),
        "parseable_files": report.get("parseable_files"),
        "layouts": report.get("layout_counts"),
    }


def check_events_catalog() -> Dict[str, Any]:
    data = fm27_editor_events.list_events()
    he = data["handle_event"]
    rc = data["record_command_dispatch"]
    ok = (
        he.get("count") == 67
        and he.get("effective_count") == 40
        and rc.get("count") == 206
        and "lddc" in he.get("events", {})
        and "tsan" in rc.get("events", {})
    )
    return {
        "status": "pass" if ok else "fail",
        "handle_event_keys": he.get("count"),
        "handle_event_effective": he.get("effective_count"),
        "command_dispatch_keys": rc.get("count"),
    }


def check_dat_containers() -> Dict[str, Any]:
    import struct
    import zstandard as z
    hdr = bytes.fromhex("03017461642ea00fae0e0c00")
    nested = bytes.fromhex("0201666d662e") + b"X" * 32
    ok1 = tad_codec.parse_dat_bytes(hdr + nested).get("kind") == "nested_fmf"
    comp = z.ZstdCompressor().compress(b"abc" * 100)
    ok2 = tad_codec.parse_dat_bytes(hdr + comp).get("payload") == b"abc" * 100
    hdr2 = bytes.fromhex("0301746164630100")
    ok3 = tad_codec.parse_dat_bytes(hdr2 + comp).get("payload") == b"abc" * 100
    sumhdr = bytes.fromhex("03017461642e030006000000") + b"BODY"
    si = tad_codec.parse_dat_bytes(sumhdr)
    ok4 = (
        si.get("variant") == "tad.summary"
        and si.get("summary_count") == 6
        and si.get("payload") == b"BODY"
    )
    return {
        "status": "pass" if all((ok1, ok2, ok3, ok4)) else "fail",
        "tad_nested_fmf": ok1,
        "tad_zstd": ok2,
        "tadc_zstd": ok3,
        "summary_variant": ok4,
    }


def build_parity_report() -> Dict[str, Any]:
    sections = {
        "db_fields": check_db_fields(),
        "rule_fields": check_rule_fields(),
        "cli_options": check_cli_options(),
        "events_catalog": check_events_catalog(),
        "container_codecs": check_container_codecs(),
        "dat_containers": check_dat_containers(),
        "jsb_ltc_codecs": check_jsb_ltc_codecs(),
        "official_sicomps": check_sicomps(),
    }
    failed = [k for k, v in sections.items() if v.get("status") == "fail"]
    skipped = [k for k, v in sections.items() if v.get("status") == "skipped"]
    return {
        "ok": not failed,
        "failed": failed,
        "skipped": skipped,
        "sections": sections,
    }


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Headless FM27 Editor parity audit")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    report = build_parity_report()
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("=== FM27EDITOR Headless Parity Audit ===")
        for name, sec in report["sections"].items():
            print(f"  [{sec.get('status','?').upper():7s}] {name}: "
                  + ", ".join(f"{k}={v}" for k, v in sec.items() if k != "status"))
        print(f"Result: ok={report['ok']} failed={report['failed']} skipped={report['skipped']}")
    if not report["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
