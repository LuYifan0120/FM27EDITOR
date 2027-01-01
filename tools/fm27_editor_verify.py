"""FM27 Editor 27 Official Rules Inspector, Preset Generator & Verification Bridge.

Provides three capabilities:
  1. Official SI Competition Rule Lookup (`search_official_comps`, `inspect_official_comp`,
     `get_nation_baseline`) directly reading Editor 27's installed `shared/data/sicomps/comps.dbc`
     (1,347 official FM27 competition `.dbc` files) and `work/schema/basic_comps/*.xml`.
     Zero copyrighted data is copied into the repository; degrades gracefully when Editor 27
     is not installed.
  2. Ready-to-customize League & Advanced Rule Spec Presets (`list_presets`, `generate_preset`)
     for multi-tier pyramids, split groups, Bundesliga-style relegation playoffs, staggered-entry
     FA Cups, 36-team UCL Swiss/League Phase, and 48-team World Cup tournaments.
  3. Safe Editor 27 Verification Bridge (`check_fm_processes`, `stage_for_editor`,
     `verify_package_with_editor`) that runs the full offline DB + Rules verifiers first,
     checks whether FM27 is running before touching GUI/files, and cleanly stages `.fmf` files
     for official Editor 27 `Rules -> Test Rules`.
"""
import contextlib
import datetime
import io
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dbc_codec
import fm27_db_index
import fm27_db_verify
import fm27_rules
import fmf_decrypt

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASIC_COMPS_DIR = os.path.join(REPO_ROOT, "work", "schema", "basic_comps")


def get_sicomps_path() -> Optional[str]:
    """Return path to installed Editor 27 `shared/data/sicomps/comps.dbc`, or None."""
    ed_root = fm27_db_index.detect_fm27_paths().get("editor_root")
    if not ed_root:
        return None
    p = os.path.join(ed_root, "shared", "data", "sicomps", "comps.dbc")
    return p if os.path.isfile(p) else None


# ``sicomps/comps.dbc`` contains three on-disk layouts (Editor 27, 1,347 members):
#
# * 1,276 competition records use the normal TLV record layout below.
# * 68 ``fixtures_N`` members use byte 8 = 0x09, a u32 fixture-set id, a u32
#   record count, then exactly N fixed-width 25-byte rows (no FourCC/TLV tags).
#   Row layout (verified on all 16,724 rows of the installed Editor 27 build):
#     0:4  team1 UID (u32 LE)        4:8  team2 UID (u32 LE)
#     8:10 year (u16 LE)            10:12 kick-off time as decimal HHMM (u16 LE)
#     12   weekday (u8: 0=unspecified, 1=Sunday .. 7=Saturday)
#     13   day (u8 1..31)           14   month (u8 1..12)
#     15:20  five 0xFF bytes        20   u8 (0 in 16,723 rows, 6 in one)
#     21   round/fixture-day index (u8)   22  u8 constant 1
#     23:25 u16 constant 0xFFFF
#   Every row decodes to a valid calendar date, HHMM time and consistent weekday;
#   the remaining opaque bytes stay visible in ``unknown_hex``/``flags_hex``/``raw_hex``.
#   No compression or external reference table is involved.
# * 3 ``nation_start_dates*`` members use normal nested TLV records, plus value
#   type 0x0c: a u32 byte length followed by UTF-8 bytes.  It is a string wire
#   type distinct from the already-supported 0x1a string, not a new container.
#
# Keep this support local to the read-only official inspector.  The general DBC
# encoder/decoder is deliberately unchanged, preserving its lossless invariants.
_SICOMPS_STRING = 0x0C
_SICOMPS_FIXTURE_ROW_SIZE = 25


def _read_sicomps_value(r: dbc_codec._Reader, value_type: int):
    """Read a sicomps value, including its private string and nested records."""
    if value_type == _SICOMPS_STRING:
        size = r.u32()
        if size > r.rem():
            raise ValueError(f"Truncated sicomps 0x0c string at offset 0x{r.p:x}")
        raw = r.raw(size)
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return {"raw_hex": raw.hex()}
    if value_type == dbc_codec.TYPE_RECORD:
        return _read_sicomps_record(r)
    if value_type == dbc_codec.TYPE_LIST:
        count = r.u32()
        items = []
        for _ in range(count):
            flag = r.u8()
            item_type = r.u8()
            items.append({
                "flag": flag,
                "type": item_type,
                "value": _read_sicomps_value(r, item_type),
            })
        return items
    return dbc_codec._read_value(r, value_type)


