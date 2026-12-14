"""Official FM27 League/Competition Rule Group (rlgr & Advanced Rules fles) schema indexer,
inspector, and high-level LeagueRuleBuilder.

Parses all 82 official FM27 Editor XMLs from work/schema/format/format/rule group/
to map every rule-group FourCC tag & enum to human-readable names, inspect existing
complex league-rule .fmf files (e.g. Cyprus, Greece, India), and build new Basic &
Advanced Rules .fmf files (multi-tier leagues, promotion/relegation, split groups,
playoffs, knockout cups, transfer windows, foreign/U21 squad rules, prize money,
discipline rules) directly from structured JSON specs.
"""
import argparse
import datetime
import json
import os
import re
import struct
import sys
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dbc_codec
import fmf_pack
import fm27_db_index

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RULE_SCHEMA_JSON = os.path.join(REPO_ROOT, "work", "schema", "fm27_rules_schema.json")
RULE_UI_EXTRACTED_MAP_JSON = os.path.join(REPO_ROOT, "work", "schema", "ui_field_tag_map.json")


def _resolve_rule_xml_root() -> str:
    """Locate the extracted rule-group XML root (archive layout varies by FM27 build)."""
    candidates = [
        os.path.join(REPO_ROOT, "work", "schema", "format", "format", "rule group"),
        os.path.join(REPO_ROOT, "work", "schema", "format", "rule group"),
        os.path.join(REPO_ROOT, "work", "schema", "editor", "editor", "format"),
        os.path.join(REPO_ROOT, "work", "schema", "editor", "format"),
    ]
    for cand in candidates:
        if os.path.isdir(cand):
            return cand
    return candidates[0]


RULE_XML_ROOT = _resolve_rule_xml_root()


def _clean(s: str) -> str:
    if not s:
        return ""
    return re.sub(r"\[COMMENT[^\]]*\]", "", s).strip()


def _parse_enum_list(lst):
    out = {}
    for rec in lst.findall("record"):
        ev = rec.attrib.get("enum") or rec.attrib.get("id")
        if ev is None:
            for ch in rec:
                if ch.attrib.get("id") in ("enum", "id", "value"):
                    ev = ch.attrib.get("value")
                    break
        nm = ""
        for ch in rec:
            if ch.attrib.get("id") == "name":
                nm = _clean(ch.attrib.get("value", ""))
                break
        if ev is not None:
            out[str(ev)] = nm
    return out


def has_extracted_rule_xmls(xml_root: str = None) -> bool:
    """Return True if official Editor 27 rule-group XMLs exist locally."""
    root = xml_root or _resolve_rule_xml_root()
    if not os.path.isdir(root):
        return False
    for _dp, _dirs, fns in os.walk(root):
        if any(fn.endswith(".xml") for fn in fns):
            return True
    return False


def is_full_rules_schema(schema: dict) -> bool:
    return isinstance(schema, dict) and (len(schema.get("fields", {})) > 0 or len(schema.get("enums", {})) > 0)


def build_rules_schema(xml_root: str = None, out_json: str = RULE_SCHEMA_JSON, write_empty: bool = False) -> dict:
    xml_root = xml_root or _resolve_rule_xml_root()
    has_xml = has_extracted_rule_xmls(xml_root)
    enums = {}
    fields = {}
    sections = {}

    # 1. enums.xml
    ef = os.path.join(xml_root, "enums.xml")
    if os.path.exists(ef):
        root = ET.parse(ef).getroot()
        for rec in root.findall("record"):
            eid = rec.attrib.get("id")
            if not eid:
                continue
            lst = rec.find("list[@id='enum_values']")
            if lst is not None:
                enums[eid] = _parse_enum_list(lst)

    # 2. Walk all 82 XML files in rule group/
    xml_count = 0
    for dirpath, _dirs, filenames in os.walk(xml_root):
        for fn in sorted(filenames):
            if not fn.endswith(".xml") or fn == "enums.xml":
                continue
            fpath = os.path.join(dirpath, fn)
            rel = os.path.relpath(fpath, xml_root).replace("\\", "/")
            try:
                root = ET.parse(fpath).getroot()
            except ET.ParseError:
                continue
            xml_count += 1
            for rec in root.iter("record"):
                rid = rec.attrib.get("id", "")
                f_el = rec.find("./flags[@id='field']")
                code = f_el.attrib.get("value", "") if f_el is not None else rid
                if not code or len(code) > 8:
                    continue
                n_el = rec.find("./translation[@id='name']")
                if n_el is None:
                    n_el = rec.find("./string[@id='name']")
                name = _clean(n_el.attrib.get("value", "")) if n_el is not None else ""
                t_el = rec.find("./flags[@id='type']")
                ftype = t_el.attrib.get("value", "") if t_el is not None else ""
                enum_el = rec.find("./flags[@id='enum_id']")
                if not name and not ftype:
                    continue
                entry = {"code": code, "name": name, "type": ftype, "source": rel}
                if enum_el is not None and "value" in enum_el.attrib:
                    entry["enum_id"] = enum_el.attrib["value"]
                inline_el = rec.find("./list[@id='enum_values']")
                if inline_el is not None:
                    entry["enum_values"] = _parse_enum_list(inline_el)
                if code not in fields or (not fields[code].get("name") and name):
                    fields[code] = entry
                if rid and len(rid) == 4 and rec.find("./list[@id='fields']") is not None:
                    sections[rid] = {"id": rid, "name": name or rid, "source": rel}

    schema = {
        "xml_files": xml_count,
        "enums": enums,
        "fields": fields,
        "sections": sections,
    }
    if has_xml or write_empty:
        os.makedirs(os.path.dirname(out_json), exist_ok=True)
        with open(out_json, "w", encoding="utf-8") as f:
            json.dump(schema, f, ensure_ascii=False, indent=2)
    return schema


def load_rules_schema(path: str = RULE_SCHEMA_JSON) -> dict:
    if not os.path.exists(path):
        return build_rules_schema(out_json=path, write_empty=False)
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------------------
# Annotated Inspector for rlgr / fles trees inside any .fmf
# ---------------------------------------------------------------------------

def _tag_label(sc: dict, tag: str) -> str:
    info = sc["fields"].get(tag) or sc["sections"].get(tag)
    if info and info.get("name"):
        return f"{tag}({info['name']})"
    return tag


def _dump_annotated(sc: dict, fields: list, depth: int = 0, max_depth: int = 4, max_items: int = 6):
    ind = "  " * depth
    for f in fields:
        tag, t, v = f["tag"], f["type"], f["value"]
        lbl = _tag_label(sc, tag)
        if t == dbc_codec.TYPE_RECORD:
            print(f"{ind}{lbl} {{ ({len(v)} fields)")
            if depth < max_depth:
                _dump_annotated(sc, v, depth + 1, max_depth, max_items)
            print(f"{ind}}}")
        elif t == dbc_codec.TYPE_LIST:
            print(f"{ind}{lbl} [list len={len(v)}]")
            if depth < max_depth:
                for i, it in enumerate(v[:max_items]):
                    if it["type"] == dbc_codec.TYPE_RECORD:
                        print(f"{ind}  [{i}] {{ ({len(it['value'])} fields)")
                        _dump_annotated(sc, it["value"], depth + 2, max_depth, max_items)
                        print(f"{ind}  }}")
                    else:
                        print(f"{ind}  [{i}] = {it['value']!r}")
                if len(v) > max_items:
                    print(f"{ind}  ... ({len(v) - max_items} more)")
        elif t == dbc_codec.TYPE_DATE and isinstance(v, dict):
            print(f"{ind}{lbl} = {v.get('iso') or v.get('hex')}")
        elif t == dbc_codec.TYPE_U32 and tag in ("id  ", "prty"):
            print(f"{ind}{lbl} = {dbc_codec.u32_to_fourcc(v)!r}")
        else:
            # Annotate enum value if known
            finfo = sc["fields"].get(tag, {})
            ev_map = finfo.get("enum_values") or sc["enums"].get(finfo.get("enum_id", ""), {})
            ev_note = f" -> {ev_map[str(v)]}" if str(v) in ev_map else ""
            print(f"{ind}{lbl} = {v!r}{ev_note}")


def cmd_inspect_rules(fmf_path: str, max_depth: int = 4, max_items: int = 6):
    sc = load_rules_schema()
    bundle = dbc_codec.extract_fmf_docs(fmf_path)
    print(f"Archive: {bundle['title']}")
    meta = bundle["dbc"]["meta"]
    for f in meta:
        if f["tag"] in ("verf", "rlgr", "ctrl", "inrl", "fles"):
            _dump_annotated(sc, [f], 0, max_depth=max_depth, max_items=max_items)


# ---------------------------------------------------------------------------
# High-level LeagueRuleBuilder (Basic + Advanced Rules .dbc/.fmf generator)
# ---------------------------------------------------------------------------

def _fld(tag: str, t: int, val) -> dict:
    return {"tag": tag, "type": t, "value": val}


def _litem(t: int, val) -> dict:
    return {"flag": 1, "type": t, "value": val}


_RAW_RULE_SCHEMA_FIELDS = None
_RAW_RULE_SCHEMA_ENUMS = None


def _rule_schema_fields() -> dict:
    global _RAW_RULE_SCHEMA_FIELDS
    if _RAW_RULE_SCHEMA_FIELDS is None:
        try:
            _RAW_RULE_SCHEMA_FIELDS = (load_rules_schema() or {}).get("fields", {})
        except Exception:
            _RAW_RULE_SCHEMA_FIELDS = {}
    return _RAW_RULE_SCHEMA_FIELDS


def _rule_schema_enums() -> dict:
    global _RAW_RULE_SCHEMA_ENUMS
    if _RAW_RULE_SCHEMA_ENUMS is None:
        try:
            _RAW_RULE_SCHEMA_ENUMS = (load_rules_schema() or {}).get("enums", {})
        except Exception:
            _RAW_RULE_SCHEMA_ENUMS = {}
    return _RAW_RULE_SCHEMA_ENUMS


# Offline fallback for every official field that the built-in presets do not emit.
# Names, types and XML paths were transcribed from work/schema/fm27_rules_schema.json
# (Editor 27 extraction, 647 fields); the extracted schema still takes precedence.
def _builtin_rule_field(tag: str, name: str, value_type: str, source: str, ref_tag: str = None) -> dict:
    info = {"code": tag, "name": name, "type": value_type, "source": source}
    if ref_tag:
        info["ref_tag"] = ref_tag
    return info


_BUILTIN_RULE_FIELDS = {
    # add advanced feature/*.xml
    "AFav": _builtin_rule_field("AFav", "Average Points Table", "record", "add advanced feature/average points.xml"),
    "AFgf": _builtin_rule_field("AFgf", "Fixture Schedule Across Groups", "record", "add advanced feature/fixture schedule across groups.xml"),
    "AFoc": _builtin_rule_field("AFoc", "Opening And Closing Stages", "record", "add advanced feature/opening closing stage.xml"),
    "AFpp": _builtin_rule_field("AFpp", "Promotion Playoffs", "record", "add advanced feature/promotion playoffs.xml"),
    # advanced/advanced rules.xml
    "OvEY": _builtin_rule_field("OvEY", "Overridden End Year", "integer", "advanced/advanced rules.xml"),
    "OvSY": _builtin_rule_field("OvSY", "Overridden Start Year", "integer", "advanced/advanced rules.xml"),
    "SubF": _builtin_rule_field("SubF", "Folder", "string", "advanced/advanced rules.xml"),
    "file": _builtin_rule_field("file", "File", "string", "advanced/advanced rules.xml"),
    # advanced/comp.xml
    "AcQf": _builtin_rule_field("AcQf", "Continental Cup Qualification Allocation Money", "cash", "advanced/comp.xml"),
    "AmaO": _builtin_rule_field("AmaO", "Outside Playoffs Allocation Money", "cash", "advanced/comp.xml"),
    "AtPM": _builtin_rule_field("AtPM", "Prize Money - Amount", "cash", "advanced/comp.xml"),
    "AttP": _builtin_rule_field("AttP", "Position", "integer", "advanced/comp.xml"),
    "AttV": _builtin_rule_field("AttV", "Attendance Prize Money Amounts", "list", "advanced/comp.xml"),
    "CSuA": _builtin_rule_field("CSuA", "Continental Support Amount", "cash", "advanced/comp.xml"),
    "D21i": _builtin_rule_field("D21i", "Young Designated Player Full Season Salary Cap Impact (Under 21)", "cash", "advanced/comp.xml"),
    "D24i": _builtin_rule_field("D24i", "Young Designated Player Full Season Salary Cap Impact (Under 24)", "cash", "advanced/comp.xml"),
    "JXml": _builtin_rule_field("JXml", "Extra TV Money For Year Before Last Year League Performance", "list", "advanced/comp.xml"),
    "JXmv": _builtin_rule_field("JXmv", "Extra TV Money For Year Before Last League Performance - Amount", "cash", "advanced/comp.xml"),
    "MLsC": _builtin_rule_field("MLsC", "MLS Salary Cap per Year", "list", "advanced/comp.xml"),
    "MgaM": _builtin_rule_field("MgaM", "MLS General Allocation Money", "list", "advanced/comp.xml"),
    "MgaV": _builtin_rule_field("MgaV", "General Allocation Money - Amount", "cash", "advanced/comp.xml"),
    "MlsY": _builtin_rule_field("MlsY", "Year", "integer", "advanced/comp.xml"),
    "MsCv": _builtin_rule_field("MsCv", "Salary Cap - Amount", "cash", "advanced/comp.xml"),
    "MtaM": _builtin_rule_field("MtaM", "MLS Targeted Allocation Money", "list", "advanced/comp.xml"),
    "MtaV": _builtin_rule_field("MtaV", "Targeted Allocation Money - Amount", "cash", "advanced/comp.xml"),
    "NaST": _builtin_rule_field("NaST", "Support Allocation Type", "enum", "advanced/comp.xml"),
    "NtGB": _builtin_rule_field("NtGB", "Good Behaviour Rule uses per Season", "integer", "advanced/comp.xml"),
    "PciL": _builtin_rule_field("PciL", "MLS Maximum Player Cap Impact", "list", "advanced/comp.xml"),
    "PciV": _builtin_rule_field("PciV", "MLS Maximum Player Cap Impact - Amount", "cash", "advanced/comp.xml"),
    "RmSL": _builtin_rule_field("RmSL", "MLS Reserve Minimum Salary", "list", "advanced/comp.xml"),
    "RmSV": _builtin_rule_field("RmSV", "MLS Reserve Minimum Salary - Amount", "cash", "advanced/comp.xml"),
    "SmSL": _builtin_rule_field("SmSL", "MLS Senior Minimum Salary", "list", "advanced/comp.xml"),
    "SmSV": _builtin_rule_field("SmSV", "MLS Senior Minimum Salary - Amount", "cash", "advanced/comp.xml"),
    "Ttea": _builtin_rule_field("Ttea", "Team", "database_record_unique_id", "advanced/comp.xml", "Ttea"),
    "XTvm": _builtin_rule_field("XTvm", "Extra TV Money For Last Year", "list", "advanced/comp.xml"),
    "XTvv": _builtin_rule_field("XTvv", "Extra TV Money - Amount", "cash", "advanced/comp.xml"),
    "YDhs": _builtin_rule_field("YDhs", "Young Designated Player Half Season Salary Cap Impact", "cash", "advanced/comp.xml"),
    "agps": _builtin_rule_field("agps", "Percentage of transfer MLS takes - Academy Graduates and Reserve contract", "integer", "advanced/comp.xml"),
    "bdps": _builtin_rule_field("bdps", "Percentage of transfer MLS takes - Bought Down Designated Player", "integer", "advanced/comp.xml"),
    "city": _builtin_rule_field("city", "City To Use As Boundary", "database_record_unique_id", "advanced/comp.xml", "city"),
    "crgt": _builtin_rule_field("crgt", "", "list", "advanced/comp.xml"),
    "derb": _builtin_rule_field("derb", "Associated Derby", "database_record_list", "advanced/comp.xml"),
    "donp": _builtin_rule_field("donp", "Percentage of transfer MLS takes - Drafted with 1 year in MLS", "integer", "advanced/comp.xml"),
    "doth": _builtin_rule_field("doth", "Percentage of transfer MLS takes - Drafted with 3+ years in MLS", "integer", "advanced/comp.xml"),
    "dpps": _builtin_rule_field("dpps", "Percentage of transfer MLS takes - Designated Players", "integer", "advanced/comp.xml"),
    "dtwp": _builtin_rule_field("dtwp", "Percentage of transfer MLS takes - Drafted with 2 years in MLS", "integer", "advanced/comp.xml"),
    "ecCp": _builtin_rule_field("ecCp", "Continental Cup Places", "list", "advanced/comp.xml"),
    "etbp": _builtin_rule_field("etbp", "New Bottom Position", "integer", "advanced/comp.xml"),
    "ettp": _builtin_rule_field("ettp", "New Top Position", "integer", "advanced/comp.xml"),
    "ftww": _builtin_rule_field("ftww", "Minimum Wage Of Full Time Contracted Players", "integer", "advanced/comp.xml"),
    "g19p": _builtin_rule_field("g19p", "Points", "list", "advanced/comp.xml"),
    "high": _builtin_rule_field("high", "Highest Ranking", "integer", "advanced/comp.xml"),
    "mMQp": _builtin_rule_field("mMQp", "Max Number of Marquee Players", "integer", "advanced/comp.xml"),
    "nCcP": _builtin_rule_field("nCcP", "Number Of Continental Cup Places To Check", "integer", "advanced/comp.xml"),
    "nclp": _builtin_rule_field("nclp", "Points", "list", "advanced/comp.xml"),
    "pts1": _builtin_rule_field("pts1", "", "integer", "advanced/comp.xml"),
    "pts2": _builtin_rule_field("pts2", "", "integer", "advanced/comp.xml"),
    "pts3": _builtin_rule_field("pts3", "", "integer", "advanced/comp.xml"),
    "pts4": _builtin_rule_field("pts4", "", "integer", "advanced/comp.xml"),
    "pts5": _builtin_rule_field("pts5", "", "integer", "advanced/comp.xml"),
    "rbfd": _builtin_rule_field("rbfd", "Payment Date (from fixture dates)", "record", "advanced/comp.xml"),
    "sSCw": _builtin_rule_field("sSCw", "Minimum Wage Of Scholarship Contracted Players", "integer", "advanced/comp.xml"),
    "scww": _builtin_rule_field("scww", "Weekly Salary Cap", "integer", "advanced/comp.xml"),
    "spps": _builtin_rule_field("spps", "Percentage of transfer MLS takes - Default", "integer", "advanced/comp.xml"),
    "vwon": _builtin_rule_field("vwon", "View-Only", "boolean", "advanced/comp.xml"),
    # advanced/conditional situational tests.xml (raw-only: context-dependent semantics)
    "Bktm": _builtin_rule_field("Bktm", "Backup Teams", "boolean", "advanced/conditional situational tests.xml"),
    "Cstd": _builtin_rule_field("Cstd", "Second Year Start Date", "boolean", "advanced/conditional situational tests.xml"),
    "ETlp": _builtin_rule_field("ETlp", "Forced League Positions", "integer", "advanced/conditional situational tests.xml"),
    "ETtw": _builtin_rule_field("ETtw", "Forced Team Results", "integer", "advanced/conditional situational tests.xml"),
    "rpri": _builtin_rule_field("rpri", "Priority", "integer", "advanced/conditional situational tests.xml"),
    "rsty": _builtin_rule_field("rsty", "Result", "enum", "advanced/conditional situational tests.xml"),
    # advanced/fixture dates.xml
    "MVFD": _builtin_rule_field("MVFD", "Move Date By Number Of Days", "string", "advanced/fixture dates.xml"),
    "text": _builtin_rule_field("text", "Description", "string", "advanced/fixture dates.xml"),
    # advanced/league.xml
    "SfSR": _builtin_rule_field("SfSR", "Specified Stage for Sort Rule", "integer", "advanced/league.xml"),
    "t037": _builtin_rule_field("t037", "37", "integer", "advanced/league.xml"),
    "t038": _builtin_rule_field("t038", "38", "integer", "advanced/league.xml"),
    "t039": _builtin_rule_field("t039", "39", "integer", "advanced/league.xml"),
    "t040": _builtin_rule_field("t040", "40", "integer", "advanced/league.xml"),
    # Remaining official sources
    "rsid": _builtin_rule_field("rsid", "Custom Reserves Competition", "database_record_unique_id", "advanced/reserves.xml", "comp"),
    "tea2": _builtin_rule_field("tea2", "Exempt Team", "database_record_unique_id", "advanced/transfer rules.xml", "Ttea"),
    "info": _builtin_rule_field("info", "Percentage", "integer", "basic nation rules.xml"),
    "spdi": _builtin_rule_field("spdi", "Specified Competition", "database_record_unique_id", "loan rules.xml", "comp"),
    # Existing long-UI/raw API fields needed by offline specs and tests.
    "colr": _builtin_rule_field("colr", "Colour", "colour", "advanced/comp.xml"),
    "endt": _builtin_rule_field("endt", "End Date", "date", "basic cup settings.xml"),
    "perd": _builtin_rule_field("perd", "Period To Check", "integer", "advanced/fixture rules.xml"),
    "prio": _builtin_rule_field("prio", "Priority", "integer", "advanced/database test/club test.xml"),
    "SBmx": _builtin_rule_field("SBmx", "Max Subs", "integer", "advanced/fixture rules.xml"),
}


# Additional static rows cover every long-UI mapping target and every tag emitted
# by the six presets and two rule examples. Schema-less internal/metadata tags use
# their observed TLV category; context-dependent records can still pass value_type.
_BUILTIN_RULE_FIELD_ROWS = (
    ('Bran', 'Branch', 'integer', 'advanced/advanced rules.xml'),
    ('CHst', 'CHst', 'list', 'presets/examples emitted TLV'),
    ('COwl', 'COwl', 'list', 'presets/examples emitted TLV'),
    ('Cdpc', 'Cdpc', 'list', 'presets/examples emitted TLV'),
    ('Chsl', 'Chsl', 'list', 'presets/examples emitted TLV'),
    ('CpXD', 'CpXD', 'boolean', 'presets/examples emitted TLV'),
    ('DBID', 'DBID', 'integer', 'presets/examples emitted TLV'),
    ('DRiH', 'DRiH', 'boolean', 'presets/examples emitted TLV'),
    ('Draf', 'Drafts', 'list', 'drafts.xml'),
    ('EDfb', 'EDfb', 'null', 'presets/examples emitted TLV'),
    ('EDvb', 'EDvb', 'integer', 'presets/examples emitted TLV'),
    ('EdBr', 'EdBr', 'string', 'presets/examples emitted TLV'),
    ('EdDt', 'EdDt', 'date', 'presets/examples emitted TLV'),
    ('FtDt', 'FtDt', 'list', 'presets/examples emitted TLV'),
    ('Gstd', 'Gstd', 'list', 'presets/examples emitted TLV'),
    ('InyL', 'InyL', 'list', 'presets/examples emitted TLV'),
    ('MnAg', 'Minimum Age', 'integer', 'contract rules.xml'),
    ('MxAg', 'Maximum Age', 'integer', 'contract rules.xml'),
    ('Nnat', 'Nation', 'database_record_unique_id', 'advanced/comp.xml'),
    ('PLgn', 'Player Gender', 'integer', 'basic continent rules.xml'),
    ('PreD', 'Extra Days Before New Date', 'integer', 'advanced/comp.xml'),
    ('RGvs', 'RGvs', 'integer', 'presets/examples emitted TLV'),
    ('Regi', 'Region', 'database_record_unique_id', 'advanced/comp.xml'),
    ('SaEC', 'SaEC', 'boolean', 'presets/examples emitted TLV'),
    ('TrSt', 'TrSt', 'record', 'presets/examples emitted TLV'),
    ('USfy', 'USfy', 'boolean', 'presets/examples emitted TLV'),
    ('WbDl', 'WbDl', 'integer', 'presets/examples emitted TLV'),
    ('WdDa', 'WdDa', 'boolean', 'presets/examples emitted TLV'),
    ('XSvC', 'Version', 'integer', 'advanced/advanced rules.xml'),
    ('accm', 'accm', 'record', 'presets/examples emitted TLV'),
    ('advs', 'advs', 'list', 'presets/examples emitted TLV'),
    ('apmn', 'apmn', 'record', 'presets/examples emitted TLV'),
    ('auth', 'auth', 'string', 'presets/examples emitted TLV'),
    ('beta', 'beta', 'boolean', 'presets/examples emitted TLV'),
    ('bnsc', 'bnsc', 'integer', 'presets/examples emitted TLV'),
    ('bppu', 'bppu', 'integer', 'presets/examples emitted TLV'),
    ('bsyi', 'bsyi', 'integer', 'presets/examples emitted TLV'),
    ('bsyo', 'bsyo', 'integer', 'presets/examples emitted TLV'),
    ('bsyr', 'bsyr', 'integer', 'presets/examples emitted TLV'),
    ('bt2l', 'bt2l', 'boolean', 'presets/examples emitted TLV'),
    ('btnp', 'btnp', 'boolean', 'presets/examples emitted TLV'),
    ('btpl', 'btpl', 'integer', 'presets/examples emitted TLV'),
    ('btpr', 'btpr', 'record', 'presets/examples emitted TLV'),
    ('cash', 'Wage', 'integer', 'basic continental cup.xml'),
    ('cftp', 'cftp', 'list', 'presets/examples emitted TLV'),
    ('chcl', 'chcl', 'integer', 'presets/examples emitted TLV'),
    ('chdc', 'chdc', 'null', 'presets/examples emitted TLV'),
    ('cllf', 'cllf', 'list', 'presets/examples emitted TLV'),
    ('cmp1', 'Competition To Get First Team From', 'database_record_unique_id', 'basic cup settings.xml'),
    ('cmp2', 'Competition To Get Second Team From', 'database_record_unique_id', 'basic cup settings.xml'),
    ('cmps', 'Competitions', 'list', 'advanced/database test/test.xml'),
    ('cmty', 'cmty', 'integer', 'presets/examples emitted TLV'),
    ('cnem', 'cnem', 'integer', 'presets/examples emitted TLV'),
    ('cnti', 'Continent', 'record', 'advanced/database test/comp test.xml'),
    ('comp', 'Division', 'record', 'advanced/comp.xml'),
    ('cont', 'cont', 'integer', 'presets/examples emitted TLV'),
    ('cpcs', 'cpcs', 'list', 'presets/examples emitted TLV'),
    ('crk ', 'Current Ranking', 'integer', 'advanced/cup rankings.xml'),
    ('ctll', 'ctll', 'list', 'presets/examples emitted TLV'),
    ('ctnp', 'ctnp', 'boolean', 'presets/examples emitted TLV'),
    ('ctrl', 'ctrl', 'record', 'presets/examples emitted TLV'),
    ('curr', 'Current Ranking', 'integer', 'advanced/database test/club test.xml'),
    ('dasn', 'dasn', 'boolean', 'presets/examples emitted TLV'),
    ('dat2', 'Date Of Second Leg', 'record', 'basic cup settings.xml'),
    ('dat3', 'Match 3', 'record', 'advanced/cup round.xml'),
    ('date', 'Date', 'record', 'basic cup settings.xml'),
    ('dats', 'Dates', 'list', 'basic international stage.xml'),
    ('dcin', 'dcin', 'integer', 'presets/examples emitted TLV'),
    ('decd', 'decd', 'integer', 'presets/examples emitted TLV'),
    ('desc', 'Description', 'string', 'advanced/nation.xml'),
    ('dfdl', 'dfdl', 'integer', 'presets/examples emitted TLV'),
    ('dist', 'Distance In Miles', 'integer', 'advanced/cup round.xml'),
    ('drdt', 'drdt', 'record', 'presets/examples emitted TLV'),
    ('drpz', 'drpz', 'record', 'presets/examples emitted TLV'),
    ('drrl', 'drrl', 'integer', 'presets/examples emitted TLV'),
    ('dsbi', 'Yellow Card/Points Ban Rules', 'record', 'advanced/discipline rules.xml'),
    ('dsrl', 'dsrl', 'record', 'presets/examples emitted TLV'),
    ('dtrn', 'dtrn', 'record', 'presets/examples emitted TLV'),
    ('dvlv', 'dvlv', 'list', 'presets/examples emitted TLV'),
    ('dyof', 'Number Of Days To Move By', 'integer', 'advanced/comp.xml'),
    ('dyom', 'dyom', 'integer', 'presets/examples emitted TLV'),
    ('dyow', 'Day Of Week', 'integer', 'advanced/database test/comp test.xml'),
    ('edtv', 'edtv', 'integer', 'presets/examples emitted TLV'),
    ('enmn', 'enmn', 'integer', 'presets/examples emitted TLV'),
    ('enyo', 'enyo', 'integer', 'presets/examples emitted TLV'),
    ('enyr', 'End Year', 'integer', 'loan rules.xml'),
    ('exlg', 'exlg', 'list', 'presets/examples emitted TLV'),
    ('fate', 'League Fate', 'integer', 'advanced/comp.xml'),
    ('fles', 'fles', 'list', 'presets/examples emitted TLV'),
    ('fmat', 'Format', 'enum', 'basic cup settings.xml'),
    ('frtj', 'frtj', 'boolean', 'presets/examples emitted TLV'),
    ('ftac', 'ftac', 'list', 'presets/examples emitted TLV'),
    ('ftye', 'ftye', 'integer', 'presets/examples emitted TLV'),
    ('fxds', 'fxds', 'list', 'presets/examples emitted TLV'),
    ('fxor', 'fxor', 'integer', 'presets/examples emitted TLV'),
    ('fxri', 'fxri', 'integer', 'presets/examples emitted TLV'),
    ('fxrl', 'fxrl', 'list', 'presets/examples emitted TLV'),
    ('gmbl', 'gmbl', 'list', 'presets/examples emitted TLV'),
    ('gmsb', 'gmsb', 'integer', 'presets/examples emitted TLV'),
    ('gnty', 'gnty', 'integer', 'presets/examples emitted TLV'),
    ('gpnl', 'gpnl', 'list', 'presets/examples emitted TLV'),
    ('grrl', 'grrl', 'integer', 'presets/examples emitted TLV'),
    ('hgrk', 'hgrk', 'integer', 'presets/examples emitted TLV'),
    ('hidl', 'hidl', 'integer', 'presets/examples emitted TLV'),
    ('hlps', 'Additional Helpers', 'list', 'advanced/comp.xml'),
    ('hrl2', 'Highest Ranking', 'integer', 'advanced/comp.xml'),
    ('hsdv', 'hsdv', 'boolean', 'presets/examples emitted TLV'),
    ('hstn', 'hstn', 'list', 'presets/examples emitted TLV'),
    ('iEsT', 'iEsT', 'boolean', 'presets/examples emitted TLV'),
    ('id  ', 'Type', 'integer', 'basic cup settings.xml'),
    ('ifdr', 'ifdr', 'list', 'presets/examples emitted TLV'),
    ('igmt', 'igmt', 'boolean', 'presets/examples emitted TLV'),
    ('ilgf', 'ilgf', 'boolean', 'presets/examples emitted TLV'),
    ('in_1', 'Cup 1 Places', 'string', 'advanced/database test/comp test.xml'),
    ('in_2', 'Other Competition Year', 'integer', 'advanced/database test/comp test.xml'),
    ('in_3', 'Other Competition 2 Year', 'integer', 'advanced/database test/comp test.xml'),
    ('inac', 'Inactive', 'boolean', 'advanced/comp.xml'),
    ('incm', 'Income Types To Use', 'multiple_enum', 'advanced/fixture rules.xml'),
    ('ind1', 'Child Comp League Stage Index', 'integer', 'advanced/comp.xml'),
    ('ind2', 'Use Results from Second League Stage', 'integer', 'advanced/comp.xml'),
    ('ind3', 'Use Results from Third League Stage', 'integer', 'advanced/comp.xml'),
    ('ind4', 'To Cup Round Index', 'integer', 'advanced/comp.xml'),
    ('indx', 'Kit', 'integer', 'advanced/database test/comp test.xml'),
    ('inrl', 'inrl', 'record', 'presets/examples emitted TLV'),
    ('iqum', 'iqum', 'boolean', 'presets/examples emitted TLV'),
    ('itvm', 'itvm', 'integer', 'presets/examples emitted TLV'),
    ('leav', 'Is Leaving Agreement', 'boolean', 'advanced/nation.xml'),
    ('levl', 'Division Level', 'integer', 'advanced/database test/national team container test.xml'),
    ('lfte', 'League Fate To Allocate', 'integer', 'advanced/comp.xml'),
    ('lgcs', 'lgcs', 'list', 'presets/examples emitted TLV'),
    ('lgfx', 'lgfx', 'list', 'presets/examples emitted TLV'),
    ('lnrl', 'lnrl', 'null', 'presets/examples emitted TLV'),
    ('losr', 'Losing Team Percentage', 'integer', 'advanced/comp.xml'),
    ('lpcr', 'lpcr', 'integer', 'presets/examples emitted TLV'),
    ('lpow', 'lpow', 'boolean', 'presets/examples emitted TLV'),
    ('lrl2', 'Lowest Ranking', 'integer', 'advanced/comp.xml'),
    ('lrnk', 'lrnk', 'record', 'presets/examples emitted TLV'),
    ('lwdl', 'Division Level', 'integer', 'advanced/conditional situational tests.xml'),
    ('lwdv', 'Custom Lower Division', 'null', 'advanced/conditional situational tests.xml'),
    ('lwpz', 'lwpz', 'record', 'presets/examples emitted TLV'),
    ('lwrk', 'Lowest Ranking', 'integer', 'advanced/comp.xml'),
    ('mdft', 'mdft', 'integer', 'presets/examples emitted TLV'),
    ('mnmt', 'mnmt', 'integer', 'presets/examples emitted TLV'),
    ('mnpl', 'mnpl', 'integer', 'presets/examples emitted TLV'),
    ('mnsn', 'mnsn', 'integer', 'presets/examples emitted TLV'),
    ('mntm', 'Minimum Of Clubs Needed', 'integer', 'advanced/database test/national team container test.xml'),
    ('mont', 'Month', 'integer', 'advanced/database test/national team container test.xml'),
    ('mtdy', 'mtdy', 'record', 'presets/examples emitted TLV'),
    ('mtfr', 'mtfr', 'list', 'presets/examples emitted TLV'),
    ('mtrl', 'mtrl', 'integer', 'presets/examples emitted TLV'),
    ('mxmt', 'mxmt', 'integer', 'presets/examples emitted TLV'),
    ('mxpl', 'mxpl', 'integer', 'presets/examples emitted TLV'),
    ('mxss', 'mxss', 'integer', 'presets/examples emitted TLV'),
    ('mxtm', 'Maximum Of Clubs Needed', 'integer', 'advanced/database test/national team container test.xml'),
    ('name', 'Description', 'string', 'advanced/conditional situational tests.xml'),
    ('nat2', 'nat2', 'record', 'presets/examples emitted TLV'),
    ('nat3', 'nat3', 'record', 'presets/examples emitted TLV'),
    ('nati', 'Nation', 'record', 'advanced/database test/comp test.xml'),
    ('natl', 'Nations', 'list', 'advanced/database test/comp test.xml'),
    ('natr', 'natr', 'boolean', 'presets/examples emitted TLV'),
    ('ncmp', 'ncmp', 'record', 'presets/examples emitted TLV'),
    ('ngps', 'ngps', 'integer', 'presets/examples emitted TLV'),
    ('nmlg', 'nmlg', 'integer', 'presets/examples emitted TLV'),
    ('nmmt', 'nmmt', 'integer', 'presets/examples emitted TLV'),
    ('nmrp', 'nmrp', 'integer', 'presets/examples emitted TLV'),
    ('nmsn', 'nmsn', 'record', 'presets/examples emitted TLV'),
    ('nmxt', 'nmxt', 'integer', 'presets/examples emitted TLV'),
    ('nplt', 'nplt', 'integer', 'presets/examples emitted TLV'),
    ('nprt', 'nprt', 'integer', 'presets/examples emitted TLV'),
    ('nrdl', 'nrdl', 'integer', 'presets/examples emitted TLV'),
    ('nrds', 'nrds', 'integer', 'presets/examples emitted TLV'),
    ('nrdw', 'nrdw', 'integer', 'presets/examples emitted TLV'),
    ('nrpl', 'nrpl', 'integer', 'presets/examples emitted TLV'),
    ('ntim', 'New Time', 'time', 'basic league dates.xml'),
    ('ntms', 'Number Of Places', 'integer', 'advanced/database test/comp test.xml'),
    ('nwdt', 'New Date', 'date', 'advanced/database test/comp test.xml'),
    ('nwpt', 'nwpt', 'integer', 'presets/examples emitted TLV'),
    ('nxss', 'nxss', 'boolean', 'presets/examples emitted TLV'),
    ('ocps', 'ocps', 'list', 'presets/examples emitted TLV'),
    ('oplf', 'oplf', 'list', 'presets/examples emitted TLV'),
    ('orvs', 'orvs', 'null', 'presets/examples emitted TLV'),
    ('pdad', 'pdad', 'integer', 'presets/examples emitted TLV'),
    ('posn', 'Position', 'integer', 'advanced/comp.xml'),
    ('pots', 'Pts[(points)]', 'integer', 'advanced/database test/comp test.xml'),
    ('pplc', 'pplc', 'integer', 'presets/examples emitted TLV'),
    ('prcm', 'prcm', 'integer', 'presets/examples emitted TLV'),
    ('pref', 'pref', 'boolean', 'presets/examples emitted TLV'),
    ('prmr', 'prmr', 'record', 'presets/examples emitted TLV'),
    ('prpl', 'prpl', 'integer', 'presets/examples emitted TLV'),
    ('przm', 'przm', 'list', 'presets/examples emitted TLV'),
    ('pvrn', 'pvrn', 'record', 'presets/examples emitted TLV'),
    ('qurl', 'qurl', 'list', 'presets/examples emitted TLV'),
    ('rank', 'rank', 'list', 'presets/examples emitted TLV'),
    ('rdci', 'rdci', 'record', 'presets/examples emitted TLV'),
    ('rdcr', 'rdcr', 'integer', 'presets/examples emitted TLV'),
    ('reas', 'Reason', 'enum', 'basic league settings.xml'),
    ('relr', 'relr', 'record', 'presets/examples emitted TLV'),
    ('retm', 'retm', 'list', 'presets/examples emitted TLV'),
    ('rlgr', 'rlgr', 'record', 'presets/examples emitted TLV'),
    ('rlpl', 'rlpl', 'integer', 'presets/examples emitted TLV'),
    ('rnds', 'Rounds[COMP stage type for panel]', 'list', 'advanced/database test/comp test.xml'),
    ('rsvl', 'rsvl', 'list', 'presets/examples emitted TLV'),
    ('rsvt', 'rsvt', 'integer', 'presets/examples emitted TLV'),
    ('rvtA', 'Team A', 'database_record_unique_id', 'advanced/league.xml'),
    ('rvtB', 'Team B', 'database_record_unique_id', 'advanced/league.xml'),
    ('rvtm', 'rvtm', 'boolean', 'presets/examples emitted TLV'),
    ('sbsn', 'sbsn', 'integer', 'presets/examples emitted TLV'),
    ('sbty', 'Max Players Type', 'enum', 'loan rules.xml'),
    ('sch?', 'sch?', 'boolean', 'presets/examples emitted TLV'),
    ('sche', 'League Schedule', 'list', 'advanced/group data.xml'),
    ('sdnf', 'sdnf', 'integer', 'presets/examples emitted TLV'),
    ('sdtr', 'sdtr', 'list', 'presets/examples emitted TLV'),
    ('seed', 'Seeding', 'integer', 'advanced/database test/comp test.xml'),
    ('semt', 'semt', 'integer', 'presets/examples emitted TLV'),
    ('sequ', 'Sequence', 'integer', 'basic discipline rules.xml'),
    ('sfal', 'sfal', 'list', 'presets/examples emitted TLV'),
    ('sfar', 'sfar', 'integer', 'presets/examples emitted TLV'),
    ('sfsr', 'sfsr', 'boolean', 'presets/examples emitted TLV'),
    ('shnt', 'shnt', 'integer', 'presets/examples emitted TLV'),
    ('shsn', 'shsn', 'boolean', 'presets/examples emitted TLV'),
    ('slgc', 'slgc', 'list', 'presets/examples emitted TLV'),
    ('snda', 'snda', 'record', 'presets/examples emitted TLV'),
    ('snft', 'snft', 'integer', 'presets/examples emitted TLV'),
    ('snrp', 'snrp', 'record', 'presets/examples emitted TLV'),
    ('sort', 'sort', 'list', 'presets/examples emitted TLV'),
    ('spst', 'Specific Stadium', 'database_record_unique_id', 'basic cup settings.xml'),
    ('sqfr', 'sqfr', 'list', 'presets/examples emitted TLV'),
    ('sqsr', 'sqsr', 'list', 'presets/examples emitted TLV'),
    ('sqsv', 'sqsv', 'integer', 'presets/examples emitted TLV'),
    ('srcc', 'srcc', 'boolean', 'presets/examples emitted TLV'),
    ('srci', 'srci', 'record', 'presets/examples emitted TLV'),
    ('sred', 'sred', 'record', 'presets/examples emitted TLV'),
    ('srnd', 'srnd', 'record', 'presets/examples emitted TLV'),
    ('srsd', 'srsd', 'record', 'presets/examples emitted TLV'),
    ('srst', 'srst', 'integer', 'presets/examples emitted TLV'),
    ('sswn', 'sswn', 'list', 'presets/examples emitted TLV'),
    ('stad', 'Stadium', 'database_record_unique_id', 'advanced/database test/club test.xml'),
    ('stag', 'Rule Index', 'integer', 'advanced/database test/comp test.xml'),
    ('stdt', 'Start Date', 'record', 'advanced/database test/comp test.xml'),
    ('stgn', 'stgn', 'database_record_unique_id', 'presets/examples emitted TLV'),
    ('stgs', 'Rounds[COMP stage type for panel]', 'list', 'advanced/database test/comp rules.xml'),
    ('sths', 'sths', 'boolean', 'presets/examples emitted TLV'),
    ('stmn', 'stmn', 'integer', 'presets/examples emitted TLV'),
    ('stnm', 'Stage Name', 'record', 'advanced/database test/comp rules.xml'),
    ('strl', 'strl', 'integer', 'presets/examples emitted TLV'),
    ('strq', 'Requirements', 'list', 'advanced/database test/comp test.xml'),
    ('styo', 'styo', 'integer', 'presets/examples emitted TLV'),
    ('styr', 'styr', 'integer', 'presets/examples emitted TLV'),
    ('subr', 'subr', 'integer', 'presets/examples emitted TLV'),
    ('svvs', 'svvs', 'string', 'presets/examples emitted TLV'),
    ('t001', '1', 'integer', 'advanced/league.xml'),
    ('t002', '2', 'integer', 'advanced/league.xml'),
    ('t003', '3', 'integer', 'advanced/league.xml'),
    ('t004', '4', 'integer', 'advanced/league.xml'),
    ('t005', '5', 'integer', 'advanced/league.xml'),
    ('t006', '6', 'integer', 'advanced/league.xml'),
    ('t007', '7', 'integer', 'advanced/league.xml'),
    ('t008', '8', 'integer', 'advanced/league.xml'),
    ('t009', '9', 'integer', 'advanced/league.xml'),
    ('t010', '10', 'integer', 'advanced/league.xml'),
    ('t011', '11', 'integer', 'advanced/league.xml'),
    ('t012', '12', 'integer', 'advanced/league.xml'),
    ('t013', '13', 'integer', 'advanced/league.xml'),
    ('t014', '14', 'integer', 'advanced/league.xml'),
    ('t015', '15', 'integer', 'advanced/league.xml'),
    ('t016', '16', 'integer', 'advanced/league.xml'),
    ('t017', '17', 'integer', 'advanced/league.xml'),
    ('t018', '18', 'integer', 'advanced/league.xml'),
    ('t019', '19', 'integer', 'advanced/league.xml'),
    ('t020', '20', 'integer', 'advanced/league.xml'),
    ('t021', '21', 'integer', 'advanced/league.xml'),
    ('t022', '22', 'integer', 'advanced/league.xml'),
    ('t023', '23', 'integer', 'advanced/league.xml'),
    ('t024', '24', 'integer', 'advanced/league.xml'),
    ('t025', '25', 'integer', 'advanced/league.xml'),
    ('t026', '26', 'integer', 'advanced/league.xml'),
    ('t027', '27', 'integer', 'advanced/league.xml'),
    ('t028', '28', 'integer', 'advanced/league.xml'),
    ('t029', '29', 'integer', 'advanced/league.xml'),
    ('t030', '30', 'integer', 'advanced/league.xml'),
    ('t031', '31', 'integer', 'advanced/league.xml'),
    ('t032', '32', 'integer', 'advanced/league.xml'),
    ('t033', '33', 'integer', 'advanced/league.xml'),
    ('t034', '34', 'integer', 'advanced/league.xml'),
    ('t035', '35', 'integer', 'advanced/league.xml'),
    ('t036', '36', 'integer', 'advanced/league.xml'),
    ('tbnd', 'tbnd', 'integer', 'presets/examples emitted TLV'),
    ('tcpf', 'tcpf', 'boolean', 'presets/examples emitted TLV'),
    ('team', 'Team', 'integer', 'basic cup settings.xml'),
    ('tems', 'Teams', 'list', 'advanced/database test/imported team rules.xml'),
    ('tim2', 'Time', 'time', 'advanced/database test/comp test.xml'),
    ('time', 'Time', 'integer', 'basic cup settings.xml'),
    ('titl', 'Heading', 'string', 'advanced/database test/broken stage rules.xml'),
    ('topp', 'Starting Index', 'integer', 'advanced/database test/imported team rules.xml'),
    ('tppl', 'tppl', 'integer', 'presets/examples emitted TLV'),
    ('tppr', 'tppr', 'record', 'presets/examples emitted TLV'),
    ('trrl', 'trrl', 'record', 'presets/examples emitted TLV'),
    ('trwi', 'trwi', 'list', 'presets/examples emitted TLV'),
    ('ttac', 'ttac', 'boolean', 'presets/examples emitted TLV'),
    ('tvds', 'Date Processed TV Matches', 'list', 'advanced/database test/comp test.xml'),
    ('tvty', 'TV', 'integer', 'advanced/database test/club test.xml'),
    ('type', 'Type', 'integer', 'basic continental cup.xml'),
    ('umox', 'umox', 'boolean', 'presets/examples emitted TLV'),
    ('updv', 'updv', 'null', 'presets/examples emitted TLV'),
    ('updy', 'updy', 'record', 'presets/examples emitted TLV'),
    ('usbs', 'usbs', 'boolean', 'presets/examples emitted TLV'),
    ('usgr', 'usgr', 'integer', 'presets/examples emitted TLV'),
    ('usqn', 'usqn', 'boolean', 'presets/examples emitted TLV'),
    ('ussf', 'ussf', 'boolean', 'presets/examples emitted TLV'),
    ('valu', 'Value', 'integer', 'basic continental cup.xml'),
    ('verf', 'Verified', 'list', 'advanced/nation.xml'),
    ('vers', 'Mode', 'integer', 'advanced/advanced rules.xml'),
    ('vsdp', 'vsdp', 'list', 'presets/examples emitted TLV'),
    ('wdft', 'wdft', 'integer', 'presets/examples emitted TLV'),
    ('wgcp', 'Wage Cap Rules', 'multiple_enum', 'advanced/fixture rules.xml'),
    ('winr', 'Winning Team', 'database_record_unique_id', 'advanced/database test/comp test.xml'),
    ('wkpm', 'wkpm', 'record', 'presets/examples emitted TLV'),
    ('wnty', 'wnty', 'integer', 'presets/examples emitted TLV'),
    ('wrnk', 'wrnk', 'record', 'presets/examples emitted TLV'),
    ('yea2', 'Is Not Running This Year', 'integer', 'advanced/comp.xml'),
    ('year', 'Year', 'integer', 'basic league other rules.xml'),
    ('ygap', 'ygap', 'integer', 'presets/examples emitted TLV'),
)
for _tag, _name, _type, _source in _BUILTIN_RULE_FIELD_ROWS:
    _BUILTIN_RULE_FIELDS.setdefault(
        _tag, _builtin_rule_field(_tag, _name, _type, _source)
    )

# Seed full 3,448-tag offline catalog (preserving curated _BUILTIN_RULE_FIELDS types/names/sources).
try:
    from fm27_rule_catalog_data import RULE_FIELD_ROWS as _CATALOG_RULE_FIELD_ROWS
except ImportError:
    _CATALOG_RULE_FIELD_ROWS = ()

_DEFAULT_MISSING_REF_TAGS = {
    "fxnm": "comp",
    "fsst": "stgn",
    "lsst": "stgn",
}
for _tag, _name, _type, _ref_tag, _source in _CATALOG_RULE_FIELD_ROWS:
    _eff_ref = _ref_tag or _DEFAULT_MISSING_REF_TAGS.get(_tag)
    if _tag not in _BUILTIN_RULE_FIELDS:
        _BUILTIN_RULE_FIELDS[_tag] = _builtin_rule_field(
            _tag, _name, _type, _source, ref_tag=_eff_ref
        )
    elif _eff_ref and not _BUILTIN_RULE_FIELDS[_tag].get("ref_tag"):
        _BUILTIN_RULE_FIELDS[_tag]["ref_tag"] = _eff_ref


# Long UI names can have a different semantic type from their FourCC tag (for
# example team_2=enum versus tea2=ref). These types come from the same extracted
# schema and are consulted only when no extracted field entry is available.
_BUILTIN_RULE_UI_FIELD_TYPES = {
    "month": "month",
    "stages": "list",
    "value": "integer",
    "format": "enum",
    "end_date": "date",
    "date_2": "date",
    "comp_1": "database_record_unique_id",
    "comp_2": "database_record_unique_id",
    "teams": "list",
    "id": "enum",
    "stadium": "database_record_unique_id",
    "rounds": "list",
    "time_2": "time",
    "sequence": "enum",
    "dates": "list",
    "tv_dates": "list",
    "new_time": "time",
    "tv_type": "enum",
    "priority": "enum",
    "points": "integer",
    "position": "integer",
    "reason": "enum",
    "nation": "database_record_unique_id",
    "info_1": "integer",
    "min_age": "integer",
    "max_age": "integer",
    "drafts": "list",
    "subtype": "enum",
    "end_year": "integer",
    "seeding": "integer",
    "index": "integer",
    "version": "enum",
    "branch": "integer",
    "year_2": "boolean",
    "level": "integer",
    "region": "database_record_unique_id",
    "index_1": "integer",
    "stage": "integer",
    "new_fate": "enum",
    "index_2": "integer",
    "index_3": "integer",
    "pre_days": "integer",
    "colour": "colour",
    "info_3": "multiple_enum",
    "info_2": "multiple_enum",
    "low": "integer",
    "winner": "integer",
    "loser": "integer",
    "high_2": "integer",
    "low_2": "integer",
    "helpers": "list",
    "index_4": "integer",
    "team_2": "enum",
    "current": "integer",
    "date_3": "record",
    "distance": "integer",
    "ban_info": "record",
    "wage_cap": "multiple_enum",
    "max_subs": "integer",
    "period": "enum",
    "income": "multiple_enum",
    "schedule": "list",
    "team_a": "database_record_unique_id",
    "team_b": "database_record_unique_id",
    "leaving": "boolean",
    "new_date": "date",
    "title": "string",
    "file": "string",
}


_RULE_UI_TAG_MAP = None


def _rule_ui_tag_map() -> dict:
    """Official long UI field name -> 4-char DBC tag (from editor.exe registration table)."""
    global _RULE_UI_TAG_MAP
    if _RULE_UI_TAG_MAP is None:
        m = {}
        here = os.path.dirname(os.path.abspath(__file__))
        # Load optional extracted ui_field_tag_map.json first so the curated repo
        # fm27_rule_field_map.json always takes precedence on ambiguous labels.
        for p in (
            RULE_UI_EXTRACTED_MAP_JSON,
            os.path.join(here, "fm27_rule_field_map.json"),
        ):
            if not p or not os.path.isfile(p):
                continue
            try:
                with open(p, "r", encoding="utf-8") as f:
                    d = json.load(f)
                for k, v in d.items():
                    if isinstance(v, list):
                        v = v[0] if v else None
                    if isinstance(v, str) and len(v) == 4:
                        m[k] = v
            except Exception:
                continue
        _RULE_UI_TAG_MAP = m
    return _RULE_UI_TAG_MAP


def resolve_rule_field(name: str):
    """Resolve a 4-char DBC tag or an official long UI field name to (tag, schema_info)."""
    if not isinstance(name, str) or not name:
        raise ValueError("Rule field must be a 4-char DBC tag or a known official UI field name.")
    fields = _rule_schema_fields()
    mapping = _rule_ui_tag_map()
    # Known 4-char DBC tags take precedence so extracted UI aliases (e.g. 'high' -> 'hgrk')
    # never hijack an explicit FourCC tag.
    if len(name) == 4:
        if name in fields:
            return name, fields[name]
        if name in _BUILTIN_RULE_FIELDS and (name not in mapping or mapping[name] != name):
            return name, _BUILTIN_RULE_FIELDS[name]
    if name in mapping:
        tag = mapping[name]
        info = fields.get(name) or fields.get(tag)
        if info is None:
            info = dict(_BUILTIN_RULE_FIELDS.get(tag) or {})
            if name in _BUILTIN_RULE_UI_FIELD_TYPES:
                info["code"] = name
                info["type"] = _BUILTIN_RULE_UI_FIELD_TYPES[name]
        return tag, info
    if len(name) == 4:
        for ui, tag in mapping.items():
            if tag == name:
                return name, (fields.get(ui) or _BUILTIN_RULE_FIELDS.get(tag) or {})
    if len(name) == 4 and name in _BUILTIN_RULE_FIELDS:
        return name, _BUILTIN_RULE_FIELDS[name]
    raise ValueError(
        f"Unknown rule field {name!r}; use a 4-char DBC tag or a known official UI field name."
    )


def _raw_ref_record(ref_tag: str, uid: int) -> list:
    db_t, db_v = dbc_codec.compact_int_typed(int(uid))
    return [
        _fld(ref_tag, dbc_codec.TYPE_UID_PAIR, [int(uid), int(uid)]),
        _fld("DBID", db_t, db_v),
    ]


def _safe_fmf_stem(title: str, default: str = "patch") -> str:
    stem = re.sub(r'[<>:"/\\|?*]', "_", str(title or "")).strip(" .")
    return stem or default


def _norm_enum_key(text: str) -> str:
    return re.sub(r"_+", "_", re.sub(r"[^a-z0-9]+", "_", str(text).lower())).strip("_")


def _resolve_enum_code(info: dict, value):
    """Resolve named enum variant strings via inline or extracted enums.xml maps."""
    if not isinstance(value, str) or value.lstrip("-").isdigit():
        return int(value)
    ev_map = dict(info.get("enum_values") or {})
    if not ev_map and info.get("enum_id"):
        ev_map = dict((_rule_schema_enums().get(info["enum_id"]) or {}))
    needle = value.strip().lower()
    needle_norm = _norm_enum_key(value)
    for k, label in ev_map.items():
        if not k.lstrip("-").isdigit():
            continue
        lbl = str(label or "").strip().lower()
        if lbl == needle or _norm_enum_key(lbl) == needle_norm:
            return int(k)
    variants = list(ev_map.values()) or list(ev_map.keys())
    raise ValueError(
        f"Enum field {info.get('code', '?')!r} needs a numeric code or known variant name; got {value!r} (known: {variants[:8]})."
    )


def _encode_tlv_record_dict(rec_dict: dict) -> list:
    fields = []
    for k, v in rec_dict.items():
        fields.append(encode_raw_rule_field(k, v))
    return fields


def _encode_tlv_list_items(items: list, ref_tag: str = None) -> list:
    out = []
    for item in items:
        if isinstance(item, dict) and "tag" not in item and "flag" in item and "type" in item and "value" in item:
            out.append(item)
        elif isinstance(item, dict):
            out.append(_litem(dbc_codec.TYPE_RECORD, _encode_tlv_record_dict(item)))
        elif isinstance(item, bool):
            out.append(_litem(dbc_codec.TYPE_BOOL, item))
        elif isinstance(item, int):
            if ref_tag and len(ref_tag) == 4:
                out.append(_litem(dbc_codec.TYPE_RECORD, _raw_ref_record(ref_tag, int(item))))
            else:
                it_t, it_v = dbc_codec.compact_int_typed(int(item))
                out.append(_litem(it_t, it_v))
        elif isinstance(item, float):
            out.append(_litem(dbc_codec.TYPE_F32, float(item)))
        elif isinstance(item, str):
            out.append(_litem(dbc_codec.TYPE_STRING, item))
        else:
            raise ValueError(f"Unsupported list item type {type(item).__name__}: {item!r}")
    return out


def encode_raw_rule_field(tag: str, value, value_type: str = None, ref_tag: str = None) -> dict:
    """Encode any official rule field by 4-char DBC tag or UI property name.

    Supports all 3,448+ official rule tags and 2,971+ UI field names offline and
    online, including recursive dict->TLV records and list->TLV items.
    """
    tag, info = resolve_rule_field(tag)

    t = (value_type or info.get("type") or "").strip().lower()
    if t in ("int", "integer", "month", "time", "cash", "day_of_week", "year", "short_distance", "attribute", "unique_id", "button"):
        tt, vv = dbc_codec.compact_int_typed(int(value))
        return _fld(tag, tt, vv)
    if t == "id":
        if isinstance(value, str) and len(value) == 4 and not value.lstrip("-").isdigit():
            return _fld(tag, dbc_codec.TYPE_U32, dbc_codec.fourcc_to_u32(value))
        tt, vv = dbc_codec.compact_int_typed(int(value))
        return _fld(tag, tt, vv)
    if t in ("bool", "boolean"):
        return _fld(tag, dbc_codec.TYPE_BOOL, bool(value))
    if t in ("string", "str", "file", "label"):
        return _fld(tag, dbc_codec.TYPE_STRING, str(value))
    if t == "string_and_sort_order":
        if isinstance(value, dict) and value:
            return _fld(tag, dbc_codec.TYPE_RECORD, _encode_tlv_record_dict(value))
        return _fld(tag, dbc_codec.TYPE_STRING, str(value))
    if t == "date":
        if isinstance(value, dict):
            if "iso" in value:
                return _fld(tag, dbc_codec.TYPE_DATE, {"iso": str(value["iso"]), "extra": int(value.get("extra", 0))})
            if {"year", "month", "day"} <= set(value):
                iso = f"{int(value['year']):04d}-{int(value['month']):02d}-{int(value['day']):02d}"
                return _fld(tag, dbc_codec.TYPE_DATE, {"iso": iso, "extra": int(value.get("extra", 0))})
            if {"dyom", "mont"} <= set(value):
                return _fld(tag, dbc_codec.TYPE_RECORD, _encode_tlv_record_dict(value))
            raise ValueError(f"Invalid date dict for {tag!r}: {value!r}")
        return _fld(tag, dbc_codec.TYPE_DATE, {"iso": str(value), "extra": 0})
    if t in ("relative_date", "date_fields", "fixture_date"):
        if isinstance(value, list):
            return _fld(tag, dbc_codec.TYPE_RECORD, value)
        if isinstance(value, dict) and value:
            if "dyom" in value or "mont" in value or any(k not in ("day", "month", "year", "day_of_week", "dyow") for k in value):
                return _fld(tag, dbc_codec.TYPE_RECORD, _encode_tlv_record_dict(value))
            yr = int(value.get("year", 26))
            if yr >= 1900:
                yr -= 2000
            return _fld(tag, dbc_codec.TYPE_RECORD, _rel_date_rec(
                int(value.get("day", 1)), int(value.get("month", 1)), yr,
                dyow=value.get("day_of_week", value.get("dyow")),
            ))
        if isinstance(value, str):
            s = value.strip()
            parts = s.split("-")
            if len(parts) == 3:
                dt = datetime.date.fromisoformat(s)
                return _fld(tag, dbc_codec.TYPE_RECORD, _rel_date_rec(dt.day, dt.month, dt.year - 2000))
            if len(parts) == 2:
                d, m = _parse_mmdd(s)
                return _fld(tag, dbc_codec.TYPE_RECORD, _day_month_rec(d, m))
        raise ValueError(f"Invalid {t} value for {tag!r}: {value!r}")
    if t in ("real", "float", "f32"):
        return _fld(tag, dbc_codec.TYPE_F32, float(value))
    if t in ("color", "colour"):
        return _fld(tag, dbc_codec.TYPE_COLOR, dbc_codec._normalize_color_hex(str(value)))
    if t == "colours_example":
        if isinstance(value, dict) and value:
            return _fld(tag, dbc_codec.TYPE_RECORD, _encode_tlv_record_dict(value))
        if isinstance(value, list):
            return _fld(tag, dbc_codec.TYPE_RECORD, value)
        if isinstance(value, int) and not isinstance(value, bool):
            tt, vv = dbc_codec.compact_int_typed(value)
            return _fld(tag, tt, vv)
        return _fld(tag, dbc_codec.TYPE_COLOR, dbc_codec._normalize_color_hex(str(value)))
    if t in ("ref", "database_record_unique_id"):
        if isinstance(value, dict):
            uid = value.get("uid", value.get("id"))
            ref_tag = value.get("ref_tag") or ref_tag
        else:
            uid = value
        ref_tag = ref_tag or info.get("ref_tag") or tag
        if len(ref_tag) != 4:
            raise ValueError(
                f"Reference field {tag!r} needs a 4-char ref_tag (e.g. 'Ttea', 'Nnat', 'comp', 'city')."
            )
        return _fld(tag, dbc_codec.TYPE_RECORD, _raw_ref_record(ref_tag, int(uid)))
    if t == "null":
        return _fld(tag, dbc_codec.TYPE_NULL, None)
    if t == "record":
        if isinstance(value, dict):
            if not value:
                raise ValueError(f"Record field {tag!r} requires a non-empty dict or list of TLV field dicts.")
            return _fld(tag, dbc_codec.TYPE_RECORD, _encode_tlv_record_dict(value))
        if not isinstance(value, list):
            raise ValueError(f"Record field {tag!r} requires a list of TLV field dicts.")
        return _fld(tag, dbc_codec.TYPE_RECORD, value)
    if t in ("list", "database_record_list"):
        if not isinstance(value, list):
            raise ValueError(f"List field {tag!r} requires a list of TLV items.")
        eff_ref = ref_tag or info.get("ref_tag")
        return _fld(tag, dbc_codec.TYPE_LIST, _encode_tlv_list_items(value, ref_tag=eff_ref))
    if t in ("enum", "multiple_enum"):
        code = _resolve_enum_code({**info, "code": tag}, value)
        tt, vv = dbc_codec.compact_int_typed(code)
        return _fld(tag, tt, vv)
    raise ValueError(
        f"Raw rule field {tag!r} has unsupported schema type {info.get('type')!r}; pass value_type explicitly."
    )


def _unwrap_rule_value(x):
    """Unwrap list-item TLV dicts ({flag,type,value}) to their record/value."""
    if isinstance(x, dict) and "tag" not in x and "type" in x and "value" in x:
        return x.get("value")
    return x


def _resolve_seg_tag(cur, raw_tag: str, path: str) -> str:
    """Resolve a 4-char tag or official UI field name inside an override path."""
    if len(raw_tag) == 4:
        if isinstance(cur, dict) and cur.get("tag") == raw_tag:
            return raw_tag
        if isinstance(cur, list) and any(isinstance(f, dict) and f.get("tag") == raw_tag for f in cur):
            return raw_tag
    try:
        resolved, _ = resolve_rule_field(raw_tag)
        return resolved
    except ValueError:
        if len(raw_tag) == 4:
            return raw_tag
        raise ValueError(f"Path {path!r}: unknown rule field or tag {raw_tag!r}")


def _match_list_selector(cur: list, pred: str, path: str) -> tuple:
    """Match [idx] or [key=val] (e.g. [comp=102900], [indx=0], [name=...]) on a TLV list."""
    if pred.lstrip("-").isdigit():
        idx = int(pred)
        if idx < 0:
            idx += len(cur)
        if not 0 <= idx < len(cur):
            raise ValueError(f"Path {path!r}: index [{pred}] out of range (len={len(cur)})")
        return idx, _unwrap_rule_value(cur[idx])
    if "=" not in pred:
        raise ValueError(f"Invalid list selector [{pred}] in path {path!r}")
    k, raw_v = [x.strip() for x in pred.split("=", 1)]
    if k in ("comp", "comp_uid", "nation"):
        kind = "nation" if k == "nation" else "comp"
        target_uid = (
            int(raw_v) if raw_v.lstrip("-").isdigit()
            else fm27_db_index.resolve_uid(kind, raw_v)
        )
        for i, item in enumerate(cur):
            rec = _unwrap_rule_value(item)
            if not isinstance(rec, list):
                continue
            uid = _record_comp_uid(rec)
            if uid == target_uid:
                return i, rec
        raise ValueError(f"Path {path!r}: no item matching [{k}={raw_v}] (uid={target_uid})")
    match_tag = k if len(k) == 4 else _resolve_seg_tag([], k, path)
    if k in ("index", "stage_index"):
        match_tag = "indx"
    for i, item in enumerate(cur):
        rec = _unwrap_rule_value(item)
        if not isinstance(rec, list):
            continue
        f = next((x for x in rec if isinstance(x, dict) and x.get("tag") == match_tag), None)
        if f is None:
            continue
        fv = f.get("value")
        if str(fv) == raw_v or (raw_v.lstrip("-").isdigit() and fv == int(raw_v)):
            return i, rec
    raise ValueError(f"Path {path!r}: no item matching [{pred}]")


def _resolve_meta_target(meta: list, path: str) -> tuple:
    """Resolve path -> (target_obj, parent_list_or_none, item_idx_or_none)."""
    cur = meta
    parent_list = None
    parent_idx = None
    for seg in path.split("."):
        m = re.match(r"^([^\[\]]+)?(?:\[([^\[\]]+)\])?$", seg)
        if not m or not (m.group(1) or m.group(2) is not None):
            raise ValueError(f"Invalid advanced_overrides path segment {seg!r} in {path!r}")
        raw_tag, pred = m.group(1), m.group(2)
        if raw_tag:
            tag = _resolve_seg_tag(cur, raw_tag, path)
            if isinstance(cur, dict):
                if cur.get("tag") != tag:
                    raise ValueError(f"Path {path!r}: expected field {tag!r}")
                cur = cur.get("value")
            elif isinstance(cur, list):
                field = next(
                    (f for f in cur if isinstance(f, dict) and f.get("tag") == tag), None
                )
                if field is None:
                    raise ValueError(f"Path {path!r}: field {tag!r} not found")
                cur = field.get("value")
            else:
                raise ValueError(f"Path {path!r}: cannot select {raw_tag!r} from {type(cur).__name__}")
            parent_list = None
            parent_idx = None
            cur = _unwrap_rule_value(cur)
        if pred is not None:
            if not isinstance(cur, list):
                raise ValueError(f"Path {path!r}: [{pred}] applied to non-list")
            parent_list = cur
            parent_idx, cur = _match_list_selector(cur, pred, path)
    return cur, parent_list, parent_idx


def _resolve_meta_record(meta: list, path: str) -> list:
    cur, _, _ = _resolve_meta_target(meta, path)
    if not isinstance(cur, list):
        raise ValueError(f"advanced_overrides path {path!r} must resolve to a record (list of fields).")
    return cur


def _is_tlv_list_container(cur: list) -> bool:
    if not cur:
        return True
    first = cur[0]
    return isinstance(first, dict) and "flag" in first and "type" in first and "tag" not in first


def apply_advanced_overrides(meta: list, overrides: list) -> list:
    """Apply raw official overrides (op: set|append|remove) at dotted/selector paths."""
    for o in overrides or []:
        path = o.get("path")
        if not isinstance(path, str) or not path:
            raise ValueError(f"advanced_overrides entry needs a non-empty 'path': {o!r}")
        op = str(o.get("op", "set")).strip().lower()
        target, parent_list, parent_idx = _resolve_meta_target(meta, path)
        tag = o.get("tag")

        if op in ("remove", "delete"):
            if tag:
                rtag, _ = resolve_rule_field(tag)
                if not isinstance(target, list):
                    raise ValueError(f"Path {path!r}: cannot remove field {rtag!r} from non-record")
                before = len(target)
                target[:] = [f for f in target if not (isinstance(f, dict) and f.get("tag") == rtag)]
                if len(target) == before:
                    raise ValueError(f"Path {path!r}: field {rtag!r} not found for removal")
            elif parent_list is not None and parent_idx is not None:
                del parent_list[parent_idx]
            else:
                raise ValueError(f"Path {path!r}: remove needs either a list item selector or 'tag'")
            continue

        if op == "append":
            if not isinstance(target, list):
                raise ValueError(f"Path {path!r}: append target must be a list or record")
            if tag is not None:
                field = encode_raw_rule_field(
                    tag, o.get("value"), value_type=o.get("value_type") or o.get("type"),
                    ref_tag=o.get("ref_tag"),
                )
                target.append(field)
            elif _is_tlv_list_container(target):
                items = _encode_tlv_list_items([o.get("value")], ref_tag=o.get("ref_tag"))
                target.extend(items)
            else:
                val = o.get("value")
                if not isinstance(val, dict):
                    raise ValueError(f"Path {path!r}: appending to a record requires a dict or 'tag'")
                target.extend(_encode_tlv_record_dict(val))
            continue

        if op != "set":
            raise ValueError(f"Unsupported advanced_overrides op {op!r}; expected 'set', 'append', or 'remove'")

        field = encode_raw_rule_field(
            tag, o.get("value"), value_type=o.get("value_type") or o.get("type"),
            ref_tag=o.get("ref_tag"),
        )
        if not isinstance(target, list):
            raise ValueError(f"advanced_overrides path {path!r} must resolve to a record (list of fields).")
        for i, existing in enumerate(target):
            if isinstance(existing, dict) and existing.get("tag") == field["tag"]:
                target[i] = field
                break
        else:
            target.append(field)
    return meta


def _record_comp_uid(rec: list):
    comp = next((f for f in rec if isinstance(f, dict) and f.get("tag") == "comp"), None)
    if not comp:
        return None
    val = comp.get("value")
    if isinstance(val, list):
        for f in val:
            if isinstance(f, dict) and f.get("type") == dbc_codec.TYPE_UID_PAIR:
                v = f.get("value")
                if isinstance(v, list) and v:
                    return v[-1]
    return None


def _iter_raw_extra(o):
    if not isinstance(o, dict):
        raise ValueError(f"extra_fields entry must be an object, got {o!r}")
    if "tag" in o:
        yield o
        return
    for k, v in o.items():
        yield {"tag": k, "value": v}


def _append_extra_fields(rec: list, extras: list) -> None:
    for o in extras or []:
        for item in _iter_raw_extra(o):
            field = encode_raw_rule_field(
                item.get("tag"), item.get("value"),
                value_type=item.get("value_type") or item.get("type"),
                ref_tag=item.get("ref_tag"),
            )
            for i, existing in enumerate(rec):
                if isinstance(existing, dict) and existing.get("tag") == field["tag"]:
                    rec[i] = field
                    break
            else:
                rec.append(field)


def apply_entity_extra_fields(fles: list, entities: list) -> None:
    """Apply per-entity ``extra_fields`` to the matching fles record (by comp UID)."""
    by_uid = {}
    for item in fles or []:
        rec = item.get("value") if isinstance(item, dict) and "tag" not in item else item
        if not isinstance(rec, list):
            continue
        uid = _record_comp_uid(rec)
        if uid is not None:
            by_uid.setdefault(uid, rec)
    for ent in entities or []:
        extras = ent.get("extra_fields") or []
        if not extras:
            continue
        rec = by_uid.get(ent.get("comp_uid"))
        if rec is not None:
            _append_extra_fields(rec, extras)


def apply_root_extra_fields(fles: list, extras: list) -> None:
    if not extras or not fles:
        return
    rec = fles[0]
    rec = rec.get("value") if isinstance(rec, dict) and "tag" not in rec else rec
    if isinstance(rec, list):
        _append_extra_fields(rec, extras)


def _cint(tag: str, v: int) -> dict:
    t, cv = dbc_codec.compact_int_typed(v)
    return _fld(tag, t, cv)


def _date_fld(tag: str, iso: str) -> dict:
    return _fld(tag, dbc_codec.TYPE_DATE, {"iso": iso, "extra": 0})


def _day_month_rec(day: int, month: int) -> list:
    # FM month in updy/dtrn is 0-indexed (0=Jan, 5=Jun, 6=Jul) or 1-indexed?
    # Observed in Cyprus: updy={dyom: 20, mont: 6} (June 20 -> 1-indexed or July 20!)
    return [_fld("dyom", dbc_codec.TYPE_U8, day), _fld("mont", dbc_codec.TYPE_U8, month)]


def _parse_mmdd(s: str):
    parts = [int(x) for x in s.split("-")]
    if len(parts) == 3:
        return parts[2], parts[1]  # day, month
    return parts[1], parts[0]      # MM-DD -> day, month


def _comp_ref(uid: int) -> list:
    db_t, db_v = dbc_codec.compact_int_typed(uid)
    return [
        _fld("comp", dbc_codec.TYPE_UID_PAIR, [uid, uid]),
        _fld("DBID", db_t, db_v),
    ]


def _build_gcfp_items(groups_cfg: list) -> list:
    items = []
    for g in (groups_cfg or []):
        if isinstance(g, dict) and "flag" in g and "tag" not in g:
            items.append(g)
            continue
        rec = [
            _cint("gpid", int(g.get("group_index", g.get("gpid", 0)))),
            _cint("goid", int(g.get("other_group_index", g.get("goid", 0)))),
        ]
        nt = g.get("number_teams", g.get("ntms"))
        if nt is not None and int(nt) > 0:
            rec.append(_cint("ntms", int(nt)))
        rec.append(_cint("nrds", int(g.get("number_rounds", g.get("nrds", 1)))))
        items.append(_litem(dbc_codec.TYPE_RECORD, rec))
    return items


def _build_avpt_record(av_cfg: dict, default_teams: int = 16, relegation_places: int = 0,
                       allow_releg: bool = True) -> list:
    """Build official ``avpt`` competition-level average points table record."""
    av_idx = int(av_cfg.get("index", av_cfg.get("index_1", 0)))
    av_years = int(av_cfg.get("years", av_cfg.get("year", 2)))
    av_type = int(av_cfg.get("type", 0))
    ftac_items = []
    if av_cfg.get("fate_actions") is not None or av_cfg.get("ftac") is not None:
        raw_ftac = av_cfg.get("fate_actions", av_cfg.get("ftac")) or []
        for fa in raw_ftac:
            if isinstance(fa, dict) and "flag" in fa and "tag" not in fa:
                ftac_items.append(fa)
            else:
                ftac_items.append(_litem(dbc_codec.TYPE_RECORD, [
                    _fld("type", dbc_codec.TYPE_U8, int(fa.get("type", 0))),
                    _cint("topp", int(fa.get("top_position", fa.get("topp", 0)))),
                    _cint("btpl", int(fa.get("bottom_position", fa.get("btpl", 0)))),
                    _cint("stag", int(fa.get("stage_index", fa.get("stag", av_idx)))),
                    _fld("srcc", dbc_codec.TYPE_BOOL, bool(fa.get("srcc", False))),
                    _fld("lfte", dbc_codec.TYPE_U8, int(fa.get("league_fate", fa.get("lfte", 4)))),
                ]))
    elif allow_releg and relegation_places > 0:
        ftac_items.append(_litem(dbc_codec.TYPE_RECORD, [
            _fld("type", dbc_codec.TYPE_U8, 0),
            _cint("topp", max(0, default_teams - relegation_places)),
            _cint("btpl", max(0, default_teams - 1)),
            _cint("stag", av_idx),
            _fld("srcc", dbc_codec.TYPE_BOOL, False),
            _fld("lfte", dbc_codec.TYPE_U8, 4),
        ]))
    rec = [
        _fld("id  ", dbc_codec.TYPE_U32, dbc_codec.fourcc_to_u32("avpt")),
        _cint("ind1", av_idx),
        _cint("year", av_years),
        _cint("type", av_type),
        _fld("ftac", dbc_codec.TYPE_LIST, ftac_items),
    ]
    if av_cfg.get("index_2") is not None:
        rec.append(_cint("ind2", int(av_cfg["index_2"])))
    if av_cfg.get("index_3") is not None:
        rec.append(_cint("ind3", int(av_cfg["index_3"])))
    return rec


def _feature_extra_afav(cfg: dict) -> dict:
    return {"tag": "AFav", "value_type": "record", "value": [
        _cint("indx", int(cfg.get("index", 0))),
        _cint("type", int(cfg.get("type", 0))),
        _cint("year", int(cfg.get("years", cfg.get("year", 2)))),
    ]}


def _feature_extra_afpp(cfg: dict, default_end: str) -> dict:
    return {"tag": "AFpp", "value_type": "record", "value": [
        _cint("indx", int(cfg.get("index", 0))),
        _date_fld("endt", cfg.get("end_date") or default_end),
        _cint("nprt", int(cfg.get("number_promoted_teams", 2))),
        _cint("CSsl", int(cfg.get("semi_final_legs", 2))),
        _cint("CSfl", int(cfg.get("final_legs", 1))),
    ]}


def _feature_extra_afoc(cfg: dict) -> dict:
    c1 = cfg.get("comp_1", cfg.get("comp1"))
    c2 = cfg.get("comp_2", cfg.get("comp2"))
    if c1 is None or c2 is None:
        raise ValueError("opening_closing requires comp_1 and comp_2")
    if not cfg.get("end_date") or not cfg.get("start_date"):
        raise ValueError("opening_closing requires end_date and start_date")
    return {"tag": "AFoc", "value_type": "record", "value": [
        _cint("indx", int(cfg.get("index", 0))),
        _fld("cmp1", dbc_codec.TYPE_RECORD, _comp_ref(fm27_db_index.resolve_uid("comp", c1))),
        _date_fld("endt", cfg["end_date"]),
        _fld("cmp2", dbc_codec.TYPE_RECORD, _comp_ref(fm27_db_index.resolve_uid("comp", c2))),
        _date_fld("stdt", cfg["start_date"]),
    ]}


def _feature_extra_afgf(cfg: dict) -> dict:
    items = []
    for g in cfg.get("groups") or []:
        items.append(_litem(dbc_codec.TYPE_RECORD, [
            _cint("gpid", int(g.get("group_index", 0))),
            _cint("goid", int(g.get("other_group_index", 0))),
            _cint("ntms", int(g.get("number_teams", 0))),
            _cint("nrds", int(g.get("number_rounds", 1))),
        ]))
    return {"tag": "AFgf", "value_type": "record", "value": [
        _cint("indx", int(cfg.get("index", 0))),
        _cint("nmmt", int(cfg.get("number_matches", 0))),
        _fld("gcfp", dbc_codec.TYPE_LIST, items),
    ]}


# Tags emitted by the structured financial spec fields below. All are comp.xml
# fields and therefore belong on the competition fles record, not a league stage.
_FIRST_CLASS_FINANCIAL_TAGS = frozenset({
    "AttV", "AttP", "AtPM", "XTvm", "XTvv", "JXml", "JXmv",
    "CSuA", "NaST", "AcQf", "AmaO",
    "MLsC", "MlsY", "MsCv", "MgaM", "MgaV", "MtaM", "MtaV",
    "PciL", "PciV", "SmSL", "SmSV", "RmSL", "RmSV",
    "D21i", "D24i", "YDhs", "spps", "agps", "dpps", "bdps",
    "donp", "dtwp", "doth",
})

_MLS_YEAR_LIST_TAGS = {
    "salary_cap": ("MLsC", "MsCv"),
    "general_allocation_money": ("MgaM", "MgaV"),
    "targeted_allocation_money": ("MtaM", "MtaV"),
    "maximum_player_cap_impact": ("PciL", "PciV"),
    "senior_minimum_salary": ("SmSL", "SmSV"),
    "reserve_minimum_salary": ("RmSL", "RmSV"),
}

_MLS_TRANSFER_PERCENTAGE_TAGS = {
    "default": "spps",
    "academy_graduates_and_reserve_contract": "agps",
    "designated_players": "dpps",
    "bought_down_designated_player": "bdps",
    "drafted_with_1_year_in_mls": "donp",
    "drafted_with_2_years_in_mls": "dtwp",
    "drafted_with_3_plus_years_in_mls": "doth",
}


def _strict_int(value, path: str, minimum: int = 0, maximum: int = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{path} must be an integer, got {value!r}")
    if value < minimum or (maximum is not None and value > maximum):
        bound = f"{minimum}..{maximum}" if maximum is not None else f">= {minimum}"
        raise ValueError(f"{path} must be {bound}, got {value!r}")
    return value


def _require_object(value, path: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{path} must be an object, got {value!r}")
    return value


def _reject_unknown_keys(cfg: dict, allowed, path: str) -> None:
    unknown = sorted(set(cfg) - set(allowed))
    if unknown:
        raise ValueError(f"{path} has unknown keys: {unknown}")


def _year_amount_items(values, amount_tag: str, path: str) -> list:
    if not isinstance(values, list):
        raise ValueError(f"{path} must be a list of {{year, amount}} objects")
    items = []
    years = set()
    for i, entry in enumerate(values):
        ep = f"{path}[{i}]"
        entry = _require_object(entry, ep)
        _reject_unknown_keys(entry, ("year", "amount"), ep)
        if "year" not in entry or "amount" not in entry:
            raise ValueError(f"{ep} requires year and amount")
        year = _strict_int(entry["year"], f"{ep}.year", 0, 9999)
        amount = _strict_int(entry["amount"], f"{ep}.amount")
        if year in years:
            raise ValueError(f"{path} has duplicate year {year}")
        years.add(year)
        items.append(_litem(dbc_codec.TYPE_RECORD, [
            _cint("MlsY", year),
            _cint(amount_tag, amount),
        ]))
    return items


def _position_amount_items(values, position_tag: str, amount_tag: str, path: str) -> list:
    if not isinstance(values, list):
        raise ValueError(f"{path} must be a list of {{position, amount}} objects")
    items = []
    positions = set()
    for i, entry in enumerate(values):
        ep = f"{path}[{i}]"
        entry = _require_object(entry, ep)
        _reject_unknown_keys(entry, ("position", "amount"), ep)
        if "position" not in entry or "amount" not in entry:
            raise ValueError(f"{ep} requires position and amount")
        position = _strict_int(entry["position"], f"{ep}.position")
        amount = _strict_int(entry["amount"], f"{ep}.amount")
        if position in positions:
            raise ValueError(f"{path} has duplicate position {position}")
        positions.add(position)
        items.append(_litem(dbc_codec.TYPE_RECORD, [
            _cint(position_tag, position),
            _cint(amount_tag, amount),
        ]))
    return items


def _competition_financial_extras(attendance_prize_money: list = None,
                                  extra_tv_money: dict = None,
                                  continental_money: dict = None,
                                  mls_rules: dict = None) -> list:
    """Validate structured comp.xml finance fields and return raw extra_fields.

    Yearly MLS amounts use MlsY plus their cash amount tag; attendance and TV
    lists use position plus cash amount. Scalars always use compact_int_typed
    through _cint/encode_raw_rule_field, including values above 32767.
    """
    extras = []
    if attendance_prize_money is not None:
        extras.append({
            "tag": "AttV", "value_type": "list",
            "value": _position_amount_items(
                attendance_prize_money, "AttP", "AtPM", "attendance_prize_money"
            ),
        })
    if extra_tv_money is not None:
        cfg = _require_object(extra_tv_money, "extra_tv_money")
        _reject_unknown_keys(cfg, ("last_year", "year_before_last"), "extra_tv_money")
        for key, list_tag, amount_tag in (
            ("last_year", "XTvm", "XTvv"),
            ("year_before_last", "JXml", "JXmv"),
        ):
            if key in cfg:
                extras.append({
                    "tag": list_tag, "value_type": "list",
                    "value": _position_amount_items(
                        cfg[key], "posn", amount_tag, f"extra_tv_money.{key}"
                    ),
                })
    if continental_money is not None:
        cfg = _require_object(continental_money, "continental_money")
        tags = {
            "support_amount": "CSuA",
            "support_allocation_type": "NaST",
            "qualification_allocation_money": "AcQf",
            "outside_playoffs_allocation_money": "AmaO",
        }
        _reject_unknown_keys(cfg, tags, "continental_money")
        for key, tag in tags.items():
            if key in cfg:
                maximum = 32767 if key == "support_allocation_type" else None
                extras.append({
                    "tag": tag,
                    "value": _strict_int(cfg[key], f"continental_money.{key}", 0, maximum),
                })
    if mls_rules is not None:
        cfg = _require_object(mls_rules, "mls_rules")
        direct_tags = {
            "young_designated_player_full_season_under_21": "D21i",
            "young_designated_player_full_season_under_24": "D24i",
            "young_designated_player_half_season": "YDhs",
        }
        _reject_unknown_keys(
            cfg, set(_MLS_YEAR_LIST_TAGS) | set(direct_tags) | {"transfer_percentages"},
            "mls_rules",
        )
        for key, (list_tag, amount_tag) in _MLS_YEAR_LIST_TAGS.items():
            if key in cfg:
                extras.append({
                    "tag": list_tag, "value_type": "list",
                    "value": _year_amount_items(cfg[key], amount_tag, f"mls_rules.{key}"),
                })
        for key, tag in direct_tags.items():
            if key in cfg:
                extras.append({
                    "tag": tag,
                    "value": _strict_int(cfg[key], f"mls_rules.{key}"),
                })
        if "transfer_percentages" in cfg:
            percentages = _require_object(cfg["transfer_percentages"], "mls_rules.transfer_percentages")
            _reject_unknown_keys(
                percentages, _MLS_TRANSFER_PERCENTAGE_TAGS, "mls_rules.transfer_percentages"
            )
            for key, tag in _MLS_TRANSFER_PERCENTAGE_TAGS.items():
                if key in percentages:
                    extras.append({
                        "tag": tag,
                        "value": _strict_int(
                            percentages[key], f"mls_rules.transfer_percentages.{key}", 0, 100
                        ),
                    })
    return extras


def _nation_ref_named(uid: int, tag: str) -> list:
    db_t, db_v = dbc_codec.compact_int_typed(int(uid))
    return [
        _fld("id  ", dbc_codec.TYPE_U32, dbc_codec.fourcc_to_u32(tag)),
        _fld("Nnat", dbc_codec.TYPE_UID_PAIR, [uid, uid]),
        _fld("DBID", db_t, db_v),
    ]


def _nation_ref(uid: int) -> list:
    return [
        _fld("id  ", dbc_codec.TYPE_U32, 0x6E617469),  # 'nati'
        _fld("Nnat", dbc_codec.TYPE_UID_PAIR, [uid, uid]),
        _fld("DBID", dbc_codec.TYPE_U64, uid),
    ]


def _stgn_ref(stgn_id: int) -> list:
    db_t, db_v = dbc_codec.compact_int_typed(stgn_id)
    return [
        _fld("stgn", dbc_codec.TYPE_UID_PAIR, [stgn_id, stgn_id]),
        _fld("DBID", db_t, db_v),
    ]


def _rel_date_rec(day: int, month: int, year: int, dyow=None) -> list:
    return [
        _fld("dyow", dbc_codec.TYPE_NULL if dyow is None else dbc_codec.TYPE_U8, dyow),
        _fld("dyom", dbc_codec.TYPE_U8, day),
        _fld("mont", dbc_codec.TYPE_U8, month),
        _fld("year", dbc_codec.TYPE_U16, year),
    ]


def _interpolate_date(start_dt: datetime.date, end_dt: datetime.date, frac: float) -> datetime.date:
    span = max(1, (end_dt - start_dt).days)
    return start_dt + datetime.timedelta(days=int(round(span * frac)))


def _to_base2000(dt: datetime.date, season_start_dt: datetime.date) -> tuple:
    """Map an actual season date to FM's base-2000 calendar (2000 or 2001)."""
    y = 2000 + (dt.year - season_start_dt.year)
    return dt.day, dt.month, y


CONTINENT_UIDS = {
    "africa": 1, "caf": 1, "非洲": 1,
    "asia": 2, "afc": 2, "亚洲": 2,
    "europe": 3, "uefa": 3, "欧洲": 3,
    "north america": 4, "concacaf": 4, "北美洲": 4, "北美": 4, "中北美": 4,
    "oceania": 5, "ofc": 5, "大洋洲": 5,
    "south america": 6, "conmebol": 6, "南美洲": 6, "南美": 6,
}

CONTINENT_NAMES = {
    1: "非洲 / Africa (1)",
    2: "亚洲 / Asia (2)",
    3: "欧洲 / Europe (3)",
    4: "北美洲 / North America (4)",
    5: "大洋洲 / Oceania (5)",
    6: "南美洲 / South America (6)",
}


def _resolve_continent_uid(val) -> int:
    if isinstance(val, int):
        return val
    s = str(val).strip()
    if s.isdigit():
        return int(s)
    key = s.lower()
    if key in CONTINENT_UIDS:
        return CONTINENT_UIDS[key]
    raise ValueError(f"无法解析大洲标识: {val!r}（支持 Africa/Asia/Europe/North America/Oceania/South America 或 1..6）")


# Verified official FM27 `srrl` tiebreaker enum IDs (from work/schema/format/rule group/enums.xml)
TIEBREAKER_ALIASES = {
    "gd": 0, "goal_difference": 0, "净胜球": 0,
    "gf": 1, "goals_for": 1, "进球数": 1, "总进球": 1,
    "wins": 2, "games_won": 2, "胜场": 2, "胜场数": 2,
    "h2h": 3, "own_match": 3, "胜负关系": 3, "相互战绩": 3,
    "away_goals": 5, "goals_for_away": 5, "客场进球": 5,
    "seeding": 6, "种子排名": 6,
    "coefficient": 7, "uefa_club_coefficient": 7, "欧战积分": 7,
    "h2h_finished": 11, "own_match_when_finished": 11,
    "h2h_away_goals": 14, "goals_for_away_own_match": 14,
    "away_wins": 16, "games_won_away": 16, "客场胜场": 16,
    "h2h_gd": 18, "goal_difference_own_match": 18, "胜负关系净胜球": 18,
    "fair_play": 20, "discipline": 20, "discipline_red_2_yellow_1": 20, "公平竞赛": 20,
    "ga": 25, "goals_against": 25, "失球数": 25,
    "h2h_gf": 29, "goals_for_own_match": 29, "胜负关系进球": 29,
    "h2h_wins": 37, "goal_won_own_match": 37, "胜负关系胜场": 37,
}


def _resolve_tiebreakers(tiebreakers) -> list:
    if not tiebreakers:
        return [3, 0, 1]
    out = []
    for tb in tiebreakers:
        if isinstance(tb, int):
            out.append(tb)
        else:
            s = str(tb).strip()
            if s.isdigit():
                out.append(int(s))
            elif s.lower() in TIEBREAKER_ALIASES:
                out.append(TIEBREAKER_ALIASES[s.lower()])
            elif s in TIEBREAKER_ALIASES:
                out.append(TIEBREAKER_ALIASES[s])
            else:
                raise ValueError(f"未知同分排名规则 tiebreaker: {tb!r}")
    return out


def _cash_rec(amount: int, currency: int = 7) -> list:
    return [_cint("cash", int(amount)), _fld("curr", dbc_codec.TYPE_U8, int(currency))]


def _team_ref(uid: int) -> list:
    db_t, db_v = dbc_codec.compact_int_typed(uid)
    return [
        _fld("Ttea", dbc_codec.TYPE_UID_PAIR, [uid, uid]),
        _fld("DBID", db_t, db_v),
    ]


def _generate_swiss_cftp(teams: int, matches: int) -> list:
    """Generate an official FM27 symmetric League Phase / Swiss `cftp` fixture table plan.

    Uses Berger 1-factorization + paired 2-factor even-cycle orientation across `matches`
    rounds so that for ANY even `teams >= 4` and even `2 <= matches <= teams - 2`:
      - Every team 1..teams plays exactly `matches` strictly distinct opponents (no self-play, no rematches).
      - Every team plays EXACTLY `matches // 2` home and `matches // 2` away matches.
      - Every pairing is strictly reciprocal: `cftp[r][a] == +b` iff `cftp[r][b] == -a`.
    Matches the exact `t001..t0NN` record structure of `comp_eur_champions_cup_2024_1454.dbc`.
    """
    n = int(teams)
    m = int(matches)
    if n < 4 or (n % 2) != 0:
        raise ValueError(f"联赛阶段/瑞士轮球队数必须为 >=4 的偶数，实际为 {n}")
    if m < 2 or (m % 2) != 0 or m >= n:
        raise ValueError(f"联赛阶段/瑞士轮场次必须为 2..{n-2} 的偶数，实际为 {m}")

    # Step 1: Build `m` edge-disjoint 1-factors (perfect matchings) via Berger circle method.
    ring = list(range(1, n))
    factors = []
    half = (n - 2) // 2
    for _ in range(m):
        adj = {}
        a, b = ring[0], n
        adj[a] = b
        adj[b] = a
        for k in range(1, half + 1):
            u, v = ring[k], ring[n - 1 - k]
            adj[u] = v
            adj[v] = u
        factors.append(adj)
        ring = [ring[-1]] + ring[:-1]

    # Step 2: Pair consecutive 1-factors (F_{2j}, F_{2j+1}). Their union is a disjoint union of
    # even cycles alternating edges from F_{2j} and F_{2j+1}. Directing each cycle consistently
    # gives every team EXACTLY 1 home and 1 away match per pair of matchdays!
    cftp_items = []
    for pair_idx in range(0, m, 2):
        f_a = factors[pair_idx]
        f_b = factors[pair_idx + 1]
        out_a = {}
        out_b = {}
        visited = set()
        for start in range(1, n + 1):
            if start in visited:
                continue
            cur = start
            use_a = True
            while True:
                visited.add(cur)
                nxt = f_a[cur] if use_a else f_b[cur]
                if use_a:
                    out_a[cur] = nxt
                    out_a[nxt] = -cur
                else:
                    out_b[cur] = nxt
                    out_b[nxt] = -cur
                cur = nxt
                use_a = not use_a
                if cur == start and use_a:
                    break
        for pairings in (out_a, out_b):
            rec_fields = [_cint(f"t{t_idx:03d}", pairings[t_idx]) for t_idx in range(1, n + 1)]
            cftp_items.append(_litem(dbc_codec.TYPE_RECORD, rec_fields))
    return cftp_items


def _build_knockout_rounds_and_fxds(teams: int, start_dt: datetime.date, end_dt: datetime.date,
                                    season_start_dt: datetime.date, subs_rule_enum: int = 67,
                                    two_legged_semis: bool = False, two_legged_quarters: bool = False,
                                    two_legged_all_except_final: bool = False,
                                    two_legged_final: bool = False,
                                    extra_time_penalties: bool = True, round_dates: list = None,
                                    final_neutral: bool = True,
                                    third_place_playoff: bool = False,
                                    entry_rounds: list = None) -> tuple:
    """Build FM27 knockout `rnds` and companion `fxds` list.

    Supports:
      - Standard power-of-2 brackets (2..128)
      - Staggered team entry rounds (`entry_rounds`: list of `{"teams": N, "new_teams": M, "legs": 1|2, "stage_name_id": int}`)
      - Two-legged QF / SF / all-except-final / final
      - Official 3rd-Place Playoff (`stnm=19`, `nrdw`/`nrdl` wired from Semi-Final as in World Cup 2026)
    """
    stgn_by_rem = {2: 20, 4: 18, 8: 17, 16: 16, 32: 6, 64: 5, 128: 4}
    mtrl_dec = 3 if extra_time_penalties else 2
    custom_rd = round_dates or []

    # Build round specs: list of dicts {ntms, nmxt, legs, stgn_id, is_final, is_third_place}
    round_specs = []
    if entry_rounds:
        alive = 0
        for er_idx, er in enumerate(entry_rounds):
            r_teams = int(er["teams"])
            r_new = int(er.get("new_teams", r_teams if er_idx == 0 else 0))
            if alive + r_new != r_teams:
                raise ValueError(
                    f"entry_rounds[{er_idx}] 队数不守恒：晋级队({alive}) + 新加入({r_new}) != 本轮总队数({r_teams})"
                )
            if r_teams < 2 or (r_teams % 2) != 0:
                raise ValueError(f"entry_rounds[{er_idx}] 本轮队数必须为 >=2 的偶数，实际为 {r_teams}")
            is_final = (r_teams == 2 and er_idx == len(entry_rounds) - 1)
            default_legs = 2 if (
                (is_final and two_legged_final)
                or (not is_final and (two_legged_all_except_final or (two_legged_semis and r_teams == 4) or (two_legged_quarters and r_teams == 8)))
            ) else 1
            r_legs = int(er.get("legs", default_legs))
            # Pick distinct stage name IDs (4=Qual, 5=Prelim, 6=1st Round, 7=2nd, 8=3rd, 9=4th, 16=R16, 17=QF, 18=SF, 20=Final)
            stgn_id = int(er["stage_name_id"]) if er.get("stage_name_id") is not None else (6 + er_idx)
            round_specs.append({
                "ntms": r_teams,
                "nmxt": r_new,
                "legs": r_legs,
                "stgn_id": stgn_id,
                "is_final": is_final,
                "is_third_place": False,
            })
            alive = r_teams // 2
        # Auto-complete remaining knockout rounds down to Final if entry_rounds stopped above 2 teams
        while alive >= 2:
            if (alive % 2) != 0:
                raise ValueError(f"entry_rounds 结束后剩余 {alive} 队，无法继续两两淘汰到决赛")
            is_final = (alive == 2)
            r_legs = 2 if (
                (is_final and two_legged_final)
                or (not is_final and (two_legged_all_except_final or (two_legged_semis and alive == 4) or (two_legged_quarters and alive == 8)))
            ) else 1
            stgn_id = stgn_by_rem.get(alive, 6 + len(round_specs))
            # Avoid duplicate stgn_id collisions with earlier entry rounds
            used_stgn = {rs["stgn_id"] for rs in round_specs}
            while stgn_id in used_stgn and stgn_id not in (17, 18, 20):
                stgn_id += 1
            round_specs.append({
                "ntms": alive,
                "nmxt": 0,
                "legs": r_legs,
                "stgn_id": stgn_id,
                "is_final": is_final,
                "is_third_place": False,
            })
            alive //= 2
    else:
        rem = int(teams)
        rem_list = []
        while rem >= 2:
            rem_list.append(rem)
            rem //= 2
        for r_idx, r_teams in enumerate(rem_list):
            is_final = (r_teams == 2)
            r_legs = 2 if (
                (is_final and two_legged_final)
                or (not is_final and (two_legged_all_except_final or (two_legged_semis and r_teams == 4) or (two_legged_quarters and r_teams == 8)))
            ) else 1
            round_specs.append({
                "ntms": r_teams,
                "nmxt": int(teams) if r_idx == 0 else 0,
                "legs": r_legs,
                "stgn_id": stgn_by_rem.get(r_teams, 6 + r_idx),
                "is_final": is_final,
                "is_third_place": False,
            })

    # Insert official 3rd-Place Playoff (stnm=19) between Semi-Final and Final when requested
    has_third = bool(third_place_playoff and len(round_specs) >= 2 and round_specs[-2]["ntms"] == 4 and round_specs[-1]["ntms"] == 2)
    if has_third:
        round_specs.insert(len(round_specs) - 1, {
            "ntms": 2,
            "nmxt": 0,
            "legs": 1,
            "stgn_id": 19,  # Third Place Playoff (official World Cup 2026)
            "is_final": False,
            "is_third_place": True,
        })

    num_r = len(round_specs)
    rounds = []
    fxds = []
    prev_stgn = None
    final_dt_ref = None
    for r_idx, rs in enumerate(round_specs):
        r_teams = rs["ntms"]
        r_new = rs["nmxt"]
        legs = rs["legs"]
        stgn_id = rs["stgn_id"]
        is_final = rs["is_final"]
        is_third = rs["is_third_place"]

        if r_idx < len(custom_rd):
            entry = custom_rd[r_idx]
            if isinstance(entry, list) and len(entry) >= 2:
                r1_dt = datetime.date.fromisoformat(entry[0])
                r_dt = datetime.date.fromisoformat(entry[1])
            else:
                r_dt = datetime.date.fromisoformat(entry if isinstance(entry, str) else entry[0])
                r1_dt = r_dt - datetime.timedelta(days=7)
        else:
            if is_third:
                # Schedule 3rd-place playoff 1 day before Final
                final_dt_ref = _interpolate_date(start_dt, end_dt, (num_r) / (num_r + 0.35))
                r_dt = final_dt_ref - datetime.timedelta(days=1)
                r1_dt = r_dt
            elif is_final and final_dt_ref is not None:
                r_dt = final_dt_ref
                r1_dt = r_dt - datetime.timedelta(days=7)
            else:
                frac = (r_idx + 1) / (num_r + 0.35)
                r_dt = _interpolate_date(start_dt, end_dt, frac)
                gap = max(3, min(7, max(1, (end_dt - start_dt).days // max(1, num_r * 2))))
                r1_dt = r_dt - datetime.timedelta(days=gap)
        rd_d, rd_m, rd_y = _to_base2000(r_dt, season_start_dt)

        if prev_stgn is None:
            draw_dt = (r1_dt if legs == 2 else r_dt) - datetime.timedelta(days=3)
            dd_d, dd_m, dd_y = _to_base2000(draw_dt, season_start_dt)
            drdt = [
                _fld("time", dbc_codec.TYPE_U16, 1200),
                _fld("dyow", dbc_codec.TYPE_U8, (draw_dt.isoweekday() % 7) + 1),
                _fld("dyom", dbc_codec.TYPE_U8, dd_d),
                _fld("mont", dbc_codec.TYPE_U8, dd_m),
                _fld("year", dbc_codec.TYPE_U16, dd_y),
            ]
        else:
            drdt = [
                _fld("pvrn", dbc_codec.TYPE_RECORD, _stgn_ref(prev_stgn)),
                _fld("dyof", dbc_codec.TYPE_U8, 1),
                _fld("time", dbc_codec.TYPE_U16, 1200),
            ]

        if legs == 2:
            date_rec = [
                _fld("mtrl", dbc_codec.TYPE_U8, 0),
                _cint("mnsn", stgn_id),
                _fld("sbsn", dbc_codec.TYPE_U8, 3),
            ]
            dat2_rec = [
                _fld("mtrl", dbc_codec.TYPE_U8, mtrl_dec),
                _cint("mnsn", stgn_id),
                _fld("sbsn", dbc_codec.TYPE_U8, 4),
            ]
            r1_d, r1_m, r1_y = _to_base2000(r1_dt, season_start_dt)
            fxds.append(_litem(dbc_codec.TYPE_RECORD, [
                _fld("time", dbc_codec.TYPE_U16, 1900),
                _fld("strl", dbc_codec.TYPE_U8, 1),
                _fld("hidl", dbc_codec.TYPE_U8, 100),
                _fld("lwdl", dbc_codec.TYPE_U8, 100),
                _fld("dyow", dbc_codec.TYPE_U8, (r1_dt.isoweekday() % 7) + 1),
                _fld("dyom", dbc_codec.TYPE_U8, r1_d),
                _fld("mont", dbc_codec.TYPE_U8, r1_m),
                _fld("year", dbc_codec.TYPE_U16, r1_y),
                _cint("mnsn", stgn_id),
                _fld("sbsn", dbc_codec.TYPE_U8, 3),
            ]))
            fxds.append(_litem(dbc_codec.TYPE_RECORD, [
                _fld("time", dbc_codec.TYPE_U16, 1900),
                _fld("strl", dbc_codec.TYPE_U8, 1),
                _fld("hidl", dbc_codec.TYPE_U8, 100),
                _fld("lwdl", dbc_codec.TYPE_U8, 100),
                _fld("dyow", dbc_codec.TYPE_U8, (r_dt.isoweekday() % 7) + 1),
                _fld("dyom", dbc_codec.TYPE_U8, rd_d),
                _fld("mont", dbc_codec.TYPE_U8, rd_m),
                _fld("year", dbc_codec.TYPE_U16, rd_y),
                _cint("mnsn", stgn_id),
                _fld("sbsn", dbc_codec.TYPE_U8, 4),
            ]))
        else:
            date_rec = [
                _fld("mtrl", dbc_codec.TYPE_U8, mtrl_dec),
                _cint("mnsn", stgn_id),
            ]
            dat2_rec = None
            fxds.append(_litem(dbc_codec.TYPE_RECORD, [
                _fld("time", dbc_codec.TYPE_U16, 1900),
                _fld("strl", dbc_codec.TYPE_U8, 1),
                _fld("hidl", dbc_codec.TYPE_U8, 100),
                _fld("lwdl", dbc_codec.TYPE_U8, 100),
                _cint("mnsn", stgn_id),
                _fld("dyow", dbc_codec.TYPE_U8, (r_dt.isoweekday() % 7) + 1),
                _fld("dyom", dbc_codec.TYPE_U8, rd_d),
                _fld("mont", dbc_codec.TYPE_U8, rd_m),
                _fld("year", dbc_codec.TYPE_U16, rd_y),
            ]))

        rnd_fields = [
            _fld("stnm", dbc_codec.TYPE_RECORD, _stgn_ref(stgn_id)),
            _cint("ntms", r_teams),
            _cint("nmmt", r_teams // 2),
            _fld("drdt", dbc_codec.TYPE_RECORD, drdt),
            _fld("date", dbc_codec.TYPE_RECORD, date_rec),
            _cint("nmxt", r_new),
            _cint("nmlg", legs),
            _fld("strl", dbc_codec.TYPE_U8, 2 if ((is_final or is_third) and final_neutral) else 1),
            _cint("subr", subs_rule_enum),
            _fld("nmrp", dbc_codec.TYPE_U8, 0),
        ]
        if dat2_rec is not None:
            rnd_fields.append(_fld("dat2", dbc_codec.TYPE_RECORD, dat2_rec))
        # Official World Cup 2026 next-round routing (`nrdw`/`nrdl`) & rankings (`wrnk`/`lrnk`) for 3rd-place playoff
        if has_third:
            sf_idx = num_r - 3
            third_idx = num_r - 2
            final_idx = num_r - 1
            if r_idx == sf_idx:
                rnd_fields.extend([
                    _cint("nrdw", final_idx),
                    _cint("nrdl", third_idx),
                    _fld("wrnk", dbc_codec.TYPE_RECORD, [_cint("crk ", 0), _cint("hgrk", 0), _cint("lwrk", 1)]),
                    _fld("lrnk", dbc_codec.TYPE_RECORD, [_cint("crk ", 2), _cint("hgrk", 2), _cint("lwrk", 3)]),
                ])
            elif r_idx == third_idx:
                rnd_fields.extend([
                    _cint("nrdw", -1),
                    _cint("nrdl", -1),
                    _fld("wrnk", dbc_codec.TYPE_RECORD, [_cint("crk ", 2)]),
                    _fld("lrnk", dbc_codec.TYPE_RECORD, [_cint("crk ", 3)]),
                ])
            elif r_idx == final_idx:
                rnd_fields.extend([
                    _cint("nrdw", -1),
                    _cint("nrdl", -1),
                    _fld("wrnk", dbc_codec.TYPE_RECORD, [_cint("crk ", 0)]),
                    _fld("lrnk", dbc_codec.TYPE_RECORD, [_cint("crk ", 1)]),
                ])
        rounds.append(_litem(dbc_codec.TYPE_RECORD, rnd_fields))
        if not is_third:
            prev_stgn = stgn_id
    return rounds, fxds, (round_specs[0]["stgn_id"] if round_specs else 20)


class LeagueRuleBuilder:
    """Build FM27 Nation League & Cup Rules (verified Cyprus/India/Greece Advanced `fles` + `rlgr` layout).

    Supports:
      - Multi-tier pyramid leagues (with team counts, rounds, promotion/relegation,
        championship/relegation split groups carrying points over, promotion playoffs,
        playable regional sub-divisions `chdc`, tiebreakers, prize money)
      - Domestic knockout cups & Super Cups (auto-wired to active divisions, power-of-2 rounds,
        1- or 2-legged semifinals, extra time & penalties, concrete fixture dates `fxds`)
      - Fixture & Squad rules (`sqsr` / `snrp`: max foreign match/starting11/squad,
        min U21 match/starting11, min homegrown, max registered squad size)
      - Transfer windows (`trwi`), winter breaks (`ifdr`), reserve leagues (`rsvl`), discipline (`dsrl`)
      - Calendar-year (e.g. China Mar-Nov) AND cross-year (e.g. Europe Aug-May) seasons
    """

    STAGE_ID_LEAG = 0x6C656167  # 'leag' = 1818583399
    STAGE_ID_PLUP = 0x706C7570  # 'plup' = 1886548076
    STAGE_ID_PLDN = 0x706C646E  # 'pldn' = 1919709292
    STAGE_ID_CHPL = 0x6368706C  # 'chpl' = 1667788908
    STAGE_ID_RELE = 0x72656C65  # 'rele' = 1919249509 (official Bundesliga relegation playoff stage ID)
    STAGE_ID_GRPU = 0x67727075  # 'grpu' = 1735553141
    STAGE_ID_CUP  = 0x63757020  # 'cup ' = 1668640800

    def __init__(self, title: str, nation, author: str = "FM27AI", description: str = "",
                 season_start: str = "2026-08-10", season_end: str = "2027-05-20",
                 season_update_day: str = "06-20", edit_date: str = None,
                 verified_versions: list = None):
        self.title = title
        self.author = author
        self.description = description or title
        self.nation_uid = fm27_db_index.resolve_uid("nation", nation)
        self.season_start = season_start
        self.season_end = season_end
        self.start_dt = datetime.date.fromisoformat(season_start)
        self.end_dt = datetime.date.fromisoformat(season_end)
        self.is_cross_year = self.end_dt.year > self.start_dt.year
        self.update_day, self.update_month = _parse_mmdd(season_update_day)
        self.edit_date = edit_date or datetime.date.today().isoformat()
        self.verified_versions = verified_versions if verified_versions is not None else ["27.0.0"]

        self.divisions = []
        self.inactive_divisions = []
        self.cups = []
        self.super_cups = []
        self.advanced_comps = []
        self.transfer_windows = []
        self.ignored_dates = []
        self.reserve_leagues = None  # e.g. {"reserve_type": 6, "enabled": True}
        self.transfer_rules = {}
        self.loan_rules = None
        self.work_permit_rules = None
        self.preseason_preparation_days = None
        self.preseason_max_days_for_friendlies = None
        self.late_preseason_preparation_days = None
        self.start_date_rules = None
        self.game_start_dates = []
        self.fixture_rules = []
        self.advanced_overrides = []
        self.root_extra_fields = []
        self.discipline = {"yellow_limit": 5, "yellow_ban": 1, "red_ban": 1}
        self.db_patch = dbc_codec.PatchBuilder(
            title=title, author=author, description=self.description, edit_date=self.edit_date
        )

    def add_transfer_window(self, start_mmdd: str, end_mmdd: str, deadline_day: bool = False,
                            window_type: int = 1, min_level: int = None, max_level: int = None,
                            squad_selection_window: bool = None, start_year: int = None,
                            extra_fields: list = None):
        self.transfer_windows.append({
            "start": start_mmdd,
            "end": end_mmdd,
            "deadline_day": deadline_day,
            "window_type": window_type,
            "min_level": min_level,
            "max_level": max_level,
            "squad_selection_window": squad_selection_window,
            "start_year": start_year,
            "extra_fields": list(extra_fields or []),
        })

    def add_ignored_date_range(self, start_mmdd: str, end_mmdd: str, match_type: int = 1):
        """Block domestic matches during winter breaks / holidays (ifdr).
        match_type: 1=All Competitive Domestic Matches (allows winter friendlies!), 6=All Matches.
        """
        self.ignored_dates.append({"start": start_mmdd, "end": end_mmdd, "type": match_type})

    def add_advanced_comp(self, comp=None, **kwargs):
        """Register an arbitrary multi-stage Advanced Competition (`fles` entry)."""
        cfg = dict(kwargs)
        if comp is not None:
            cfg["comp"] = comp
        if cfg.get("comp") is None and cfg.get("comp_uid") is None:
            raise ValueError("advanced_comps entry requires 'comp'")
        cfg["comp_uid"] = int(
            cfg["comp_uid"] if cfg.get("comp_uid") is not None
            else fm27_db_index.resolve_uid("comp", cfg["comp"])
        )
        self.advanced_comps.append(cfg)

    def _build_advanced_comp_record(self, ac: dict, dtrn: list, div_fxri: dict) -> list:
        cid = ac["comp_uid"]
        is_parent = bool(ac.get("child_comps"))
        ftye = int(ac.get("ftye", 3 if is_parent else 1))
        ctype = int(ac.get("type", ac.get("comp_type", 1)))
        fields = [
            _fld("ftye", dbc_codec.TYPE_U8, ftye),
            _fld("Bran", dbc_codec.TYPE_U8, int(ac.get("branch", 0))),
            _fld("vers", dbc_codec.TYPE_U16, int(ac.get("vers", 999))),
            _fld("type", dbc_codec.TYPE_U8, ctype),
            _fld("year", dbc_codec.TYPE_U16, int(ac.get("year", 2000))),
            _fld("ygap", dbc_codec.TYPE_U8, int(ac.get("year_interval", ac.get("ygap", 1)))),
            _fld("bsyr", dbc_codec.TYPE_U16, int(ac.get("base_year", ac.get("bsyr", 2000)))),
            _fld("dcin", dbc_codec.TYPE_U8, int(ac.get("dcin", 0))),
            _fld("dtrn", dbc_codec.TYPE_RECORD, dtrn),
            _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(cid)),
            _fld("inac", dbc_codec.TYPE_BOOL, bool(ac.get("inactive", False))),
        ]
        if ac.get("level") is not None:
            fields.append(_cint("levl", int(ac["level"])))
        fxri_val = ac.get("fixture_rule_index", div_fxri.get(cid))
        if fxri_val is not None:
            fxri_i = int(fxri_val)
            fields.append(_fld("fxri", dbc_codec.TYPE_U8, 255) if fxri_i < 0 else _cint("fxri", fxri_i))
        elif ctype == 1:
            fields.append(_fld("fxri", dbc_codec.TYPE_U8, 0))
        if is_parent:
            chdc_items = [
                _litem(dbc_codec.TYPE_RECORD, [
                    _fld("comp", dbc_codec.TYPE_UID_PAIR, [
                        fm27_db_index.resolve_uid("comp", cc),
                        fm27_db_index.resolve_uid("comp", cc),
                    ])
                ])
                for cc in ac["child_comps"]
            ]
            fields.append(_fld("chdc", dbc_codec.TYPE_LIST, chdc_items))

        extra_fxds = []
        comp_start = datetime.date.fromisoformat(ac.get("start_date") or self.season_start)
        comp_end = datetime.date.fromisoformat(ac.get("end_date") or self.season_end)
        stgs_raw = list(ac.get("stages") or [])
        stage_id_by_idx = {}
        stage_name_by_idx = {}
        for si, stg in enumerate(stgs_raw):
            idx_k = int(stg.get("index", si))
            rsid = stg.get("stage_id", stg.get("id", "leag"))
            if isinstance(rsid, str) and len(rsid) == 4 and not rsid.lstrip("-").isdigit():
                stage_id_by_idx[idx_k] = (dbc_codec.fourcc_to_u32(rsid), rsid)
            else:
                su32 = int(rsid)
                stage_id_by_idx[idx_k] = (su32, dbc_codec.u32_to_fourcc(su32) if su32 > 255 else "")
            if stg.get("stage_name_id") is not None:
                stage_name_by_idx[idx_k] = int(stg["stage_name_id"])
            elif stage_id_by_idx[idx_k][1] in ("chpl", "plup"):
                stage_name_by_idx[idx_k] = 117
            elif stage_id_by_idx[idx_k][1] == "pldn":
                stage_name_by_idx[idx_k] = 118
        stages = []
        for s_idx, stg in enumerate(stgs_raw):
            stages.append(self._build_advanced_stage_rec(
                s_idx, stg, comp_start, comp_end, extra_fxds, stage_id_by_idx, stage_name_by_idx
            ))
        fields.append(_fld("stgs", dbc_codec.TYPE_LIST, stages))
        if ctype == 1:
            fields.append(_fld("ilgf", dbc_codec.TYPE_BOOL, bool(ac.get("ilgf", False))))

        all_fxds = list(extra_fxds)
        for fd in (ac.get("fixture_dates") or []):
            all_fxds.append(_litem(dbc_codec.TYPE_RECORD, _encode_tlv_record_dict(fd)) if isinstance(fd, dict) else fd)
        if all_fxds:
            fields.append(_fld("fxds", dbc_codec.TYPE_LIST, all_fxds))

        if ac.get("average_points") is not None:
            av = ac["average_points"]
            fields.append(_build_avpt_record(av, default_teams=int(ac.get("teams", 16))))

        if ac.get("extra_fields"):
            _append_extra_fields(fields, ac["extra_fields"])
        return fields

    def _build_advanced_stage_rec(self, s_idx: int, stg: dict, comp_start: datetime.date,
                                  comp_end: datetime.date, extra_fxds: list,
                                  stage_id_by_idx: dict = None, stage_name_by_idx: dict = None) -> dict:
        stage_id_by_idx = stage_id_by_idx or {}
        stage_name_by_idx = stage_name_by_idx or {}
        raw_sid = stg.get("stage_id", stg.get("id", "leag"))
        if isinstance(raw_sid, str) and len(raw_sid) == 4 and not raw_sid.lstrip("-").isdigit():
            sid_u32 = dbc_codec.fourcc_to_u32(raw_sid)
            sid_str = raw_sid
        else:
            sid_u32 = int(raw_sid)
            sid_str = dbc_codec.u32_to_fourcc(sid_u32) if sid_u32 > 255 else ""

        default_stype = 1 if sid_str == "leag" else (2 if sid_str == "grpu" else (8 if sid_str == "avgr" else 0))
        stype = int(stg.get("type", default_stype))
        idx_val = int(stg.get("index", s_idx))
        sf = [
            _fld("id  ", dbc_codec.TYPE_U32, sid_u32),
            _cint("indx", idx_val),
            _fld("type", dbc_codec.TYPE_U8, stype),
        ]
        stnm_id = stg.get("stage_name_id", stage_name_by_idx.get(idx_val))
        if stnm_id is None and stype == 8:
            stnm_id = 225
        if stnm_id is not None:
            sf.append(_fld("stnm", dbc_codec.TYPE_RECORD, _stgn_ref(int(stnm_id))))
        elif stg.get("name") is not None:
            if isinstance(stg["name"], int):
                sf.append(_fld("stnm", dbc_codec.TYPE_RECORD, _stgn_ref(int(stg["name"]))))
            else:
                sf.append(_fld("titl", dbc_codec.TYPE_STRING, str(stg["name"])))
        if stg.get("teams") is not None:
            sf.append(_cint("ntms", int(stg["teams"])))
        if stg.get("rounds_count") is not None:
            sf.append(_cint("nrds", int(stg["rounds_count"])))
        if stg.get("points_win") is not None:
            sf.append(_cint("pwin", int(stg["points_win"])))
        if stg.get("points_draw") is not None:
            sf.append(_cint("pdrw", int(stg["points_draw"])))
        if stg.get("points_loss") is not None:
            sf.append(_cint("pdef", int(stg["points_loss"])))
        if stg.get("tv_type") is not None:
            sf.append(_cint("tvty", int(stg["tv_type"])))
        elif stype == 1:
            sf.append(_fld("tvty", dbc_codec.TYPE_U8, 2))
        if stg.get("tiebreakers") is not None:
            sf.append(_fld("sort", dbc_codec.TYPE_LIST, [
                _litem(dbc_codec.TYPE_U8, s) for s in _resolve_tiebreakers(stg["tiebreakers"])
            ]))
        if stype in (1, 2):
            sf.append(_fld("prio", dbc_codec.TYPE_U8, int(stg.get("priority", 2))))
            sf.append(_cint("subr", int(stg.get("subs_rule_enum", 67))))
            sf.append(_fld("fxor", dbc_codec.TYPE_U8, int(stg.get("fixture_order", 1))))
            sf.append(_fld("edtv", dbc_codec.TYPE_U8, 1))
            sf.append(_fld("ttac", dbc_codec.TYPE_BOOL, bool(stg.get("ttac", True))))
        if stype == 2:
            ngps_v = stg.get("num_groups", stg.get("ngps"))
            if ngps_v is not None:
                sf.append(_cint("ngps", int(ngps_v)))
            sf.append(_fld("gnty", dbc_codec.TYPE_U8, int(stg.get("group_types", stg.get("gnty", 0)))))
            sf.append(_fld("grrl", dbc_codec.TYPE_U8, int(stg.get("group_rules", stg.get("grrl", 0)))))
            nmmt_v = stg.get("number_matches", stg.get("nmmt"))
            if nmmt_v is not None:
                sf.append(_cint("nmmt", int(nmmt_v)))
            gcfp_src = stg.get("group_custom_fixture_plan", stg.get("gcfp"))
            if gcfp_src is not None:
                sf.append(_fld("gcfp", dbc_codec.TYPE_LIST, _build_gcfp_items(gcfp_src)))
        if stype == 8 and stg.get("stage_flags", stg.get("stfl")) is None:
            sf.append(_fld("stfl", dbc_codec.TYPE_I32, 1))

        def _stage_rec_item(raw_d: dict, remapper):
            if "tag" not in raw_d and "flag" in raw_d and "type" in raw_d and "value" in raw_d:
                return raw_d
            rec = remapper(raw_d)
            if raw_d.get("extra_fields"):
                _append_extra_fields(rec, raw_d["extra_fields"])
            return _litem(dbc_codec.TYPE_RECORD, rec)

        tems_src = stg.get("team_sources") if "team_sources" in stg else stg.get("tems")
        if tems_src is not None:
            def _map_tem(d):
                tid = int(d.get("id", d.get("type", 1)))
                r = [_cint("id  ", tid)]
                if d.get("comp") is not None:
                    r.append(_fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(fm27_db_index.resolve_uid("comp", d["comp"]))))
                ref_sid = None
                if d.get("stage_id") is not None:
                    sv = d["stage_id"]
                    ref_sid = dbc_codec.fourcc_to_u32(sv) if isinstance(sv, str) and len(sv) == 4 else int(sv)
                elif d.get("stage_index") is not None and int(d["stage_index"]) in stage_id_by_idx:
                    ref_sid = stage_id_by_idx[int(d["stage_index"])][0]
                if tid in (2, 15) and ref_sid is not None:
                    r.append(_fld("stag", dbc_codec.TYPE_U32, ref_sid))
                    nmsn_id = d.get("stage_name_id", d.get("nmsn", stnm_id or 117))
                    r.append(_fld("nmsn", dbc_codec.TYPE_RECORD, _stgn_ref(int(nmsn_id))))
                    r.append(_fld("rvtm", dbc_codec.TYPE_BOOL, bool(d.get("reverse_teams", False))))
                    r.append(_fld("semt", dbc_codec.TYPE_U8, int(d.get("team_pool_sort_method", 2))))
                for k, tag in (
                    ("stage_rank", "strk"), ("seeding", "seed"),
                    ("max_teams", "mxte"), ("min_teams", "mnte"),
                    ("top_position", "topp"), ("bottom_position", "btpl"), ("index", "indx"),
                ):
                    if d.get(k) is not None:
                        r.append(_cint(tag, int(d[k])))
                return r
            sf.append(_fld("tems", dbc_codec.TYPE_LIST, [_stage_rec_item(d, _map_tem) for d in tems_src]))

        strq_src = stg.get("requirements") if "requirements" in stg else stg.get("strq")
        if strq_src is not None:
            def _map_req(d):
                r = [_fld("pref", dbc_codec.TYPE_BOOL, bool(d.get("pref", False)))]
                req_sid = None
                if d.get("stage_id") is not None:
                    sidv = d["stage_id"]
                    req_sid = dbc_codec.fourcc_to_u32(sidv) if isinstance(sidv, str) and len(sidv) == 4 else int(sidv)
                else:
                    sref = d.get("stage_index", d.get("stgi"))
                    if sref is not None and int(sref) in stage_id_by_idx:
                        req_sid = stage_id_by_idx[int(sref)][0]
                if req_sid is not None:
                    r.append(_fld("stag", dbc_codec.TYPE_U32, req_sid))
                if d.get("comp") is not None:
                    r.append(_fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(fm27_db_index.resolve_uid("comp", d["comp"]))))
                return r
            sf.append(_fld("strq", dbc_codec.TYPE_LIST, [_stage_rec_item(d, _map_req) for d in strq_src]))

        sche_src = stg.get("schedule") if "schedule" in stg else stg.get("sche")
        if sche_src is not None:
            sche_list = sche_src if isinstance(sche_src, list) else [sche_src]
            def _map_sche(d):
                r = []
                sd = datetime.date.fromisoformat(d.get("start_date") or comp_start.isoformat())
                ed = datetime.date.fromisoformat(d.get("end_date") or comp_end.isoformat())
                s_d, s_m, s_y = _to_base2000(sd, self.start_dt)
                e_d, e_m, e_y = _to_base2000(ed, self.start_dt)
                r.append(_fld("stdt", dbc_codec.TYPE_RECORD, _rel_date_rec(s_d, s_m, s_y, dyow=d.get("start_day_of_week"))))
                r.append(_fld("endt", dbc_codec.TYPE_RECORD, _rel_date_rec(e_d, e_m, e_y, dyow=d.get("end_day_of_week"))))
                chcl_v = d.get("check_clashes", 3)
                r.append(_fld("chcl", dbc_codec.TYPE_U8, 3 if isinstance(chcl_v, bool) else int(chcl_v)))
                mds = d.get("match_days") or [{"day": 7, "time": int(d.get("time", 1500))}]
                r.append(_fld("mtdy", dbc_codec.TYPE_LIST, [
                    _litem(dbc_codec.TYPE_RECORD, [
                        _fld("dyow", dbc_codec.TYPE_U8, int(md.get("day", md.get("dyow", 7)))),
                        _fld("time", dbc_codec.TYPE_U16, int(md.get("time", 1500))),
                    ]) for md in mds
                ]))
                return r
            sf.append(_fld("sche", dbc_codec.TYPE_LIST, [_stage_rec_item(d, _map_sche) for d in sche_list]))

        qurl_src = stg.get("qualification_rules") if "qualification_rules" in stg else stg.get("qurl")
        if qurl_src is not None:
            def _map_qurl(d):
                dst_idx = d.get("fate_stage", d.get("next_stage", d.get("to_stage_index", d.get("stgi"))))
                nmsn_id = d.get("stage_name_id", d.get("nmsn"))
                if nmsn_id is None and dst_idx is not None and int(dst_idx) in stage_name_by_idx:
                    nmsn_id = stage_name_by_idx[int(dst_idx)]
                r = []
                if nmsn_id is not None:
                    r.append(_fld("nmsn", dbc_codec.TYPE_RECORD, _stgn_ref(int(nmsn_id))))
                elif d.get("id", d.get("fate")) is not None:
                    r.append(_cint("id  ", int(d.get("id", d.get("fate")))))
                for k, tag in (("top_position", "topp"), ("bottom_position", "btpl"), ("number_teams", "nrpl"), ("seed", "seed")):
                    if d.get(k) is not None:
                        r.append(_cint(tag, int(d[k])))
                if dst_idx is not None:
                    r.append(_cint("stag", int(dst_idx)))
                if d.get("comp") is not None:
                    r.append(_fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(fm27_db_index.resolve_uid("comp", d["comp"]))))
                return r
            sf.append(_fld("qurl", dbc_codec.TYPE_LIST, [_stage_rec_item(d, _map_qurl) for d in qurl_src]))

        rank_src = stg.get("ranking_rules") if "ranking_rules" in stg else stg.get("rank")
        if rank_src is not None:
            sf.append(_fld("rank", dbc_codec.TYPE_LIST, [
                _litem(dbc_codec.TYPE_RECORD, _encode_tlv_record_dict(d))
                if isinstance(d, dict) and "flag" not in d else d
                for d in rank_src
            ]))
        elif stype == 1 and stg.get("teams"):
            sf.append(_fld("rank", dbc_codec.TYPE_LIST, [
                _litem(dbc_codec.TYPE_RECORD, [_cint("team", pos), _cint("crk ", pos)])
                for pos in range(int(stg["teams"]))
            ]))
        elif stype == 2 and stg.get("teams"):
            ng = max(1, int(stg.get("num_groups", stg.get("ngps", 2))))
            g_sz = max(2, int(stg["teams"]) // ng)
            sf.append(_fld("rank", dbc_codec.TYPE_LIST, [
                _litem(dbc_codec.TYPE_RECORD, [_cint("team", pos), _cint("crk ", pos)])
                for pos in range(g_sz)
            ]))

        for key, tag in (("ranking_level_info", "rkli"), ("cup_tie_mapping", "ctmp")):
            src = stg.get(key) if key in stg else stg.get(tag)
            if src is not None:
                sf.append(_fld(tag, dbc_codec.TYPE_LIST, [
                    _litem(dbc_codec.TYPE_RECORD, _encode_tlv_record_dict(d))
                    if isinstance(d, dict) and "flag" not in d else d
                    for d in src
                ]))

        ftac_src = stg.get("stage_fates") if "stage_fates" in stg else stg.get("ftac")
        if ftac_src is not None:
            def _map_ftac(d):
                r = [_cint("type", int(d.get("type", 0)))]
                if d.get("stage_name_id") is not None:
                    r.append(_fld("stnm", dbc_codec.TYPE_RECORD, _stgn_ref(int(d["stage_name_id"]))))
                for k, tag in (("team", "team"), ("league_fate", "lfte"), ("top_position", "topp"), ("bottom_position", "btpl"), ("fate", "id  ")):
                    if d.get(k) is not None:
                        r.append(_cint(tag, int(d[k])))
                if d.get("set_on_reserve") is not None or d.get("srcc") is not None:
                    r.append(_fld("srcc", dbc_codec.TYPE_BOOL, bool(d.get("srcc", d.get("set_on_reserve")))))
                if d.get("stage_id") is not None:
                    sv = d["stage_id"]
                    r.append(_fld("stag", dbc_codec.TYPE_U32, dbc_codec.fourcc_to_u32(sv) if isinstance(sv, str) and len(sv) == 4 else int(sv)))
                elif d.get("stage_index") is not None and int(d["stage_index"]) in stage_id_by_idx:
                    r.append(_fld("stag", dbc_codec.TYPE_U32, stage_id_by_idx[int(d["stage_index"])][0]))
                if d.get("next_stage") is not None:
                    r.append(_cint("stgi", int(d["next_stage"])))
                if d.get("comp") is not None:
                    r.append(_fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(fm27_db_index.resolve_uid("comp", d["comp"]))))
                return r
            sf.append(_fld("ftac", dbc_codec.TYPE_LIST, [_stage_rec_item(d, _map_ftac) for d in ftac_src]))

        srnd_src = stg.get("round_defaults") if "round_defaults" in stg else stg.get("srnd")
        if srnd_src is not None:
            if isinstance(srnd_src, list):
                sf.append(_fld("srnd", dbc_codec.TYPE_RECORD, srnd_src))
            else:
                sr = [
                    _cint("subr", int(srnd_src.get("subs_rule_enum", srnd_src.get("subr", 67)))),
                    _cint("prio", int(srnd_src.get("priority", srnd_src.get("prio", 4)))),
                ]
                if srnd_src.get("extra_fields"):
                    _append_extra_fields(sr, srnd_src["extra_fields"])
                sf.append(_fld("srnd", dbc_codec.TYPE_RECORD, sr))
        elif stg.get("knockout"):
            sf.append(_fld("srnd", dbc_codec.TYPE_RECORD, [
                _cint("subr", int(stg["knockout"].get("subs_rule_enum", 67))),
                _fld("prio", dbc_codec.TYPE_U8, 4),
            ]))

        if stg.get("knockout"):
            ko = stg["knockout"]
            k_start = datetime.date.fromisoformat(ko.get("start_date") or comp_start.isoformat())
            k_end = datetime.date.fromisoformat(ko.get("end_date") or comp_end.isoformat())
            rnds, k_fxds, _ = _build_knockout_rounds_and_fxds(
                teams=int(ko.get("teams", stg.get("teams", 4))),
                start_dt=k_start,
                end_dt=k_end,
                season_start_dt=self.start_dt,
                subs_rule_enum=int(ko.get("subs_rule_enum", 67)),
                two_legged_semis=bool(ko.get("two_legged_semis", False)),
                two_legged_quarters=bool(ko.get("two_legged_quarters", False)),
                two_legged_all_except_final=bool(ko.get("two_legged_all_except_final", False)),
                two_legged_final=bool(ko.get("two_legged_final", False)),
                extra_time_penalties=bool(ko.get("extra_time_penalties", True)),
                round_dates=ko.get("round_dates"),
                final_neutral=bool(ko.get("final_neutral", True)),
                third_place_playoff=bool(ko.get("third_place_playoff", False)),
                entry_rounds=ko.get("entry_rounds"),
            )
            sf.append(_fld("rnds", dbc_codec.TYPE_LIST, rnds))
            extra_fxds.extend(k_fxds)
        elif stg.get("rounds") is not None or stg.get("rnds") is not None:
            rnds_src = stg.get("rounds") if "rounds" in stg else stg.get("rnds")
            sf.append(_fld("rnds", dbc_codec.TYPE_LIST, [
                _litem(dbc_codec.TYPE_RECORD, _encode_tlv_record_dict(d))
                if isinstance(d, dict) and "flag" not in d else d
                for d in rnds_src
            ]))

        for key, tag in (("relegation_rules", "relr"), ("promotion_rules", "prmr")):
            val = stg.get(key) if key in stg else stg.get(tag)
            if val is not None:
                sf.append(_fld(tag, dbc_codec.TYPE_RECORD, _encode_tlv_record_dict(val) if isinstance(val, dict) else val))

        przm_src = stg.get("prize_money") if "prize_money" in stg else stg.get("przm")
        if przm_src is not None:
            przm_items = []
            for pi, p in enumerate(przm_src):
                if isinstance(p, dict) and "flag" not in p:
                    pos = p.get("position", pi)
                    amt = p.get("amount", p.get("cash", 0))
                    curr = p.get("currency", 7)
                    przm_items.append(_litem(dbc_codec.TYPE_RECORD, [
                        _cint("posn", int(pos)), _cint("cash", int(amt)), _fld("curr", dbc_codec.TYPE_U8, int(curr)),
                    ]))
                elif isinstance(p, int):
                    przm_items.append(_litem(dbc_codec.TYPE_RECORD, [
                        _cint("posn", pi), _cint("cash", p), _fld("curr", dbc_codec.TYPE_U8, 7),
                    ]))
                else:
                    przm_items.append(p)
            sf.append(_fld("przm", dbc_codec.TYPE_LIST, przm_items))

        if stg.get("extra_fields"):
            _append_extra_fields(sf, stg["extra_fields"])
        return _litem(dbc_codec.TYPE_RECORD, sf)

    def add_super_cup(self, comp, league_comp, main_cup_comp, date_mmdd: str = "08-01",
                      extra_time_penalties: bool = True, subs_rule_enum: int = 67,
                      extra_fields: list = None):
        self.super_cups.append({
            "comp_uid": fm27_db_index.resolve_uid("comp", comp),
            "league_uid": fm27_db_index.resolve_uid("comp", league_comp),
            "cup_uid": fm27_db_index.resolve_uid("comp", main_cup_comp),
            "date_mmdd": date_mmdd,
            "extra_time_penalties": extra_time_penalties,
            "subs_rule_enum": subs_rule_enum,
            "extra_fields": list(extra_fields or []),
        })

    def add_fixture_rule(self, subs_used: int = 5, subs_bench: int = 9,
                         max_foreign_match: int = None, max_foreign_starting11: int = None,
                         max_foreign_squad: int = None, max_non_eu_squad: int = None,
                         max_foreign_gks_squad: int = None, max_foreign_gks_match: int = None,
                         max_foreign_per_season: int = None,
                         min_u21_match: int = None, min_u21_first11: int = None,
                         min_u23_match: int = None, min_u23_first11: int = None,
                         min_u23_national_match: int = None, min_u23_national_first11: int = None,
                         min_homegrown_squad: int = None, min_homegrown_club: int = None,
                         max_loan_match: int = None, max_loan_squad: int = None,
                         min_gks_squad: int = None, max_squad_size: int = None,
                         annual_wage_cap: int = None, foreign_wage_cap: int = None,
                         custom_sqsr: list = None, extra_fields: list = None,
                         max_subs: int = None, period: int = None, priority: int = None) -> int:
        extras = list(extra_fields or [])
        if max_subs is not None:
            extras.append({"tag": "SBmx", "value": max_subs})
        if period is not None:
            extras.append({"tag": "perd", "value": period})
        if priority is not None:
            extras.append({"tag": "prio", "value": priority})
        idx = len(self.fixture_rules)
        self.fixture_rules.append({
            "subs_used": subs_used,
            "subs_bench": subs_bench,
            "max_foreign_match": max_foreign_match,
            "max_foreign_starting11": max_foreign_starting11,
            "max_foreign_squad": max_foreign_squad,
            "max_non_eu_squad": max_non_eu_squad,
            "max_foreign_gks_squad": max_foreign_gks_squad,
            "max_foreign_gks_match": max_foreign_gks_match,
            "max_foreign_per_season": max_foreign_per_season,
            "min_u21_match": min_u21_match,
            "min_u21_first11": min_u21_first11,
            "min_u23_match": min_u23_match,
            "min_u23_first11": min_u23_first11,
            "min_u23_national_match": min_u23_national_match,
            "min_u23_national_first11": min_u23_national_first11,
            "min_homegrown_squad": min_homegrown_squad,
            "min_homegrown_club": min_homegrown_club,
            "max_loan_match": max_loan_match,
            "max_loan_squad": max_loan_squad,
            "min_gks_squad": min_gks_squad,
            "max_squad_size": max_squad_size,
            "annual_wage_cap": annual_wage_cap,
            "foreign_wage_cap": foreign_wage_cap,
            "custom_sqsr": list(custom_sqsr or []),
            "extra_fields": extras,
        })
        return idx

    def add_division(self, comp, level: int, teams: int, rounds: int = 2,
                     promotion_places: int = 0, relegation_places: int = 0,
                     promotion_playoff_teams: int = 0, relegation_playoff_teams: int = 0,
                     relegation_playoff_places: int = 0,
                     relegation_playoff_two_legged: bool = True,
                     playoff_two_legged_semis: bool = True,
                     playoff_two_legged_final: bool = False,
                     playoff_final_neutral: bool = True,
                     split_groups: list = None,
                     sub_divisions: list = None,
                     points_win: int = 3, points_draw: int = 1, points_loss: int = 0,
                     admin_points_deduction: int = None,
                     points_deductions: list = None,
                     tiebreakers: list = None,
                     prize_money: list = None,
                     win_prize_money: int = None,
                     draw_prize_money: int = None,
                     appearance_money: int = None,
                     fixture_rule_index: int = 0,
                     start_date: str = None, end_date: str = None,
                     subs_rule_enum: int = 61,
                     lower_comp=None,
                     match_days: list = None, extra_fields: list = None,
                     average_points: dict = None, promotion_playoffs: dict = None,
                     opening_closing: dict = None, fixture_schedule_across_groups: dict = None,
                     attendance_prize_money: list = None, extra_tv_money: dict = None,
                     continental_money: dict = None, mls_rules: dict = None):
        comp_uid = fm27_db_index.resolve_uid("comp", comp)
        lower_uid = fm27_db_index.resolve_uid("comp", lower_comp) if lower_comp is not None else None
        # Backward-compat alias: if caller passed relegation_playoff_teams without relegation_playoff_places
        rel_po_places = int(relegation_playoff_places or 0)
        if rel_po_places == 0 and relegation_playoff_teams:
            rel_po_places = max(1, int(relegation_playoff_teams) // 2)
        norm_deductions = []
        for pd in (points_deductions or []):
            club_uid = fm27_db_index.resolve_uid("club", pd.get("club_id", pd.get("club")))
            norm_deductions.append({
                "club_uid": club_uid,
                "points": int(pd["points"]),
                "year": int(pd.get("year", self.start_dt.year)),
                "reason": int(pd.get("reason", 5)),
            })
        norm_subs = []
        for sd in (sub_divisions or []):
            sd_uid = fm27_db_index.resolve_uid("comp", sd["comp"])
            sd_lower = fm27_db_index.resolve_uid("comp", sd["lower_comp"]) if sd.get("lower_comp") is not None else lower_uid
            norm_subs.append({
                "comp_uid": sd_uid,
                "teams": int(sd.get("teams", max(2, teams // max(1, len(sub_divisions))))),
                "rounds": int(sd.get("rounds", rounds)),
                "promotion_places": sd.get("promotion_places"),
                "relegation_places": sd.get("relegation_places"),
                "lower_comp_uid": sd_lower,
                "start_date": sd.get("start_date") or start_date or self.season_start,
                "end_date": sd.get("end_date") or end_date or self.season_end,
                "match_days": sd.get("match_days") or match_days or [{"day": 7, "time": 1500}],
            })
        feature_extras = list(extra_fields or [])
        feature_extras.extend(_competition_financial_extras(
            attendance_prize_money=attendance_prize_money,
            extra_tv_money=extra_tv_money,
            continental_money=continental_money,
            mls_rules=mls_rules,
        ))
        if average_points is not None:
            feature_extras.append(_feature_extra_afav(average_points))
        if promotion_playoffs is not None:
            feature_extras.append(_feature_extra_afpp(promotion_playoffs, self.season_end))
            if not promotion_playoff_teams and level > 0 and not split_groups and not norm_subs:
                po_cand = int(promotion_playoffs.get("teams", 4))
                promotion_playoff_teams = po_cand if po_cand in (2, 4, 8) else 4
                playoff_two_legged_semis = int(promotion_playoffs.get("semi_final_legs", 2)) == 2
                playoff_two_legged_final = int(promotion_playoffs.get("final_legs", 1)) == 2
                if end_date is None and promotion_playoffs.get("end_date"):
                    end_date = promotion_playoffs["end_date"]
        if opening_closing is not None:
            feature_extras.append(_feature_extra_afoc(opening_closing))
        if fixture_schedule_across_groups is not None:
            feature_extras.append(_feature_extra_afgf(fixture_schedule_across_groups))
        self.divisions.append({
            "comp_uid": comp_uid,
            "level": level,
            "teams": teams,
            "rounds": rounds,
            "promotion_places": promotion_places,
            "relegation_places": relegation_places,
            "promotion_playoff_teams": promotion_playoff_teams,
            "relegation_playoff_teams": relegation_playoff_teams,
            "relegation_playoff_places": rel_po_places,
            "relegation_playoff_two_legged": bool(relegation_playoff_two_legged),
            "playoff_two_legged_semis": playoff_two_legged_semis,
            "playoff_two_legged_final": bool(playoff_two_legged_final),
            "playoff_final_neutral": bool(playoff_final_neutral),
            "split_groups": split_groups or [],
            "sub_divisions": norm_subs,
            "average_points": average_points,
            "promotion_playoffs": promotion_playoffs,
            "opening_closing": opening_closing,
            "fixture_schedule_across_groups": fixture_schedule_across_groups,
            "points_win": int(points_win),
            "points_draw": int(points_draw),
            "points_loss": int(points_loss),
            "admin_points_deduction": admin_points_deduction,
            "points_deductions": norm_deductions,
            "tiebreakers": _resolve_tiebreakers(tiebreakers),
            "prize_money": prize_money or [],
            "win_prize_money": win_prize_money,
            "draw_prize_money": draw_prize_money,
            "appearance_money": appearance_money,
            "fixture_rule_index": fixture_rule_index,
            "start_date": start_date or self.season_start,
            "end_date": end_date or self.season_end,
            "subs_rule_enum": subs_rule_enum,
            "lower_comp_uid": lower_uid,
            "match_days": match_days or [{"day": 7, "time": 1500}],
            "extra_fields": feature_extras,
        })

    def add_cup(self, comp, teams: int = 32, cup_type: int = 2,
                two_legged_semis: bool = False, two_legged_quarters: bool = False,
                two_legged_all_except_final: bool = False, two_legged_final: bool = False,
                extra_time_penalties: bool = True,
                third_place_playoff: bool = False,
                final_neutral: bool = True,
                fixture_rule_index: int = 0, start_date: str = None, end_date: str = None,
                subs_rule_enum: int = 67, source_divisions: list = None,
                round_dates: list = None, entry_rounds: list = None,
                extra_fields: list = None):
        comp_uid = fm27_db_index.resolve_uid("comp", comp)
        src_uids = [fm27_db_index.resolve_uid("comp", c) for c in (source_divisions or [])]
        norm_er = []
        for er in (entry_rounds or []):
            er_copy = dict(er)
            if er.get("source_divisions"):
                er_copy["source_div_uids"] = [fm27_db_index.resolve_uid("comp", c) for c in er["source_divisions"]]
            norm_er.append(er_copy)
        self.cups.append({
            "comp_uid": comp_uid,
            "teams": teams,
            "cup_type": cup_type,
            "two_legged_semis": bool(two_legged_semis),
            "two_legged_quarters": bool(two_legged_quarters),
            "two_legged_all_except_final": bool(two_legged_all_except_final),
            "two_legged_final": bool(two_legged_final),
            "extra_time_penalties": bool(extra_time_penalties),
            "third_place_playoff": bool(third_place_playoff),
            "final_neutral": bool(final_neutral),
            "fixture_rule_index": fixture_rule_index,
            "start_date": start_date or self.season_start,
            "end_date": end_date or self.season_end,
            "subs_rule_enum": subs_rule_enum,
            "source_div_uids": src_uids,
            "round_dates": round_dates or [],
            "entry_rounds": norm_er,
            "extra_fields": list(extra_fields or []),
        })

    def _season_dtrn(self) -> list:
        if self.is_cross_year:
            stmn = (self.update_month % 12) + 1
            return [
                _fld("stmn", dbc_codec.TYPE_U8, stmn),
                _fld("styo", dbc_codec.TYPE_U8, 0),
                _fld("enmn", dbc_codec.TYPE_U8, max(1, self.update_month)),
                _fld("enyo", dbc_codec.TYPE_U8, 1),
            ]
        return [
            _fld("stmn", dbc_codec.TYPE_U8, 1),
            _fld("styo", dbc_codec.TYPE_U8, 0),
            _fld("enmn", dbc_codec.TYPE_U8, 12),
            _fld("enyo", dbc_codec.TYPE_U8, 0),
        ]

    def _window_year(self, month: int) -> int:
        if not self.is_cross_year:
            return 2000
        return 2000 if month >= self.update_month else 2001

    def _build_fxrl_entry(self, fr: dict, comp_uid: int, level: int = None) -> list:
        """Build an official FM27 `fxrl` fixture-rule entry verified against Editor 27 enums & sicomps.

        `cmty` (compare_type): -1 = At Most (<=), 0 = Equal To (==), 1 = At Least (>=).
        """
        def _sq(rule_type: int, cmty: int, value: int = None, cash: int = None) -> dict:
            fields = [
                _cint("cmty", cmty),
                _cint("type", rule_type),
            ]
            if cash is not None:
                fields.extend(_cash_rec(cash))
            else:
                fields.append(_cint("valu", int(value)))
            return _litem(dbc_codec.TYPE_RECORD, fields)

        # Match-day squad / starting-11 rules (`sqsr`)
        match_specs = [
            ("max_foreign_starting11", 398, -1),    # all_foreign_players_in_starting_11
            ("max_foreign_match", 4, -1),           # all_foreign_players_in_match_squad
            ("max_foreign_gks_match", 213, -1),     # all_foreign_gks_in_match_squad
            ("max_loan_match", 62, -1),             # loan_players_in_match_squad
            ("min_u21_match", 16, 1),               # under_21_players_in_match_squad
            ("min_u21_first11", 121, 1),            # under_21_players_in_starting_11
            ("min_u23_match", 23, 1),               # under_23_players_in_match_squad
            ("min_u23_first11", 122, 1),            # under_23_players_in_starting_11
            ("min_u23_national_match", 105, 1),     # under_23_national_players_in_match_squad
            ("min_u23_national_first11", 319, 1),   # under_23_national_players_in_starting_11
        ]
        sqsr = []
        for key, rid, cmty in match_specs:
            if fr.get(key) is not None:
                sqsr.append(_sq(rid, cmty, value=fr[key]))

        # Overall / registered squad rules (`reg_rules`)
        squad_specs = [
            ("max_foreign_squad", 21, -1),          # all_foreign_players_in_squad
            ("max_non_eu_squad", 18, -1),           # non_eu_players_in_squad
            ("max_foreign_gks_squad", 40, -1),      # all_foreign_gks_in_squad
            ("max_foreign_per_season", 350, -1),    # foreign_players_registered_per_season
            ("max_loan_squad", 13, -1),             # loan_players_in_squad
            ("min_homegrown_squad", 39, 1),         # homegrown_players_15_21_from_nation
            ("min_homegrown_club", 38, 1),          # homegrown_players_15_21_from_club
            ("min_gks_squad", 87, 1),               # goalkeepers_in_squad
        ]
        reg_rules = []
        for key, rid, cmty in squad_specs:
            if fr.get(key) is not None:
                reg_rules.append(_sq(rid, cmty, value=fr[key]))
        if fr.get("annual_wage_cap") is not None:
            reg_rules.append(_sq(0, -1, cash=fr["annual_wage_cap"]))
        if fr.get("foreign_wage_cap") is not None:
            reg_rules.append(_sq(93, -1, cash=fr["foreign_wage_cap"]))

        cmp_map = {"max": -1, "less_than": -1, "<=": -1, "eq": 0, "equal": 0, "==": 0, "min": 1, "more_than": 1, ">=": 1}
        for c_item in fr.get("custom_sqsr") or []:
            cmty_raw = c_item.get("compare", c_item.get("cmty", -1))
            cmty = cmp_map.get(str(cmty_raw).lower(), int(cmty_raw) if isinstance(cmty_raw, int) else -1)
            entry = _sq(int(c_item["type"]), cmty, value=c_item.get("value"), cash=c_item.get("cash"))
            if c_item.get("scope") == "squad":
                reg_rules.append(entry)
            else:
                sqsr.append(entry)

        rec = []
        if level is not None:
            rec.append(_cint("hidl", level))
            rec.append(_cint("lwdl", level))
        rec.extend([
            _fld("usqn", dbc_codec.TYPE_BOOL, True),
            _fld("tcpf", dbc_codec.TYPE_BOOL, False),
            _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(comp_uid)),
            _fld("sqsr", dbc_codec.TYPE_LIST, sqsr),
        ])

        # Raw official fixture-rule fields from the spec
        for item in fr.get("extra_fields") or []:
            rec.append(encode_raw_rule_field(
                item.get("tag"), item.get("value"),
                value_type=item.get("value_type") or item.get("type"),
                ref_tag=item.get("ref_tag"),
            ))

        # Squad registration rules (snrp) when max_squad_size or any squad registration rule is set
        if level is not None and (fr.get("max_squad_size") is not None or reg_rules):
            sdtr = []
            for tw in self.transfer_windows:
                sd, sm = _parse_mmdd(tw["start"])
                ed, em = _parse_mmdd(tw["end"])
                sdtr.append(_litem(dbc_codec.TYPE_RECORD, [
                    _cint("mxss", fr.get("max_squad_size") or 99),
                    _fld("srsd", dbc_codec.TYPE_RECORD, _rel_date_rec(sd, sm, self._window_year(sm))),
                    _fld("sred", dbc_codec.TYPE_RECORD, _rel_date_rec(ed, em, self._window_year(em))),
                    _fld("sqsr", dbc_codec.TYPE_LIST, reg_rules),
                    _fld("sdnf", dbc_codec.TYPE_U8, 2),
                ]))
            rec.extend([
                _fld("sqsv", dbc_codec.TYPE_U8, 8),
                _fld("snrp", dbc_codec.TYPE_RECORD, [
                    _fld("snda", dbc_codec.TYPE_RECORD, [
                        _cint("mxss", fr.get("max_squad_size") or 30),
                        _fld("sdnf", dbc_codec.TYPE_U8, 2),
                    ]),
                    _fld("sdtr", dbc_codec.TYPE_LIST, sdtr),
                ]),
            ])
        return rec

    def _build_rlgr_record(self) -> list:
        """Build the companion `rlgr` record (`usgr=False` so Editor 27 uses `fles` Advanced Rules)."""
        lgcs = []
        if self.divisions:
            div = self.divisions[0]
            lgcs.append(_litem(dbc_codec.TYPE_RECORD, [
                _fld("comp", dbc_codec.TYPE_U32, div["comp_uid"]),
                _fld("usgr", dbc_codec.TYPE_U8, 2),
                _fld("hsdv", dbc_codec.TYPE_BOOL, False),
                _fld("type", dbc_codec.TYPE_U8, 0),
                _cint("mntm", div["teams"]),
                _cint("mxtm", div["teams"]),
                _fld("ussf", dbc_codec.TYPE_BOOL, False),
                _date_fld("stdt", div["start_date"]),
                _date_fld("endt", div["end_date"]),
                _fld("lgfx", dbc_codec.TYPE_LIST, []),
                _fld("oplf", dbc_codec.TYPE_LIST, []),
                _fld("cllf", dbc_codec.TYPE_LIST, []),
                _fld("przm", dbc_codec.TYPE_LIST, []),
                _fld("mtfr", dbc_codec.TYPE_LIST, []),
                _fld("sqfr", dbc_codec.TYPE_LIST, []),
                _cint("nrds", div["rounds"]),
                _fld("prio", dbc_codec.TYPE_U8, 2),
                _fld("prpl", dbc_codec.TYPE_U8, 0),
                _fld("rlpl", dbc_codec.TYPE_U8, 0),
                _fld("btnp", dbc_codec.TYPE_BOOL, False),
                _fld("ctnp", dbc_codec.TYPE_BOOL, False),
                _fld("bt2l", dbc_codec.TYPE_BOOL, False),
                _fld("sort", dbc_codec.TYPE_LIST, []),
                _fld("itvm", dbc_codec.TYPE_U8, 0),
                _fld("prcm", dbc_codec.TYPE_U8, 0),
                _fld("mtdy", dbc_codec.TYPE_RECORD, [
                    _fld("dyow", dbc_codec.TYPE_U8, 7),
                    _fld("time", dbc_codec.TYPE_U16, 1500),
                ]),
                _fld("CpXD", dbc_codec.TYPE_BOOL, False),
                _fld("tvds", dbc_codec.TYPE_LIST, []),
                _cint("subr", 40),
                _fld("chdc", dbc_codec.TYPE_NULL, None),
                _fld("updv", dbc_codec.TYPE_NULL, None),
                _fld("lwdv", dbc_codec.TYPE_NULL, None),
            ]))

        return [
            _fld("usgr", dbc_codec.TYPE_BOOL, False),
            _fld("updy", dbc_codec.TYPE_RECORD, _day_month_rec(self.update_day, self.update_month)),
            _date_fld("stdt", self.season_start),
            _date_fld("endt", self.season_end),
            _fld("tbnd", dbc_codec.TYPE_U16, 183),
            _fld("nati", dbc_codec.TYPE_U32, self.nation_uid),
            _fld("trwi", dbc_codec.TYPE_LIST, []),
            _fld("usbs", dbc_codec.TYPE_BOOL, True),
            _fld("frtj", dbc_codec.TYPE_BOOL, True),
            _fld("lpow", dbc_codec.TYPE_BOOL, False),
            _fld("dsrl", dbc_codec.TYPE_RECORD, [
                _fld("accm", dbc_codec.TYPE_RECORD, [
                    _fld("sequ", dbc_codec.TYPE_U8, 1),
                    _fld("gmsb", dbc_codec.TYPE_U8, 1),
                    _fld("stdt", dbc_codec.TYPE_U8, 0),
                ]),
                _fld("rdci", dbc_codec.TYPE_RECORD, [
                    _fld("rdcr", dbc_codec.TYPE_U8, 0),
                    _fld("gmsb", dbc_codec.TYPE_U8, 1),
                ]),
            ]),
            _fld("wkpm", dbc_codec.TYPE_RECORD, []),
            _fld("lgcs", dbc_codec.TYPE_LIST, lgcs),
            _fld("slgc", dbc_codec.TYPE_LIST, []),
            _fld("cpcs", dbc_codec.TYPE_LIST, []),
        ]

    def _build_advanced_fles(self) -> list:
        """Build complete Editor-27-verified Advanced Rules `fles` (ftye=4 nation + ftye=1 comps)."""
        if not self.fixture_rules:
            self.add_fixture_rule()

        divs_sorted = sorted(self.divisions, key=lambda d: d["level"])
        verf_items = [_litem(dbc_codec.TYPE_STRING, v) for v in self.verified_versions]

        # Build nation-level lists: dvlv, cmps, retm, fxrl
        dvlv = []
        cmps = []
        retm = []
        fxrl = []
        div_fxri = {}

        for i, div in enumerate(divs_sorted):
            dvlv_fields = [
                _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(div["comp_uid"])),
                _fld("verf", dbc_codec.TYPE_LIST, verf_items),
            ]
            # nccc = number of child comps; Editor 27 needs it on the parent dvlv
            # entry when the division is split into playable sub-divisions.
            if div["sub_divisions"]:
                dvlv_fields.append(_cint("nccc", len(div["sub_divisions"])))
            dvlv.append(_litem(dbc_codec.TYPE_RECORD, dvlv_fields))
            cmps.append(_litem(dbc_codec.TYPE_RECORD, [
                _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(div["comp_uid"])),
            ]))
            fr = self.fixture_rules[min(div["fixture_rule_index"], len(self.fixture_rules) - 1)]
            div_fxri[div["comp_uid"]] = len(fxrl)
            fxrl.append(_litem(dbc_codec.TYPE_RECORD, self._build_fxrl_entry(fr, div["comp_uid"], level=div["level"])))

            if div["sub_divisions"]:
                for sd in div["sub_divisions"]:
                    # Child comps are declared via dvlv.nccc + ftye=3 chdc, not in nation.cmps.
                    retm.append(_litem(dbc_codec.TYPE_RECORD, [
                        _cint("mntm", sd["teams"]),
                        _cint("mxtm", sd["teams"]),
                        _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(sd["comp_uid"])),
                        _fld("igmt", dbc_codec.TYPE_BOOL, False),
                        _fld("umox", dbc_codec.TYPE_BOOL, False),
                        _fld("nxss", dbc_codec.TYPE_BOOL, False),
                    ]))
                    div_fxri[sd["comp_uid"]] = div_fxri[div["comp_uid"]]
            else:
                retm.append(_litem(dbc_codec.TYPE_RECORD, [
                    _cint("mntm", div["teams"]),
                    _cint("mxtm", div["teams"]),
                    _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(div["comp_uid"])),
                    _fld("igmt", dbc_codec.TYPE_BOOL, False),
                    _fld("umox", dbc_codec.TYPE_BOOL, False),
                    _fld("nxss", dbc_codec.TYPE_BOOL, False),
                ]))

        seen_cmps_uid = {d["comp_uid"] for d in divs_sorted}
        for cup in self.cups:
            seen_cmps_uid.add(cup["comp_uid"])
            cmps.append(_litem(dbc_codec.TYPE_RECORD, [
                _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(cup["comp_uid"])),
            ]))
        for scup in self.super_cups:
            seen_cmps_uid.add(scup["comp_uid"])
            cmps.append(_litem(dbc_codec.TYPE_RECORD, [
                _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(scup["comp_uid"])),
            ]))
        for ac in self.advanced_comps:
            cid = ac["comp_uid"]
            ac_ctype = int(ac.get("type", ac.get("comp_type", 1)))
            if ac.get("fixture_rule") and cid not in div_fxri:
                div_fxri[cid] = len(fxrl)
                fxrl.append(_litem(dbc_codec.TYPE_RECORD, self._build_fxrl_entry(
                    ac["fixture_rule"], cid, level=int(ac.get("level") or 0)
                )))
            elif ac_ctype == 1 and not ac.get("child_comp") and cid not in div_fxri and ac.get("fixture_rule_index") is None:
                fr = self.fixture_rules[0]
                div_fxri[cid] = len(fxrl)
                fxrl.append(_litem(dbc_codec.TYPE_RECORD, self._build_fxrl_entry(
                    fr, cid, level=int(ac.get("level") or 0)
                )))
            if ac.get("child_comp"):
                if ac.get("teams"):
                    retm.append(_litem(dbc_codec.TYPE_RECORD, [
                        _cint("mntm", int(ac["teams"])),
                        _cint("mxtm", int(ac["teams"])),
                        _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(cid)),
                        _fld("igmt", dbc_codec.TYPE_BOOL, False),
                        _fld("umox", dbc_codec.TYPE_BOOL, False),
                        _fld("nxss", dbc_codec.TYPE_BOOL, False),
                    ]))
                continue
            if ac.get("register_in_cmps", True) and cid not in seen_cmps_uid:
                seen_cmps_uid.add(cid)
                cmps.append(_litem(dbc_codec.TYPE_RECORD, [
                    _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(cid)),
                ]))
            if int(ac.get("type", ac.get("comp_type", 1))) == 1 and ac.get("level") is not None and not any(
                d["comp_uid"] == cid for d in divs_sorted
            ):
                dvlv_f = [
                    _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(cid)),
                    _fld("verf", dbc_codec.TYPE_LIST, verf_items),
                ]
                if ac.get("child_comps"):
                    dvlv_f.append(_cint("nccc", len(ac["child_comps"])))
                dvlv.append(_litem(dbc_codec.TYPE_RECORD, dvlv_f))
                if ac.get("teams"):
                    retm.append(_litem(dbc_codec.TYPE_RECORD, [
                        _cint("mntm", int(ac["teams"])),
                        _cint("mxtm", int(ac["teams"])),
                        _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(cid)),
                        _fld("igmt", dbc_codec.TYPE_BOOL, False),
                        _fld("umox", dbc_codec.TYPE_BOOL, False),
                        _fld("nxss", dbc_codec.TYPE_BOOL, False),
                    ]))

        # Season window & transfer windows
        s_d, s_m, s_y = _to_base2000(self.start_dt, self.start_dt)
        e_d, e_m, e_y = _to_base2000(self.end_dt, self.start_dt)
        sswn = [_litem(dbc_codec.TYPE_RECORD, [
            _fld("stdt", dbc_codec.TYPE_RECORD, _rel_date_rec(s_d, s_m, s_y, dyow=7)),
            _fld("endt", dbc_codec.TYPE_RECORD, _rel_date_rec(e_d, e_m, e_y, dyow=7)),
            _fld("hidl", dbc_codec.TYPE_U8, 255),
            _fld("lwdl", dbc_codec.TYPE_U8, 255),
        ])]

        max_lvl = max((d["level"] for d in divs_sorted), default=0)
        trwi = []
        for tw in self.transfer_windows:
            sd, sm = _parse_mmdd(tw["start"])
            ed, em = _parse_mmdd(tw["end"])
            sy = int(tw["start_year"]) if tw.get("start_year") is not None else self._window_year(sm)
            tw_fields = [
                _fld("stdt", dbc_codec.TYPE_RECORD, _rel_date_rec(sd, sm, sy)),
                _fld("endt", dbc_codec.TYPE_RECORD, _rel_date_rec(ed, em, self._window_year(em))),
                _cint("wnty", int(tw.get("window_type", 1))),
                _cint("hidl", int(tw["min_level"]) if tw.get("min_level") is not None else 0),
                _cint("lwdl", int(tw["max_level"]) if tw.get("max_level") is not None else max_lvl),
            ]
            if tw.get("squad_selection_window") is not None:
                tw_fields.append(_fld("Ufss", dbc_codec.TYPE_BOOL, bool(tw["squad_selection_window"])))
            if tw.get("start_year") is not None:
                tw_fields.append(_cint("styr", int(tw["start_year"])))
            if tw.get("deadline_day"):
                tw_fields.append(_fld("WdDa", dbc_codec.TYPE_BOOL, True))
                tw_fields.append(_fld("WbDl", dbc_codec.TYPE_U8, 0))
            if tw.get("extra_fields"):
                _append_extra_fields(tw_fields, tw["extra_fields"])
            trwi.append(_litem(dbc_codec.TYPE_RECORD, tw_fields))

        y_limit = int(self.discipline.get("yellow_limit", 5))
        # Official DcSq enum IDs (verified from enums.xml):
        # 2->6 (2,4,6), 3->2 (3,6,9), 4->14 (4,8,12,16), 5->3 (5,10,15)
        y_sequ = {2: 6, 3: 2, 4: 14, 5: 3}.get(y_limit, 3)
        gmbl_vals = list(self.discipline.get("yellow_ban_list") or [self.discipline.get("yellow_ban", 1)])
        dsrl_rec = [
            _fld("name", dbc_codec.TYPE_STRING, str(self.discipline.get("name", "default"))),
            _fld("accm", dbc_codec.TYPE_RECORD, [
                _fld("type", dbc_codec.TYPE_U8, int(self.discipline.get("yellow_acc_type", 0))),
                _cint("sequ", y_sequ),
                _fld("gmbl", dbc_codec.TYPE_LIST, [
                    _litem(*dbc_codec.compact_int_typed(int(v))) for v in gmbl_vals
                ]),
            ]),
            _fld("dsbi", dbc_codec.TYPE_RECORD, [
                _cint("bnsc", int(self.discipline.get("ban_scope", 3))),
                _fld("stdt", dbc_codec.TYPE_U8, 0),
            ]),
            _fld("rdci", dbc_codec.TYPE_RECORD, [
                _cint("gmsb", int(self.discipline.get("red_ban", 1))),
                _cint("rdcr", int(self.discipline.get("red_card_rule", 0))),
            ]),
            _fld("srci", dbc_codec.TYPE_RECORD, [
                _fld("decd", dbc_codec.TYPE_U8, 0),
                _cint("bnsc", int(self.discipline.get("serious_red_ban_scope", self.discipline.get("ban_scope", 3)))),
                _fld("sfsr", dbc_codec.TYPE_BOOL, bool(self.discipline.get("suspended_for_serious_red", False))),
            ]),
        ]
        if self.discipline.get("extra_fields"):
            _append_extra_fields(dsrl_rec, self.discipline["extra_fields"])

        tr_cfg = dict(self.transfer_rules or {})
        trrl_fields = [
            _fld("usbs", dbc_codec.TYPE_BOOL, bool(tr_cfg.get("use_bosman_rules", True))),
            _fld("tbnd", dbc_codec.TYPE_U16, int(tr_cfg.get("transfer_ban_days", 183))),
            _fld("frtj", dbc_codec.TYPE_BOOL, bool(tr_cfg.get("free_transfers_until_june", False))),
            _fld("lpow", dbc_codec.TYPE_BOOL, bool(tr_cfg.get("work_permit_rule_override", False))),
            _fld("natr", dbc_codec.TYPE_BOOL, bool(tr_cfg.get("national_transfer_fee_limit", False))),
            _cint("cnem", int(tr_cfg.get("non_eu_players", 5))),
            _cint("lpcr", int(tr_cfg.get("loan_players_counted_as_bought", 1))),
        ]
        if tr_cfg.get("max_prices"):
            mxpr_items = []
            for mp in tr_cfg["max_prices"]:
                mprec = [
                    _cint("type", int(mp.get("type", 12))),
                    _cint("valu", int(mp.get("value", 0))),
                ]
                if mp.get("team") is not None:
                    mprec.append(_fld("team", dbc_codec.TYPE_RECORD, _team_ref(fm27_db_index.resolve_uid("club", mp["team"]))))
                if mp.get("extra_fields"):
                    _append_extra_fields(mprec, mp["extra_fields"])
                mxpr_items.append(_litem(dbc_codec.TYPE_RECORD, mprec))
            trrl_fields.append(_fld("mxpr", dbc_codec.TYPE_LIST, mxpr_items))
        if tr_cfg.get("extra_fields"):
            _append_extra_fields(trrl_fields, tr_cfg["extra_fields"])

        if self.loan_rules is not None:
            lnrl_items = []
            for lr in self.loan_rules:
                if isinstance(lr, dict) and "flag" not in lr:
                    lrec = [_cint("type", int(lr.get("type", 0)))]
                    if lr.get("subtype", lr.get("sbty")) is not None:
                        lrec.append(_cint("sbty", int(lr.get("subtype", lr.get("sbty")))))
                    if lr.get("value", lr.get("valu")) is not None:
                        lrec.append(_cint("valu", int(lr.get("value", lr.get("valu")))))
                    if lr.get("player_type", lr.get("plty")) is not None:
                        lrec.append(_cint("plty", int(lr.get("player_type", lr.get("plty")))))
                    if lr.get("expiry_days", lr.get("expd")) is not None:
                        lrec.append(_cint("expd", int(lr.get("expiry_days", lr.get("expd")))))
                    if lr.get("extra_fields"):
                        _append_extra_fields(lrec, lr["extra_fields"])
                    lnrl_items.append(_litem(dbc_codec.TYPE_RECORD, lrec))
                else:
                    lnrl_items.append(lr)
            lnrl_field = _fld("lnrl", dbc_codec.TYPE_LIST, lnrl_items)
        else:
            lnrl_field = _fld("lnrl", dbc_codec.TYPE_NULL, None)

        nation_fields = [
            _fld("ftye", dbc_codec.TYPE_U8, 4),
            _cint("nati", self.nation_uid),
            _fld("PLgn", dbc_codec.TYPE_U8, 0),
            _fld("dvlv", dbc_codec.TYPE_LIST, dvlv),
            _fld("cmps", dbc_codec.TYPE_LIST, cmps),
            _fld("fxrl", dbc_codec.TYPE_LIST, fxrl),
            _fld("dsrl", dbc_codec.TYPE_LIST, [_litem(dbc_codec.TYPE_RECORD, dsrl_rec)]),
            _fld("retm", dbc_codec.TYPE_LIST, retm),
            _fld("vers", dbc_codec.TYPE_U16, 999),
            _fld("year", dbc_codec.TYPE_U16, 2000),
            _fld("sswn", dbc_codec.TYPE_LIST, sswn),
            _fld("updy", dbc_codec.TYPE_RECORD, _day_month_rec(self.update_day, self.update_month)),
            _fld("trrl", dbc_codec.TYPE_RECORD, trrl_fields),
            lnrl_field,
            _fld("trwi", dbc_codec.TYPE_LIST, trwi),
            _fld("Bran", dbc_codec.TYPE_U8, 0),
            _fld("dfdl", dbc_codec.TYPE_U8, 1),
            _fld("wdft", dbc_codec.TYPE_U16, 1700),
            _fld("mdft", dbc_codec.TYPE_U16, 1900),
            _fld("snft", dbc_codec.TYPE_U16, 1600),
        ]
        if self.work_permit_rules:
            wp_fields = [_cint("id  ", int(self.work_permit_rules["id"]))] if self.work_permit_rules.get("id") is not None else []
            for k, v in self.work_permit_rules.items():
                if k in ("id", "extra_fields"):
                    continue
                wp_fields.append(encode_raw_rule_field(k, v))
            if self.work_permit_rules.get("extra_fields"):
                _append_extra_fields(wp_fields, self.work_permit_rules["extra_fields"])
            nation_fields.append(_fld("wkpm", dbc_codec.TYPE_RECORD, wp_fields))
        if self.preseason_preparation_days is not None:
            nation_fields.append(_cint("pspd", int(self.preseason_preparation_days)))
        if self.preseason_max_days_for_friendlies is not None:
            nation_fields.append(_cint("pmdf", int(self.preseason_max_days_for_friendlies)))
        if self.late_preseason_preparation_days is not None:
            nation_fields.append(_cint("Lpsd", int(self.late_preseason_preparation_days)))
        if self.start_date_rules is not None:
            stdr_items = [_litem(dbc_codec.TYPE_RECORD, _encode_tlv_record_dict(d)) if isinstance(d, dict) and "flag" not in d else d for d in self.start_date_rules]
            nation_fields.append(_fld("stdr", dbc_codec.TYPE_LIST, stdr_items))

        if self.ignored_dates:
            ifdr = []
            for ig in self.ignored_dates:
                sd, sm = _parse_mmdd(ig["start"])
                ed, em = _parse_mmdd(ig["end"])
                ifdr.append(_litem(dbc_codec.TYPE_RECORD, [
                    _cint("type", ig.get("type", 1)),
                    _fld("stdt", dbc_codec.TYPE_RECORD, _rel_date_rec(sd, sm, self._window_year(sm))),
                    _fld("endt", dbc_codec.TYPE_RECORD, _rel_date_rec(ed, em, self._window_year(em))),
                ]))
            nation_fields.append(_fld("ifdr", dbc_codec.TYPE_LIST, ifdr))

        if self.game_start_dates and divs_sorted:
            top_cid = divs_sorted[0]["comp_uid"]
            gstd = []
            for gs_iso in self.game_start_dates:
                gstd.append(_litem(dbc_codec.TYPE_RECORD, [
                    _fld("type", dbc_codec.TYPE_U8, 1),
                    _fld("comp", dbc_codec.TYPE_I32, top_cid),
                    _fld("yea2", dbc_codec.TYPE_U8, 0),
                    _fld("bsyi", dbc_codec.TYPE_U8, 1),
                    _date_fld("stdt", gs_iso),
                    _fld("bsyo", dbc_codec.TYPE_U8, 0),
                ]))
            nation_fields.append(_fld("Gstd", dbc_codec.TYPE_LIST, gstd))

        if self.reserve_leagues and self.reserve_leagues.get("enabled"):
            rtype = int(self.reserve_leagues.get("reserve_type", 6))
            custom_rl = self.reserve_leagues.get("leagues")
            rsvl = []
            if custom_rl:
                for rl_cfg in custom_rl:
                    rl_sd, rl_sm = _parse_mmdd(rl_cfg.get("start_date") or f"{s_m:02d}-{s_d:02d}")
                    rl_ed, rl_em = _parse_mmdd(rl_cfg.get("end_date") or f"{e_m:02d}-{e_d:02d}")
                    rl_f = [
                        _cint("rsvt", int(rl_cfg.get("reserve_team_type", 0))),
                        _cint("type", int(rl_cfg.get("type", 2))),
                        _fld("hidl", dbc_codec.TYPE_U8, int(rl_cfg.get("min_level", 0))),
                        _fld("lwdl", dbc_codec.TYPE_U8, int(rl_cfg.get("max_level", 0))),
                        _fld("fxri", dbc_codec.TYPE_U8, int(rl_cfg.get("fixture_rule_index", 255))),
                        _fld("stdt", dbc_codec.TYPE_RECORD, _day_month_rec(rl_sd, rl_sm)),
                        _fld("endt", dbc_codec.TYPE_RECORD, _day_month_rec(rl_ed, rl_em)),
                        _cint("vers", int(rl_cfg.get("version", 5))),
                    ]
                    if rl_cfg.get("number_dates") is not None:
                        rl_f.append(_cint("nmdt", int(rl_cfg["number_dates"])))
                    if rl_cfg.get("teams") is not None:
                        rl_f.append(_cint("ntms", int(rl_cfg["teams"])))
                    if rl_cfg.get("match_days_ratio") is not None:
                        rl_f.append(_cint("mtdr", int(rl_cfg["match_days_ratio"])))
                    if rl_cfg.get("match_day"):
                        md = rl_cfg["match_day"]
                        rl_f.append(_fld("mtdy", dbc_codec.TYPE_RECORD, [
                            _fld("dyow", dbc_codec.TYPE_U8, int(md.get("day_of_week", md.get("day", 7)))),
                            _fld("time", dbc_codec.TYPE_U16, int(md.get("time", 1200))),
                        ]))
                    if rl_cfg.get("comp") is not None:
                        c_uid = fm27_db_index.resolve_uid("comp", rl_cfg["comp"])
                        c_tag = "rsid" if int(rl_cfg.get("type", 2)) == 5 else "comp"
                        rl_f.append(_fld(c_tag, dbc_codec.TYPE_RECORD, _comp_ref(c_uid)))
                    if rl_cfg.get("use_teams_in_comp") is not None:
                        rl_f.append(_fld("utic", dbc_codec.TYPE_BOOL, bool(rl_cfg["use_teams_in_comp"])))
                    if rl_cfg.get("extra_fields"):
                        _append_extra_fields(rl_f, rl_cfg["extra_fields"])
                    rsvl.append(_litem(dbc_codec.TYPE_RECORD, rl_f))
            else:
                for div in divs_sorted:
                    rsvl.append(_litem(dbc_codec.TYPE_RECORD, [
                        _fld("rsvt", dbc_codec.TYPE_U8, 1),
                        _fld("type", dbc_codec.TYPE_U8, 3),
                        _fld("fxri", dbc_codec.TYPE_U8, 255),
                        _fld("stdt", dbc_codec.TYPE_RECORD, _day_month_rec(s_d, s_m)),
                        _fld("endt", dbc_codec.TYPE_RECORD, _day_month_rec(e_d, e_m)),
                        _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(div["comp_uid"])),
                    ]))
            nation_fields.append(_cint("rsvt", rtype))
            nation_fields.append(_fld("rsvl", dbc_codec.TYPE_LIST, rsvl))
            if self.reserve_leagues.get("non_optional_reserves") is not None:
                rsno_items = [_litem(dbc_codec.TYPE_U8, int(x)) for x in self.reserve_leagues["non_optional_reserves"]]
                nation_fields.append(_fld("rsno", dbc_codec.TYPE_LIST, rsno_items))

        nation_file = _litem(dbc_codec.TYPE_RECORD, nation_fields)

        fles = [nation_file]
        dtrn = self._season_dtrn()

        # Build each active Division (ftye=1, type=1)
        inactive_needed = []
        for idx, div in enumerate(divs_sorted):
            upper_uid = divs_sorted[idx - 1]["comp_uid"] if idx > 0 else None
            lower_uid = (
                divs_sorted[idx + 1]["comp_uid"]
                if idx + 1 < len(divs_sorted)
                else div.get("lower_comp_uid")
            )
            if idx + 1 == len(divs_sorted) and lower_uid and div["relegation_places"] > 0:
                inactive_needed.append((lower_uid, div["level"] + 1))

            d_start = datetime.date.fromisoformat(div["start_date"])
            d_end = datetime.date.fromisoformat(div["end_date"])
            sort_list = [_litem(dbc_codec.TYPE_U8, s) for s in div["tiebreakers"]]
            przm = [
                _litem(dbc_codec.TYPE_RECORD, [
                    _cint("posn", pi),
                    _cint("cash", amt),
                    _fld("curr", dbc_codec.TYPE_U8, 7),
                ])
                for pi, amt in enumerate(div["prize_money"])
            ]

            stages = []
            comp_fxds = []
            has_split = len(div["split_groups"]) >= 2
            has_subs = len(div["sub_divisions"]) > 0

            if has_subs:
                # Parent division with playable regional sub-divisions (aligned with Greece fles[14] chdc)
                chdc_items = [
                    _litem(dbc_codec.TYPE_RECORD, [
                        _fld("comp", dbc_codec.TYPE_UID_PAIR, [sd["comp_uid"], sd["comp_uid"]]),
                    ])
                    for sd in div["sub_divisions"]
                ]
                parent_rec = [
                    # ftye=3 = parent_comp (official chn_second / eng north-south / Greece fle[14])
                    _fld("ftye", dbc_codec.TYPE_U8, 3),
                    _fld("vers", dbc_codec.TYPE_U16, 999),
                    _fld("type", dbc_codec.TYPE_U8, 1),
                    _cint("levl", div["level"]),
                    _fld("year", dbc_codec.TYPE_U16, 2000),
                    _fld("ygap", dbc_codec.TYPE_U8, 1),
                    _fld("bsyr", dbc_codec.TYPE_U16, 2000),
                    _fld("dcin", dbc_codec.TYPE_U8, 0),
                    _fld("dtrn", dbc_codec.TYPE_RECORD, dtrn),
                    _cint("fxri", div_fxri.get(div["comp_uid"], 0)),
                    _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(div["comp_uid"])),
                    _fld("chdc", dbc_codec.TYPE_LIST, chdc_items),
                    _fld("stgs", dbc_codec.TYPE_LIST, []),
                    _fld("Bran", dbc_codec.TYPE_U8, 0),
                    _fld("inac", dbc_codec.TYPE_BOOL, False),
                    _fld("ilgf", dbc_codec.TYPE_BOOL, False),
                ]
                fles.append(_litem(dbc_codec.TYPE_RECORD, parent_rec))

                n_subs = len(div["sub_divisions"])
                sd_promo_list = [
                    sd["promotion_places"]
                    if sd["promotion_places"] is not None
                    else (div["promotion_places"] // n_subs + (1 if s_i < (div["promotion_places"] % n_subs) else 0))
                    for s_i, sd in enumerate(div["sub_divisions"])
                ]
                # Total promotion slots the children declare to the parent comp.
                total_parent_promo = sum(sd_promo_list)
                for s_i, sd in enumerate(div["sub_divisions"]):
                    sd_start = datetime.date.fromisoformat(sd["start_date"])
                    sd_end = datetime.date.fromisoformat(sd["end_date"])
                    sds_d, sds_m, sds_y = _to_base2000(sd_start, self.start_dt)
                    sde_d, sde_m, sde_y = _to_base2000(sd_end, self.start_dt)
                    sd_promo = sd_promo_list[s_i]
                    sd_releg = (
                        sd["relegation_places"]
                        if sd["relegation_places"] is not None
                        else (div["relegation_places"] // n_subs + (1 if s_i < (div["relegation_places"] % n_subs) else 0))
                    )
                    sd_lower = sd["lower_comp_uid"]
                    if idx + 1 == len(divs_sorted) and sd_lower and sd_releg > 0:
                        if (sd_lower, div["level"] + 1) not in inactive_needed:
                            inactive_needed.append((sd_lower, div["level"] + 1))

                    sd_s0 = [
                        _fld("id  ", dbc_codec.TYPE_U32, self.STAGE_ID_LEAG),
                        _fld("indx", dbc_codec.TYPE_U8, 0),
                        _fld("type", dbc_codec.TYPE_U8, 1),
                        _cint("nrds", sd["rounds"]),
                        _fld("sort", dbc_codec.TYPE_LIST, sort_list),
                        _fld("prio", dbc_codec.TYPE_U8, 2),
                        _cint("subr", div["subs_rule_enum"]),
                        _fld("fxor", dbc_codec.TYPE_U8, 1),
                        _fld("edtv", dbc_codec.TYPE_U8, 1),
                        _cint("ntms", sd["teams"]),
                        _fld("tems", dbc_codec.TYPE_LIST, [
                            _litem(dbc_codec.TYPE_RECORD, [_fld("id  ", dbc_codec.TYPE_U8, 1)]),
                        ]),
                        _fld("sche", dbc_codec.TYPE_LIST, [
                            _litem(dbc_codec.TYPE_RECORD, [
                                _fld("stdt", dbc_codec.TYPE_RECORD, _rel_date_rec(sds_d, sds_m, sds_y)),
                                _fld("endt", dbc_codec.TYPE_RECORD, _rel_date_rec(sde_d, sde_m, sde_y)),
                                _fld("chcl", dbc_codec.TYPE_U8, 3),
                                _fld("mtdy", dbc_codec.TYPE_LIST, [
                                    _litem(dbc_codec.TYPE_RECORD, [
                                        _fld("dyow", dbc_codec.TYPE_U8, md.get("day", 7)),
                                        _fld("time", dbc_codec.TYPE_U16, md.get("time", 1500)),
                                    ])
                                    for md in sd["match_days"]
                                ]),
                            ])
                        ]),
                        _fld("strq", dbc_codec.TYPE_LIST, []),
                        _fld("rank", dbc_codec.TYPE_LIST, [
                            _litem(dbc_codec.TYPE_RECORD, [_cint("team", pos), _cint("crk ", pos)])
                            for pos in range(sd["teams"])
                        ]),
                        _fld("tvty", dbc_codec.TYPE_U8, 2),
                        _fld("ttac", dbc_codec.TYPE_BOOL, True),
                    ]
                    if upper_uid and sd_promo > 0:
                        sd_s0.append(_fld("prmr", dbc_codec.TYPE_RECORD, [
                            _cint("nrpl", sd_promo),
                            _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(upper_uid)),
                            _cint("mnpl", sd_promo),
                            _cint("mxpl", sd_promo),
                            # mnpc = min places for the parent comp (official order: after mxpl)
                            _cint("mnpc", total_parent_promo),
                        ]))
                    if sd_lower and sd_releg > 0:
                        sd_s0.append(_fld("relr", dbc_codec.TYPE_RECORD, [
                            _cint("nrpl", sd_releg),
                            _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(sd_lower)),
                            _cint("mnpl", sd_releg),
                            _cint("mxpl", sd_releg),
                        ]))
                    fles.append(_litem(dbc_codec.TYPE_RECORD, [
                        _fld("ftye", dbc_codec.TYPE_U8, 1),
                        _fld("vers", dbc_codec.TYPE_U16, 999),
                        _fld("type", dbc_codec.TYPE_U8, 1),
                        _cint("levl", div["level"]),
                        _fld("year", dbc_codec.TYPE_U16, 2000),
                        _fld("ygap", dbc_codec.TYPE_U8, 1),
                        _fld("bsyr", dbc_codec.TYPE_U16, 2000),
                        _fld("dcin", dbc_codec.TYPE_U8, 0),
                        _fld("dtrn", dbc_codec.TYPE_RECORD, dtrn),
                        _cint("fxri", div_fxri.get(sd["comp_uid"], 0)),
                        _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(sd["comp_uid"])),
                        _fld("stgs", dbc_codec.TYPE_LIST, [_litem(dbc_codec.TYPE_RECORD, sd_s0)]),
                        _fld("Bran", dbc_codec.TYPE_U8, 0),
                        _fld("inac", dbc_codec.TYPE_BOOL, False),
                        _fld("ilgf", dbc_codec.TYPE_BOOL, False),
                    ]))
                continue

            feeds_upper_releg_po = False
            upper_rele_idx = 1
            if has_split:
                sg_top, sg_bot = div["split_groups"][0], div["split_groups"][1]
                top_n = int(sg_top.get("top_n") or (div["teams"] // 2))
                bot_n = int(sg_bot.get("bottom_n") or (div["teams"] - top_n))
                reg_end_dt = _interpolate_date(d_start, d_end, 0.72)
                spl_start_dt = reg_end_dt + datetime.timedelta(days=7)

                rs_d, rs_m, rs_y = _to_base2000(d_start, self.start_dt)
                re_d, re_m, re_y = _to_base2000(reg_end_dt, self.start_dt)
                ss_d, ss_m, ss_y = _to_base2000(spl_start_dt, self.start_dt)
                se_d, se_m, se_y = _to_base2000(d_end, self.start_dt)

                # Stage 0: Regular season -> splits top_n to stgn 142 (Championship) and bot_n to stgn 111 (Relegation)
                s0_rank = []
                for pos in range(div["teams"]):
                    hgrk, lwrk = (0, top_n - 1) if pos < top_n else (top_n, div["teams"] - 1)
                    s0_rank.append(_litem(dbc_codec.TYPE_RECORD, [
                        _cint("team", pos), _cint("crk ", pos),
                        _cint("hgrk", hgrk), _cint("lwrk", lwrk),
                    ]))
                s0 = [
                    _fld("id  ", dbc_codec.TYPE_U32, self.STAGE_ID_LEAG),
                    _fld("indx", dbc_codec.TYPE_U8, 0),
                    _fld("type", dbc_codec.TYPE_U8, 1),  # League stage
                    _cint("nrds", div["rounds"]),
                    _fld("sort", dbc_codec.TYPE_LIST, sort_list),
                    _fld("prio", dbc_codec.TYPE_U8, 2),
                    _cint("subr", div["subs_rule_enum"]),
                    _fld("fxor", dbc_codec.TYPE_U8, 1),
                    _fld("edtv", dbc_codec.TYPE_U8, 1),
                    _cint("ntms", div["teams"]),
                    _fld("tems", dbc_codec.TYPE_LIST, [
                        _litem(dbc_codec.TYPE_RECORD, [_fld("id  ", dbc_codec.TYPE_U8, 1)]),
                    ]),
                    _fld("sche", dbc_codec.TYPE_LIST, [
                        _litem(dbc_codec.TYPE_RECORD, [
                            _fld("stdt", dbc_codec.TYPE_RECORD, _rel_date_rec(rs_d, rs_m, rs_y)),
                            _fld("endt", dbc_codec.TYPE_RECORD, _rel_date_rec(re_d, re_m, re_y)),
                            _fld("chcl", dbc_codec.TYPE_U8, 3),
                            _fld("mtdy", dbc_codec.TYPE_LIST, [
                                _litem(dbc_codec.TYPE_RECORD, [
                                    _fld("dyow", dbc_codec.TYPE_U8, md.get("day", 7)),
                                    _fld("time", dbc_codec.TYPE_U16, md.get("time", 1500)),
                                ])
                                for md in div["match_days"]
                            ]),
                        ])
                    ]),
                    _fld("strq", dbc_codec.TYPE_LIST, []),
                    _fld("rank", dbc_codec.TYPE_LIST, s0_rank),
                    _fld("tppr", dbc_codec.TYPE_RECORD, [
                        _cint("nrpl", top_n),
                        _fld("nmsn", dbc_codec.TYPE_RECORD, _stgn_ref(142)),
                    ]),
                    _fld("btpr", dbc_codec.TYPE_RECORD, [
                        _cint("nrpl", bot_n),
                        _fld("nmsn", dbc_codec.TYPE_RECORD, _stgn_ref(111)),
                    ]),
                    _fld("ttac", dbc_codec.TYPE_BOOL, False),
                ]
                if przm:
                    s0.append(_fld("przm", dbc_codec.TYPE_LIST, przm))
                if upper_uid and div["promotion_places"] > 0:
                    s0.append(_fld("prmr", dbc_codec.TYPE_RECORD, [
                        _fld("nrpl", dbc_codec.TYPE_U8, 0),
                        _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(upper_uid)),
                        _cint("mnpl", div["promotion_places"]),
                        _cint("mxpl", div["promotion_places"]),
                    ]))
                if lower_uid and div["relegation_places"] > 0:
                    s0.append(_fld("relr", dbc_codec.TYPE_RECORD, [
                        _fld("nrpl", dbc_codec.TYPE_U8, 0),
                        _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(lower_uid)),
                        _cint("mnpl", div["relegation_places"]),
                        _cint("mxpl", div["relegation_places"]),
                    ]))
                stages.append(_litem(dbc_codec.TYPE_RECORD, s0))

                # Stage 1: Championship Group (stgn 142)
                s1 = [
                    _fld("id  ", dbc_codec.TYPE_U32, self.STAGE_ID_PLUP),
                    _fld("indx", dbc_codec.TYPE_U8, 1),
                    _fld("type", dbc_codec.TYPE_U8, 1),
                    _fld("sort", dbc_codec.TYPE_LIST, sort_list),
                    _cint("subr", div["subs_rule_enum"]),
                    _fld("prio", dbc_codec.TYPE_U8, 4),
                    _fld("strq", dbc_codec.TYPE_LIST, [
                        _litem(dbc_codec.TYPE_RECORD, [
                            _fld("pref", dbc_codec.TYPE_BOOL, False),
                            _fld("stag", dbc_codec.TYPE_U32, self.STAGE_ID_LEAG),
                        ])
                    ]),
                    _fld("tems", dbc_codec.TYPE_LIST, [
                        _litem(dbc_codec.TYPE_RECORD, [
                            _fld("id  ", dbc_codec.TYPE_U8, 2),
                            _fld("stag", dbc_codec.TYPE_U32, self.STAGE_ID_LEAG),
                            _fld("nmsn", dbc_codec.TYPE_RECORD, _stgn_ref(142)),
                            _fld("rvtm", dbc_codec.TYPE_BOOL, False),
                            _fld("semt", dbc_codec.TYPE_U8, 2),
                        ])
                    ]),
                    _fld("sche", dbc_codec.TYPE_LIST, [
                        _litem(dbc_codec.TYPE_RECORD, [
                            _fld("chcl", dbc_codec.TYPE_U8, 3),
                            _fld("mtdy", dbc_codec.TYPE_LIST, [
                                _litem(dbc_codec.TYPE_RECORD, [
                                    _fld("dyow", dbc_codec.TYPE_U8, 7),
                                    _fld("time", dbc_codec.TYPE_U16, 1500),
                                ]),
                            ]),
                            _fld("stdt", dbc_codec.TYPE_RECORD, _rel_date_rec(ss_d, ss_m, ss_y)),
                            _fld("endt", dbc_codec.TYPE_RECORD, _rel_date_rec(se_d, se_m, se_y)),
                        ])
                    ]),
                    _fld("rank", dbc_codec.TYPE_LIST, [
                        _litem(dbc_codec.TYPE_RECORD, [_cint("team", pos), _cint("crk ", pos)])
                        for pos in range(top_n)
                    ]),
                    _fld("stnm", dbc_codec.TYPE_RECORD, _stgn_ref(142)),
                    _cint("ntms", top_n),
                    _cint("nrds", sg_top.get("rounds", 1)),
                    _fld("fxor", dbc_codec.TYPE_U8, 0),
                    _fld("edtv", dbc_codec.TYPE_U8, 1),
                    _fld("ttac", dbc_codec.TYPE_BOOL, True),
                    _fld("sths", dbc_codec.TYPE_BOOL, True),
                    _fld("shsn", dbc_codec.TYPE_BOOL, False),
                    _cint("shnt", div["teams"]),
                    _fld("ftac", dbc_codec.TYPE_LIST, [
                        _litem(dbc_codec.TYPE_RECORD, [
                            _fld("type", dbc_codec.TYPE_U8, 6),
                            _fld("fate", dbc_codec.TYPE_U8, 255),
                            _fld("lfte", dbc_codec.TYPE_U8, 255),
                            _fld("srcc", dbc_codec.TYPE_BOOL, False),
                            _fld("stag", dbc_codec.TYPE_U32, self.STAGE_ID_LEAG),
                        ])
                    ]),
                ]
                if sg_top.get("keep_points", True):
                    s1.append(_fld("exlg", dbc_codec.TYPE_LIST, [
                        _litem(dbc_codec.TYPE_RECORD, [_fld("stag", dbc_codec.TYPE_U8, 0)])
                    ]))
                    s1.append(_fld("TrSt", dbc_codec.TYPE_RECORD, [
                        _fld("srcc", dbc_codec.TYPE_BOOL, False),
                        _fld("stag", dbc_codec.TYPE_U8, 0),
                        _fld("type", dbc_codec.TYPE_U8, 0),
                    ]))
                if upper_uid and div["promotion_places"] > 0:
                    s1.append(_fld("prmr", dbc_codec.TYPE_RECORD, [
                        _cint("nrpl", div["promotion_places"]),
                        _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(upper_uid)),
                        _cint("mnpl", div["promotion_places"]),
                        _cint("mxpl", div["promotion_places"]),
                    ]))
                stages.append(_litem(dbc_codec.TYPE_RECORD, s1))

                # Stage 2: Relegation Group (stgn 111)
                s2 = [
                    _fld("id  ", dbc_codec.TYPE_U32, self.STAGE_ID_PLDN),
                    _fld("indx", dbc_codec.TYPE_U8, 2),
                    _fld("type", dbc_codec.TYPE_U8, 1),
                    _fld("sort", dbc_codec.TYPE_LIST, sort_list),
                    _cint("subr", div["subs_rule_enum"]),
                    _fld("prio", dbc_codec.TYPE_U8, 4),
                    _fld("strq", dbc_codec.TYPE_LIST, [
                        _litem(dbc_codec.TYPE_RECORD, [
                            _fld("pref", dbc_codec.TYPE_BOOL, False),
                            _fld("stag", dbc_codec.TYPE_U32, self.STAGE_ID_LEAG),
                        ])
                    ]),
                    _fld("tems", dbc_codec.TYPE_LIST, [
                        _litem(dbc_codec.TYPE_RECORD, [
                            _fld("id  ", dbc_codec.TYPE_U8, 2),
                            _fld("stag", dbc_codec.TYPE_U32, self.STAGE_ID_LEAG),
                            _fld("nmsn", dbc_codec.TYPE_RECORD, _stgn_ref(111)),
                            _fld("rvtm", dbc_codec.TYPE_BOOL, False),
                            _fld("semt", dbc_codec.TYPE_U8, 2),
                        ])
                    ]),
                    _fld("sche", dbc_codec.TYPE_LIST, [
                        _litem(dbc_codec.TYPE_RECORD, [
                            _fld("chcl", dbc_codec.TYPE_U8, 3),
                            _fld("mtdy", dbc_codec.TYPE_LIST, [
                                _litem(dbc_codec.TYPE_RECORD, [
                                    _fld("dyow", dbc_codec.TYPE_U8, 7),
                                    _fld("time", dbc_codec.TYPE_U16, 1500),
                                ]),
                            ]),
                            _fld("stdt", dbc_codec.TYPE_RECORD, _rel_date_rec(ss_d, ss_m, ss_y)),
                            _fld("endt", dbc_codec.TYPE_RECORD, _rel_date_rec(se_d, se_m, se_y)),
                        ])
                    ]),
                    _fld("rank", dbc_codec.TYPE_LIST, [
                        _litem(dbc_codec.TYPE_RECORD, [_cint("team", pos), _cint("crk ", top_n + pos)])
                        for pos in range(bot_n)
                    ]),
                    _fld("stnm", dbc_codec.TYPE_RECORD, _stgn_ref(111)),
                    _cint("ntms", bot_n),
                    _cint("nrds", sg_bot.get("rounds", 1)),
                    _fld("fxor", dbc_codec.TYPE_U8, 0),
                    _fld("edtv", dbc_codec.TYPE_U8, 1),
                    _fld("pref", dbc_codec.TYPE_BOOL, False),
                    _fld("ttac", dbc_codec.TYPE_BOOL, False),
                    _fld("ftac", dbc_codec.TYPE_LIST, [
                        _litem(dbc_codec.TYPE_RECORD, [
                            _fld("type", dbc_codec.TYPE_U8, 6),
                            _fld("fate", dbc_codec.TYPE_U8, 6),
                            _fld("lfte", dbc_codec.TYPE_U8, 6),
                            _fld("srcc", dbc_codec.TYPE_BOOL, True),
                            _fld("stag", dbc_codec.TYPE_U32, self.STAGE_ID_LEAG),
                        ]),
                        _litem(dbc_codec.TYPE_RECORD, [
                            _fld("type", dbc_codec.TYPE_U8, 6),
                            _fld("fate", dbc_codec.TYPE_U8, 4),
                            _fld("lfte", dbc_codec.TYPE_U8, 4),
                            _fld("srcc", dbc_codec.TYPE_BOOL, True),
                            _fld("stag", dbc_codec.TYPE_U32, self.STAGE_ID_LEAG),
                        ]),
                    ]),
                ]
                if sg_bot.get("keep_points", True):
                    s2.append(_fld("exlg", dbc_codec.TYPE_LIST, [
                        _litem(dbc_codec.TYPE_RECORD, [_fld("stag", dbc_codec.TYPE_U8, 0)])
                    ]))
                    s2.append(_fld("TrSt", dbc_codec.TYPE_RECORD, [
                        _fld("srcc", dbc_codec.TYPE_BOOL, False),
                        _fld("stag", dbc_codec.TYPE_U8, 0),
                        _fld("type", dbc_codec.TYPE_U8, 0),
                    ]))
                if lower_uid and div["relegation_places"] > 0:
                    s2.append(_fld("relr", dbc_codec.TYPE_RECORD, [
                        _cint("nrpl", div["relegation_places"]),
                        _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(lower_uid)),
                    ]))
                stages.append(_litem(dbc_codec.TYPE_RECORD, s2))

            else:
                # Single-stage league (with optional Promotion Playoff 'chpl' and/or Cross-Tier Relegation Playoff 'rele')
                playoff_n = int(div.get("promotion_playoff_teams") or 0)
                has_promo_playoff = (playoff_n >= 2 and upper_uid is not None)
                rel_po_places = int(div.get("relegation_playoff_places") or 0)
                has_releg_playoff = (rel_po_places >= 1 and lower_uid is not None)
                # Check if upper division hosts a cross-tier relegation playoff pulling from this division
                upper_div_rec = divs_sorted[idx - 1] if idx > 0 else None
                upper_rel_po = int(upper_div_rec.get("relegation_playoff_places") or 0) if upper_div_rec else 0
                feeds_upper_releg_po = (upper_rel_po >= 1 and upper_uid is not None and not has_promo_playoff)

                if has_promo_playoff:
                    # Snap playoff_n to power of 2 (2, 4, 8)
                    p2 = 2
                    while p2 * 2 <= playoff_n and p2 < 8:
                        p2 *= 2
                    playoff_n = p2
                oc_cfg = div.get("opening_closing")
                has_open_close = bool(
                    oc_cfg and not has_promo_playoff and not has_releg_playoff
                    and oc_cfg.get("build_stages", True)
                )
                av_cfg = div.get("average_points")
                has_avpt = bool(av_cfg and av_cfg.get("build_stages", True))
                fg_cfg = div.get("fixture_schedule_across_groups")
                fg_groups = (fg_cfg or {}).get("groups") or []
                has_group_plan = bool(
                    fg_cfg and fg_groups
                    and not has_promo_playoff and not has_releg_playoff and not has_open_close
                    and fg_cfg.get("build_stages", True)
                )
                if has_group_plan:
                    max_gid = max(
                        [int(g.get("group_index", 0)) for g in fg_groups]
                        + [int(g.get("other_group_index", 0)) for g in fg_groups]
                    )
                    gp_ngps = max(2, int(fg_cfg.get("num_groups", max_gid + 1)))
                    gp_size = max(2, div["teams"] // gp_ngps)
                if has_promo_playoff or has_releg_playoff:
                    reg_end_dt = d_end - datetime.timedelta(days=14)
                    po_start_dt = reg_end_dt + datetime.timedelta(days=4)
                elif has_open_close:
                    reg_end_dt = _interpolate_date(d_start, d_end, 0.48)
                else:
                    reg_end_dt = d_end

                ds_d, ds_m, ds_y = _to_base2000(d_start, self.start_dt)
                de_d, de_m, de_y = _to_base2000(reg_end_dt, self.start_dt)
                s0 = [
                    _fld("id  ", dbc_codec.TYPE_U32, self.STAGE_ID_GRPU if has_group_plan else self.STAGE_ID_LEAG),
                    _fld("indx", dbc_codec.TYPE_U8, 0),
                    _fld("type", dbc_codec.TYPE_U8, 2 if has_group_plan else 1),  # Group or League stage
                    _cint("nrds", div["rounds"]),
                    _fld("sort", dbc_codec.TYPE_LIST, sort_list),
                    _fld("prio", dbc_codec.TYPE_U8, 2),
                    _cint("subr", div["subs_rule_enum"]),
                    _fld("fxor", dbc_codec.TYPE_U8, 1),
                    _fld("edtv", dbc_codec.TYPE_U8, 1),
                    _cint("ntms", div["teams"]),
                    _fld("tems", dbc_codec.TYPE_LIST, [
                        _litem(dbc_codec.TYPE_RECORD, [_fld("id  ", dbc_codec.TYPE_U8, 1)]),
                    ]),
                    _fld("sche", dbc_codec.TYPE_LIST, [
                        _litem(dbc_codec.TYPE_RECORD, [
                            _fld("stdt", dbc_codec.TYPE_RECORD, _rel_date_rec(ds_d, ds_m, ds_y)),
                            _fld("endt", dbc_codec.TYPE_RECORD, _rel_date_rec(de_d, de_m, de_y)),
                            _fld("chcl", dbc_codec.TYPE_U8, 3),
                            _fld("mtdy", dbc_codec.TYPE_LIST, [
                                _litem(dbc_codec.TYPE_RECORD, [
                                    _fld("dyow", dbc_codec.TYPE_U8, md.get("day", 7)),
                                    _fld("time", dbc_codec.TYPE_U16, md.get("time", 1500)),
                                ])
                                for md in div["match_days"]
                            ]),
                        ])
                    ]),
                    _fld("strq", dbc_codec.TYPE_LIST, []),
                    _fld("rank", dbc_codec.TYPE_LIST, [
                        _litem(dbc_codec.TYPE_RECORD, [_cint("team", pos), _cint("crk ", pos)])
                        for pos in range(gp_size if has_group_plan else div["teams"])
                    ]),
                    _fld("tvty", dbc_codec.TYPE_U8, 2),
                    _fld("ttac", dbc_codec.TYPE_BOOL, True),
                ]
                if has_group_plan:
                    s0.extend([
                        _cint("ngps", gp_ngps),
                        _fld("grrl", dbc_codec.TYPE_U8, 0),
                        _fld("gnty", dbc_codec.TYPE_U8, 0),
                        _fld("gpdt", dbc_codec.TYPE_LIST, []),
                        _fld("gcfp", dbc_codec.TYPE_LIST, _build_gcfp_items(fg_groups)),
                    ])
                    if fg_cfg.get("number_matches") is not None:
                        s0.append(_cint("nmmt", int(fg_cfg["number_matches"])))
                # Official custom points (pwin / pdrw / pdef), admin deduction (pdad), per-club deductions (ptsd)
                if div["points_win"] != 3 or div["points_draw"] != 1 or div["points_loss"] != 0:
                    s0.append(_cint("pwin", div["points_win"]))
                    s0.append(_cint("pdrw", div["points_draw"]))
                    s0.append(_cint("pdef", div["points_loss"]))
                if div.get("admin_points_deduction") is not None:
                    s0.append(_cint("pdad", int(div["admin_points_deduction"])))
                if div.get("points_deductions"):
                    ptsd_items = [
                        _litem(dbc_codec.TYPE_RECORD, [
                            _fld("team", dbc_codec.TYPE_RECORD, _team_ref(pd["club_uid"])),
                            _cint("year", pd["year"]),
                            _cint("pots", pd["points"]),
                            _cint("reas", pd["reason"]),
                        ])
                        for pd in div["points_deductions"]
                    ]
                    s0.append(_fld("ptsd", dbc_codec.TYPE_LIST, ptsd_items))
                # Official per-win / per-draw / appearance / position prize money
                if div.get("win_prize_money") is not None:
                    s0.append(_fld("lwpz", dbc_codec.TYPE_RECORD, _cash_rec(div["win_prize_money"])))
                if div.get("draw_prize_money") is not None:
                    s0.append(_fld("drpz", dbc_codec.TYPE_RECORD, _cash_rec(div["draw_prize_money"])))
                if div.get("appearance_money") is not None:
                    s0.append(_fld("apmn", dbc_codec.TYPE_RECORD, _cash_rec(div["appearance_money"])))
                if przm:
                    s0.append(_fld("przm", dbc_codec.TYPE_LIST, przm))

                # Promotion rules (prmr + optional tppr)
                if has_promo_playoff:
                    auto_p = int(div["promotion_places"])
                    total_p = auto_p + 1
                    s0.append(_fld("tppr", dbc_codec.TYPE_RECORD, [
                        _cint("nrpl", playoff_n),
                        _fld("nmsn", dbc_codec.TYPE_RECORD, _stgn_ref(117)),
                        _fld("stag", dbc_codec.TYPE_U8, 1),
                    ]))
                    s0.append(_fld("prmr", dbc_codec.TYPE_RECORD, [
                        _cint("nrpl", auto_p),
                        _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(upper_uid)),
                        _cint("mnpl", total_p),
                        _cint("mxpl", total_p),
                    ]))
                elif feeds_upper_releg_po:
                    # Official 2. Bundesliga -> 1. Bundesliga relegation playoff wiring (comp_ger_second_1438.dbc)
                    auto_p = int(div["promotion_places"])
                    upper_has_po = int(upper_div_rec.get("promotion_playoff_teams") or 0) >= 2 and idx > 1
                    upper_rele_idx = 2 if upper_has_po else 1
                    s0.append(_fld("tppr", dbc_codec.TYPE_RECORD, [
                        _cint("nrpl", upper_rel_po),
                        _fld("nmsn", dbc_codec.TYPE_RECORD, _stgn_ref(117)),
                        _cint("stag", upper_rele_idx),
                        _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(upper_uid)),
                    ]))
                    s0.append(_fld("prmr", dbc_codec.TYPE_RECORD, [
                        _cint("nrpl", auto_p),
                        _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(upper_uid)),
                        _cint("mnpl", auto_p),
                        _cint("mxpl", auto_p + upper_rel_po),
                    ]))
                elif upper_uid and div["promotion_places"] > 0:
                    p_cnt = (div["promotion_places"] // gp_ngps) if has_group_plan else div["promotion_places"]
                    s0.append(_fld("prmr", dbc_codec.TYPE_RECORD, [
                        _cint("nrpl", p_cnt),
                        _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(upper_uid)),
                        _cint("mnpl", div["promotion_places"]),
                        _cint("mxpl", div["promotion_places"]),
                    ]))

                # Relegation rules (relr + optional btpr for cross-tier relegation playoff)
                rele_stage_idx = 2 if has_promo_playoff else 1
                if has_releg_playoff:
                    auto_r = int(div["relegation_places"])
                    lower_auto_p = int(divs_sorted[idx + 1]["promotion_places"]) if idx + 1 < len(divs_sorted) else auto_r
                    btpr_nmsn = [
                        _fld("id  ", dbc_codec.TYPE_U32, dbc_codec.fourcc_to_u32("nmsn")),
                        *_stgn_ref(111),
                    ]
                    s0.append(_fld("btpr", dbc_codec.TYPE_RECORD, [
                        _fld("id  ", dbc_codec.TYPE_I32, dbc_codec.fourcc_to_u32("btpr")),
                        _cint("nrpl", rel_po_places),
                        _fld("nmsn", dbc_codec.TYPE_RECORD, btpr_nmsn),
                        _cint("stag", rele_stage_idx),
                    ]))
                    s0.append(_fld("relr", dbc_codec.TYPE_RECORD, [
                        _cint("nrpl", auto_r),
                        _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(lower_uid)),
                        _cint("mnpl", auto_r),
                        _cint("mxpl", auto_r + rel_po_places),
                    ]))
                    s0.append(_fld("ftac", dbc_codec.TYPE_LIST, [
                        _litem(dbc_codec.TYPE_RECORD, [
                            _fld("type", dbc_codec.TYPE_U8, 17),
                            _cint("tppl", rel_po_places),
                            _cint("pplc", lower_auto_p),
                            _cint("bppu", rel_po_places),
                            _cint("nwpt", rel_po_places),
                            _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(lower_uid)),
                        ])
                    ]))
                elif lower_uid and div["relegation_places"] > 0:
                    r_cnt = (div["relegation_places"] // gp_ngps) if has_group_plan else div["relegation_places"]
                    s0.append(_fld("relr", dbc_codec.TYPE_RECORD, [
                        _cint("nrpl", 0 if (has_avpt and not has_open_close) else r_cnt),
                        _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(lower_uid)),
                        _cint("mnpl", div["relegation_places"]),
                        _cint("mxpl", div["relegation_places"]),
                    ]))
                if has_open_close:
                    oc_c_start = reg_end_dt + datetime.timedelta(days=7)
                    oc_op_rounds = int(oc_cfg.get("opening_rounds", max(1, div["rounds"] // 2)))
                    oc_cl_rounds = int(oc_cfg.get("closing_rounds", max(1, div["rounds"] - oc_op_rounds)))
                    op_nrds_idx = next(i for i, f in enumerate(s0) if f["tag"] == "nrds")
                    s0[op_nrds_idx] = _cint("nrds", oc_op_rounds)
                    for i, f in enumerate(s0):
                        if f["tag"] == "id  ":
                            s0[i] = _fld("id  ", dbc_codec.TYPE_U32, dbc_codec.fourcc_to_u32("lge1"))
                        elif f["tag"] == "ttac":
                            s0[i] = _fld("ttac", dbc_codec.TYPE_BOOL, False)
                        elif f["tag"] == "rank":
                            s0[i] = _fld("rank", dbc_codec.TYPE_LIST, [
                                _litem(dbc_codec.TYPE_RECORD, [
                                    _cint("team", pos), _cint("crk ", pos),
                                    _fld("hgrk", dbc_codec.TYPE_U8, 0),
                                    _cint("lwrk", div["teams"] - 1),
                                ])
                                for pos in range(div["teams"])
                            ])
                    stages.append(_litem(dbc_codec.TYPE_RECORD, s0))

                    cs_d, cs_m, cs_y = _to_base2000(oc_c_start, self.start_dt)
                    ce_d, ce_m, ce_y = _to_base2000(d_end, self.start_dt)
                    s1_oc = [
                        _fld("id  ", dbc_codec.TYPE_U32, dbc_codec.fourcc_to_u32("lge2")),
                        _fld("indx", dbc_codec.TYPE_U8, 1),
                        _fld("type", dbc_codec.TYPE_U8, 1),
                        _cint("nrds", oc_cl_rounds),
                        _fld("sort", dbc_codec.TYPE_LIST, sort_list),
                        _fld("prio", dbc_codec.TYPE_U8, 2),
                        _cint("subr", div["subs_rule_enum"]),
                        _fld("fxor", dbc_codec.TYPE_U8, 1),
                        _fld("edtv", dbc_codec.TYPE_U8, 1),
                        _cint("ntms", div["teams"]),
                        _fld("strq", dbc_codec.TYPE_LIST, [
                            _litem(dbc_codec.TYPE_RECORD, [
                                _fld("stag", dbc_codec.TYPE_U32, dbc_codec.fourcc_to_u32("lge1")),
                                _fld("pref", dbc_codec.TYPE_BOOL, False),
                                _fld("iEsT", dbc_codec.TYPE_BOOL, False),
                            ])
                        ]),
                        _fld("tems", dbc_codec.TYPE_LIST, [
                            _litem(dbc_codec.TYPE_RECORD, [_fld("id  ", dbc_codec.TYPE_U8, 1)]),
                        ]),
                        _fld("sche", dbc_codec.TYPE_LIST, [
                            _litem(dbc_codec.TYPE_RECORD, [
                                _fld("stdt", dbc_codec.TYPE_RECORD, _rel_date_rec(cs_d, cs_m, cs_y)),
                                _fld("endt", dbc_codec.TYPE_RECORD, _rel_date_rec(ce_d, ce_m, ce_y)),
                                _fld("chcl", dbc_codec.TYPE_U8, 3),
                                _fld("mtdy", dbc_codec.TYPE_LIST, [
                                    _litem(dbc_codec.TYPE_RECORD, [
                                        _fld("dyow", dbc_codec.TYPE_U8, md.get("day", 7)),
                                        _fld("time", dbc_codec.TYPE_U16, md.get("time", 1500)),
                                    ])
                                    for md in div["match_days"]
                                ]),
                            ])
                        ]),
                        _fld("rank", dbc_codec.TYPE_LIST, [
                            _litem(dbc_codec.TYPE_RECORD, [_cint("team", pos), _cint("crk ", pos)])
                            for pos in range(div["teams"])
                        ]),
                        _fld("tvty", dbc_codec.TYPE_U8, 2),
                        _fld("ttac", dbc_codec.TYPE_BOOL, True),
                    ]
                    if upper_uid and div["promotion_places"] > 0:
                        s1_oc.append(_fld("prmr", dbc_codec.TYPE_RECORD, [
                            _cint("nrpl", div["promotion_places"]),
                            _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(upper_uid)),
                            _cint("mnpl", div["promotion_places"]),
                            _cint("mxpl", div["promotion_places"]),
                        ]))
                    if lower_uid and div["relegation_places"] > 0:
                        s1_oc.append(_fld("relr", dbc_codec.TYPE_RECORD, [
                            _cint("nrpl", 0 if has_avpt else div["relegation_places"]),
                            _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(lower_uid)),
                            _cint("mnpl", div["relegation_places"]),
                            _cint("mxpl", div["relegation_places"]),
                        ]))
                    stages.append(_litem(dbc_codec.TYPE_RECORD, s1_oc))
                else:
                    stages.append(_litem(dbc_codec.TYPE_RECORD, s0))
                if not has_split and div.get("average_points") and div["average_points"].get("build_stages", True):
                    stages.append(_litem(dbc_codec.TYPE_RECORD, [
                        _fld("id  ", dbc_codec.TYPE_U32, dbc_codec.fourcc_to_u32("avgr")),
                        _cint("indx", len(stages)),
                        _fld("stnm", dbc_codec.TYPE_RECORD, _stgn_ref(225)),
                        _fld("type", dbc_codec.TYPE_U8, 8),
                        _fld("stfl", dbc_codec.TYPE_I32, 1),
                    ]))

                if has_promo_playoff:
                    po_rnds, po_fxds, _ = _build_knockout_rounds_and_fxds(
                        teams=playoff_n,
                        start_dt=po_start_dt,
                        end_dt=d_end,
                        season_start_dt=self.start_dt,
                        subs_rule_enum=div["subs_rule_enum"],
                        two_legged_semis=bool(div.get("playoff_two_legged_semis", True)),
                        two_legged_final=bool(div.get("playoff_two_legged_final", False)),
                        extra_time_penalties=True,
                        final_neutral=bool(div.get("playoff_final_neutral", True)),
                    )
                    comp_fxds.extend(po_fxds)
                    # Cup stages (type=0) do NOT use prmr; official FM27 (EFL Championship/League One & AFpp)
                    # promotes the playoff Final winner via ftac (type=52 set_league_fate, lfte=1 promoted)
                    # and clears losing playoff teams' top_playoff fate (lfte=6 none) in Stage 0.
                    po_ftac = [
                        _litem(dbc_codec.TYPE_RECORD, [
                            _fld("type", dbc_codec.TYPE_U8, 52),  # set_league_fate
                            _fld("stnm", dbc_codec.TYPE_RECORD, _stgn_ref(20)),  # Final
                            _fld("team", dbc_codec.TYPE_U8, 0),   # Winning Team
                            _fld("lfte", dbc_codec.TYPE_U8, 1),   # Promoted (lgft=1)
                            _fld("srcc", dbc_codec.TYPE_BOOL, False),
                            _fld("stag", dbc_codec.TYPE_U32, self.STAGE_ID_LEAG),
                        ])
                    ]
                    po_stgn_by_rem = {2: 20, 4: 18, 8: 17}
                    rem_po = playoff_n
                    while rem_po >= 2:
                        r_stgn = po_stgn_by_rem.get(rem_po)
                        if r_stgn is not None:
                            po_ftac.append(_litem(dbc_codec.TYPE_RECORD, [
                                _fld("type", dbc_codec.TYPE_U8, 52),  # set_league_fate
                                _fld("stnm", dbc_codec.TYPE_RECORD, _stgn_ref(r_stgn)),
                                _fld("team", dbc_codec.TYPE_U8, 1),   # Losing Team
                                _fld("lfte", dbc_codec.TYPE_U8, 6),   # No Fate (lgft=6)
                                _fld("srcc", dbc_codec.TYPE_BOOL, False),
                                _fld("stag", dbc_codec.TYPE_U32, self.STAGE_ID_LEAG),
                            ]))
                        rem_po //= 2
                    s1_po = [
                        _fld("id  ", dbc_codec.TYPE_U32, self.STAGE_ID_CHPL),
                        _fld("indx", dbc_codec.TYPE_U8, 1),
                        _fld("type", dbc_codec.TYPE_U8, 0),  # Cup/Playoff knockout stage
                        _fld("strq", dbc_codec.TYPE_LIST, [
                            _litem(dbc_codec.TYPE_RECORD, [
                                _fld("pref", dbc_codec.TYPE_BOOL, False),
                                _fld("stag", dbc_codec.TYPE_U32, self.STAGE_ID_LEAG),
                            ])
                        ]),
                        _fld("tems", dbc_codec.TYPE_LIST, [
                            _litem(dbc_codec.TYPE_RECORD, [
                                _fld("id  ", dbc_codec.TYPE_U8, 2),
                                _fld("stag", dbc_codec.TYPE_U32, self.STAGE_ID_LEAG),
                                _fld("nmsn", dbc_codec.TYPE_RECORD, _stgn_ref(117)),
                                _fld("rvtm", dbc_codec.TYPE_BOOL, False),
                                _fld("semt", dbc_codec.TYPE_U8, 2),
                            ])
                        ]),
                        _fld("stnm", dbc_codec.TYPE_RECORD, _stgn_ref(117)),
                        _fld("srnd", dbc_codec.TYPE_RECORD, [
                            _cint("subr", div["subs_rule_enum"]),
                            _fld("prio", dbc_codec.TYPE_U8, 4),
                        ]),
                        _fld("rnds", dbc_codec.TYPE_LIST, po_rnds),
                        _fld("ftac", dbc_codec.TYPE_LIST, po_ftac),
                        _cint("ntms", playoff_n),
                    ]
                    stages.append(_litem(dbc_codec.TYPE_RECORD, s1_po))

                if has_releg_playoff:
                    # Official Bundesliga Cross-Tier Relegation Playoff (comp_ger_first_1437.dbc stage[1] 'rele')
                    rele_ntms = rel_po_places * 2
                    rele_legs = 2 if div.get("relegation_playoff_two_legged", True) else 1
                    rele_stgn = 111
                    r1_dt = po_start_dt + datetime.timedelta(days=2)
                    r2_dt = d_end
                    r1_d, r1_m, r1_y = _to_base2000(r1_dt, self.start_dt)
                    r2_d, r2_m, r2_y = _to_base2000(r2_dt, self.start_dt)
                    draw_dt = r1_dt - datetime.timedelta(days=2)
                    dd_d, dd_m, dd_y = _to_base2000(draw_dt, self.start_dt)
                    rele_drdt = [
                        _fld("time", dbc_codec.TYPE_U16, 1200),
                        _fld("dyow", dbc_codec.TYPE_U8, 4),
                        _fld("dyom", dbc_codec.TYPE_U8, dd_d),
                        _fld("mont", dbc_codec.TYPE_U8, dd_m),
                        _fld("year", dbc_codec.TYPE_U16, dd_y),
                    ]
                    if rele_legs == 2:
                        rele_date = [_fld("mtrl", dbc_codec.TYPE_U8, 0), _cint("mnsn", rele_stgn), _fld("sbsn", dbc_codec.TYPE_U8, 3)]
                        rele_dat2 = [_fld("mtrl", dbc_codec.TYPE_U8, 3), _cint("mnsn", rele_stgn), _fld("sbsn", dbc_codec.TYPE_U8, 4)]
                        comp_fxds.append(_litem(dbc_codec.TYPE_RECORD, [
                            _fld("time", dbc_codec.TYPE_U16, 1930),
                            _fld("strl", dbc_codec.TYPE_U8, 1),
                            _fld("hidl", dbc_codec.TYPE_U8, 100),
                            _fld("lwdl", dbc_codec.TYPE_U8, 100),
                            _fld("dyow", dbc_codec.TYPE_U8, 5),
                            _fld("dyom", dbc_codec.TYPE_U8, r1_d),
                            _fld("mont", dbc_codec.TYPE_U8, r1_m),
                            _fld("year", dbc_codec.TYPE_U16, r1_y),
                            _cint("mnsn", rele_stgn),
                            _fld("sbsn", dbc_codec.TYPE_U8, 3),
                        ]))
                        comp_fxds.append(_litem(dbc_codec.TYPE_RECORD, [
                            _fld("time", dbc_codec.TYPE_U16, 1930),
                            _fld("strl", dbc_codec.TYPE_U8, 1),
                            _fld("hidl", dbc_codec.TYPE_U8, 100),
                            _fld("lwdl", dbc_codec.TYPE_U8, 100),
                            _fld("dyow", dbc_codec.TYPE_U8, 2),
                            _fld("dyom", dbc_codec.TYPE_U8, r2_d),
                            _fld("mont", dbc_codec.TYPE_U8, r2_m),
                            _fld("year", dbc_codec.TYPE_U16, r2_y),
                            _cint("mnsn", rele_stgn),
                            _fld("sbsn", dbc_codec.TYPE_U8, 4),
                        ]))
                    else:
                        rele_date = [_fld("mtrl", dbc_codec.TYPE_U8, 3), _cint("mnsn", rele_stgn)]
                        rele_dat2 = None
                        comp_fxds.append(_litem(dbc_codec.TYPE_RECORD, [
                            _fld("time", dbc_codec.TYPE_U16, 1930),
                            _fld("strl", dbc_codec.TYPE_U8, 1),
                            _fld("hidl", dbc_codec.TYPE_U8, 100),
                            _fld("lwdl", dbc_codec.TYPE_U8, 100),
                            _fld("dyow", dbc_codec.TYPE_U8, 7),
                            _fld("dyom", dbc_codec.TYPE_U8, r2_d),
                            _fld("mont", dbc_codec.TYPE_U8, r2_m),
                            _fld("year", dbc_codec.TYPE_U16, r2_y),
                            _cint("mnsn", rele_stgn),
                        ]))
                    rele_rnd = [
                        _cint("ntms", rele_ntms),
                        _cint("nmmt", rel_po_places),
                        _fld("drdt", dbc_codec.TYPE_RECORD, rele_drdt),
                        _fld("date", dbc_codec.TYPE_RECORD, rele_date),
                        _cint("nmxt", rele_ntms),
                        _cint("nmlg", rele_legs),
                        _fld("strl", dbc_codec.TYPE_U8, 1 if rele_legs == 2 else 2),
                        _cint("subr", div["subs_rule_enum"]),
                        _fld("nmrp", dbc_codec.TYPE_U8, 0),
                    ]
                    if rele_dat2 is not None:
                        rele_rnd.append(_fld("dat2", dbc_codec.TYPE_RECORD, rele_dat2))
                    rele_rnd.append(_fld("iqum", dbc_codec.TYPE_BOOL, False))
                    rele_rnd.append(_fld("tvty", dbc_codec.TYPE_U8, 1))
                    lower_auto_p = int(divs_sorted[idx + 1]["promotion_places"]) if idx + 1 < len(divs_sorted) else int(div["relegation_places"])
                    lower_stage_count = 1
                    if idx + 1 < len(divs_sorted):
                        ldiv = divs_sorted[idx + 1]
                        if ldiv.get("split_groups"):
                            lower_stage_count = 1 + len(ldiv["split_groups"])
                        else:
                            l_has_promo = int(ldiv.get("promotion_playoff_teams") or 0) >= 2
                            l_has_releg = int(ldiv.get("relegation_playoff_places") or 0) >= 1 and (
                                (idx + 2 < len(divs_sorted)) or bool(ldiv.get("lower_comp_uid"))
                            )
                            lower_stage_count = 1 + (1 if l_has_promo else 0) + (1 if l_has_releg else 0)
                    rele_ftac = [
                        # Upper team wins -> stays (No Fate)
                        _litem(dbc_codec.TYPE_RECORD, [
                            _fld("type", dbc_codec.TYPE_U8, 52),
                            _fld("team", dbc_codec.TYPE_U8, 0),
                            _fld("lfte", dbc_codec.TYPE_U8, 6),
                            _fld("srcc", dbc_codec.TYPE_BOOL, False),
                            _fld("stag", dbc_codec.TYPE_I32, self.STAGE_ID_LEAG),
                            _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(div["comp_uid"])),
                        ]),
                        # Upper team loses -> Relegated (lfte=4)
                        _litem(dbc_codec.TYPE_RECORD, [
                            _fld("type", dbc_codec.TYPE_U8, 52),
                            _fld("team", dbc_codec.TYPE_U8, 1),
                            _fld("lfte", dbc_codec.TYPE_U8, 4),
                            _fld("srcc", dbc_codec.TYPE_BOOL, True),
                            _fld("stag", dbc_codec.TYPE_I32, self.STAGE_ID_LEAG),
                            _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(div["comp_uid"])),
                        ]),
                        # Lower team wins -> Promoted (lfte=1)
                        _litem(dbc_codec.TYPE_RECORD, [
                            _fld("type", dbc_codec.TYPE_U8, 52),
                            _fld("team", dbc_codec.TYPE_U8, 0),
                            _fld("lfte", dbc_codec.TYPE_U8, 1),
                            _fld("srcc", dbc_codec.TYPE_BOOL, False),
                            _fld("stag", dbc_codec.TYPE_U8, 0),
                            _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(lower_uid)),
                        ]),
                        # Lower team loses -> stays in lower division (No Fate)
                        _litem(dbc_codec.TYPE_RECORD, [
                            _fld("type", dbc_codec.TYPE_U8, 52),
                            _fld("team", dbc_codec.TYPE_U8, 1),
                            _fld("lfte", dbc_codec.TYPE_U8, 6),
                            _fld("srcc", dbc_codec.TYPE_BOOL, False),
                            _fld("stag", dbc_codec.TYPE_U8, 0),
                            _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(lower_uid)),
                        ]),
                    ]
                    s_rele = [
                        _fld("id  ", dbc_codec.TYPE_U32, self.STAGE_ID_RELE),
                        _cint("indx", rele_stage_idx),
                        _fld("type", dbc_codec.TYPE_U8, 0),
                        _cint("ntms", rele_ntms),
                        _fld("strq", dbc_codec.TYPE_LIST, [
                            _litem(dbc_codec.TYPE_RECORD, [
                                _fld("stag", dbc_codec.TYPE_U8, 0),
                                _fld("pref", dbc_codec.TYPE_BOOL, False),
                                _fld("iEsT", dbc_codec.TYPE_BOOL, False),
                            ]),
                            _litem(dbc_codec.TYPE_RECORD, [
                                _fld("stag", dbc_codec.TYPE_U8, 0),
                                _fld("pref", dbc_codec.TYPE_BOOL, False),
                                _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(lower_uid)),
                                _fld("iEsT", dbc_codec.TYPE_BOOL, False),
                            ]),
                        ]),
                        _fld("advs", dbc_codec.TYPE_LIST, [
                            _litem(dbc_codec.TYPE_RECORD, [
                                _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(lower_uid)),
                                _cint("indx", lower_stage_count),
                                _fld("stnm", dbc_codec.TYPE_RECORD, _stgn_ref(117)),
                            ]),
                        ]),
                        _fld("tems", dbc_codec.TYPE_LIST, [
                            _litem(dbc_codec.TYPE_RECORD, [
                                _fld("id  ", dbc_codec.TYPE_U8, 2),
                                _fld("stag", dbc_codec.TYPE_U8, 0),
                                _fld("nmsn", dbc_codec.TYPE_RECORD, _stgn_ref(111)),
                            ]),
                            _litem(dbc_codec.TYPE_RECORD, [
                                _fld("id  ", dbc_codec.TYPE_U8, 2),
                                _fld("stag", dbc_codec.TYPE_U8, 0),
                                _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(lower_uid)),
                                _fld("nmsn", dbc_codec.TYPE_RECORD, _stgn_ref(117)),
                                _fld("ncmp", dbc_codec.TYPE_RECORD, _comp_ref(div["comp_uid"])),
                            ]),
                            _litem(dbc_codec.TYPE_RECORD, [
                                _fld("id  ", dbc_codec.TYPE_U8, 3),
                                _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(lower_uid)),
                                _cint("nprt", lower_auto_p),
                                _cint("nplt", rel_po_places),
                            ]),
                        ]),
                        _fld("stnm", dbc_codec.TYPE_RECORD, _stgn_ref(111)),
                        _fld("srnd", dbc_codec.TYPE_RECORD, [
                            _fld("id  ", dbc_codec.TYPE_I32, dbc_codec.fourcc_to_u32("srnd")),
                            _cint("subr", div["subs_rule_enum"]),
                            _fld("prio", dbc_codec.TYPE_U8, 2),
                            _fld("drrl", dbc_codec.TYPE_U32, 67108864),
                            _fld("tvty", dbc_codec.TYPE_U8, 2),
                        ]),
                        _fld("rnds", dbc_codec.TYPE_LIST, [_litem(dbc_codec.TYPE_RECORD, rele_rnd)]),
                        _fld("ftac", dbc_codec.TYPE_LIST, rele_ftac),
                    ]
                    stages.append(_litem(dbc_codec.TYPE_RECORD, s_rele))

            comp_rec = [
                _fld("ftye", dbc_codec.TYPE_U8, 1),
                _fld("vers", dbc_codec.TYPE_U16, 999),
                _fld("type", dbc_codec.TYPE_U8, 1),
                _cint("levl", div["level"]),
                _fld("year", dbc_codec.TYPE_U16, 2000),
                _fld("ygap", dbc_codec.TYPE_U8, 1),
                _fld("bsyr", dbc_codec.TYPE_U16, 2000),
                _fld("dcin", dbc_codec.TYPE_U8, 0),
                _fld("dtrn", dbc_codec.TYPE_RECORD, dtrn),
                _cint("fxri", div_fxri.get(div["comp_uid"], 0)),
                _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(div["comp_uid"])),
                _fld("stgs", dbc_codec.TYPE_LIST, stages),
                _fld("Bran", dbc_codec.TYPE_U8, 0),
                _fld("inac", dbc_codec.TYPE_BOOL, False),
                _fld("ilgf", dbc_codec.TYPE_BOOL, False),
            ]
            if not has_split and div.get("average_points") and div["average_points"].get("build_stages", True):
                av_spec = dict(div["average_points"])
                if has_open_close and av_spec.get("index_2") is None and int(av_spec.get("index", 0)) == 0:
                    av_spec["index_2"] = 1
                comp_rec.append(_fld("avpt", dbc_codec.TYPE_RECORD, _build_avpt_record(
                    av_spec,
                    default_teams=div["teams"],
                    relegation_places=int(div["relegation_places"] or 0),
                    allow_releg=bool(lower_uid and not has_releg_playoff),
                )))
            if comp_fxds:
                comp_rec.append(_fld("fxds", dbc_codec.TYPE_LIST, comp_fxds))
            if feeds_upper_releg_po:
                comp_rec.append(_fld("vsdp", dbc_codec.TYPE_LIST, [
                    _litem(dbc_codec.TYPE_RECORD, [
                        _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(upper_uid)),
                        _cint("indx", upper_rele_idx),
                        _fld("id  ", dbc_codec.TYPE_I32, 1061109567),
                    ])
                ]))
            if has_split:
                comp_rec.append(_fld("sfal", dbc_codec.TYPE_LIST, [
                    _litem(dbc_codec.TYPE_RECORD, [
                        _fld("sfar", dbc_codec.TYPE_U8, 2),
                        _fld("indx", dbc_codec.TYPE_U8, 1),
                        _fld("sths", dbc_codec.TYPE_BOOL, True),
                    ])
                ]))
            fles.append(_litem(dbc_codec.TYPE_RECORD, comp_rec))

        # Inactive lower divisions (so bottom active tier can relegate cleanly)
        for in_uid, in_lvl in inactive_needed:
            fles.append(_litem(dbc_codec.TYPE_RECORD, [
                _fld("ftye", dbc_codec.TYPE_U8, 1),
                _fld("Bran", dbc_codec.TYPE_U8, 0),
                _fld("vers", dbc_codec.TYPE_U16, 999),
                _fld("year", dbc_codec.TYPE_U16, 2000),
                _fld("ygap", dbc_codec.TYPE_U8, 1),
                _fld("type", dbc_codec.TYPE_U8, 1),
                _fld("inac", dbc_codec.TYPE_BOOL, True),
                _fld("bsyr", dbc_codec.TYPE_U16, 2000),
                _fld("dtrn", dbc_codec.TYPE_RECORD, [
                    _fld("stmn", dbc_codec.TYPE_U8, 1),
                    _fld("styo", dbc_codec.TYPE_U8, 0),
                    _fld("enmn", dbc_codec.TYPE_U8, 1),
                    _fld("enyo", dbc_codec.TYPE_U8, 0),
                ]),
                _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(in_uid)),
                _cint("levl", in_lvl),
            ]))

        # Domestic Cups (ftye=1, type=2, stage type=0; supports staggered entry_rounds + 3rd-place playoff!)
        for cup in self.cups:
            entry_rounds = cup.get("entry_rounds") or []
            if entry_rounds:
                # Collect source divisions in staggered entry order (lowest tier enters first -> highest enters last)
                ordered_src = []
                for er in entry_rounds:
                    for suid in er.get("source_div_uids", []):
                        if suid not in ordered_src:
                            ordered_src.append(suid)
                src_uids = ordered_src or cup["source_div_uids"] or [d["comp_uid"] for d in reversed(divs_sorted)]
                cup_teams = sum(int(er.get("new_teams", er["teams"] if i == 0 else 0)) for i, er in enumerate(entry_rounds))
            else:
                src_uids = cup["source_div_uids"] or [d["comp_uid"] for d in reversed(divs_sorted)]
                avail_teams = sum(d["teams"] for d in divs_sorted if d["comp_uid"] in src_uids)
                cup_teams = cup["teams"]
                if avail_teams > 0 and cup_teams > avail_teams:
                    p2 = 1
                    while p2 * 2 <= avail_teams:
                        p2 *= 2
                    cup_teams = p2

            tems = [
                _litem(dbc_codec.TYPE_RECORD, [
                    _fld("id  ", dbc_codec.TYPE_U8, 1),
                    _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(suid)),
                    _fld("semt", dbc_codec.TYPE_U8, 0),
                    _cint("seed", s_idx),
                ])
                for s_idx, suid in enumerate(src_uids)
            ]

            c_start = datetime.date.fromisoformat(cup["start_date"]) + datetime.timedelta(days=21)
            c_end = datetime.date.fromisoformat(cup["end_date"])
            rounds, fxds, _ = _build_knockout_rounds_and_fxds(
                teams=cup_teams,
                start_dt=c_start,
                end_dt=c_end,
                season_start_dt=self.start_dt,
                subs_rule_enum=cup["subs_rule_enum"],
                two_legged_semis=cup["two_legged_semis"],
                two_legged_quarters=cup.get("two_legged_quarters", False),
                two_legged_all_except_final=cup.get("two_legged_all_except_final", False),
                two_legged_final=cup.get("two_legged_final", False),
                extra_time_penalties=cup["extra_time_penalties"],
                round_dates=cup.get("round_dates"),
                final_neutral=cup.get("final_neutral", True),
                third_place_playoff=cup.get("third_place_playoff", False),
                entry_rounds=entry_rounds if entry_rounds else None,
            )

            fles.append(_litem(dbc_codec.TYPE_RECORD, [
                _fld("ftye", dbc_codec.TYPE_U8, 1),
                _fld("Bran", dbc_codec.TYPE_U8, 0),
                _fld("vers", dbc_codec.TYPE_U16, 999),
                _fld("year", dbc_codec.TYPE_U16, 2000),
                _fld("ygap", dbc_codec.TYPE_U8, 1),
                _cint("type", cup["cup_type"]),
                _fld("inac", dbc_codec.TYPE_BOOL, False),
                _fld("bsyr", dbc_codec.TYPE_U16, 2000),
                _fld("dtrn", dbc_codec.TYPE_RECORD, dtrn),
                _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(cup["comp_uid"])),
                _fld("stgs", dbc_codec.TYPE_LIST, [
                    _litem(dbc_codec.TYPE_RECORD, [
                        _fld("id  ", dbc_codec.TYPE_U32, self.STAGE_ID_CUP),
                        _fld("indx", dbc_codec.TYPE_U8, 0),
                        _fld("type", dbc_codec.TYPE_U8, 0),  # Cup knockout stage
                        _fld("strq", dbc_codec.TYPE_LIST, []),
                        _fld("tems", dbc_codec.TYPE_LIST, tems),
                        _fld("srnd", dbc_codec.TYPE_RECORD, [
                            _cint("subr", cup["subs_rule_enum"]),
                            _fld("prio", dbc_codec.TYPE_U8, 3),
                        ]),
                        _fld("rnds", dbc_codec.TYPE_LIST, rounds),
                        _fld("ftac", dbc_codec.TYPE_LIST, []),
                        _fld("mntm", dbc_codec.TYPE_U8, 2),
                        _cint("mxtm", cup_teams),
                        _fld("srst", dbc_codec.TYPE_U8, 3),
                        _fld("ctll", dbc_codec.TYPE_LIST, []),
                        _fld("rvtm", dbc_codec.TYPE_BOOL, True),
                    ])
                ]),
                _fld("fxds", dbc_codec.TYPE_LIST, fxds),
                _fld("fxri", dbc_codec.TYPE_U8, 255),
                _fld("levl", dbc_codec.TYPE_U8, 0),
                _fld("dcin", dbc_codec.TYPE_U8, 0),
            ]))

        # Super Cups (ftye=1, type=5, Cyprus-verified 3-entry tems: League Champ + Cup Winner + League Runner-Up)
        for scup in self.super_cups:
            sc_d, sc_m = _parse_mmdd(scup["date_mmdd"])
            sc_y = self._window_year(sc_m)
            draw_dt = datetime.date(sc_y, sc_m, sc_d) - datetime.timedelta(days=10)
            mtrl_dec = 3 if scup["extra_time_penalties"] else 2
            fles.append(_litem(dbc_codec.TYPE_RECORD, [
                _fld("ftye", dbc_codec.TYPE_U8, 1),
                _fld("Bran", dbc_codec.TYPE_U8, 0),
                _fld("vers", dbc_codec.TYPE_U16, 999),
                _fld("year", dbc_codec.TYPE_U16, 2000),
                _fld("ygap", dbc_codec.TYPE_U8, 1),
                _fld("type", dbc_codec.TYPE_U8, 5),  # Super Cup
                _fld("inac", dbc_codec.TYPE_BOOL, False),
                _fld("bsyr", dbc_codec.TYPE_U16, 2000),
                _fld("dtrn", dbc_codec.TYPE_RECORD, dtrn),
                _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(scup["comp_uid"])),
                _fld("levl", dbc_codec.TYPE_U8, 0),
                _fld("stgs", dbc_codec.TYPE_LIST, [
                    _litem(dbc_codec.TYPE_RECORD, [
                        _fld("id  ", dbc_codec.TYPE_U32, self.STAGE_ID_CUP),
                        _fld("indx", dbc_codec.TYPE_U8, 0),
                        _fld("type", dbc_codec.TYPE_U8, 0),
                        _fld("strq", dbc_codec.TYPE_LIST, []),
                        _fld("tems", dbc_codec.TYPE_LIST, [
                            _litem(dbc_codec.TYPE_RECORD, [
                                _fld("id  ", dbc_codec.TYPE_U8, 9),  # League Champion
                                _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(scup["league_uid"])),
                            ]),
                            _litem(dbc_codec.TYPE_RECORD, [
                                _fld("id  ", dbc_codec.TYPE_U8, 9),  # Cup Winner
                                _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(scup["cup_uid"])),
                            ]),
                            _litem(dbc_codec.TYPE_RECORD, [
                                _fld("id  ", dbc_codec.TYPE_U8, 10),  # League Runner-up fallback
                                _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(scup["league_uid"])),
                            ]),
                        ]),
                        _fld("srnd", dbc_codec.TYPE_RECORD, [
                            _cint("subr", scup["subs_rule_enum"]),
                            _fld("prio", dbc_codec.TYPE_U8, 5),
                        ]),
                        _fld("rnds", dbc_codec.TYPE_LIST, [
                            _litem(dbc_codec.TYPE_RECORD, [
                                _fld("ntms", dbc_codec.TYPE_U8, 2),
                                _fld("nmmt", dbc_codec.TYPE_U8, 1),
                                _fld("drdt", dbc_codec.TYPE_RECORD, [
                                    _fld("dyow", dbc_codec.TYPE_U8, 1),
                                    _fld("dyom", dbc_codec.TYPE_U8, draw_dt.day),
                                    _fld("mont", dbc_codec.TYPE_U8, draw_dt.month),
                                    _fld("year", dbc_codec.TYPE_U16, draw_dt.year),
                                    _fld("time", dbc_codec.TYPE_U16, 1200),
                                ]),
                                _fld("date", dbc_codec.TYPE_RECORD, [
                                    _fld("mtrl", dbc_codec.TYPE_U8, mtrl_dec),
                                    _fld("mnsn", dbc_codec.TYPE_U8, 20),
                                ]),
                                _fld("nmxt", dbc_codec.TYPE_U8, 2),
                                _fld("nmlg", dbc_codec.TYPE_U8, 1),
                                _fld("strl", dbc_codec.TYPE_U8, 2),  # Neutral venue
                                _cint("subr", scup["subs_rule_enum"]),
                                _fld("nmrp", dbc_codec.TYPE_U8, 0),
                            ])
                        ]),
                        _fld("ftac", dbc_codec.TYPE_LIST, []),
                        _fld("ntms", dbc_codec.TYPE_U8, 2),
                        _fld("dasn", dbc_codec.TYPE_BOOL, True),
                    ])
                ]),
                _fld("fxds", dbc_codec.TYPE_LIST, [
                    _litem(dbc_codec.TYPE_RECORD, [
                        _fld("mnsn", dbc_codec.TYPE_U8, 20),
                        _fld("dyow", dbc_codec.TYPE_U8, 7),
                        _fld("dyom", dbc_codec.TYPE_U8, sc_d),
                        _fld("mont", dbc_codec.TYPE_U8, sc_m),
                        _fld("year", dbc_codec.TYPE_U16, sc_y),
                        _fld("time", dbc_codec.TYPE_U16, 1935),
                        _fld("strl", dbc_codec.TYPE_U8, 1),
                        _fld("hidl", dbc_codec.TYPE_U8, 100),
                        _fld("lwdl", dbc_codec.TYPE_U8, 100),
                    ])
                ]),
                _fld("fxri", dbc_codec.TYPE_U8, 255),
            ]))

        for ac in self.advanced_comps:
            fles.append(_litem(dbc_codec.TYPE_RECORD, self._build_advanced_comp_record(ac, dtrn, div_fxri)))

        apply_entity_extra_fields(fles, self.divisions + self.cups + self.super_cups + self.advanced_comps)
        apply_root_extra_fields(fles, self.root_extra_fields)
        return fles

    def build_dbc_doc(self) -> dict:
        verf_list = [_litem(dbc_codec.TYPE_STRING, v) for v in self.verified_versions]
        summary = [
            _fld("dchc", dbc_codec.TYPE_U64, len(self.db_patch.changes)),
            _fld("rlgr", dbc_codec.TYPE_RECORD, [_fld("nati", dbc_codec.TYPE_U32, self.nation_uid)]),
            _fld("desc", dbc_codec.TYPE_STRING, self.description),
            _fld("auth", dbc_codec.TYPE_STRING, self.author),
            _fld("vers", dbc_codec.TYPE_U16, dbc_codec.DEFAULT_VERS),
            _fld("beta", dbc_codec.TYPE_BOOL, False),
            _fld("verf", dbc_codec.TYPE_LIST, verf_list),
        ]
        meta = [
            _fld("XSvC", dbc_codec.TYPE_U8, 1),
            _fld("EdBr", dbc_codec.TYPE_STRING, dbc_codec.DEFAULT_ED_BRANCH),
            _date_fld("EdDt", self.edit_date),
            _fld("verf", dbc_codec.TYPE_LIST, verf_list),
            _fld("desc", dbc_codec.TYPE_STRING, self.description),
            _fld("fles", dbc_codec.TYPE_LIST, self._build_advanced_fles()),
            _fld("auth", dbc_codec.TYPE_STRING, self.author),
            _fld("orvs", dbc_codec.TYPE_NULL, None),
            _fld("svvs", dbc_codec.TYPE_STRING, dbc_codec.DEFAULT_DB_VER),
            _fld("EDvb", dbc_codec.TYPE_U8, 1),
            _fld("EDfb", dbc_codec.TYPE_NULL, None),
            _fld("rlgr", dbc_codec.TYPE_RECORD, self._build_rlgr_record()),
            _fld("vers", dbc_codec.TYPE_U16, dbc_codec.DEFAULT_VERS),
            _fld("RGvs", dbc_codec.TYPE_U16, dbc_codec.DEFAULT_RGVS),
            _fld("beta", dbc_codec.TYPE_BOOL, False),
        ]
        if self.advanced_overrides:
            meta = apply_advanced_overrides(meta, self.advanced_overrides)
        return {
            "header_hex": dbc_codec.DBC_MAGIC.hex(),
            "summary": summary,
            "meta": meta,
            "changes": self.db_patch.changes,
        }

    def write_fmf(self, out_path: str, magic: bytes = b"afe.", comp_mode: int = 0) -> dict:
        dbc_bytes = dbc_codec.encode_dbc(self.build_dbc_doc())
        aom_bytes = dbc_codec.encode_aom(self.db_patch.build_aom_doc())
        title_b = self.title.encode("utf-8")
        dbc_name_b = _safe_fmf_stem(self.title).encode("utf-8")
        now_ts = int(datetime.datetime.now().timestamp())
        fmf_bytes = fmf_pack.build_fmf(
            title=title_b,
            top_entries=[(dbc_name_b, b".dbc", dbc_bytes, now_ts, now_ts)],
            folder_entries=[(b"_data", [(b"details", b".aom", aom_bytes, now_ts, now_ts)])],
            magic=magic,
            comp_mode=comp_mode,
        )
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        with open(out_path, "wb") as f:
            f.write(fmf_bytes)
        return {
            "out_path": out_path,
            "fmf_size": len(fmf_bytes),
            "dbc_size": len(dbc_bytes),
            "aom_size": len(aom_bytes),
            "divisions": len(self.divisions),
            "cups": len(self.cups),
            "super_cups": len(self.super_cups),
            "changes": len(self.db_patch.changes),
            "dbc_bytes": dbc_bytes,
            "aom_bytes": aom_bytes,
        }


class TournamentRuleBuilder:
    """Build FM27 Continental Club (`ftye=5`) & International (`ftye=6`) Tournament Rules.

    Supports:
      - Continental club competitions (`scope="continent"`, `type=12` club_finals), e.g. custom
        Champions League / Asian Super Cup with group stage (`type=2`) + knockout (`type=0`) or pure knockout.
      - International national-team tournaments (`scope="international"`, `type=6` international_finals
        or `type=10` main_continental_international_finals), with configurable `year_interval` (`ygap`, e.g. 4 years).
      - Companion DB edits via `self.db_patch` (same spec JSON format as `LeagueRuleBuilder`).
    """

    STAGE_ID_LEAG = 0x6C656167  # 'leag' (Swiss / League Phase)
    STAGE_ID_GRPU = 0x67727075  # 'grpu'
    STAGE_ID_CUP  = 0x63757020  # 'cup '

    def __init__(self, title: str, scope: str = "continent", continent=None,
                 author: str = "FM27AI", description: str = "",
                 season_start: str = "2026-09-01", season_end: str = "2027-05-30",
                 edit_date: str = None, verified_versions: list = None):
        if scope not in ("continent", "international"):
            raise ValueError(f"TournamentRuleBuilder scope 仅支持 'continent' 或 'international'，实际为 {scope!r}")
        self.title = title
        self.scope = scope
        self.continent_uid = _resolve_continent_uid(continent) if continent is not None else None
        if scope == "continent" and self.continent_uid is None:
            raise ValueError("scope='continent' 必须指定 continent（如 'Asia' / 'Europe' / 2 / 3）")
        self.author = author
        self.description = description or title
        self.season_start = season_start
        self.season_end = season_end
        self.start_dt = datetime.date.fromisoformat(season_start)
        self.end_dt = datetime.date.fromisoformat(season_end)
        self.is_cross_year = self.end_dt.year > self.start_dt.year
        self.edit_date = edit_date or datetime.date.today().isoformat()
        self.verified_versions = verified_versions if verified_versions is not None else ["27.0.0"]
        self.discipline = {"yellow_limit": 3, "yellow_ban": 1, "red_ban": 1}
        self.tournaments = []
        self.advanced_overrides = []
        self.root_extra_fields = []
        self.db_patch = dbc_codec.PatchBuilder(
            title=title, author=author, description=self.description, edit_date=self.edit_date
        )

    def add_tournament(self, comp, teams: int = 32, groups: int = 8,
                       group_rounds: int = 2, knockout_teams: int = 16,
                       format: str = "auto",
                       league_phase_matches: int = 8,
                       direct_knockout_teams: int = 8,
                       playoff_knockout_teams: int = 16,
                       comp_type: int = None, year_interval: int = None,
                       base_year: int = 2026,
                       start_date: str = None, end_date: str = None,
                       group_end_date: str = None,
                       two_legged_knockout: bool = None,
                       two_legged_semis: bool = False,
                       two_legged_quarters: bool = False,
                       two_legged_final: bool = False,
                       third_place_playoff: bool = False,
                       extra_time_penalties: bool = True,
                       subs_rule_enum: int = 67,
                       tiebreakers: list = None,
                       points_win: int = 3, points_draw: int = 1, points_loss: int = 0,
                       win_prize_money: int = None,
                       draw_prize_money: int = None,
                       appearance_money: int = None,
                       prize_money: list = None,
                       source_comps: list = None,
                       team_source_id: int = None,
                       continent=None,
                       round_dates: list = None,
                       host_nations: list = None, extra_fields: list = None,
                       host_stadiums: list = None,
                       host_selection_rule: int = 9,
                       attendance_prize_money: list = None,
                       extra_tv_money: dict = None, continental_money: dict = None):
        comp_uid = fm27_db_index.resolve_uid("comp", comp)
        default_ctype = 12 if self.scope == "continent" else 6
        default_ygap = 1 if self.scope == "continent" else 4
        default_two_leg = (self.scope == "continent")
        src_uids = [fm27_db_index.resolve_uid("comp", c) for c in (source_comps or [])]
        cont_uid = _resolve_continent_uid(continent) if continent is not None else self.continent_uid
        fmt = str(format or "auto").strip().lower()
        if fmt == "auto":
            fmt = "groups_knockout" if int(groups) >= 2 else "knockout"
        feature_extras = list(extra_fields or [])
        feature_extras.extend(_competition_financial_extras(
            attendance_prize_money=attendance_prize_money,
            extra_tv_money=extra_tv_money,
            continental_money=continental_money,
        ))
        self.tournaments.append({
            "comp_uid": comp_uid,
            "format": fmt,
            "teams": int(teams),
            "groups": int(groups),
            "group_rounds": int(group_rounds),
            "knockout_teams": int(knockout_teams),
            "league_phase_matches": int(league_phase_matches),
            "direct_knockout_teams": int(direct_knockout_teams),
            "playoff_knockout_teams": int(playoff_knockout_teams),
            "comp_type": int(comp_type if comp_type is not None else default_ctype),
            "year_interval": int(year_interval if year_interval is not None else default_ygap),
            "base_year": int(base_year),
            "start_date": start_date or self.season_start,
            "end_date": end_date or self.season_end,
            "group_end_date": group_end_date,
            "two_legged_knockout": bool(default_two_leg if two_legged_knockout is None else two_legged_knockout),
            "two_legged_semis": bool(two_legged_semis),
            "two_legged_quarters": bool(two_legged_quarters),
            "two_legged_final": bool(two_legged_final),
            "third_place_playoff": bool(third_place_playoff),
            "extra_time_penalties": bool(extra_time_penalties),
            "subs_rule_enum": int(subs_rule_enum),
            "tiebreakers": _resolve_tiebreakers(tiebreakers),
            "points_win": int(points_win),
            "points_draw": int(points_draw),
            "points_loss": int(points_loss),
            "win_prize_money": win_prize_money,
            "draw_prize_money": draw_prize_money,
            "appearance_money": appearance_money,
            "prize_money": prize_money or [],
            "source_comp_uids": src_uids,
            "team_source_id": team_source_id,
            "continent_uid": cont_uid,
            "round_dates": round_dates or [],
            "host_nations": [fm27_db_index.resolve_uid("nation", n) for n in (host_nations or [])],
            "host_stadiums": list(host_stadiums or []),
            "host_selection_rule": int(host_selection_rule),
            "extra_fields": feature_extras,
        })

    def _build_tems(self, t: dict) -> list:
        if t["source_comp_uids"]:
            per_comp = max(1, t["teams"] // len(t["source_comp_uids"]))
            out = []
            for idx, suid in enumerate(t["source_comp_uids"]):
                rec = [
                    _cint("id  ", t["team_source_id"] if t["team_source_id"] is not None else 4),
                    _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(suid)),
                    _cint("ntms", per_comp),
                    _cint("topp", 1),
                    _cint("seed", idx),
                ]
                out.append(_litem(dbc_codec.TYPE_RECORD, rec))
            return out
        if self.scope == "international":
            rec = [
                _cint("id  ", t["team_source_id"] if t["team_source_id"] is not None else 18),  # get_best_national_teams
                _cint("mxtm", t["teams"]),
            ]
            if t["continent_uid"] is not None:
                rec.append(_cint("cnti", t["continent_uid"]))
            return [_litem(dbc_codec.TYPE_RECORD, rec)]
        # Continental club fallback: get_continental_cup_qualifiers (34)
        rec = [
            _cint("id  ", t["team_source_id"] if t["team_source_id"] is not None else 34),
            _cint("mxtm", t["teams"]),
        ]
        if t["continent_uid"] is not None:
            rec.append(_cint("cnti", t["continent_uid"]))
        return [_litem(dbc_codec.TYPE_RECORD, rec)]

    def _build_rule_lists(self):
        """Shared `cmps` / `fxrl` / `dsrl` lists for fles and cnrl/inrl rule groups."""
        cmps = [
            _litem(dbc_codec.TYPE_RECORD, [_fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(t["comp_uid"]))])
            for t in self.tournaments
        ]
        fxrl = [
            _litem(dbc_codec.TYPE_RECORD, [
                _fld("usqn", dbc_codec.TYPE_BOOL, True),
                _fld("tcpf", dbc_codec.TYPE_BOOL, False),
                _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(t["comp_uid"])),
                _fld("sqsr", dbc_codec.TYPE_LIST, []),
            ])
            for t in self.tournaments
        ]
        y_limit = int(self.discipline.get("yellow_limit", 3))
        y_sequ = {2: 6, 3: 2, 4: 14, 5: 3}.get(y_limit, 3)
        dsrl = [
            _litem(dbc_codec.TYPE_RECORD, [
                _fld("name", dbc_codec.TYPE_STRING, "default"),
                _fld("accm", dbc_codec.TYPE_RECORD, [
                    _fld("type", dbc_codec.TYPE_U8, 0),
                    _cint("sequ", y_sequ),
                    _fld("gmbl", dbc_codec.TYPE_LIST, [_litem(dbc_codec.TYPE_U8, self.discipline.get("yellow_ban", 1))]),
                ]),
                _fld("dsbi", dbc_codec.TYPE_RECORD, [
                    _fld("bnsc", dbc_codec.TYPE_U8, 3),
                    _fld("stdt", dbc_codec.TYPE_U8, 0),
                ]),
                _fld("rdci", dbc_codec.TYPE_RECORD, [
                    _cint("gmsb", self.discipline.get("red_ban", 1)),
                    _fld("rdcr", dbc_codec.TYPE_U8, 0),
                ]),
                _fld("srci", dbc_codec.TYPE_RECORD, [
                    _fld("decd", dbc_codec.TYPE_U8, 0),
                    _fld("bnsc", dbc_codec.TYPE_U8, 3),
                    _fld("sfsr", dbc_codec.TYPE_BOOL, False),
                ]),
            ])
        ]
        return cmps, fxrl, dsrl

    def _build_advanced_fles(self) -> list:
        cmps, fxrl, dsrl = self._build_rule_lists()

        root_fields = [
            _fld("ftye", dbc_codec.TYPE_U8, 5 if self.scope == "continent" else 6),
        ]
        if self.continent_uid is not None:
            root_fields.append(_cint("cnti", self.continent_uid))
        root_fields.extend([
            _fld("PLgn", dbc_codec.TYPE_U8, 0),
            _fld("cmps", dbc_codec.TYPE_LIST, cmps),
            _fld("fxrl", dbc_codec.TYPE_LIST, fxrl),
            _fld("dsrl", dbc_codec.TYPE_LIST, dsrl),
            _fld("vers", dbc_codec.TYPE_U16, 999),
            _fld("year", dbc_codec.TYPE_U16, 2000),
            _fld("Bran", dbc_codec.TYPE_U8, 0),
        ])
        fles = [_litem(dbc_codec.TYPE_RECORD, root_fields)]

        for t_idx, t in enumerate(self.tournaments):
            t_start = datetime.date.fromisoformat(t["start_date"])
            t_end = datetime.date.fromisoformat(t["end_date"])
            dtrn = [
                _fld("stmn", dbc_codec.TYPE_U8, t_start.month),
                _fld("styo", dbc_codec.TYPE_U8, 0),
                _fld("enmn", dbc_codec.TYPE_U8, t_end.month),
                _fld("enyo", dbc_codec.TYPE_U8, 1 if t_end.year > t_start.year else 0),
            ]
            tems = self._build_tems(t)
            sort_list = [_litem(dbc_codec.TYPE_U8, s) for s in t["tiebreakers"]]
            stages = []
            fxds = []

            fmt = t.get("format", "groups_knockout" if t["groups"] >= 2 else "knockout")
            if fmt in ("league_phase", "swiss"):
                # Official FM27 Swiss / League Phase (verified from comp_eur_champions_cup_2024_1454.dbc!)
                n_teams = t["teams"]
                n_matches = t["league_phase_matches"]
                direct_n = t["direct_knockout_teams"]
                po_n = t["playoff_knockout_teams"]
                total_qual = direct_n + po_n
                if total_qual > n_teams:
                    raise ValueError(f"联赛阶段晋级队数 ({direct_n}+{po_n}={total_qual}) 超过总队数 {n_teams}")
                if po_n > 0 and (po_n % 2) != 0:
                    raise ValueError(f"联赛阶段淘汰附加赛队数 playoff_knockout_teams 必须为偶数，实际为 {po_n}")
                r16_n = direct_n + (po_n // 2)
                if r16_n < 2 or (r16_n & (r16_n - 1)) != 0:
                    raise ValueError(f"联赛阶段进入正赛淘汰赛队数 ({direct_n} + {po_n}//2 = {r16_n}) 必须为 2 的幂（如 8/16/32）")

                lp_end = datetime.date.fromisoformat(t["group_end_date"]) if t["group_end_date"] else _interpolate_date(t_start, t_end, 0.55)
                ko_start = lp_end + datetime.timedelta(days=max(7, min(21, (t_end - lp_end).days // 6)))
                ls_d, ls_m, ls_y = _to_base2000(t_start, t_start)
                le_d, le_m, le_y = _to_base2000(lp_end, t_start)

                cftp = _generate_swiss_cftp(n_teams, n_matches)
                ftdt_list = []
                lp_mnsn = 145  # League Phase matchday stage name ID (official UCL 2024)
                for md_i in range(n_matches):
                    frac = md_i / max(1, n_matches - 1) if n_matches > 1 else 0.5
                    md_dt = _interpolate_date(t_start, lp_end, frac)
                    md_d, md_m, md_y = _to_base2000(md_dt, t_start)
                    ftdt_list.append(_litem(dbc_codec.TYPE_RECORD, [
                        _cint("mnsn", lp_mnsn),
                        _cint("in_2", md_i),
                    ]))
                    fxds.append(_litem(dbc_codec.TYPE_RECORD, [
                        _fld("time", dbc_codec.TYPE_U16, 2000),
                        _fld("strl", dbc_codec.TYPE_U8, 1),
                        _fld("hidl", dbc_codec.TYPE_U8, 100),
                        _fld("lwdl", dbc_codec.TYPE_U8, 100),
                        _fld("dyow", dbc_codec.TYPE_U8, 4),
                        _fld("dyom", dbc_codec.TYPE_U8, md_d),
                        _fld("mont", dbc_codec.TYPE_U8, md_m),
                        _fld("year", dbc_codec.TYPE_U16, md_y),
                        _cint("mnsn", lp_mnsn),
                        _cint("in_2", md_i),
                    ]))

                # Knockout stage: optional Playoff Round (po_n teams -> po_n//2 winners) + R16 (direct_n enter!) -> Final
                ko_entry_rounds = []
                po_stgn = 117  # Knockout Playoff Round
                r16_stgn = {16: 16, 8: 17, 4: 18, 2: 20}.get(r16_n, 16)
                if po_n >= 2:
                    ko_entry_rounds.append({"teams": po_n, "new_teams": po_n, "stage_name_id": po_stgn})
                    ko_entry_rounds.append({"teams": r16_n, "new_teams": direct_n, "stage_name_id": r16_stgn})
                else:
                    ko_entry_rounds.append({"teams": r16_n, "new_teams": direct_n, "stage_name_id": r16_stgn})

                ko_rnds, ko_fxds, _ = _build_knockout_rounds_and_fxds(
                    teams=total_qual,
                    start_dt=ko_start,
                    end_dt=t_end,
                    season_start_dt=t_start,
                    subs_rule_enum=t["subs_rule_enum"],
                    two_legged_semis=t["two_legged_semis"],
                    two_legged_quarters=t.get("two_legged_quarters", False),
                    two_legged_all_except_final=t["two_legged_knockout"],
                    two_legged_final=t.get("two_legged_final", False),
                    extra_time_penalties=t["extra_time_penalties"],
                    round_dates=t["round_dates"],
                    final_neutral=True,
                    third_place_playoff=t.get("third_place_playoff", False),
                    entry_rounds=ko_entry_rounds,
                )
                fxds.extend(ko_fxds)

                s0_lp = [
                    _fld("id  ", dbc_codec.TYPE_U32, self.STAGE_ID_LEAG),
                    _fld("indx", dbc_codec.TYPE_U8, 0),
                    _fld("type", dbc_codec.TYPE_U8, 1),  # League Phase (official UCL 2024 type=1!)
                    _cint("ntms", n_teams),
                    _cint("nrds", 0),
                    _fld("sch?", dbc_codec.TYPE_BOOL, True),
                    _fld("sort", dbc_codec.TYPE_LIST, sort_list),
                    _cint("subr", t["subs_rule_enum"]),
                    _fld("prio", dbc_codec.TYPE_U8, 6),
                    _fld("fxor", dbc_codec.TYPE_U8, 1),
                    _fld("edtv", dbc_codec.TYPE_U8, 0),
                    _fld("ttac", dbc_codec.TYPE_BOOL, False),
                    _fld("tems", dbc_codec.TYPE_LIST, tems),
                    _fld("strq", dbc_codec.TYPE_LIST, []),
                    _fld("FtDt", dbc_codec.TYPE_LIST, ftdt_list),
                    _fld("cftp", dbc_codec.TYPE_LIST, cftp),
                    _fld("exlg", dbc_codec.TYPE_LIST, [
                        _litem(dbc_codec.TYPE_RECORD, [
                            _fld("stag", dbc_codec.TYPE_U8, 0),
                            _cint("mnmt", n_matches),
                            _cint("mxmt", n_matches),
                        ])
                    ]),
                    _fld("sche", dbc_codec.TYPE_LIST, [
                        _litem(dbc_codec.TYPE_RECORD, [
                            _fld("stdt", dbc_codec.TYPE_RECORD, _rel_date_rec(ls_d, ls_m, ls_y)),
                            _fld("endt", dbc_codec.TYPE_RECORD, _rel_date_rec(le_d, le_m, le_y)),
                            _fld("chcl", dbc_codec.TYPE_U8, 3),
                            _fld("mtdy", dbc_codec.TYPE_LIST, [
                                _litem(dbc_codec.TYPE_RECORD, [
                                    _fld("dyow", dbc_codec.TYPE_U8, 4),
                                    _fld("time", dbc_codec.TYPE_U16, 2000),
                                ])
                            ]),
                        ])
                    ]),
                    _fld("rank", dbc_codec.TYPE_LIST, [
                        _litem(dbc_codec.TYPE_RECORD, [_cint("team", pos), _cint("crk ", pos)])
                        for pos in range(n_teams)
                    ]),
                    _fld("qurl", dbc_codec.TYPE_LIST, [
                        _litem(dbc_codec.TYPE_RECORD, [
                            _fld("nmsn", dbc_codec.TYPE_RECORD, _stgn_ref(r16_stgn)),
                            _fld("stag", dbc_codec.TYPE_U8, 1),
                            _cint("nrpl", direct_n),
                        ])
                    ]),
                ]
                if po_n >= 2:
                    s0_lp.append(_fld("tppr", dbc_codec.TYPE_RECORD, [
                        _cint("nrpl", po_n),
                        _fld("nmsn", dbc_codec.TYPE_RECORD, _stgn_ref(po_stgn)),
                        _fld("stag", dbc_codec.TYPE_U8, 1),
                    ]))
                if total_qual < n_teams:
                    s0_lp.append(_fld("ftac", dbc_codec.TYPE_LIST, [
                        _litem(dbc_codec.TYPE_RECORD, [
                            _fld("type", dbc_codec.TYPE_U8, 8),  # Eliminated bottom teams
                            _cint("topp", total_qual),
                            _cint("btpl", n_teams - 1),
                        ])
                    ]))
                if t["points_win"] != 3 or t["points_draw"] != 1 or t["points_loss"] != 0:
                    s0_lp.extend([
                        _cint("pwin", t["points_win"]),
                        _cint("pdrw", t["points_draw"]),
                        _cint("pdef", t["points_loss"]),
                    ])
                if t.get("win_prize_money") is not None:
                    s0_lp.append(_fld("lwpz", dbc_codec.TYPE_RECORD, _cash_rec(t["win_prize_money"])))
                if t.get("draw_prize_money") is not None:
                    s0_lp.append(_fld("drpz", dbc_codec.TYPE_RECORD, _cash_rec(t["draw_prize_money"])))
                if t.get("appearance_money") is not None:
                    s0_lp.append(_fld("apmn", dbc_codec.TYPE_RECORD, _cash_rec(t["appearance_money"])))
                if t.get("prize_money"):
                    s0_lp.append(_fld("przm", dbc_codec.TYPE_LIST, [
                        _litem(dbc_codec.TYPE_RECORD, [_cint("posn", pi), _cint("cash", amt), _fld("curr", dbc_codec.TYPE_U8, 7)])
                        for pi, amt in enumerate(t["prize_money"])
                    ]))
                stages.append(_litem(dbc_codec.TYPE_RECORD, s0_lp))

                ko_tems = []
                if po_n >= 2:
                    ko_tems.append(_litem(dbc_codec.TYPE_RECORD, [
                        _fld("id  ", dbc_codec.TYPE_U8, 2),
                        _fld("stag", dbc_codec.TYPE_U32, self.STAGE_ID_LEAG),
                        _fld("nmsn", dbc_codec.TYPE_RECORD, _stgn_ref(po_stgn)),
                        _fld("rvtm", dbc_codec.TYPE_BOOL, False),
                        _fld("semt", dbc_codec.TYPE_U8, 2),
                    ]))
                ko_tems.append(_litem(dbc_codec.TYPE_RECORD, [
                    _fld("id  ", dbc_codec.TYPE_U8, 2),
                    _fld("stag", dbc_codec.TYPE_U32, self.STAGE_ID_LEAG),
                    _fld("nmsn", dbc_codec.TYPE_RECORD, _stgn_ref(r16_stgn)),
                    _fld("rvtm", dbc_codec.TYPE_BOOL, False),
                    _fld("semt", dbc_codec.TYPE_U8, 2),
                ]))
                s1_ko = [
                    _fld("id  ", dbc_codec.TYPE_U32, self.STAGE_ID_CUP),
                    _fld("indx", dbc_codec.TYPE_U8, 1),
                    _fld("type", dbc_codec.TYPE_U8, 0),
                    _fld("strq", dbc_codec.TYPE_LIST, [
                        _litem(dbc_codec.TYPE_RECORD, [
                            _fld("pref", dbc_codec.TYPE_BOOL, False),
                            _fld("stag", dbc_codec.TYPE_U32, self.STAGE_ID_LEAG),
                        ])
                    ]),
                    _fld("tems", dbc_codec.TYPE_LIST, ko_tems),
                    _fld("srnd", dbc_codec.TYPE_RECORD, [
                        _cint("subr", t["subs_rule_enum"]),
                        _fld("prio", dbc_codec.TYPE_U8, 5),
                    ]),
                    _fld("rnds", dbc_codec.TYPE_LIST, ko_rnds),
                    _fld("ftac", dbc_codec.TYPE_LIST, []),
                    _cint("ntms", total_qual),
                ]
                stages.append(_litem(dbc_codec.TYPE_RECORD, s1_ko))

            elif fmt == "groups_knockout" and t["groups"] >= 2:
                ngps = t["groups"]
                ko_n = t["knockout_teams"]
                if ko_n < ngps or (ko_n % ngps) != 0:
                    ko_n = ngps * 2
                # Snap ko_n to power of 2
                p2 = 2
                while p2 * 2 <= ko_n:
                    p2 *= 2
                ko_n = p2
                qual_per_grp = max(1, ko_n // ngps)
                grp_size = max(2, t["teams"] // ngps)

                if t["group_end_date"]:
                    grp_end = datetime.date.fromisoformat(t["group_end_date"])
                else:
                    grp_end = _interpolate_date(t_start, t_end, 0.55)
                ko_start = grp_end + datetime.timedelta(days=max(4, min(14, (t_end - grp_end).days // 6)))

                ko_rnds, ko_fxds, first_ko_stgn = _build_knockout_rounds_and_fxds(
                    teams=ko_n,
                    start_dt=ko_start,
                    end_dt=t_end,
                    season_start_dt=t_start,
                    subs_rule_enum=t["subs_rule_enum"],
                    two_legged_semis=t["two_legged_semis"],
                    two_legged_quarters=t.get("two_legged_quarters", False),
                    two_legged_all_except_final=t["two_legged_knockout"],
                    two_legged_final=t.get("two_legged_final", False),
                    extra_time_penalties=t["extra_time_penalties"],
                    round_dates=t["round_dates"],
                    final_neutral=True,
                    third_place_playoff=t.get("third_place_playoff", False),
                )
                fxds.extend(ko_fxds)

                gs_d, gs_m, gs_y = _to_base2000(t_start, t_start)
                ge_d, ge_m, ge_y = _to_base2000(grp_end, t_start)
                s0_grp = [
                    _fld("id  ", dbc_codec.TYPE_U32, self.STAGE_ID_GRPU),
                    _fld("indx", dbc_codec.TYPE_U8, 0),
                    _fld("type", dbc_codec.TYPE_U8, 2),  # Group stage
                    _cint("ngps", ngps),
                    _fld("gnty", dbc_codec.TYPE_U8, 0),
                    _fld("grrl", dbc_codec.TYPE_U8, 0),
                    _cint("ntms", t["teams"]),
                    _cint("nrds", t["group_rounds"]),
                    _fld("sort", dbc_codec.TYPE_LIST, sort_list),
                    _cint("subr", t["subs_rule_enum"]),
                    _fld("prio", dbc_codec.TYPE_U8, 3),
                    _fld("tems", dbc_codec.TYPE_LIST, tems),
                    _fld("strq", dbc_codec.TYPE_LIST, []),
                    _fld("sche", dbc_codec.TYPE_LIST, [
                        _litem(dbc_codec.TYPE_RECORD, [
                            _fld("stdt", dbc_codec.TYPE_RECORD, _rel_date_rec(gs_d, gs_m, gs_y)),
                            _fld("endt", dbc_codec.TYPE_RECORD, _rel_date_rec(ge_d, ge_m, ge_y)),
                            _fld("chcl", dbc_codec.TYPE_U8, 3),
                            _fld("mtdy", dbc_codec.TYPE_LIST, [
                                _litem(dbc_codec.TYPE_RECORD, [
                                    _fld("dyow", dbc_codec.TYPE_U8, 4),
                                    _fld("time", dbc_codec.TYPE_U16, 1945),
                                ])
                            ]),
                        ])
                    ]),
                    _fld("rank", dbc_codec.TYPE_LIST, [
                        _litem(dbc_codec.TYPE_RECORD, [_cint("team", pos), _cint("crk ", pos)])
                        for pos in range(grp_size)
                    ]),
                    _fld("tppr", dbc_codec.TYPE_RECORD, [
                        _cint("nrpl", qual_per_grp),
                        _fld("nmsn", dbc_codec.TYPE_RECORD, _stgn_ref(first_ko_stgn)),
                    ]),
                    _fld("ttac", dbc_codec.TYPE_BOOL, False),
                ]
                if t.get("win_prize_money") is not None:
                    s0_grp.append(_fld("lwpz", dbc_codec.TYPE_RECORD, _cash_rec(t["win_prize_money"])))
                if t.get("draw_prize_money") is not None:
                    s0_grp.append(_fld("drpz", dbc_codec.TYPE_RECORD, _cash_rec(t["draw_prize_money"])))
                if t.get("appearance_money") is not None:
                    s0_grp.append(_fld("apmn", dbc_codec.TYPE_RECORD, _cash_rec(t["appearance_money"])))
                stages.append(_litem(dbc_codec.TYPE_RECORD, s0_grp))

                s1_ko = [
                    _fld("id  ", dbc_codec.TYPE_U32, self.STAGE_ID_CUP),
                    _fld("indx", dbc_codec.TYPE_U8, 1),
                    _fld("type", dbc_codec.TYPE_U8, 0),  # Knockout stage
                    _fld("strq", dbc_codec.TYPE_LIST, [
                        _litem(dbc_codec.TYPE_RECORD, [
                            _fld("pref", dbc_codec.TYPE_BOOL, False),
                            _fld("stag", dbc_codec.TYPE_U32, self.STAGE_ID_GRPU),
                        ])
                    ]),
                    _fld("tems", dbc_codec.TYPE_LIST, [
                        _litem(dbc_codec.TYPE_RECORD, [
                            _fld("id  ", dbc_codec.TYPE_U8, 2),
                            _fld("stag", dbc_codec.TYPE_U32, self.STAGE_ID_GRPU),
                            _fld("nmsn", dbc_codec.TYPE_RECORD, _stgn_ref(first_ko_stgn)),
                            _fld("rvtm", dbc_codec.TYPE_BOOL, False),
                            _fld("semt", dbc_codec.TYPE_U8, 2),
                        ])
                    ]),
                    _fld("srnd", dbc_codec.TYPE_RECORD, [
                        _cint("subr", t["subs_rule_enum"]),
                        _fld("prio", dbc_codec.TYPE_U8, 4),
                    ]),
                    _fld("rnds", dbc_codec.TYPE_LIST, ko_rnds),
                    _fld("ftac", dbc_codec.TYPE_LIST, []),
                    _cint("ntms", ko_n),
                ]
                stages.append(_litem(dbc_codec.TYPE_RECORD, s1_ko))
            else:
                # Pure knockout tournament
                ko_n = t["teams"]
                ko_rnds, ko_fxds, _ = _build_knockout_rounds_and_fxds(
                    teams=ko_n,
                    start_dt=t_start,
                    end_dt=t_end,
                    season_start_dt=t_start,
                    subs_rule_enum=t["subs_rule_enum"],
                    two_legged_semis=t["two_legged_semis"],
                    two_legged_quarters=t.get("two_legged_quarters", False),
                    two_legged_all_except_final=t["two_legged_knockout"],
                    two_legged_final=t.get("two_legged_final", False),
                    extra_time_penalties=t["extra_time_penalties"],
                    round_dates=t["round_dates"],
                    final_neutral=True,
                    third_place_playoff=t.get("third_place_playoff", False),
                )
                fxds.extend(ko_fxds)
                stages.append(_litem(dbc_codec.TYPE_RECORD, [
                    _fld("id  ", dbc_codec.TYPE_U32, self.STAGE_ID_CUP),
                    _fld("indx", dbc_codec.TYPE_U8, 0),
                    _fld("type", dbc_codec.TYPE_U8, 0),
                    _fld("strq", dbc_codec.TYPE_LIST, []),
                    _fld("tems", dbc_codec.TYPE_LIST, tems),
                    _fld("srnd", dbc_codec.TYPE_RECORD, [
                        _cint("subr", t["subs_rule_enum"]),
                        _fld("prio", dbc_codec.TYPE_U8, 4),
                    ]),
                    _fld("rnds", dbc_codec.TYPE_LIST, ko_rnds),
                    _fld("ftac", dbc_codec.TYPE_LIST, []),
                    _cint("ntms", ko_n),
                ]))

            fles.append(_litem(dbc_codec.TYPE_RECORD, [
                _fld("ftye", dbc_codec.TYPE_U8, 1),
                _fld("Bran", dbc_codec.TYPE_U8, 0),
                _fld("vers", dbc_codec.TYPE_U16, 999),
                _fld("year", dbc_codec.TYPE_U16, 2000),
                _cint("ygap", t["year_interval"]),
                _cint("type", t["comp_type"]),
                _fld("inac", dbc_codec.TYPE_BOOL, False),
                _cint("bsyr", 2000),
                _fld("dtrn", dbc_codec.TYPE_RECORD, dtrn),
                _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(t["comp_uid"])),
                _fld("Cdpc", dbc_codec.TYPE_LIST, []),
                _fld("styr", dbc_codec.TYPE_U64, t["base_year"]),
                _fld("stgs", dbc_codec.TYPE_LIST, stages),
                _fld("fxds", dbc_codec.TYPE_LIST, fxds),
                *self._build_host_fields(t),
                _cint("fxri", t_idx),
                _fld("levl", dbc_codec.TYPE_U8, 0),
                _fld("dcin", dbc_codec.TYPE_U8, 0),
            ]))
        apply_entity_extra_fields(fles, self.tournaments)
        apply_root_extra_fields(fles, self.root_extra_fields)
        return fles

    
    def _build_ctrl_record(self) -> list:
        """Continent rule group (`ctrl`), matching working editor-data packages."""
        uid = int(self.continent_uid)
        return [
            _fld("cnti", dbc_codec.TYPE_RECORD, [_fld("cont", dbc_codec.TYPE_U8, uid)]),
            _fld("natl", dbc_codec.TYPE_LIST, []),
            _fld("tems", dbc_codec.TYPE_LIST, []),
            _fld("cpcs", dbc_codec.TYPE_LIST, []),
            _fld("ocps", dbc_codec.TYPE_LIST, []),
            _fld("updy", dbc_codec.TYPE_RECORD, _day_month_rec(20, 6)),
            _fld("PLgn", dbc_codec.TYPE_U8, 0),
            _fld("DRiH", dbc_codec.TYPE_BOOL, False),
            _fld("USfy", dbc_codec.TYPE_BOOL, False),
            _fld("SaEC", dbc_codec.TYPE_BOOL, False),
            _fld("COwl", dbc_codec.TYPE_LIST, []),
            _fld("InyL", dbc_codec.TYPE_LIST, []),
            _fld("gpnl", dbc_codec.TYPE_LIST, []),
        ]

    def _build_host_fields(self, t: dict) -> list:
        hosts = t.get("host_nations") or []
        if not hosts:
            return []
        rec = [_fld("nati", dbc_codec.TYPE_RECORD, _nation_ref_named(hosts[0], "nati"))]
        if len(hosts) > 1:
            rec.append(_fld("CHst", dbc_codec.TYPE_LIST, []))
            rec.append(_fld("nat2", dbc_codec.TYPE_RECORD, _nation_ref_named(hosts[1], "nat2")))
        if len(hosts) > 2:
            rec.append(_fld("nat3", dbc_codec.TYPE_RECORD, _nation_ref_named(hosts[2], "nat3")))
        rec.append(_fld("year", dbc_codec.TYPE_U16, int(t["base_year"])))
        rec.append(_fld("Chsl", dbc_codec.TYPE_LIST, [
            _litem(dbc_codec.TYPE_RECORD, [_fld("stad", dbc_codec.TYPE_UID_PAIR, [u, u])])
            for u in (t.get("host_stadiums") or [])
        ]))
        rec.append(_fld("natl", dbc_codec.TYPE_LIST, [
            _litem(dbc_codec.TYPE_RECORD, [_fld("Nnat", dbc_codec.TYPE_UID_PAIR, [u, u])])
            for u in hosts
        ]))
        # Official comp.xml declares `hstn` depends on `strl` (stadium_rules) existing;
        # without `strl`, official Editor 27 drops `hstn` on save. Default 9 = pick_from_major_nations.
        strl_val = int(t.get("host_selection_rule", 9))
        return [
            _fld("strl", dbc_codec.TYPE_U8, strl_val),
            _fld("hstn", dbc_codec.TYPE_LIST, [_litem(dbc_codec.TYPE_RECORD, rec)]),
        ]

    def _build_inrl_record(self) -> list:
        """International rule group (`ftye=17`), matching official comps.dbc inrl records."""
        _, fxrl, dsrl = self._build_rule_lists()
        return [
            _fld("ftye", dbc_codec.TYPE_U8, 17),
            _fld("PLgn", dbc_codec.TYPE_U8, 0),
            _fld("Bran", dbc_codec.TYPE_U8, 1),
            _cint("vers", 1),
            _fld("fxrl", dbc_codec.TYPE_LIST, fxrl),
            _fld("dsrl", dbc_codec.TYPE_LIST, dsrl),
            _cint("XSvC", 6),
            _fld("EdBr", dbc_codec.TYPE_STRING, dbc_codec.DEFAULT_ED_BRANCH),
            _date_fld("EdDt", self.edit_date),
        ]

    def build_dbc_doc(self) -> dict:
        verf_list = [_litem(dbc_codec.TYPE_STRING, v) for v in self.verified_versions]
        summary = [
            _fld("dchc", dbc_codec.TYPE_U64, len(self.db_patch.changes)),
        ]
        if self.scope == "continent":
            summary.append(_fld("ctrl", dbc_codec.TYPE_RECORD, [
                _fld("cnti", dbc_codec.TYPE_RECORD,
                     [_fld("cont", dbc_codec.TYPE_U8, self.continent_uid)]),
            ]))
            summary.append(_fld("PLgn", dbc_codec.TYPE_U8, 0))
        else:
            summary.append(_fld("inrl", dbc_codec.TYPE_RECORD, [
                _fld("PLgn", dbc_codec.TYPE_U8, 0),
                _fld("Bran", dbc_codec.TYPE_U8, 1),
            ]))
        summary.extend([
            _fld("desc", dbc_codec.TYPE_STRING, self.description),
            _fld("auth", dbc_codec.TYPE_STRING, self.author),
            _fld("vers", dbc_codec.TYPE_U16, dbc_codec.DEFAULT_VERS),
            _fld("beta", dbc_codec.TYPE_BOOL, False),
            _fld("verf", dbc_codec.TYPE_LIST, verf_list),
        ])
        meta = [
            _fld("XSvC", dbc_codec.TYPE_U8, 1),
            _fld("EdBr", dbc_codec.TYPE_STRING, dbc_codec.DEFAULT_ED_BRANCH),
            _date_fld("EdDt", self.edit_date),
            _fld("verf", dbc_codec.TYPE_LIST, verf_list),
            _fld("desc", dbc_codec.TYPE_STRING, self.description),
            _fld("fles", dbc_codec.TYPE_LIST, self._build_advanced_fles()),
            _fld("auth", dbc_codec.TYPE_STRING, self.author),
            _fld("orvs", dbc_codec.TYPE_NULL, None),
            _fld("svvs", dbc_codec.TYPE_STRING, dbc_codec.DEFAULT_DB_VER),
            _fld("EDvb", dbc_codec.TYPE_U8, 1),
            _fld("EDfb", dbc_codec.TYPE_NULL, None),
            _fld("vers", dbc_codec.TYPE_U16, dbc_codec.DEFAULT_VERS),
            _fld("RGvs", dbc_codec.TYPE_U16, dbc_codec.DEFAULT_RGVS),
            _fld("beta", dbc_codec.TYPE_BOOL, False),
        ]
        rule_group = (
            _fld("ctrl", dbc_codec.TYPE_RECORD, self._build_ctrl_record())
            if self.scope == "continent"
            else _fld("inrl", dbc_codec.TYPE_RECORD, self._build_inrl_record())
        )
        meta.insert(next(i for i, m in enumerate(meta) if m["tag"] == "EDfb") + 1, rule_group)
        if self.advanced_overrides:
            meta = apply_advanced_overrides(meta, self.advanced_overrides)
        return {
            "header_hex": dbc_codec.DBC_MAGIC.hex(),
            "summary": summary,
            "meta": meta,
            "changes": self.db_patch.changes,
        }

    def write_fmf(self, out_path: str, magic: bytes = b"afe.", comp_mode: int = 0) -> dict:
        dbc_bytes = dbc_codec.encode_dbc(self.build_dbc_doc())
        aom_bytes = dbc_codec.encode_aom(self.db_patch.build_aom_doc())
        title_b = self.title.encode("utf-8")
        dbc_name_b = _safe_fmf_stem(self.title).encode("utf-8")
        now_ts = int(datetime.datetime.now().timestamp())
        fmf_bytes = fmf_pack.build_fmf(
            title=title_b,
            top_entries=[(dbc_name_b, b".dbc", dbc_bytes, now_ts, now_ts)],
            folder_entries=[(b"_data", [(b"details", b".aom", aom_bytes, now_ts, now_ts)])],
            magic=magic,
            comp_mode=comp_mode,
        )
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        with open(out_path, "wb") as f:
            f.write(fmf_bytes)
        return {
            "out_path": out_path,
            "fmf_size": len(fmf_bytes),
            "dbc_size": len(dbc_bytes),
            "aom_size": len(aom_bytes),
            "scope": self.scope,
            "divisions": 0,
            "cups": len(self.tournaments),
            "super_cups": 0,
            "tournaments": len(self.tournaments),
            "changes": len(self.db_patch.changes),
            "dbc_bytes": dbc_bytes,
            "aom_bytes": aom_bytes,
        }


# ---------------------------------------------------------------------------
# Integrated Rule Tester (11-point FM27 Rule Engine Validator + Mini-Scheduler
# + FM27Simulator native binary check + optional official Editor 27 launcher)
# ---------------------------------------------------------------------------

BASIC_COMPS_DIR = os.path.join(REPO_ROOT, "work", "schema", "basic_comps")
EDITOR_EXE_PATH = os.path.join(fm27_db_index.detect_fm27_paths()["editor_root"], "editor.exe")


def _rec_map(fields: list) -> dict:
    return {f["tag"]: f for f in (fields or [])}


def _extract_uid(field_obj) -> int:
    """Extract numeric UID from scalar ID32/I32/U32, UID_PAIR [id, id], or Record {comp/stgn: [id,id], DBID: id}."""
    if field_obj is None:
        return None
    val = field_obj.get("value") if isinstance(field_obj, dict) else field_obj
    if isinstance(val, int):
        return val
    if isinstance(val, list) and val:
        if isinstance(val[0], int):
            return val[0]
        if isinstance(val[0], dict):
            m = _rec_map(val)
            for k in ("comp", "stgn", "Nnat", "Ttea"):
                if k in m:
                    v = m[k]["value"]
                    return v[0] if isinstance(v, list) else v
            if "DBID" in m:
                return m["DBID"]["value"]
    return None


def _parse_rel_date(field_obj):
    """Parse FM27 base-2000 relative date record {dyom, mont, year} -> datetime.date or None."""
    if not field_obj or field_obj.get("type") != dbc_codec.TYPE_RECORD:
        return None
    m = _rec_map(field_obj["value"])
    d = m.get("dyom", {}).get("value")
    mo = m.get("mont", {}).get("value")
    y = m.get("year", {}).get("value") or 2000
    if not isinstance(d, int) or not isinstance(mo, int):
        return None
    try:
        return datetime.date(int(y), int(mo), int(d))
    except ValueError:
        return None


def _load_basic_comp_baselines() -> dict:
    """Load official team count baselines {comp_uid: (min_teams, max_teams)} from basic_comps/*.xml."""
    out = {}
    if not os.path.isdir(BASIC_COMPS_DIR):
        return out
    for fn in os.listdir(BASIC_COMPS_DIR):
        if not fn.endswith(".xml") or fn == "config.xml":
            continue
        try:
            root = ET.parse(os.path.join(BASIC_COMPS_DIR, fn)).getroot()
        except Exception:
            continue
        for rec in root.findall(".//list[@id='required_teams']/record"):
            comp_el = rec.find("integer[@id='competition']")
            min_el = rec.find("integer[@id='minimum_number_teams']")
            max_el = rec.find("integer[@id='maximum_number_teams']")
            nxt_el = rec.find("boolean[@id='next_season']")
            if comp_el is None or min_el is None:
                continue
            if nxt_el is not None and nxt_el.attrib.get("value") == "true":
                continue
            cid = int(comp_el.attrib["value"])
            mn = int(min_el.attrib["value"])
            mx = int(max_el.attrib["value"]) if max_el is not None else -1
            if cid not in out:
                out[cid] = (mn, mx)
    return out


def _lookup_entity_name(kind: str, uid: int) -> str:
    if uid is None:
        return "None"
    try:
        import sqlite3
        if not os.path.exists(fm27_db_index.DEFAULT_SQLITE_PATH):
            return f"uid={uid}"
        conn = sqlite3.connect(fm27_db_index.DEFAULT_SQLITE_PATH)
        try:
            row = conn.execute(
                "SELECT name_zh, name_en FROM entities WHERE kind = ? AND uid = ?", (kind, uid)
            ).fetchone()
        finally:
            conn.close()
        if row:
            return f"{row[0] or row[1]} ({uid})"
    except Exception:
        pass
    return f"uid={uid}"


def _entity_exists(kind: str, uid: int) -> bool:
    if uid is None:
        return False
    try:
        import sqlite3
        if not os.path.exists(fm27_db_index.DEFAULT_SQLITE_PATH):
            return True
        conn = sqlite3.connect(fm27_db_index.DEFAULT_SQLITE_PATH)
        try:
            row = conn.execute(
                "SELECT 1 FROM entities WHERE kind = ? AND uid = ?", (kind, uid)
            ).fetchone()
        finally:
            conn.close()
        return row is not None
    except Exception:
        return True


def test_rules(fmf_path: str, run_simulator: bool = True) -> dict:
    """Run comprehensive 11-point FM27 rule validation + mini-scheduler + native simulator check.

    Checks structural, mathematical, scheduling, pyramid conservation, and native binary
    invariants matching official Editor 27's Rule Tester.
    """
    errors = []
    warnings = []
    checks = []

    def _err(scope: str, msg: str):
        errors.append({"scope": scope, "message": msg})

    def _warn(scope: str, msg: str):
        warnings.append({"scope": scope, "message": msg})

    def _pass(name: str, detail: str):
        checks.append({"check": name, "ok": True, "detail": detail})

    # 1. Extract & parse .fmf / .dbc
    try:
        bundle = dbc_codec.extract_fmf_docs(fmf_path)
    except Exception as e:
        _err("容器解析", f"无法解析 .fmf/.dbc: {e}")
        return {"ok": False, "errors": errors, "warnings": warnings, "checks": checks}

    dbc = bundle["dbc"]
    meta = _rec_map(dbc["meta"])
    _pass("容器与 .dbc 解析", f"成功解码 '{bundle['title']}' (changes={len(dbc['changes'])})")

    # 2. Native FM27Simulator.exe binary verification
    sim_res = None
    if run_simulator:
        try:
            sim_res = fmf_pack.verify_with_simulator(fmf_path)
            if sim_res.get("skipped"):
                _pass("FM27Simulator 原生校验", f"跳过（{sim_res.get('reason', '未安装可选模拟器')}）")
            elif sim_res.get("ok") and sim_res.get("fmf_open"):
                _pass("FM27Simulator 原生校验", f"exit={sim_res['exit_code']}, fmf_open=True, raw_len={sim_res['raw_len']}B")
            else:
                _err("FM27Simulator 原生校验", f"原生引擎未接受 .fmf: {sim_res}")
        except Exception as e:
            _warn("FM27Simulator 原生校验", f"未能运行原生校验: {e}")

    # 3. Check verf + rlgr + fles presence
    verf_vals = [it["value"] for it in meta.get("verf", {}).get("value", [])]
    if "27.0.0" not in verf_vals:
        _warn("版本标记", f"verf={verf_vals} 不含 '27.0.0'，游戏内可能显示未验证")
    else:
        _pass("版本标记", f"verf={verf_vals}")

    fles = meta.get("fles", {}).get("value", [])
    if not fles:
        if "rlgr" in meta:
            _warn("规则模式", "未包含高级规则 fles，仅检测到基础规则 rlgr")
            return {"ok": len(errors) == 0, "errors": errors, "warnings": warnings, "checks": checks, "simulator": sim_res}
        _err("规则结构", "文件既不包含高级规则 fles 也不包含基础规则 rlgr")
        return {"ok": False, "errors": errors, "warnings": warnings, "checks": checks, "simulator": sim_res}

    # 4. Root file (fles[0]): ftye=4 (Nation), ftye=5 (Continent), or ftye=6 (International)
    root_rec = _rec_map(fles[0]["value"])
    root_ftye = root_rec.get("ftye", {}).get("value")

    # Editor 27 enables "测试规则" only when the matching rule-group record exists.
    if root_ftye == 5:
        ctrl = _rec_map(meta.get("ctrl", {}).get("value", []))
        if not ctrl:
            _err("洲际规则组", "缺少 meta.ctrl")
        else:
            cnti_rec = _rec_map(ctrl.get("cnti", {}).get("value", []))
            cnti = cnti_rec.get("cont", {}).get("value")
            root_cnti = root_rec.get("cnti", {}).get("value")
            if root_cnti is not None and cnti != root_cnti:
                _err("洲际规则组", f"ctrl.cnti.cont={cnti} 与 fles root cnti={root_cnti} 不一致")
            else:
                _pass("洲际规则组", f"ctrl cnti.cont={cnti}")
    elif root_ftye == 6:
        inrl = _rec_map(meta.get("inrl", {}).get("value", []))
        if not inrl:
            _err("国际规则组", "缺少 meta.inrl（ftye=17）")
        elif inrl.get("ftye", {}).get("value") != 17:
            _err("国际规则组", f"inrl.ftye 应为 17，实际 {inrl.get('ftye', {}).get('value')}")
        else:
            _pass("国际规则组", "inrl ftye=17")

    ifdr_ranges = []
    retm_by_comp = {}
    fxrl = root_rec.get("fxrl", {}).get("value", [])

    if root_ftye == 4:
        nat_uid = _extract_uid(root_rec.get("nati"))
        nat_label = _lookup_entity_name("nation", nat_uid)
        if not _entity_exists("nation", nat_uid):
            _err("国家规则", f"国家 UID 无效: {nat_uid}")
        else:
            _pass("国家规则", f"国家={nat_label}")

        updy = root_rec.get("updy", {}).get("value")
        if not updy:
            _err("国家规则", "缺少赛季更新日 updy")
        else:
            um = _rec_map(updy)
            d, m = um.get("dyom", {}).get("value"), um.get("mont", {}).get("value")
            try:
                datetime.date(2000, int(m), int(d))
            except Exception:
                _err("国家规则", f"赛季更新日 updy 日期非法: month={m}, day={d}")

        # Transfer windows & fixture rules
        trwi = root_rec.get("trwi", {}).get("value", [])
        for ti, tw_it in enumerate(trwi):
            tm = _rec_map(tw_it["value"])
            sd = _parse_rel_date(tm.get("stdt"))
            ed = _parse_rel_date(tm.get("endt"))
            if not sd or not ed or sd > ed:
                _err("转会窗", f"trwi[{ti}] 日期非法或开始晚于结束: {sd} -> {ed}")
        if trwi:
            _pass("转会窗校验", f"共 {len(trwi)} 个转会窗日期有效")

        # Ignored dates / winter break (ifdr)
        for ii, ig_it in enumerate(root_rec.get("ifdr", {}).get("value", [])):
            im = _rec_map(ig_it["value"])
            isd = _parse_rel_date(im.get("stdt"))
            ied = _parse_rel_date(im.get("endt"))
            if not isd or not ied or isd > ied:
                _err("停赛期/冬歇期", f"ifdr[{ii}] 日期非法: {isd} -> {ied}")
            else:
                ifdr_ranges.append((isd, ied, im.get("type", {}).get("value", 1)))
        if ifdr_ranges:
            _pass("冬歇期/停赛期校验", f"共 {len(ifdr_ranges)} 段停赛期日期有效")

        for fi, fr_it in enumerate(fxrl):
            fm = _rec_map(fr_it["value"])
            snrp = fm.get("snrp", {}).get("value")
            if isinstance(snrp, list):
                snm = _rec_map(snrp)
                for ri, reg in enumerate(snm.get("sdtr", {}).get("value", [])):
                    rm = _rec_map(reg["value"])
                    rsd = _parse_rel_date(rm.get("srsd"))
                    red = _parse_rel_date(rm.get("sred"))
                    if not rsd or not red or rsd > red:
                        _err("报名规则", f"fxrl[{fi}].snrp.sdtr[{ri}] 日期非法: {rsd} -> {red}")

        for it in root_rec.get("retm", {}).get("value", []):
            rm = _rec_map(it["value"])
            cid = _extract_uid(rm.get("comp"))
            if cid is not None:
                retm_by_comp[cid] = (
                    rm.get("mntm", {}).get("value", 0),
                    rm.get("mxtm", {}).get("value", 0),
                )
    elif root_ftye == 5:
        cnti = _extract_uid(root_rec.get("cnti"))
        if cnti not in CONTINENT_NAMES:
            _err("洲际规则", f"fles[0].cnti 大洲 UID 无效: {cnti}（应为 1..6）")
            nat_label = f"Continent({cnti})"
        else:
            nat_label = CONTINENT_NAMES[cnti]
            _pass("洲际规则", f"大洲={nat_label}")
    elif root_ftye == 6:
        nat_label = "国际大赛 / International"
        _pass("国际规则", "国际大赛根规则 (ftye=6)")
    else:
        nat_label = f"Unknown(ftye={root_ftye})"
        _err("根规则", f"fles[0].ftye 应为 4（国家）/ 5（洲际）/ 6（国际），实际为 {root_ftye}")

    # Index all competitions in fles[1:]
    baselines = _load_basic_comp_baselines()
    comps_by_uid = {}
    active_divs = []   # (level, year, cid, cname, cm)
    inactive_divs = set()
    cups_list = []     # (year, cid, cname, cm)
    parent_to_children = {}
    child_to_parent = {}

    for idx, comp_item in enumerate(fles[1:], start=1):
        cm = _rec_map(comp_item["value"])
        ftye = cm.get("ftye", {}).get("value")
        cid = _extract_uid(cm.get("comp"))
        # Skip non-competition helper entries (reserve/parent/misc records without comp UID)
        if cid is None:
            if ftye == 1 and cm.get("stgs", {}).get("value"):
                _err(f"fles[{idx}]", "赛事记录缺少有效 comp UID")
            continue
        cname = _lookup_entity_name("comp", cid)
        ctype = cm.get("type", {}).get("value")
        inac = bool(cm.get("inac", {}).get("value", False))
        lvl = cm.get("levl", {}).get("value")
        yr = cm.get("year", {}).get("value") or 2000
        if not _entity_exists("comp", cid):
            _err(f"fles[{idx}]", f"赛事 UID 无效: {cid}")
            continue
        comps_by_uid[cid] = cm
        chdc = cm.get("chdc", {}).get("value", [])
        if chdc:
            kids = []
            for ch_it in chdc:
                kid = _extract_uid(_rec_map(ch_it["value"]).get("comp"))
                if kid is not None:
                    kids.append(kid)
                    child_to_parent[kid] = cid
            if kids:
                parent_to_children[cid] = kids
        if ctype == 1:
            if inac:
                inactive_divs.add(cid)
            else:
                active_divs.append((lvl if lvl is not None else idx, yr, cid, cname, cm))
        elif ctype in (2, 3, 4, 5, 6, 7, 10, 11, 12, 15):
            cups_list.append((yr, cid, cname, cm))

    # Deduplicate level check by unique competition UID (a comp may have multiple year versions)
    unique_active_by_cid = {}
    for lvl, yr, cid, cname, cm in active_divs:
        if cid not in unique_active_by_cid or yr > unique_active_by_cid[cid][1]:
            unique_active_by_cid[cid] = (lvl, yr, cid, cname, cm)
    unique_levels = sorted(set(v[0] for v in unique_active_by_cid.values()))
    if unique_levels and unique_levels != list(range(len(unique_levels))):
        _warn("联赛层级", f"活跃联赛级别序列 {unique_levels} 不是连续的 0..{len(unique_levels)-1}")
    else:
        n_sub_active = sum(1 for cid in unique_active_by_cid if cid in child_to_parent)
        sub_note = f"（含 {n_sub_active} 个子分区）" if n_sub_active else ""
        _pass("赛事层级结构", f"共 {len(unique_levels)} 级活跃联赛{sub_note} + {len(inactive_divs)} 级非激活承接联赛 + {len(set(c[1] for c in cups_list))} 项杯赛/大赛")

    # 5-8. Deep per-division stage / team / split / schedule / promo-releg validation
    div_teams_map = {}
    # Track promo/releg per (latest version of each comp)
    releg_flows = {}   # (from_cid, to_cid) -> count
    promo_flows = {}   # (from_cid, to_cid) -> count
    releg_ranges = {}  # (from_cid, to_cid) -> [mn, mx]
    promo_ranges = {}  # (from_cid, to_cid) -> [mn, mx]

    for lvl, yr, cid, cname, cm in sorted(active_divs, key=lambda x: (x[0], x[1])):
        is_latest_ver = (unique_active_by_cid[cid][1] == yr)
        fxri = cm.get("fxri", {}).get("value")
        if isinstance(fxri, int) and fxri not in (-1, 255) and (fxri < 0 or fxri >= len(fxrl)):
            _err(cname, f"fxri={fxri} 越界（fxrl 仅定义了 {len(fxrl)} 项）")

        stgs = cm.get("stgs", {}).get("value", [])
        if not stgs:
            # Parent divisions with child comps (chdc) or year-stub overrides may have no stages
            if cm.get("chdc") or not is_latest_ver:
                continue
            _warn(cname, "未定义具体阶段 (stgs 为空，可能依赖子联赛或游戏内置规则)")
            continue

        stage_refs = set()       # both stage 'id  ' and stage index 0,1,2...
        stage_end_dates = {}
        stage_emitted_stgn = {}  # ref -> {stgn_id: count}
        stage0_ntms = 0
        stage0_ngps = 1
        stage0_is_group = False
        stage0_fixed_ntms = False
        stage0_has_both_splits = False
        stage0_promo_comp = None
        stage0_promo_nrpl = 0
        stage0_promo_mnpl = None
        playoff_ftac_promos = 0
        final_rank_slots = set()
        split_league_teams = 0
        all_dep_are_league_splits = True
        all_dep_have_fixed_ntms = True

        for s_idx, stg_item in enumerate(stgs):
            sm = _rec_map(stg_item["value"])
            stype = sm.get("type", {}).get("value")
            sid = sm.get("id  ", {}).get("value")
            explicit_ntms = sm.get("ntms", {}).get("value")
            ntms = explicit_ntms if explicit_ntms is not None else (sm.get("mntm", {}).get("value") or 0)
            nrds = sm.get("nrds", {}).get("value") or 0
            tems = sm.get("tems", {}).get("value", [])
            sche = sm.get("sche", {}).get("value", [])
            strq = sm.get("strq", {}).get("value", [])

            stage_refs.add(s_idx)
            if sid is not None:
                stage_refs.add(sid)

            # Stage type check: 0=Cup/Playoff, 1=League, 2=Group, 3=Group+Subgroups, 8=Average Points
            if stype not in (0, 1, 2, 3, 8):
                _err(f"{cname}/阶段{s_idx}", f"非法阶段类型 type={stype}（应为 0=杯赛, 1=联赛, 2/3=分组, 8=平均积分）")
            if s_idx == 0 and stype not in (1, 2, 3):
                _err(f"{cname}/阶段0", f"联赛第 0 阶段 type={stype}，必须为 1（League）或 2/3（Group）")

            # CRITICAL: Teams source check (catches "找到0队，需要16队"!)
            if not tems and stype != 8:
                _err(f"{cname}/阶段{s_idx}", f"无法找到足够的球队来创建：tems 为空（找到 0 队，需要 {ntms} 队）")

            # Stage 0 checks
            if s_idx == 0:
                stage0_ntms = ntms
                stage0_is_group = stype in (2, 3)
                stage0_ngps = max(1, sm.get("ngps", {}).get("value") or 1) if stage0_is_group else 1
                stage0_fixed_ntms = (explicit_ntms is not None)
                div_teams_map[cid] = max(div_teams_map.get(cid, 0), ntms)
                if stype == 1 and cid in retm_by_comp:
                    rmn, rmx = retm_by_comp[cid]
                    if ntms > 0 and (ntms < rmn or (rmx > 0 and ntms > rmx)):
                        _warn(f"{cname}/阶段0", f"阶段球队数 ntms={ntms} 超出 retm 范围 [{rmn}..{rmx}]")
                if stype == 1 and cid in baselines:
                    bmn, bmx = baselines[cid]
                    if bmx > 0 and ntms > bmx and len(dbc["changes"]) == 0:
                        _warn(f"{cname}/阶段0", f"ntms={ntms} 大于官方原库默认队数上限 ({bmn}..{bmx})，请确保数据库中有足够球队")
                    elif bmn > 0 and ntms < bmn and len(dbc["changes"]) == 0:
                        _warn(f"{cname}/阶段0", f"ntms={ntms} 小于官方原库默认队数下限 ({bmn}..{bmx})")
                # Track split targets emitted by Stage 0 (tppr / btpr / qurl)
                emitted = {}
                s0_grp_mult = stage0_ngps if stage0_is_group else 1
                for pr_tag in ("tppr", "btpr"):
                    pr = sm.get(pr_tag, {}).get("value")
                    if isinstance(pr, list):
                        pm = _rec_map(pr)
                        nrpl = pm.get("nrpl", {}).get("value", 0)
                        stgn_id = _extract_uid(pm.get("nmsn"))
                        if stgn_id is not None:
                            emitted[stgn_id] = nrpl * s0_grp_mult if nrpl is not None else None
                stage0_has_both_splits = ("tppr" in sm and "btpr" in sm)
                for q_it in sm.get("qurl", {}).get("value", []):
                    qm = _rec_map(q_it["value"])
                    q_stgn = _extract_uid(qm.get("nmsn")) or _extract_uid(qm.get("stnm"))
                    if q_stgn is not None:
                        emitted.setdefault(q_stgn, None)
                stage_emitted_stgn[0] = emitted
                if sid is not None:
                    stage_emitted_stgn[sid] = emitted
            else:
                if stype != 1:
                    all_dep_are_league_splits = False
                # Dependent stage: check strq & tems links
                for rq in strq:
                    rqm = _rec_map(rq["value"])
                    req_stag = rqm.get("stag", {}).get("value")
                    if req_stag is not None and req_stag not in stage_refs:
                        _err(f"{cname}/阶段{s_idx}", f"前置条件 strq 引用了不存在的阶段 ID: {req_stag}")
                id2_tems = [t_it for t_it in tems if _rec_map(t_it["value"]).get("id  ", {}).get("value") == 2]
                for t_it in id2_tems:
                    tm = _rec_map(t_it["value"])
                    src_stag = tm.get("stag", {}).get("value")
                    src_comp = _extract_uid(tm.get("comp"))
                    nmsn_id = _extract_uid(tm.get("nmsn"))
                    if src_comp is not None and src_comp != cid:
                        continue  # Cross-division team pull (e.g. relegation playoff 'rele')
                    if src_stag is not None and src_stag not in stage_refs:
                        _err(f"{cname}/阶段{s_idx}", f"tems(id=2) 引用了不存在的源阶段 {src_stag}")
                    elif len(id2_tems) == 1 and nmsn_id is not None and src_stag in stage_emitted_stgn:
                        em_map = stage_emitted_stgn[src_stag]
                        if em_map and nmsn_id in em_map and em_map[nmsn_id] is not None:
                            if explicit_ntms is not None and em_map[nmsn_id] != explicit_ntms:
                                _err(f"{cname}/阶段{s_idx}", f"分组球队数不匹配：源阶段分配 {em_map[nmsn_id]} 队，本阶段要求 ntms={explicit_ntms}")
                            elif explicit_ntms is None and ntms and em_map[nmsn_id] < ntms:
                                _err(f"{cname}/阶段{s_idx}", f"分组球队数不足：源阶段分配 {em_map[nmsn_id]} 队，少于本阶段下限 mntm={ntms}")
                    if stype == 1:
                        if explicit_ntms is None:
                            all_dep_have_fixed_ntms = False
                        split_league_teams += ntms

            # League schedule mini-simulation check
            if stype == 1:
                if not sche and not sm.get("fxds") and not cm.get("fxds") and not (sid == 0x6F767261 and sm.get("exlg")):
                    _err(f"{cname}/阶段{s_idx}", "缺少赛程定义 sche 或 fxds")
                elif sche:
                    sc0 = _rec_map(sche[0]["value"])
                    sd = _parse_rel_date(sc0.get("stdt"))
                    ed = _parse_rel_date(sc0.get("endt"))
                    if sd and ed:
                        if sd >= ed:
                            _err(f"{cname}/阶段{s_idx}", f"sche 开始日期 {sd} 晚于或等于结束日期 {ed}")
                        else:
                            stage_end_dates[s_idx] = ed
                            if sid is not None:
                                stage_end_dates[sid] = ed
                            days_avail = (ed - sd).days
                            matchdays = max(0, (ntms - 1) * nrds) if ntms > 1 else 0
                            if matchdays > 0 and days_avail < matchdays * 2:
                                _err(f"{cname}/阶段{s_idx}", f"赛程过密：{matchdays} 轮比赛仅有 {days_avail} 天可用 ({sd}..{ed})")
                            elif matchdays > 0 and days_avail < matchdays * 3:
                                _warn(f"{cname}/阶段{s_idx}", f"赛程偏紧：{matchdays} 轮比赛安排在 {days_avail} 天内 ({sd}..{ed})")
                            for rq in strq:
                                req_stag = _rec_map(rq["value"]).get("stag", {}).get("value")
                                if req_stag in stage_end_dates and sd < stage_end_dates[req_stag]:
                                    _err(f"{cname}/阶段{s_idx}", f"阶段开始日 {sd} 早于前置阶段结束日 {stage_end_dates[req_stag]}")

                # Per-club points deduction check (`ptsd`)
                for pd_i, pd_it in enumerate(sm.get("ptsd", {}).get("value", [])):
                    pdm = _rec_map(pd_it["value"])
                    pd_club = _extract_uid(pdm.get("team"))
                    pd_pts = pdm.get("pots", {}).get("value", 0)
                    if pd_club is None or not _entity_exists("club", pd_club):
                        _err(f"{cname}/阶段{s_idx}/扣分[{pd_i}]", f"扣分俱乐部 UID 无效: {pd_club}")
                    if not isinstance(pd_pts, int) or pd_pts <= 0:
                        _err(f"{cname}/阶段{s_idx}/扣分[{pd_i}]", f"扣分分值 pots 应为正整数，实际 {pd_pts}")

            # Knockout playoff stage inside a division (e.g. Promotion Playoff 'chpl' or Relegation Playoff 'rele')
            if stype == 0:
                if "prmr" in sm:
                    _err(f"{cname}/阶段{s_idx}", "淘汰赛/附加赛阶段 (type=0) 不支持 prmr，官方 Editor 27 会忽略它；请改用 ftac(type=52, lfte=1)")
                is_rele_po = (sid == LeagueRuleBuilder.STAGE_ID_RELE)
                po_rnds = sm.get("rnds", {}).get("value", [])
                po_nmmt_by_stgn = {}
                if not po_rnds:
                    _err(f"{cname}/阶段{s_idx}", "附加赛阶段缺少轮次定义 rnds")
                else:
                    div_fxds = {}
                    for fx_it in cm.get("fxds", {}).get("value", []):
                        fm = _rec_map(fx_it["value"])
                        div_fxds[(fm.get("mnsn", {}).get("value"), fm.get("sbsn", {}).get("value"))] = _parse_rel_date(fx_it)
                    for ri, r_it in enumerate(po_rnds):
                        rm = _rec_map(r_it["value"])
                        r_ntms = rm.get("ntms", {}).get("value", 0)
                        r_nmmt = rm.get("nmmt", {}).get("value", 0)
                        r_nmlg = rm.get("nmlg", {}).get("value", 1)
                        r_stgn = _extract_uid(rm.get("stnm"))
                        if r_stgn is not None and r_nmmt > 0:
                            po_nmmt_by_stgn[r_stgn] = r_nmmt
                        if r_ntms != r_nmmt * 2:
                            _err(f"{cname}/附加赛/第{ri+1}轮", f"轮次队数 ntms={r_ntms} ≠ 2×场次 nmmt={r_nmmt}")
                        for dtag in ("date", "dat2") if r_nmlg == 2 else ("date",):
                            drec = rm.get(dtag, {}).get("value")
                            if isinstance(drec, list) and cm.get("fxds"):
                                dm = _rec_map(drec)
                                mnsn = dm.get("mnsn", {}).get("value")
                                sbsn = dm.get("sbsn", {}).get("value")
                                if (mnsn, sbsn) not in div_fxds and (mnsn, None) not in div_fxds:
                                    _err(f"{cname}/附加赛/第{ri+1}轮", f"{dtag} 引用了 (mnsn={mnsn}, sbsn={sbsn})，但 fxds 中无对应比赛日")
                # Count playoff promotions awarded via Cup Fate Actions (type=52 set_league_fate, lfte=1 promoted)
                # Note: Cross-tier relegation playoff ('rele') resides inside the upper division and sets lfte=1
                # on the lower division's team (comp=lower_uid); it does NOT promote out of the upper division.
                if is_latest_ver and not is_rele_po:
                    for fa_it in sm.get("ftac", {}).get("value", []):
                        fam = _rec_map(fa_it["value"])
                        if fam.get("type", {}).get("value") == 52 and fam.get("lfte", {}).get("value") == 1:
                            fa_team = fam.get("team", {}).get("value", 0)
                            if fa_team == 0:
                                fa_stgn = _extract_uid(fam.get("stnm"))
                                cnt = po_nmmt_by_stgn.get(fa_stgn, 1)
                                to_c = (
                                    _extract_uid(fam.get("Nxdv"))
                                    or _extract_uid(fam.get("comp"))
                                    or stage0_promo_comp
                                )
                                if to_c is not None and cnt > 0:
                                    promo_flows[(cid, to_c)] = promo_flows.get((cid, to_c), 0) + cnt
                                    playoff_ftac_promos += cnt
                elif is_latest_ver and is_rele_po:
                    has_up_rel = any(
                        _rec_map(fa["value"]).get("type", {}).get("value") == 52
                        and _rec_map(fa["value"]).get("lfte", {}).get("value") == 4
                        for fa in sm.get("ftac", {}).get("value", [])
                    )
                    has_lo_pro = any(
                        _rec_map(fa["value"]).get("type", {}).get("value") == 52
                        and _rec_map(fa["value"]).get("lfte", {}).get("value") == 1
                        for fa in sm.get("ftac", {}).get("value", [])
                    )
                    if not (has_up_rel and has_lo_pro):
                        _err(f"{cname}/升降级附加赛", "升降级附加赛阶段 'rele' 缺少完整的 ftac 命运动作（需含上级降级 lfte=4 与下级升级 lfte=1）")

            # Final ranking coverage
            for rk in sm.get("rank", {}).get("value", []):
                rkm = _rec_map(rk["value"])
                if "hgrk" not in rkm and "crk " in rkm:
                    final_rank_slots.add(rkm["crk "]["value"])

            # Collect promotion / relegation flows from the latest version of each division
            if is_latest_ver and stype != 0:
                grp_mult = max(1, sm.get("ngps", {}).get("value") or 1) if stype in (2, 3) else 1
                prmr = sm.get("prmr", {}).get("value")
                if isinstance(prmr, list):
                    pm = _rec_map(prmr)
                    nrpl = pm.get("nrpl", {}).get("value", 0)
                    mnpl = pm.get("mnpl", {}).get("value", nrpl)
                    mxpl = pm.get("mxpl", {}).get("value", nrpl)
                    eff_nrpl = (nrpl or 0) * grp_mult if nrpl and nrpl > 0 else 0
                    eff_mn = int(mnpl) if mnpl is not None else eff_nrpl
                    eff_mx = int(mxpl) if mxpl is not None else eff_nrpl
                    to_c = _extract_uid(pm.get("comp"))
                    if s_idx == 0:
                        stage0_promo_comp = to_c
                        stage0_promo_nrpl = eff_nrpl
                        stage0_promo_mnpl = eff_mn if mnpl is not None else None
                    if eff_nrpl > 0 and to_c is not None:
                        promo_flows[(cid, to_c)] = promo_flows.get((cid, to_c), 0) + eff_nrpl
                    if to_c is not None and (eff_mn or eff_mx):
                        cur = promo_ranges.get((cid, to_c), [0, 0])
                        promo_ranges[(cid, to_c)] = [cur[0] + eff_mn, cur[1] + eff_mx]
                relr = sm.get("relr", {}).get("value")
                if isinstance(relr, list):
                    rm = _rec_map(relr)
                    nrpl = rm.get("nrpl", {}).get("value", 0)
                    mnpl = rm.get("mnpl", {}).get("value", nrpl)
                    mxpl = rm.get("mxpl", {}).get("value", nrpl)
                    eff_nrpl = (nrpl or 0) * grp_mult if nrpl and nrpl > 0 else 0
                    eff_mn = int(mnpl) if mnpl is not None else eff_nrpl
                    eff_mx = int(mxpl) if mxpl is not None else eff_nrpl
                    to_c = _extract_uid(rm.get("comp"))
                    if eff_nrpl > 0 and to_c is not None:
                        releg_flows[(cid, to_c)] = releg_flows.get((cid, to_c), 0) + eff_nrpl
                    if to_c is not None and (eff_mn or eff_mx):
                        cur = releg_ranges.get((cid, to_c), [0, 0])
                        releg_ranges[(cid, to_c)] = [cur[0] + eff_mn, cur[1] + eff_mx]

        if is_latest_ver and playoff_ftac_promos > 0 and stage0_promo_mnpl is not None:
            total_expected = stage0_promo_nrpl + playoff_ftac_promos
            if stage0_promo_mnpl < total_expected:
                _err(
                    cname,
                    f"Stage 0 prmr.mnpl={stage0_promo_mnpl} 小于总升级名额 {total_expected}（自动 {stage0_promo_nrpl} + 附加赛 {playoff_ftac_promos}），官方 Editor 27 将报升降级数目不符",
                )

        # Verify full-league split sum (when Stage 0 emits both tppr & btpr and all stages declare fixed ntms)
        if stage0_has_both_splits and all_dep_are_league_splits and stage0_fixed_ntms and all_dep_have_fixed_ntms and split_league_teams > 0 and stage0_ntms > 0:
            if split_league_teams != stage0_ntms:
                _err(cname, f"分组总队数 ({split_league_teams}) 与第 0 阶段队数 ({stage0_ntms}) 不一致")
        if final_rank_slots and stage0_ntms > 0:
            slot_count = max(1, stage0_ntms // stage0_ngps) if stage0_is_group else stage0_ntms
            expected_slots = set(range(slot_count))
            missing = sorted(expected_slots - final_rank_slots)
            if missing:
                _warn(cname, f"最终排名 rank 缺少名次索引: {missing}")

        _pass(f"联赛校验: {cname} (y={yr})", f"{len(stgs)} 阶段, {stage0_ntms} 队")

    # 9. Pyramid promotion/relegation conservation (grouped by level, supporting parent + chdc sub-divisions)
    by_level = {}
    for lvl, yr, cid, cname, cm in unique_active_by_cid.values():
        by_level.setdefault(lvl, []).append((cid, cname))
    ordered_levels = sorted(by_level.keys())
    for i in range(len(ordered_levels) - 1):
        up_lvl, lo_lvl = ordered_levels[i], ordered_levels[i + 1]
        up_cids = {c for c, _ in by_level[up_lvl]}
        lo_cids = {c for c, _ in by_level[lo_lvl]}
        # Include any parent/child relationships at the same tier
        up_all = set(up_cids)
        lo_all = set(lo_cids)
        for c in list(up_cids):
            up_all.update(parent_to_children.get(c, []))
        for c in list(lo_cids):
            lo_all.update(parent_to_children.get(c, []))
        upper_n = " / ".join(n for c, n in by_level[up_lvl] if c not in child_to_parent) or by_level[up_lvl][0][1]
        lower_n = " / ".join(n for c, n in by_level[lo_lvl] if c not in child_to_parent) or by_level[lo_lvl][0][1]

        rel_down = sum(cnt for (fc, tc), cnt in releg_flows.items() if fc in up_all and tc in lo_all)
        pro_up = sum(cnt for (fc, tc), cnt in promo_flows.items() if fc in lo_all and tc in up_all)
        rel_mn = sum(rg[0] for (fc, tc), rg in releg_ranges.items() if fc in up_all and tc in lo_all)
        rel_mx = sum(rg[1] for (fc, tc), rg in releg_ranges.items() if fc in up_all and tc in lo_all)
        pro_mn = sum(rg[0] for (fc, tc), rg in promo_ranges.items() if fc in lo_all and tc in up_all)
        pro_mx = sum(rg[1] for (fc, tc), rg in promo_ranges.items() if fc in lo_all and tc in up_all)
        if rel_down != pro_up:
            if rel_down == 0 and rel_mx > 0 and (rel_mn, rel_mx) == (pro_mn, pro_mx):
                _pass("升降级守恒", f"{upper_n} ↓{rel_mn}..{rel_mx}（平均积分/附加赛）↔ {lower_n} ↑{pro_mn}..{pro_mx}")
            elif rel_down > 0 and pro_up > 0:
                _warn("升降级守恒", f"{upper_n} 静态降级 {rel_down} 队 vs {lower_n} 静态升级 {pro_up} 队（若含附加赛或跨赛季扩军请复核）")
            else:
                _err("升降级守恒", f"{upper_n} 降级 {rel_down} 队 ≠ {lower_n} 升级 {pro_up} 队")
        elif rel_mx > rel_mn or pro_mx > pro_mn:
            if (rel_mn, rel_mx) != (pro_mn, pro_mx):
                _err("升降级守恒", f"{upper_n} 降级区间 [{rel_mn}..{rel_mx}] ≠ {lower_n} 升级区间 [{pro_mn}..{pro_mx}]（升降级附加赛名额不匹配）")
            else:
                _pass("升降级守恒", f"{upper_n} ↓{rel_mn}..{rel_mx}（含附加赛）↔ {lower_n} ↑{pro_mn}..{pro_mx}")
        else:
            _pass("升降级守恒", f"{upper_n} ↓{rel_down} ↔ {lower_n} ↑{pro_up}")

    for (from_c, to_c), cnt in releg_flows.items():
        if to_c not in comps_by_uid:
            _warn("降级目标", f"{_lookup_entity_name('comp', from_c)} 降级 {cnt} 队至 {_lookup_entity_name('comp', to_c)}（未在 fles 中显式声明，将依赖原库非激活联赛）")

    # 10. Cup / Continental / International bracket, group stage, team pool & fxds alignment
    for yr, cid, cname, cm in cups_list:
        stgs = cm.get("stgs", {}).get("value", [])
        if not stgs:
            _err(cname, "杯赛/大赛没有任何阶段 (stgs 为空)")
            continue

        # Collect fxds lookup
        fxds_dates = {}  # (mnsn, sbsn) -> date
        prev_fxd_dt = None
        for fi, fx_it in enumerate(cm.get("fxds", {}).get("value", [])):
            fm = _rec_map(fx_it["value"])
            mnsn = fm.get("mnsn", {}).get("value")
            sbsn = fm.get("sbsn", {}).get("value")
            fdt = _parse_rel_date(fx_it)
            if fdt:
                fxds_dates[(mnsn, sbsn)] = fdt
                if prev_fxd_dt and fdt < prev_fxd_dt:
                    _warn(cname, f"fxds[{fi}] 日期 {fdt} 早于上一轮日期 {prev_fxd_dt}")
                for isd, ied, itype in ifdr_ranges:
                    if itype in (0, 1, 3, 4, 6) and isd <= fdt <= ied:
                        _warn(cname, f"杯赛比赛日 fxds[{fi}] ({fdt}) 落入停赛/冬歇期 [{isd}..{ied}]")
                prev_fxd_dt = fdt

        cup_ok_stages = 0
        cup_stage_refs = set()
        for s_idx, stg_item in enumerate(stgs):
            sm = _rec_map(stg_item["value"])
            stype = sm.get("type", {}).get("value")
            sid = sm.get("id  ", {}).get("value")
            tems = sm.get("tems", {}).get("value", [])
            strq = sm.get("strq", {}).get("value", [])
            if not tems:
                _err(f"{cname}/阶段{s_idx}", "杯赛/大赛阶段缺少球队抓取规则 tems（找到 0 队）")
            for rq in strq:
                req_stag = _rec_map(rq["value"]).get("stag", {}).get("value")
                if req_stag is not None and req_stag not in cup_stage_refs:
                    _err(f"{cname}/阶段{s_idx}", f"前置条件 strq 引用了不存在的阶段 ID: {req_stag}")
            cup_stage_refs.add(s_idx)
            if sid is not None:
                cup_stage_refs.add(sid)

            if stype in (2, 3):
                # Group stage validation
                ngps = sm.get("ngps", {}).get("value") or 0
                g_ntms = sm.get("ntms", {}).get("value") or sm.get("mxtm", {}).get("value") or 0
                if ngps < 1:
                    _err(f"{cname}/阶段{s_idx}", f"小组赛阶段缺少有效分组数 ngps={ngps}")
                if g_ntms > 0 and ngps > 0 and g_ntms < ngps * 2:
                    _err(f"{cname}/阶段{s_idx}", f"小组赛队数 ntms={g_ntms} 少于 {ngps} 组最低要求 ({ngps*2})")
                g_sche = sm.get("sche", {}).get("value", [])
                if g_sche:
                    sc0 = _rec_map(g_sche[0]["value"])
                    gsd = _parse_rel_date(sc0.get("stdt"))
                    ged = _parse_rel_date(sc0.get("endt"))
                    if gsd and ged and gsd >= ged:
                        _err(f"{cname}/阶段{s_idx}", f"小组赛日期非法: {gsd} -> {ged}")
                cup_ok_stages += 1
                continue

            if stype != 0:
                # League Phase / Swiss stage inside a cup or continental tournament (e.g. UCL 36-team League Phase)
                cftp = sm.get("cftp", {}).get("value", [])
                if cftp:
                    lp_ntms = sm.get("ntms", {}).get("value") or 0
                    seen_pairs = set()
                    home_cnt = {t_i: 0 for t_i in range(1, lp_ntms + 1)}
                    away_cnt = {t_i: 0 for t_i in range(1, lp_ntms + 1)}
                    cftp_ok = True
                    for md_i, md_it in enumerate(cftp):
                        md_map = {}
                        for fld in md_it["value"]:
                            if fld["tag"].startswith("t") and fld["tag"][1:].isdigit():
                                md_map[int(fld["tag"][1:])] = int(fld["value"])
                        if lp_ntms > 0 and len(md_map) != lp_ntms:
                            _err(f"{cname}/联赛阶段/第{md_i+1}轮", f"cftp 对阵表队数 {len(md_map)} ≠ ntms={lp_ntms}")
                            cftp_ok = False
                            continue
                        for a, val in md_map.items():
                            b = abs(val)
                            if b == 0 or b == a or b not in md_map:
                                _err(f"{cname}/联赛阶段/第{md_i+1}轮", f"cftp 非法对阵: 队 {a} -> {val}")
                                cftp_ok = False
                                break
                            if md_map.get(b) != (-a if val > 0 else a):
                                _err(f"{cname}/联赛阶段/第{md_i+1}轮", f"cftp 主客不对称: 队 {a}->{val} 但 队 {b}->{md_map.get(b)}")
                                cftp_ok = False
                                break
                            if val > 0:
                                pair = (min(a, b), max(a, b))
                                if pair in seen_pairs:
                                    _err(f"{cname}/联赛阶段/第{md_i+1}轮", f"cftp 重复对阵: 队 {a} vs 队 {b}")
                                    cftp_ok = False
                                    break
                                seen_pairs.add(pair)
                                home_cnt[a] = home_cnt.get(a, 0) + 1
                                away_cnt[b] = away_cnt.get(b, 0) + 1
                    if cftp_ok and lp_ntms > 0:
                        _pass(f"联赛阶段/瑞士轮校验: {cname}", f"{lp_ntms} 队 × {len(cftp)} 轮 cftp 对称无重复对阵")
                cup_ok_stages += 1
                continue

            pool = 0
            for t_it in tems:
                tm = _rec_map(t_it["value"])
                src_c = _extract_uid(tm.get("comp"))
                mx = tm.get("mxtm", {}).get("value")
                if mx:
                    pool += mx
                elif src_c in div_teams_map:
                    pool += div_teams_map[src_c]

            rnds = sm.get("rnds", {}).get("value", [])
            if not rnds:
                _err(f"{cname}/阶段{s_idx}", "淘汰赛阶段缺少轮次定义 rnds")
                continue

            total_entering = 0
            total_matches = 0
            third_place_matches = 0
            alive = 0
            is_single_stage_cup = (len(stgs) == 1)
            for ri, r_it in enumerate(rnds):
                rm = _rec_map(r_it["value"])
                ntms = rm.get("ntms", {}).get("value", 0)
                nmmt = rm.get("nmmt", {}).get("value", 0)
                nmxt = rm.get("nmxt", {}).get("value", 0)
                nmlg = rm.get("nmlg", {}).get("value", 1)
                r_stgn = _extract_uid(rm.get("stnm"))
                is_third = (r_stgn == 19)
                if ntms != nmmt * 2:
                    _err(f"{cname}/阶段{s_idx}/第{ri+1}轮", f"轮次队数 ntms={ntms} ≠ 2×场次 nmmt={nmmt}")
                if is_third:
                    third_place_matches += nmmt
                else:
                    total_entering += nmxt
                    total_matches += nmmt
                    alive += nmxt
                    if alive < ntms and (ri == 0 or nmxt > 0):
                        _err(f"{cname}/阶段{s_idx}/第{ri+1}轮", f"入场后存活队数 {alive}（含新入场 nmxt={nmxt}）小于所需队数 ntms={ntms}")
                    alive -= nmmt

                for dtag in ("date", "dat2") if nmlg == 2 else ("date",):
                    drec = rm.get(dtag, {}).get("value")
                    if isinstance(drec, list):
                        dm = _rec_map(drec)
                        mnsn = dm.get("mnsn", {}).get("value")
                        sbsn = dm.get("sbsn", {}).get("value")
                        if cm.get("fxds") and (mnsn, sbsn) not in fxds_dates and (mnsn, None) not in fxds_dates:
                            _err(f"{cname}/阶段{s_idx}/第{ri+1}轮", f"{dtag} 引用了 (mnsn={mnsn}, sbsn={sbsn})，但 fxds 中无对应比赛日")

            if is_single_stage_cup or s_idx == len(stgs) - 1:
                if total_entering > 0 and total_entering != total_matches + 1:
                    _err(cname, f"淘汰赛守恒失败：总参赛队数 {total_entering} ≠ 总淘汰场次 {total_matches} + 1")
                if is_single_stage_cup and pool > 0 and total_entering > pool:
                    _err(cname, f"杯赛需要 {total_entering} 队，但来源仅提供 {pool} 队")
                last_ntms = _rec_map(rnds[-1]["value"]).get("ntms", {}).get("value", 0)
                if last_ntms != 2:
                    _err(cname, f"决赛轮队数应为 2，实际为 {last_ntms}")
            cup_ok_stages += 1

        _pass(f"杯赛/大赛校验: {cname}", f"{cup_ok_stages} 阶段, {len(fxds_dates)} 个比赛日")

    ok = len(errors) == 0
    return {
        "ok": ok,
        "title": bundle["title"],
        "nation": nat_label,
        "errors": errors,
        "warnings": warnings,
        "checks": checks,
        "simulator": sim_res,
    }


def _print_test_report(res: dict):
    status = "PASS (通过)" if res["ok"] else "FAIL (失败)"
    print(f"=== FM27 Rule Tester: {status} ===")
    if "title" in res:
        print(f"File: {res['title']} | Nation: {res.get('nation', '?')}")
    for c in res.get("checks", []):
        print(f"  [OK]   {c['check']}: {c['detail']}")
    for w in res.get("warnings", []):
        print(f"  [WARN] [{w['scope']}] {w['message']}")
    for e in res.get("errors", []):
        print(f"  [ERR]  [{e['scope']}] {e['message']}")
    print(f"Summary: {len(res.get('checks', []))} passed, {len(res.get('warnings', []))} warnings, {len(res.get('errors', []))} errors")


def build_rules_from_base_fmf(spec: dict, out_path: str, mode: str = "afe0") -> dict:
    """Clone an existing Advanced Rules .fmf and patch its fles tree & DB changes."""
    base_raw = spec.get("base_fmf") or spec.get("from_fmf")
    base_path = base_raw
    if not os.path.isabs(base_path):
        cand = os.path.join(REPO_ROOT, base_raw)
        if os.path.isfile(cand):
            base_path = cand
    if not os.path.isfile(base_path):
        raise ValueError(f"base_fmf file not found: {base_raw!r}")

    bundle = dbc_codec.extract_fmf_docs(base_path)
    dbc = bundle["dbc"]
    meta = dbc["meta"]
    summary = dbc.get("summary") or []

    def _set_text_field(container: list, tag: str, val: str, ftype: int = dbc_codec.TYPE_STRING):
        if not val:
            return
        for f in container:
            if isinstance(f, dict) and f.get("tag") == tag:
                f["type"] = ftype
                f["value"] = val
                return

    title = spec.get("title") or bundle.get("title") or "Patched Rules"
    if spec.get("title"):
        _set_text_field(meta, "desc", spec.get("description", title))
        _set_text_field(summary, "desc", spec.get("description", title))
    if spec.get("description"):
        _set_text_field(meta, "desc", spec["description"])
        _set_text_field(summary, "desc", spec["description"])
    if spec.get("author"):
        _set_text_field(meta, "auth", spec["author"])
        _set_text_field(summary, "auth", spec["author"])
    if spec.get("edit_date"):
        for container in (meta, summary):
            for f in container:
                if isinstance(f, dict) and f.get("tag") == "EdDt":
                    f["value"] = {"iso": spec["edit_date"], "extra": 0}
    if spec.get("verified_versions") is not None:
        vitems = [_litem(dbc_codec.TYPE_STRING, v) for v in spec["verified_versions"]]
        for container in (meta, summary):
            for f in container:
                if isinstance(f, dict) and f.get("tag") == "verf":
                    f["value"] = vitems

    fles_f = next((f for f in meta if isinstance(f, dict) and f.get("tag") == "fles"), None)
    if fles_f is not None and isinstance(fles_f.get("value"), list):
        fles = fles_f["value"]
        if spec.get("advanced_comps"):
            nat_uid = None
            if fles and isinstance(fles[0].get("value"), list):
                nat_uid = _extract_uid(next((f for f in fles[0]["value"] if f.get("tag") == "nati"), None))
            rb_tmp = LeagueRuleBuilder(
                title=title,
                nation=nat_uid or spec.get("nation") or "China",
                season_start=spec.get("season_start", "2026-08-10"),
                season_end=spec.get("season_end", "2027-05-20"),
            )
            dtrn = rb_tmp._season_dtrn()
            cmps_f = next((f for f in fles[0]["value"] if isinstance(f, dict) and f.get("tag") == "cmps"), None)
            existing_cmps = {
                _record_comp_uid(_unwrap_rule_value(it))
                for it in (cmps_f.get("value", []) if cmps_f else [])
                if isinstance(_unwrap_rule_value(it), list)
            }
            for ac_raw in spec["advanced_comps"]:
                rb_tmp.add_advanced_comp(**ac_raw)
                ac = rb_tmp.advanced_comps[-1]
                cid = ac["comp_uid"]
                rec = rb_tmp._build_advanced_comp_record(ac, dtrn, {})
                replaced = False
                for idx in range(1, len(fles)):
                    r = _unwrap_rule_value(fles[idx])
                    if isinstance(r, list) and _record_comp_uid(r) == cid:
                        fles[idx] = _litem(dbc_codec.TYPE_RECORD, rec)
                        replaced = True
                        break
                if not replaced:
                    fles.append(_litem(dbc_codec.TYPE_RECORD, rec))
                if cmps_f is not None and ac.get("register_in_cmps", True) and not ac.get("child_comp") and cid not in existing_cmps:
                    cmps_f["value"].append(_litem(dbc_codec.TYPE_RECORD, [
                        _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(cid)),
                    ]))
                    existing_cmps.add(cid)

        root_extras = list(spec.get("root_extra_fields", []) or [])
        if spec.get("overridden_start_year") is not None:
            root_extras.append({"tag": "OvSY", "value": spec["overridden_start_year"]})
        if spec.get("overridden_end_year") is not None:
            root_extras.append({"tag": "OvEY", "value": spec["overridden_end_year"]})
        apply_root_extra_fields(fles, root_extras)

    if spec.get("advanced_overrides"):
        apply_advanced_overrides(meta, spec["advanced_overrides"])

    pb = dbc_codec.PatchBuilder(
        title=title,
        author=spec.get("author", "FM27AI"),
        description=spec.get("description", title),
        edit_date=spec.get("edit_date"),
    )
    dbc_codec.apply_spec_to_builder(pb, spec)
    if pb.changes:
        dbc["changes"].extend(pb.changes)
        for container in (summary, meta):
            for f in container:
                if isinstance(f, dict) and f.get("tag") == "dchc":
                    f["value"] = len(dbc["changes"])

    dbc_bytes = dbc_codec.encode_dbc(dbc)
    aom_bytes = dbc_codec.encode_aom(pb.build_aom_doc())
    magic, comp_mode = fmf_pack._parse_mode(mode)
    title_b = str(title).encode("utf-8")
    dbc_name_b = _safe_fmf_stem(title).encode("utf-8")
    now_ts = int(datetime.datetime.now().timestamp())
    fmf_bytes = fmf_pack.build_fmf(
        title=title_b,
        top_entries=[(dbc_name_b, b".dbc", dbc_bytes, now_ts, now_ts)],
        folder_entries=[(b"_data", [(b"details", b".aom", aom_bytes, now_ts, now_ts)])],
        magic=magic,
        comp_mode=comp_mode,
    )
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "wb") as f:
        f.write(fmf_bytes)
    return {
        "out_path": out_path,
        "fmf_size": len(fmf_bytes),
        "dbc_size": len(dbc_bytes),
        "aom_size": len(aom_bytes),
        "base_fmf": base_path,
        "changes": len(dbc["changes"]),
        "dbc_bytes": dbc_bytes,
        "aom_bytes": aom_bytes,
    }


def build_rules_from_spec(spec: dict, out_path: str, mode: str = "afe0") -> dict:
    if spec.get("base_fmf") or spec.get("from_fmf"):
        return build_rules_from_base_fmf(spec, out_path, mode=mode)
    scope = spec.get("scope", "nation")
    root_extras = list(spec.get("root_extra_fields", []) or [])
    if spec.get("overridden_start_year") is not None:
        root_extras.append({"tag": "OvSY", "value": spec["overridden_start_year"]})
    if spec.get("overridden_end_year") is not None:
        root_extras.append({"tag": "OvEY", "value": spec["overridden_end_year"]})
    if scope in ("continent", "international") or ("tournaments" in spec and "nation" not in spec):
        if scope not in ("continent", "international"):
            scope = "continent" if spec.get("continent") is not None else "international"
        tb = TournamentRuleBuilder(
            title=spec["title"],
            scope=scope,
            continent=spec.get("continent"),
            author=spec.get("author", "FM27AI"),
            description=spec.get("description", spec["title"]),
            season_start=spec.get("season_start", "2026-09-01"),
            season_end=spec.get("season_end", "2027-05-30"),
            edit_date=spec.get("edit_date"),
            verified_versions=spec.get("verified_versions", ["27.0.0"]),
        )
        tb.advanced_overrides = list(spec.get("advanced_overrides", []))
        tb.root_extra_fields = root_extras
        if "discipline" in spec:
            tb.discipline.update(spec["discipline"])
        for t in spec.get("tournaments", []):
            tb.add_tournament(**t)
        dbc_codec.apply_spec_to_builder(tb.db_patch, spec)
        magic, comp_mode = fmf_pack._parse_mode(mode)
        return tb.write_fmf(out_path, magic=magic, comp_mode=comp_mode)

    rb = LeagueRuleBuilder(
        title=spec["title"],
        nation=spec["nation"],
        author=spec.get("author", "FM27AI"),
        description=spec.get("description", spec["title"]),
        season_start=spec.get("season_start", "2026-08-10"),
        season_end=spec.get("season_end", "2027-05-20"),
        season_update_day=spec.get("season_update_day", "06-20"),
        edit_date=spec.get("edit_date"),
        verified_versions=spec.get("verified_versions", ["27.0.0"]),
    )
    rb.advanced_overrides = list(spec.get("advanced_overrides", []))
    rb.root_extra_fields = root_extras
    if "discipline" in spec:
        rb.discipline.update(spec["discipline"])
    for key in (
        "transfer_rules", "loan_rules", "work_permit_rules",
        "preseason_preparation_days", "preseason_max_days_for_friendlies",
        "late_preseason_preparation_days", "start_date_rules",
    ):
        if key in spec:
            setattr(rb, key, spec[key])
    for tw in spec.get("transfer_windows", []):
        rb.add_transfer_window(
            tw["start"], tw["end"],
            deadline_day=tw.get("deadline_day", False),
            window_type=tw.get("window_type", 1),
            min_level=tw.get("min_level"),
            max_level=tw.get("max_level"),
            squad_selection_window=tw.get("squad_selection_window"),
            start_year=tw.get("start_year"),
            extra_fields=tw.get("extra_fields"),
        )
    for ig in spec.get("ignored_dates", []):
        rb.add_ignored_date_range(ig["start"], ig["end"], match_type=ig.get("type", 1))
    if "reserve_leagues" in spec:
        rb.reserve_leagues = spec["reserve_leagues"]
    if "game_start_dates" in spec:
        rb.game_start_dates = list(spec["game_start_dates"])
    for fr in spec.get("fixture_rules", []):
        rb.add_fixture_rule(**fr)
    for div in spec.get("divisions", []):
        rb.add_division(**div)
    for cup in spec.get("cups", []):
        rb.add_cup(**cup)
    for scup in spec.get("super_cups", []):
        rb.add_super_cup(**scup)
    for ac in spec.get("advanced_comps", []):
        rb.add_advanced_comp(**ac)

    # Bundle any DB changes (edits, transfers, loans, future_transfers, kits, affiliations, rivals, relations, history, languages, creates, removes)
    dbc_codec.apply_spec_to_builder(rb.db_patch, spec)
    magic, comp_mode = fmf_pack._parse_mode(mode)
    return rb.write_fmf(out_path, magic=magic, comp_mode=comp_mode)


def rules_coverage() -> dict:
    """Build all built-in presets/examples and report official rule fields not emitted."""
    import tempfile
    import collections
    import fm27_editor_verify

    emitted = set()
    built = []
    failed = []
    specs = []
    for name in ("pyramid", "relegation_playoff", "split", "staggered_cup", "ucl_swiss", "world_cup"):
        try:
            specs.append((name, fm27_editor_verify.generate_preset(name)))
        except Exception as e:
            failed.append({"name": name, "error": str(e)})
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for fn in ("csl_cross_year_spec.json", "ai_league_rules_spec.json"):
        p = os.path.join(base, "examples", fn)
        if os.path.isfile(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    specs.append((fn, json.load(f)))
            except Exception as e:
                failed.append({"name": fn, "error": str(e)})

    def _walk(x):
        if isinstance(x, dict):
            if isinstance(x.get("tag"), str):
                emitted.add(x["tag"])
            for v in x.values():
                _walk(v)
        elif isinstance(x, list):
            for v in x:
                _walk(v)

    with tempfile.TemporaryDirectory() as td:
        for name, spec in specs:
            try:
                out = os.path.join(td, re.sub(r"[^A-Za-z0-9_.-]+", "_", name) + ".fmf")
                build_rules_from_spec(spec, out, mode="afe0")
                _walk(dbc_codec.extract_fmf_docs(out)["dbc"]["meta"])
                built.append(name)
            except Exception as e:
                failed.append({"name": name, "error": str(e)})

    schema = load_rules_schema() or {}
    fields = schema.get("fields", {})
    # Check if we're using builtin fields due to empty schema
    if not fields and len(schema) > 0:
        # Schema exists but is empty, use builtin fields
        fields = _BUILTIN_RULE_FIELDS
        schema_source = "builtin"
    elif not schema:
        # No schema file exists at all, use builtin fields
        fields = _BUILTIN_RULE_FIELDS
        schema_source = "builtin"
    else:
        schema_source = "extracted"

    feature = []
    for tag, info in fields.items():
        src = info.get("source") or ""
        if "database test" in src:
            continue
        if info.get("type") in ("button", "colours_example"):
            continue
        feature.append((tag, info))
    tags4 = [(t, i) for t, i in feature if len(t) == 4]
    long_ui = [(t, i) for t, i in feature if len(t) != 4]
    missing4 = [(t, i) for t, i in tags4 if t not in emitted]
    ui_map = _rule_ui_tag_map()
    by_source = collections.Counter(i.get("source") for t, i in missing4)
    encodable_types = {
        "int", "integer", "month", "time", "cash", "day_of_week", "year",
        "short_distance", "attribute", "unique_id", "button", "id",
        "bool", "boolean", "string", "str", "file", "label", "string_and_sort_order",
        "date", "relative_date", "date_fields", "fixture_date",
        "real", "float", "f32", "color", "colour", "colours_example", "null",
        "ref", "database_record_unique_id", "record", "list",
        "database_record_list", "enum", "multiple_enum",
    }
    first_class_tags = _FIRST_CLASS_FINANCIAL_TAGS | {
        "AFav", "AFgf", "AFoc", "AFpp", "OvSY", "OvEY",
    }
    supported4 = [
        {
            "tag": t, "type": i.get("type"), "name": i.get("name"),
            "source": i.get("source"),
            "supported": (i.get("type") or "").lower() in encodable_types,
            "emitted": t in emitted,
            "offline_supported": t in _BUILTIN_RULE_FIELDS,
            "support_level": "first_class" if t in first_class_tags else "raw",
        }
        for t, i in sorted(tags4, key=lambda x: (x[1].get("source") or "", x[0]))
    ]
    supported_count = sum(1 for item in supported4 if item["supported"])
    return {
        "built": built,
        "failed": failed,
        "emitted_tag_count": len(emitted),
        "emitted_tags": sorted(emitted),
        "emitted_feature_4char_count": sum(1 for t, _ in tags4 if t in emitted),
        "feature_field_count": len(feature),
        "tag4_count": len(tags4),
        "supported_4char_count": supported_count,
        "unsupported_4char_count": len(tags4) - supported_count,
        "supported_4char": supported4,
        "unemitted_supported_4char_count": sum(
            1 for item in supported4 if item["supported"] and not item["emitted"]
        ),
        "missing_offline_supported_4char_count": sum(
            1 for t, _ in missing4 if t in _BUILTIN_RULE_FIELDS
        ),
        "missing_offline_unsupported_4char": [
            t for t, _ in sorted(missing4) if t not in _BUILTIN_RULE_FIELDS
        ],
        "missing_4char_count": len(missing4),
        "missing_4char": [
            {"tag": t, "type": i.get("type"), "name": i.get("name"), "source": i.get("source")}
            for t, i in sorted(missing4, key=lambda x: (x[1].get("source") or "", x[0]))
        ],
        "long_ui_count": len(long_ui),
        "long_ui_mapped_count": sum(1 for t, _ in long_ui if t in ui_map),
        "long_ui": [
            {
                "name": t, "tag": ui_map.get(t), "mapped": t in ui_map,
                "type": i.get("type"), "label": i.get("name"), "source": i.get("source"),
            }
            for t, i in long_ui
        ],
        "missing_by_source": dict(by_source.most_common()),
        "schema_source": schema_source,
    }


def main():
    ap = argparse.ArgumentParser(description="FM27 League/Competition Rules (rlgr & Advanced Rules) toolkit")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("build-schema", help="Index all 82 official rule-group XMLs into fm27_rules_schema.json")

    p_s = sub.add_parser("search", help="Search official rule-group FourCC tags & enums")
    p_s.add_argument("query")
    p_s.add_argument("--limit", type=int, default=25)

    p_ins = sub.add_parser("inspect", help="Inspect rlgr / Advanced Rules (fles) in any .fmf")
    p_ins.add_argument("fmf")
    p_ins.add_argument("--depth", type=int, default=3)
    p_ins.add_argument("--items", type=int, default=4)

    p_b = sub.add_parser("build", help="Build a complex league/cup rules .fmf from a JSON spec")
    p_b.add_argument("spec_json")
    p_b.add_argument("out_fmf")
    p_b.add_argument("--mode", default="afe0", choices=["afe0", "afe3", "fmf0", "fmf3"])
    p_b.add_argument("--verify", action="store_true", help="Run native FM27Simulator + 11-point Rule Tester")

    p_t = sub.add_parser("test", help="Run integrated 11-point FM27 Rule Tester (+ native simulator check) on any .fmf")
    p_t.add_argument("fmf")
    p_t.add_argument("--no-sim", action="store_true", help="Skip FM27Simulator.exe native binary check")
    p_t.add_argument("--json", action="store_true", help="Output raw JSON report")
    p_t.add_argument("--open-editor", action="store_true", help="Copy to editor data/ and launch official Editor 27 for full multi-season simulation")

    args = ap.parse_args()
    if args.cmd == "build-schema":
        sc = build_rules_schema()
        print(
            f"Built {RULE_SCHEMA_JSON}: xml_files={sc['xml_files']}, "
            f"fields={len(sc['fields'])}, sections={len(sc['sections'])}, enums={len(sc['enums'])}"
        )
    elif args.cmd == "search":
        sc = load_rules_schema()
        q = args.query.lower()
        hits = [
            v for v in sc["fields"].values()
            if q in v["code"].lower() or q in v["name"].lower() or q in v["source"].lower()
        ]
        for h in hits[:args.limit]:
            print(f"  {h['code']:8s} | {h['type']:12s} | {h['source']:36s} | {h['name']}")
        print(f"Total hits: {len(hits)}")
    elif args.cmd == "inspect":
        cmd_inspect_rules(args.fmf, max_depth=args.depth, max_items=args.items)
    elif args.cmd == "test":
        res = test_rules(args.fmf, run_simulator=not args.no_sim)
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            _print_test_report(res)
        if args.open_editor:
            import shutil, subprocess
            ed_dir = fm27_db_index.detect_fm27_paths()["editor_data_dir"]
            os.makedirs(ed_dir, exist_ok=True)
            dst = os.path.join(ed_dir, os.path.basename(args.fmf))
            if os.path.abspath(args.fmf).lower() != os.path.abspath(dst).lower():
                shutil.copy2(args.fmf, dst)
                print(f"Copied to {dst}")
            if os.path.exists(EDITOR_EXE_PATH):
                subprocess.Popen([EDITOR_EXE_PATH])
                print("Launched official Editor 27.")
            else:
                print(f"Editor 27 not found at {EDITOR_EXE_PATH}")
        sys.exit(0 if res["ok"] else 1)
    elif args.cmd == "build":
        with open(args.spec_json, encoding="utf-8") as f:
            spec = json.load(f)
        res = build_rules_from_spec(spec, args.out_fmf, mode=args.mode)
        print(
            f"Built {res['out_path']} ({res['fmf_size']}B, dbc={res['dbc_size']}B, "
            f"divisions={res['divisions']}, cups={res['cups']}, "
            f"super_cups={res['super_cups']}, changes={res['changes']})"
        )
        if args.verify:
            tres = test_rules(args.out_fmf, run_simulator=True)
            _print_test_report(tres)
            sys.exit(0 if tres["ok"] else 1)


if __name__ == "__main__":
    main()
