"""Build and query the official FM27 Editor database schema index from editor.fmf XMLs."""
import argparse
import json
import os
import re
import sys
import xml.etree.ElementTree as ET

import fm27_db_catalog

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCHEMA_JSON_PATH = os.path.join(REPO_ROOT, "work", "schema", "fm27_schema.json")

# Verified core FM27 database table IDs (`dbts` enum) so PatchBuilder and unit tests
# work cleanly on fresh clones even when official Editor 27 XMLs are not extracted.
BUILTIN_TABLES = {
    "0": "Award",
    "1": "Person",
    "2": "City",
    "3": "Club",
    "5": "Continent",
    "6": "Injury",
    "7": "Media Source",
    "8": "Language",
    "9": "National Team",
    "10": "Nation",
    "18": "Derby Name",
    "19": "Region",
    "21": "Stadium",
    "23": "Stage Name",
    "24": "Team",
    "25": "Competition",
    "27": "Weather",
    "35": "Description",
    "41": "Currency",
    "47": "Local Region",
    "55": "Database (Add/Remove Record)",
    "56": "Agreement",
}


def has_extracted_xmls(xml_root: str = None) -> bool:
    """Return True if official Editor 27 database XMLs have been extracted locally."""
    root = xml_root or _resolve_xml_root()
    return os.path.isfile(os.path.join(root, "db enums.xml")) or os.path.isdir(os.path.join(root, "database"))


def is_full_schema(schema: dict) -> bool:
    """Return True if `schema` contains extracted Editor 27 XML definitions (beyond built-in catalog)."""
    return isinstance(schema, dict) and (
        bool(schema.get("enums"))
        or len(schema.get("fields", {})) > len(fm27_db_catalog.BUILTIN_FIELDS) + 50
    )


ENTITY_TO_DTTY = {
    "award": 0,
    "person": 1,
    "player": 1,
    "staff": 1,
    "non player": 1,
    "official": 1,
    "agent": 1,
    "journalist": 1,
    "contract": 1,
    "city": 2,
    "club": 3,
    "club b team": 3,
    "club c team": 3,
    "club d team": 3,
    "continent": 5,
    "injury": 6,
    "media source": 7,
    "media_source": 7,
    "language": 8,
    "national team container": 9,
    "national_team": 9,
    "nation": 10,
    "derby": 18,
    "derby name": 18,
    "region": 19,
    "stadium": 21,
    "stage name": 23,
    "stage_name": 23,
    "team": 24,
    "comp": 25,
    "competition": 25,
    "weather": 27,
    "description": 35,
    "currency": 41,
    "local region": 47,
    "local_region": 47,
    "agreement": 56,
}


def _ensure_builtin_defaults(schema: dict) -> dict:
    tables = schema.setdefault("tables", {})
    for k, v in BUILTIN_TABLES.items():
        tables.setdefault(k, v)
    fields = schema.setdefault("fields", {})
    for code, entry in fields.items():
        if "dtty" not in entry:
            ent = entry.get("entity", "")
            if ent in ENTITY_TO_DTTY:
                entry["dtty"] = ENTITY_TO_DTTY[ent]
    for code, info in fm27_db_catalog.BUILTIN_FIELDS.items():
        if code not in fields:
            fields[code] = dict(info)
        elif "dtty" not in fields[code] and "dtty" in info:
            fields[code]["dtty"] = info["dtty"]
    schema.setdefault("enums", {})
    by_entity = schema.setdefault("by_entity", {})
    builtin_by_ent = fm27_db_catalog.build_by_entity()
    for ent, entries in builtin_by_ent.items():
        existing = by_entity.setdefault(ent, [])
        existing_codes = {item.get("code") for item in existing}
        for item in entries:
            if item["code"] not in existing_codes:
                existing.append(item)
                existing_codes.add(item["code"])
    schema.setdefault("entities", {})
    for ent, entries in by_entity.items():
        schema["entities"].setdefault(ent, len(entries))
    return schema


def _resolve_xml_root() -> str:
    """Locate the extracted editor XML root (archive layout varies by FM27 build)."""
    candidates = [
        os.path.join(REPO_ROOT, "work", "schema", "editor", "editor", "format"),
        os.path.join(REPO_ROOT, "work", "schema", "editor", "format"),
        os.path.join(REPO_ROOT, "work", "schema", "format", "format"),
        os.path.join(REPO_ROOT, "work", "schema", "format"),
    ]
    for cand in candidates:
        if os.path.isdir(os.path.join(cand, "database")):
            return cand
    return candidates[0]