def _read_sicomps_record(r: dbc_codec._Reader) -> list:
    """TLV record reader equivalent to dbc_codec, with sicomps type 0x0c."""
    count = r.u32()
    fields = []
    for _ in range(count):
        tag = r.raw(4)[::-1].decode("latin1")
        flag = r.u8()
        value_type = r.u8()
        item = {
            "tag": tag,
            "type": value_type,
            "value": _read_sicomps_value(r, value_type),
        }
        if flag != 1:
            item["flag"] = flag
        fields.append(item)
    return fields


def _parse_sicomps_fixtures(raw_bytes: bytes) -> Dict[str, Any]:
    """Decode the untagged, fixed-width fixture table (header byte 0x09)."""
    r = dbc_codec._Reader(raw_bytes)
    r.raw(9)
    fixture_set_id = r.u32()
    count = r.u32()
    expected_size = r.p + count * _SICOMPS_FIXTURE_ROW_SIZE
    if expected_size != len(raw_bytes):
        raise ValueError(
            f"Invalid sicomps fixture table: {count} rows require {expected_size} bytes, "
            f"got {len(raw_bytes)}"
        )
    weekday_names = (None, "Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")
    fixtures = []
    for index in range(count):
        row = r.raw(_SICOMPS_FIXTURE_ROW_SIZE)
        year = int.from_bytes(row[8:10], "little")
        hhmm = int.from_bytes(row[10:12], "little")
        weekday = row[12]
        day = row[13]
        month = row[14]
        iso = None
        try:
            iso = datetime.date(year, month, day).isoformat()
        except ValueError:
            pass
        fixtures.append({
            "index": index,
            # Team order is preserved; home/away roles are not assumed here.
            "team_uids": [
                int.from_bytes(row[0:4], "little"),
                int.from_bytes(row[4:8], "little"),
            ],
            "date": {"iso": iso, "year": year, "month": month, "day": day},
            "time": None if hhmm == 0 else f"{hhmm // 100:02d}:{hhmm % 100:02d}",
            "time_hhmm": hhmm,
            "weekday": weekday,
            "weekday_name": weekday_names[weekday] if 1 <= weekday <= 7 else None,
            "round": row[21],
            "round_index": row[21],
            # Opaque bytes stay visible rather than receiving invented names.
            "unknown_hex": row[15:21].hex(),
            "flags_hex": row[22:25].hex(),
            "raw_hex": row.hex(),
        })
    return {
        "layout": "fixtures_fixed25",
        "fixture_set_id": fixture_set_id,
        "fixture_count": count,
        "fixture_record_bytes": _SICOMPS_FIXTURE_ROW_SIZE,
        "fixtures": fixtures,
        "parsed_bytes": r.p,
        "total_bytes": len(raw_bytes),
    }


def _parse_sicomps_member(raw_bytes: bytes) -> Dict[str, Any]:
    """Decode an uncompressed competition, fixture, or start-date sicomps member."""
    if len(raw_bytes) < 16 or raw_bytes[:8] != b"\x03\x01cbd.\x05\x00":
        raise ValueError(f"Unrecognized sicomps member header: {raw_bytes[:8]!r}")
    if raw_bytes[8] == 0x09:
        return _parse_sicomps_fixtures(raw_bytes)
    r = dbc_codec._Reader(raw_bytes)
    r.raw(8)
    hdr3 = r.raw(3)
    _fl = r.u8()
    tp = r.u8()
    key_val = _read_sicomps_value(r, tp)
    fields = _read_sicomps_record(r)
    layout = (
        "nation_start_dates_tlv"
        if any(field["tag"] == "Nstd" for field in fields)
        else "competition_tlv"
    )
    return {
        "layout": layout,
        "hdr3_hex": hdr3.hex(),
        "key": key_val,
        "fields": fields,
        "parsed_bytes": r.p,
        "total_bytes": len(raw_bytes),
    }