SCHEMA_XML_ROOT = _resolve_xml_root()


def _clean_name(s: str) -> str:
    if not s:
        return ""
    return re.sub(r"\[COMMENT[^\]]*\]", "", s).strip()


def _parse_enum_list(list_el):
    vals = {}
    for rec in list_el.findall("record"):
        ev = rec.attrib.get("enum")
        if ev is None:
            for ch in rec:
                if ch.attrib.get("id") in ("enum", "id", "value"):
                    ev = ch.attrib.get("value")
                    break
        name = ""
        for ch in rec:
            if ch.attrib.get("id") == "name":
                name = _clean_name(ch.attrib.get("value", ""))
                break
        if ev is not None:
            vals[str(ev)] = name
    return vals


def build_schema(xml_root: str = None, out_json: str = SCHEMA_JSON_PATH, write_empty: bool = False,
                 write_file: bool = True) -> dict:
    xml_root = xml_root or _resolve_xml_root()
    has_xml = has_extracted_xmls(xml_root)
    enums = {}
    tables = {}
    fields_by_code = {}
    fields_by_entity = {}

    # 1. Parse db enums.xml
    enum_file = os.path.join(xml_root, "db enums.xml")
    if os.path.exists(enum_file):
        root = ET.parse(enum_file).getroot()
        for rec in root.findall("record"):
            eid = rec.attrib.get("id")
            if not eid:
                continue
            lst = rec.find("list[@id='enum_values']")
            if lst is not None:
                enums[eid] = _parse_enum_list(lst)
        if "dbts" in enums:
            tables = enums["dbts"]

    # 2. Parse database/*.xml
    db_dir = os.path.join(xml_root, "database")
    if os.path.isdir(db_dir):
        for fn in sorted(os.listdir(db_dir)):
            if not fn.endswith(".xml"):
                continue
            fpath = os.path.join(db_dir, fn)
            entity = os.path.splitext(fn)[0]
            try:
                root = ET.parse(fpath).getroot()
            except ET.ParseError:
                continue
            ent_fields = []
            # Walk top-level fields first (<record>/<list id="fields">/<record>), then nested sub-fields
            top_records = set()
            for main_rec in root.findall("record"):
                flist = main_rec.find("list[@id='fields']")
                if flist is not None:
                    for rec in flist.findall("record"):
                        top_records.add(rec)

            # Process top-level records FIRST so they always win over nested list sub-fields
            ordered_recs = list(top_records) + [r for r in root.iter("record") if r not in top_records]
            for rec in ordered_recs:
                f_el = rec.find("./flags[@id='field']")
                if f_el is None:
                    continue
                code = f_el.attrib.get("value", "")
                if not code or len(code) > 8:
                    continue
                is_top = rec in top_records
                name_el = rec.find("./translation[@id='name']")
                if name_el is None:
                    name_el = rec.find("./string[@id='name']")
                name = _clean_name(name_el.attrib.get("value", "")) if name_el is not None else ""
                type_el = rec.find("./flags[@id='type']")
                ftype = type_el.attrib.get("value", "") if type_el is not None else ""
                cat_el = rec.find("./translation[@id='category']")
                if cat_el is None:
                    cat_el = rec.find("./string[@id='category']")
                category = _clean_name(cat_el.attrib.get("value", "")) if cat_el is not None else ""
                min_el = rec.find("./integer[@id='min_value']")
                if min_el is None:
                    min_el = rec.find("./real[@id='min_value']")
                max_el = rec.find("./integer[@id='max_value']")
                if max_el is None:
                    max_el = rec.find("./real[@id='max_value']")
                db_ref_el = rec.find("./flags[@id='database_table_type']")
                if db_ref_el is None and ftype == "database_record_unique_id":
                    for fl in rec.iter("flags"):
                        if fl.attrib.get("id") == "database_table_type":
                            db_ref_el = fl
                            break
                enum_ref_el = rec.find("./flags[@id='enum_id']")
                inline_enum_el = rec.find("./list[@id='enum_values']")
                ro_el = rec.find("./boolean[@id='is_read_only']")
                dbg_el = rec.find("./boolean[@id='debug_only']")

                entry = {
                    "code": code,
                    "name": name,
                    "type": ftype,
                    "entity": entity,
                    "top_level": is_top,
                }
                if entity in ENTITY_TO_DTTY:
                    entry["dtty"] = ENTITY_TO_DTTY[entity]
                if db_ref_el is not None and "value" in db_ref_el.attrib:
                    entry["ref_table"] = db_ref_el.attrib["value"]
                if category:
                    entry["category"] = category
                if min_el is not None and "value" in min_el.attrib:
                    raw_mn = min_el.attrib["value"]
                    try:
                        entry["min"] = int(raw_mn)
                    except ValueError:
                        try:
                            entry["min"] = float(raw_mn)
                        except ValueError:
                            pass
                if max_el is not None and "value" in max_el.attrib:
                    raw_mx = max_el.attrib["value"]
                    try:
                        entry["max"] = int(raw_mx)
                    except ValueError:
                        try:
                            entry["max"] = float(raw_mx)
                        except ValueError:
                            pass
                if enum_ref_el is not None and "value" in enum_ref_el.attrib:
                    entry["enum_id"] = enum_ref_el.attrib["value"]
                if inline_enum_el is not None:
                    entry["enum_values"] = _parse_enum_list(inline_enum_el)
                if ro_el is not None and ro_el.attrib.get("value") == "true":
                    entry["read_only"] = True
                if dbg_el is not None and dbg_el.attrib.get("value") == "true":
                    entry["debug_only"] = True

                ent_fields.append(entry)
                prev = fields_by_code.get(code)
                if prev is None or (is_top and not prev.get("top_level")) or (not prev.get("name") and name):
                    fields_by_code[code] = entry
            fields_by_entity[entity] = ent_fields

    # Merge verified built-in FM27 core tables and DB meta operations
    schema = _ensure_builtin_defaults({
        "tables": tables,
        "enums": enums,
        "fields": fields_by_code,
        "entities": {k: len(v) for k, v in fields_by_entity.items()},
        "by_entity": fields_by_entity,
    })
    if write_file and (has_xml or write_empty):
        os.makedirs(os.path.dirname(out_json), exist_ok=True)
        with open(out_json, "w", encoding="utf-8") as f:
            json.dump(schema, f, ensure_ascii=False, indent=2)
    return schema