def _summarize_sicomps_record(fields: list) -> Dict[str, Any]:
    m = {x["tag"]: x for x in fields}
    summary: Dict[str, Any] = {
        "ftye": m.get("ftye", {}).get("value"),
        "comp_uid": fm27_rules._extract_uid(m.get("comp")),
        "nation_uid": fm27_rules._extract_uid(m.get("nati")),
        "type": m.get("type", {}).get("value"),
        "level": m.get("levl", {}).get("value"),
        "year": m.get("year", {}).get("value"),
        "ygap": m.get("ygap", {}).get("value"),
        "top_tags": [x["tag"] for x in fields],
        "stages": [],
        "fxrl_count": len(m.get("fxrl", {}).get("value", [])),
    }
    for si, st in enumerate(m.get("stgs", {}).get("value", [])):
        sm = {x["tag"]: x for x in st["value"]}
        sid = sm.get("id  ", {}).get("value")
        sid_str = dbc_codec.u32_to_fourcc(sid) if isinstance(sid, int) and sid > 255 else str(sid)
        st_info: Dict[str, Any] = {
            "index": si,
            "id": sid_str,
            "type": sm.get("type", {}).get("value"),
            "teams": sm.get("ntms", {}).get("value"),
            "rounds": sm.get("nrds", {}).get("value"),
            "groups": sm.get("ngps", {}).get("value"),
            "has_cftp": "cftp" in sm,
            "cftp_matchdays": len(sm.get("cftp", {}).get("value", [])) if "cftp" in sm else 0,
            "tags": [x["tag"] for x in st["value"]],
        }
        if "rnds" in sm:
            st_info["cup_rounds"] = [
                {
                    "ntms": {y["tag"]: y["value"] for y in r["value"]}.get("ntms"),
                    "nmxt": {y["tag"]: y["value"] for y in r["value"]}.get("nmxt"),
                    "nmmt": {y["tag"]: y["value"] for y in r["value"]}.get("nmmt"),
                    "nmlg": {y["tag"]: y["value"] for y in r["value"]}.get("nmlg", 1),
                    "stnm": fm27_rules._extract_uid({y["tag"]: y for y in r["value"]}.get("stnm")),
                }
                for r in sm["rnds"]["value"]
            ]
        for k in ("prmr", "relr", "tppr", "btpr"):
            if k in sm and isinstance(sm[k]["value"], list):
                km = {y["tag"]: y for y in sm[k]["value"]}
                st_info[k] = {
                    "nrpl": km.get("nrpl", {}).get("value"),
                    "mnpl": km.get("mnpl", {}).get("value"),
                    "mxpl": km.get("mxpl", {}).get("value"),
                    "comp": fm27_rules._extract_uid(km.get("comp")),
                    "stag": km.get("stag", {}).get("value"),
                }
        summary["stages"].append(st_info)
    return summary


def _empty_sicomps_summary(layout: str) -> Dict[str, Any]:
    """Keep the CLI's standard summary keys available for non-competition layouts."""
    return {
        "layout": layout,
        "ftye": None,
        "comp_uid": None,
        "nation_uid": None,
        "type": None,
        "level": None,
        "year": None,
        "ygap": None,
        "top_tags": [],
        "stages": [],
        "fxrl_count": 0,
    }


def _summarize_sicomps_member(parsed: Dict[str, Any]) -> Dict[str, Any]:
    """Summarize every supported layout without discarding unknown raw fields."""
    layout = parsed.get("layout", "competition_tlv")
    if layout == "fixtures_fixed25":
        summary = _empty_sicomps_summary(layout)
        summary.update({
            "fixture_set_id": parsed["fixture_set_id"],
            "fixture_count": parsed["fixture_count"],
            "fixture_record_bytes": parsed["fixture_record_bytes"],
            "fixtures": parsed["fixtures"],
        })
        return summary

    fields = parsed["fields"]
    root = {field["tag"]: field for field in fields}
    if "Nstd" not in root:
        summary = _summarize_sicomps_record(fields)
        summary["layout"] = layout
        return summary

    # Start-date files have a root Nstd record whose stdr list contains ordinary
    # records.  Only observed tags receive semantic labels; each complete record
    # is also retained so unrecognised fields and future additions remain visible.
    summary = _empty_sicomps_summary("nation_start_dates_tlv")
    summary["top_tags"] = [field["tag"] for field in fields]
    nstd_value = root["Nstd"].get("value")
    nstd = {field["tag"]: field for field in nstd_value} if isinstance(nstd_value, list) else {}
    rule_items = nstd.get("stdr", {}).get("value", [])
    rules = []
    for index, item in enumerate(rule_items):
        record = item.get("value", []) if isinstance(item, dict) else []
        values = {field["tag"]: field for field in record} if isinstance(record, list) else {}
        rules.append({
            "index": index,
            "type": values.get("type", {}).get("value"),
            "comp_uid": fm27_rules._extract_uid(values.get("comp")),
            "nation_uid": fm27_rules._extract_uid(values.get("nati")),
            "date": values.get("date", {}).get("value"),
            "raw_record": record,
        })
    summary["start_date_rule_count"] = len(rules)
    summary["start_date_rules"] = rules
    summary["raw_fields"] = fields
    return summary


def _read_sicomps_members(sicomps_path: str) -> List[Any]:
    """Return ``(filename, bytes)`` pairs; temporary plaintext is always removed."""
    with open(sicomps_path, "rb") as f:
        raw = f.read()
    members = []
    with tempfile.TemporaryDirectory() as td:
        inner = pathlib.Path(td) / "inner.fmf"
        with open(inner, "wb") as f:
            f.write(raw[8:])
        out = pathlib.Path(td) / "out"
        with contextlib.redirect_stdout(io.StringIO()):
            fmf_decrypt.extract_archive(str(inner), str(out))
        for path in sorted(f for f in out.rglob("*.dbc") if f.is_file()):
            with open(path, "rb") as f:
                members.append((path.name, f.read()))
    return members


def search_official_comps(query: str, limit: int = 25, sicomps_path: str = None) -> Dict[str, Any]:
    """Search official Editor 27 `shared/data/sicomps/comps.dbc` member filenames."""
    sp = sicomps_path or get_sicomps_path()
    if not sp or not os.path.isfile(sp):
        return {
            "ok": False,
            "error": "Editor 27 `shared/data/sicomps/comps.dbc` not found (Editor 27 not installed).",
            "matches": [],
        }
    members = _read_sicomps_members(sp)
    all_files = [name for name, _raw in members]
    q = (query or "").strip().lower()
    matches = [n for n in all_files if not q or q in n.lower()]
    return {
        "ok": True,
        "sicomps_path": sp,
        "total_files": len(all_files),
        "total_matches": len(matches),
        "matches": matches[:limit],
    }


def inspect_official_comp(name_or_query: str, sicomps_path: str = None) -> Dict[str, Any]:
    """Decode and summarize any supported member from Editor 27 ``comps.dbc``."""
    sp = sicomps_path or get_sicomps_path()
    if not sp or not os.path.isfile(sp):
        return {
            "ok": False,
            "error": "Editor 27 `shared/data/sicomps/comps.dbc` not found (Editor 27 not installed).",
        }
    members = _read_sicomps_members(sp)
    q = (name_or_query or "").strip().lower()
    exact = [m for m in members if m[0].lower() == q or os.path.splitext(m[0])[0].lower() == q]
    chosen = exact[0] if exact else next((m for m in members if q in m[0].lower()), None)
    if chosen is None:
        return {"ok": False, "error": f"No official sicomps file matching {name_or_query!r}"}
    name, raw = chosen
    try:
        parsed = _parse_sicomps_member(raw)
        summary = _summarize_sicomps_member(parsed)
    except Exception as exc:
        return {"ok": False, "file": name, "error": f"Cannot parse sicomps member: {exc}"}
    return {
        "ok": True,
        "file": name,
        "layout": parsed["layout"],
        "parsed_bytes": parsed["parsed_bytes"],
        "total_bytes": parsed["total_bytes"],
        "summary": summary,
    }


def audit_official_comps(sicomps_path: str = None) -> Dict[str, Any]:
    """Parse every member independently and report layout and failure counts."""
    sp = sicomps_path or get_sicomps_path()
    if not sp or not os.path.isfile(sp):
        return {
            "ok": False,
            "error": "Editor 27 `shared/data/sicomps/comps.dbc` not found (Editor 27 not installed).",
        }
    layout_counts: Dict[str, int] = {}
    errors = []
    parseable = 0
    for name, raw in _read_sicomps_members(sp):
        try:
            parsed = _parse_sicomps_member(raw)
            # Exercise summary generation too: a valid TLV payload must never
            # make inspection of one member abort the aggregate audit.
            _summarize_sicomps_member(parsed)
        except Exception as exc:
            errors.append({"file": name, "error": str(exc)})
        else:
            parseable += 1
            layout = parsed["layout"]
            layout_counts[layout] = layout_counts.get(layout, 0) + 1
    total = parseable + len(errors)
    return {
        "ok": not errors,
        "sicomps_path": sp,
        "total_files": total,
        "parseable_files": parseable,
        "unparseable_files": len(errors),
        "layout_counts": layout_counts,
        "errors": errors,
    }