def load_schema(path: str = SCHEMA_JSON_PATH) -> dict:
    if not os.path.exists(path):
        is_default = os.path.abspath(path) == os.path.abspath(SCHEMA_JSON_PATH)
        return build_schema(out_json=path, write_empty=False, write_file=is_default)
    with open(path, encoding="utf-8") as f:
        return _ensure_builtin_defaults(json.load(f))


def main():
    ap = argparse.ArgumentParser(description="FM27 official database schema indexer & lookup")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build", help="Rebuild work/schema/fm27_schema.json from extracted XMLs")
    p_s = sub.add_parser("search", help="Search fields by code or English name")
    p_s.add_argument("query")
    p_s.add_argument("--entity", default=None)
    p_s.add_argument("--limit", type=int, default=30)
    p_t = sub.add_parser("tables", help="List all database table types (dtty)")

    args = ap.parse_args()
    if args.cmd == "build":
        sc = build_schema()
        print(f"Built {SCHEMA_JSON_PATH}: tables={len(sc['tables'])}, enums={len(sc['enums'])}, fields={len(sc['fields'])}")
    elif args.cmd == "tables":
        sc = load_schema()
        for k, v in sorted(sc["tables"].items(), key=lambda x: int(x[0]) if x[0].lstrip("-").isdigit() else 9999):
            print(f"  {k:>4s}: {v}")
    elif args.cmd == "search":
        sc = load_schema()
        q = args.query.lower()
        hits = []
        source_iter = (
            sc.get("by_entity", {}).get(args.entity, [])
            if args.entity and "by_entity" in sc
            else sc["fields"].values()
        )
        for info in source_iter:
            code = info["code"]
            if q in code.lower() or q in info.get("name", "").lower() or q in info.get("category", "").lower():
                hits.append(info)
        hits.sort(key=lambda x: (0 if x.get("top_level") else 1, x["code"]))
        for h in hits[:args.limit]:
            rng = ""
            if "min" in h or "max" in h:
                rng = f" [{h.get('min', '')}..{h.get('max', '')}]"
            enum_tag = f" enum={h['enum_id']}" if "enum_id" in h else ""
            tl = "TOP" if h.get("top_level") else "sub"
            print(f"  {h['code']:6s} | {tl:3s} | {h['entity']:14s} | {h['type']:12s}{rng}{enum_tag} | {h['name']}")
        print(f"Total hits: {len(hits)}")


if __name__ == "__main__":
    main()