def get_nation_baseline(nation_code_or_uid: Any) -> Dict[str, Any]:
    """Read official `work/schema/basic_comps/*.xml` required-teams baseline for a nation."""
    if not os.path.isdir(BASIC_COMPS_DIR):
        return {"ok": False, "error": "work/schema/basic_comps/ not extracted yet (run `python fm27.py init --skip-db`)."}
    target_str = str(nation_code_or_uid).strip().lower()
    target_uid = int(target_str) if target_str.isdigit() else None
    for fn in sorted(os.listdir(BASIC_COMPS_DIR)):
        if not fn.endswith(".xml") or fn == "config.xml":
            continue
        stem = os.path.splitext(fn)[0].lower()
        fpath = os.path.join(BASIC_COMPS_DIR, fn)
        try:
            root = ET.parse(fpath).getroot()
        except Exception:
            continue
        nat_el = root.find(".//record[@id='rule_group']/integer[@id='nation']")
        nat_uid = int(nat_el.attrib["value"]) if nat_el is not None else None
        if stem == target_str or (target_uid is not None and nat_uid == target_uid):
            reqs = []
            seen = set()
            for rec in root.findall(".//list[@id='required_teams']/record"):
                nxt = rec.find("boolean[@id='next_season']")
                if nxt is not None and nxt.attrib.get("value") == "true":
                    continue
                c_el = rec.find("integer[@id='competition']")
                mn_el = rec.find("integer[@id='minimum_number_teams']")
                mx_el = rec.find("integer[@id='maximum_number_teams']")
                if c_el is None or mn_el is None:
                    continue
                cid = int(c_el.attrib["value"])
                if cid in seen:
                    continue
                seen.add(cid)
                reqs.append({
                    "comp_uid": cid,
                    "comp_name": fm27_rules._lookup_entity_name("comp", cid),
                    "min_teams": int(mn_el.attrib["value"]),
                    "max_teams": int(mx_el.attrib["value"]) if mx_el is not None else -1,
                })
            return {"ok": True, "file": fn, "nation_uid": nat_uid, "required_teams": reqs}
    return {"ok": False, "error": f"No basic_comps baseline found for {nation_code_or_uid!r}"}


# ---------------------------------------------------------------------------
# Built-in Rule Spec Presets (guaranteed-valid scaffolding for AI & users)
# ---------------------------------------------------------------------------

def list_presets() -> List[Dict[str, str]]:
    return [
        {"name": "pyramid", "description": "Standard 2-tier national pyramid + domestic cup + super cup + winter break"},
        {"name": "relegation_playoff", "description": "Bundesliga-style 2-tier league with 2-legged cross-tier relegation playoff (14th vs 3rd, official rele + vsdp)"},
        {"name": "split", "description": "League with Championship / Relegation split groups carrying points over"},
        {"name": "staggered_cup", "description": "2-tier pyramid + 32-team national cup with 3rd-place playoff (staggered-entry builder remains available for valid multi-tier data)"},
        {"name": "ucl_swiss", "description": "UEFA Champions League-style 36-team Swiss / League Phase (8 matches) + KO Playoff + R16..Final"},
        {"name": "world_cup", "description": "32-team international cup with group stage, knockout bracket, 3rd-place playoff, and host nations/stadiums"},
    ]


def generate_preset(name: str) -> Dict[str, Any]:
    key = (name or "").strip().lower().replace("-", "_")
    if key == "pyramid":
        return {
            "title": "Preset 2-Tier National Pyramid",
            "author": "FM27AI",
            "scope": "nation",
            "nation": 110,
            "season_start": "2026-08-15",
            "season_end": "2027-05-25",
            "season_update_day": "06-20",
            "discipline": {"yellow_limit": 5, "yellow_ban": 1, "red_ban": 1},
            "transfer_windows": [
                {"start": "06-25", "end": "08-31", "deadline_day": True},
                {"start": "01-01", "end": "02-01", "deadline_day": True},
            ],
            "ignored_dates": [
                {"start": "12-20", "end": "12-31", "type": 1},
                {"start": "01-01", "end": "01-25", "type": 1},
            ],
            "fixture_rules": [
                {
                    "subs_used": 5, "subs_bench": 9,
                    "max_foreign_starting11": 5, "max_foreign_match": 5,
                    "max_foreign_squad": 6, "max_foreign_gks_squad": 0,
                    "min_u21_match": 2, "min_homegrown_squad": 8, "max_squad_size": 30,
                }
            ],
            "divisions": [
                {
                    "comp": 130931, "level": 0, "teams": 16, "rounds": 2,
                    "relegation_places": 2, "tiebreakers": ["h2h", "gd", "gf"],
                    "win_prize_money": 500000, "draw_prize_money": 200000,
                    "prize_money": [10000000, 6000000, 4000000],
                },
                {
                    "comp": 131126, "level": 1, "teams": 16, "rounds": 2,
                    "promotion_places": 2, "relegation_places": 2,
                    "lower_comp": 130932, "tiebreakers": ["h2h", "gd", "gf"],
                },
            ],
            "cups": [
                {"comp": 135941, "teams": 32, "two_legged_semis": True, "source_divisions": [131126, 130931]}
            ],
            "super_cups": [
                {"comp": 135942, "league_comp": 130931, "main_cup_comp": 135941, "date_mmdd": "08-05"}
            ],
        }
    if key == "relegation_playoff":
        return {
            "title": "Preset Bundesliga-Style Relegation Playoff",
            "author": "FM27AI",
            "scope": "nation",
            "nation": 110,
            "season_start": "2026-08-15",
            "season_end": "2027-05-28",
            "season_update_day": "06-20",
            "discipline": {"yellow_limit": 5, "yellow_ban": 1, "red_ban": 1},
            "transfer_windows": [
                {"start": "07-01", "end": "08-31", "deadline_day": True},
                {"start": "01-01", "end": "01-31", "deadline_day": True},
            ],
            "fixture_rules": [{"subs_used": 5, "subs_bench": 9, "min_homegrown_club": 4, "min_homegrown_squad": 8}],
            "divisions": [
                {
                    "comp": 130931, "level": 0, "teams": 16, "rounds": 2,
                    "relegation_places": 2, "relegation_playoff_places": 1,
                    "relegation_playoff_two_legged": True,
                    "tiebreakers": ["gd", "gf", "h2h"],
                    "admin_points_deduction": 9,
                },
                {
                    "comp": 131126, "level": 1, "teams": 16, "rounds": 2,
                    "promotion_places": 2, "relegation_places": 2,
                    "lower_comp": 130932, "tiebreakers": ["gd", "gf", "h2h"],
                },
            ],
        }
    if key == "split":
        return {
            "title": "Preset Split-Group Championship League",
            "author": "FM27AI",
            "scope": "nation",
            "nation": 110,
            "season_start": "2026-08-10",
            "season_end": "2027-05-20",
            "season_update_day": "06-20",
            "fixture_rules": [{"subs_used": 5, "subs_bench": 9, "max_foreign_match": 5}],
            "divisions": [
                {
                    "comp": 130931, "level": 0, "teams": 16, "rounds": 2,
                    "relegation_places": 2,
                    "split_groups": [
                        {"top_n": 8, "rounds": 1, "keep_points": True},
                        {"bottom_n": 8, "rounds": 1, "keep_points": True},
                    ],
                    "tiebreakers": ["h2h", "gd", "gf"],
                },
                {
                    "comp": 131126, "level": 1, "teams": 16, "rounds": 2,
                    "promotion_places": 2, "relegation_places": 0,
                },
            ],
        }
    if key == "staggered_cup":
        return {
            "title": "Preset 2-Tier National Cup",
            "author": "FM27AI",
            "scope": "nation",
            "nation": 110,
            "season_start": "2026-03-01",
            "season_end": "2026-11-25",
            "season_update_day": "12-15",
            "fixture_rules": [{"subs_used": 5, "subs_bench": 9, "max_foreign_match": 5, "min_u23_match": 2}],
            "divisions": [
                {"comp": 130931, "level": 0, "teams": 16, "rounds": 2, "relegation_places": 2},
                {"comp": 131126, "level": 1, "teams": 16, "rounds": 2, "promotion_places": 2, "relegation_places": 0},
            ],
            "cups": [
                {
                    "comp": 135941,
                    "teams": 32,
                    "two_legged_semis": True,
                    "third_place_playoff": True,
                    "entry_rounds": [
                        {"teams": 32, "new_teams": 32, "source_divisions": [130931, 131126]},
                    ],
                }
            ],
        }
    if key == "ucl_swiss":
        return {
            "title": "Preset 36-Team Swiss League Phase Continental Cup",
            "author": "FM27AI",
            "scope": "continent",
            "continent": "Europe",
            "season_start": "2026-09-15",
            "season_end": "2027-05-30",
            "tournaments": [
                {
                    "comp": 1301394,
                    "format": "league_phase",
                    "teams": 36,
                    "league_phase_matches": 8,
                    "direct_knockout_teams": 8,
                    "playoff_knockout_teams": 16,
                    "two_legged_knockout": True,
                    "win_prize_money": 2100000,
                    "draw_prize_money": 700000,
                    "appearance_money": 18620000,
                    "tiebreakers": ["gd", "gf", "away_goals", "wins"],
                }
            ],
        }
    if key == "world_cup":
        return {
            "title": "Preset 32-Team International Cup with 3rd-Place Playoff",
            "author": "FM27AI",
            "scope": "international",
            "season_start": "2026-06-11",
            "season_end": "2026-07-19",
            "tournaments": [
                {
                    "comp": 1301385,
                    "format": "groups_knockout",
                    "teams": 32,
                    "groups": 8,
                    "group_rounds": 1,
                    "knockout_teams": 16,
                    "year_interval": 4,
                    "base_year": 2026,
                    "host_nations": [390, 364, 379],
                    "host_stadiums": [72022056],
                    "host_selection_rule": 9,
                    "two_legged_knockout": False,
                    "third_place_playoff": True,
                }
            ],
        }
    valid = ", ".join(p["name"] for p in list_presets())
    raise ValueError(f"Unknown preset {name!r}; available presets: {valid}")


def activation_baseline_spec(nation_uid: int) -> Dict[str, Any]:
    """Minimal league-activation-only rules spec used as a comp errors baseline.

    Contains just enough structure for official Editor 27 to activate the nation's
    leagues: nation header, season dates, discipline, transfer windows and the top
    two divisions with their official ``basic_comps`` minimum team counts (div0 a
    plain ``relegation_places``, div1 a plain promotion/relegation chain pointing at
    the baseline's third-tier comp as ``lower_comp``).  Deliberately excludes cups, playoffs, relegation-playoff
    specials, points deductions, fixture rules and every other feature under test:
    a baseline carrying the tested feature would mask the feature's own errors as
    'noise' and defeat the whole purpose of :func:`fm27_editor_re_verify.verify_with_baseline_diff`.
    Nations whose baseline lists fewer than two divisions fall back to the top
    division only.
    """
    baseline = get_nation_baseline(nation_uid)
    if not baseline.get("ok"):
        raise ValueError(f"Cannot get official baseline for nation {nation_uid}: {baseline.get('error')}")
    reqs = baseline.get("required_teams") or []
    if not reqs:
        raise ValueError(f"Official baseline for nation {nation_uid} lists no divisions")

    divisions: List[Dict[str, Any]] = [
        {
            "comp": reqs[0]["comp_uid"],
            "level": 0,
            "teams": reqs[0]["min_teams"],
            "rounds": 2,
            # Plain relegation only (no playoff): required so the level 0->1
            # promotion/relegation conservation check stays valid.
            "relegation_places": 2,
        }
    ]
    if len(reqs) >= 2:
        div1: Dict[str, Any] = {
            "comp": reqs[1]["comp_uid"],
            "level": 1,
            "teams": reqs[1]["min_teams"],
            "rounds": 2,
            "promotion_places": 2,
            "relegation_places": 2,
        }
        if len(reqs) >= 3:
            div1["lower_comp"] = reqs[2]["comp_uid"]
        divisions.append(div1)

    return {
        "title": f"Activation Baseline for Nation {nation_uid}",
        "author": "FM27AI",
        "scope": "nation",
        "nation": nation_uid,
        "season_start": "2026-08-15",
        "season_end": "2027-05-28",
        "season_update_day": "06-20",
        "discipline": {"yellow_limit": 5, "yellow_ban": 1, "red_ban": 1},
        "transfer_windows": [
            {"start": "07-01", "end": "08-31", "deadline_day": True},
            {"start": "01-01", "end": "01-31", "deadline_day": True},
        ],
        "divisions": divisions,
    }


# ---------------------------------------------------------------------------
# Safe Editor 27 Process Check & Verification Staging Bridge
# ---------------------------------------------------------------------------

def check_fm_processes() -> Dict[str, Any]:
    """Detect whether Football Manager 27 or Editor 27 is currently running (Windows-safe)."""
    running = []
    if sys.platform == "win32":
        try:
            out = subprocess.check_output(
                ["tasklist", "/FO", "CSV", "/NH"],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=5,
            )
            for line in out.splitlines():
                parts = [p.strip('"') for p in line.split(",")]
                if not parts:
                    continue
                pname = parts[0].lower()
                if pname in ("fm27.exe", "fm.exe", "editor.exe", "editor27.exe"):
                    running.append({"name": parts[0], "pid": parts[1] if len(parts) > 1 else ""})
        except Exception:
            pass
    return {
        "fm27_running": any(p["name"].lower() in ("fm27.exe", "fm.exe") for p in running),
        "editor_running": any("editor" in p["name"].lower() for p in running),
        "processes": running,
    }


def stage_for_editor(fmf_path: str, launch: bool = False, force_launch: bool = False) -> Dict[str, Any]:
    """Run full offline verification, safely stage `.fmf` to `editor data/`, and optionally launch Editor 27."""
    if not os.path.isfile(fmf_path):
        return {"ok": False, "error": f"File not found: {fmf_path}"}

    db_report = fm27_db_verify.verify_db_patch(fmf_path, check_db_uids=True, run_simulator=True)
    # Check if the archive also contains rules
    bundle = dbc_codec.extract_fmf_docs(fmf_path)
    meta = {f["tag"]: f for f in bundle["dbc"]["meta"]}
    has_rules = bool(meta.get("fles", {}).get("value")) or ("rlgr" in meta) or ("ctrl" in meta) or ("inrl" in meta)
    rule_report = fm27_rules.test_rules(fmf_path, run_simulator=True) if has_rules else None

    offline_ok = db_report["ok"] and (rule_report["ok"] if rule_report is not None else True)
    paths = fm27_db_index.detect_fm27_paths()
    ed_root = paths.get("editor_root")
    ed_exe = os.path.join(ed_root, "editor.exe") if ed_root else None
    ed_data = paths.get("editor_data_dir")
    procs = check_fm_processes()

    staged_path = None
    if ed_data and offline_ok:
        os.makedirs(ed_data, exist_ok=True)
        staged_path = os.path.join(ed_data, os.path.basename(fmf_path))
        if os.path.abspath(fmf_path).lower() != os.path.abspath(staged_path).lower():
            shutil.copy2(fmf_path, staged_path)

    launched = False
    launch_note = "Not requested (pass --open-editor to launch official Editor 27 GUI)."
    if launch:
        if not offline_ok:
            launch_note = "Skipped launching Editor 27 because offline verification failed."
        elif not ed_exe or not os.path.isfile(ed_exe):
            launch_note = "Editor 27 executable not found."
        elif procs["fm27_running"] and not force_launch:
            launch_note = "FM27 game is currently running — skipped launching Editor 27 to avoid disrupting gameplay (pass --force-launch to override)."
        else:
            subprocess.Popen([ed_exe])
            launched = True
            launch_note = f"Launched Editor 27 ({ed_exe}). In Editor 27: File -> Load Editor Data -> select {os.path.basename(fmf_path)} -> Rules -> Test Rules."

    return {
        "ok": offline_ok,
        "offline_ok": offline_ok,
        "db_report": db_report,
        "rule_report": rule_report,
        "editor_installed": bool(ed_exe and os.path.isfile(ed_exe)),
        "editor_exe": ed_exe,
        "staged_path": staged_path,
        "processes": procs,
        "launched": launched,
        "launch_note": launch_note,
    }
