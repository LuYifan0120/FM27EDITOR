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


def _build_knockout_rounds_and_fxds(teams: int, start_dt: datetime.date, end_dt: datetime.date,
                                    season_start_dt: datetime.date, subs_rule_enum: int = 67,
                                    two_legged_semis: bool = False, two_legged_all_except_final: bool = False,
                                    extra_time_penalties: bool = True, round_dates: list = None,
                                    final_neutral: bool = True) -> tuple:
    """Build standard FM27 knockout `rnds` and companion `fxds` list for power-of-2 brackets (2..128)."""
    rem_list = []
    rem = int(teams)
    while rem >= 2:
        rem_list.append(rem)
        rem //= 2
    stgn_by_rem = {2: 20, 4: 18, 8: 17, 16: 16, 32: 6, 64: 5, 128: 4}
    num_r = len(rem_list)
    custom_rd = round_dates or []
    mtrl_dec = 3 if extra_time_penalties else 2

    rounds = []
    fxds = []
    prev_stgn = None
    for r_idx, r_teams in enumerate(rem_list):
        stgn_id = stgn_by_rem.get(r_teams, 6 + r_idx)
        is_final = (r_teams == 2)
        legs = 2 if (not is_final and (two_legged_all_except_final or (two_legged_semis and r_teams == 4))) else 1

        if r_idx < len(custom_rd):
            entry = custom_rd[r_idx]
            if isinstance(entry, list) and len(entry) >= 2:
                r1_dt = datetime.date.fromisoformat(entry[0])
                r_dt = datetime.date.fromisoformat(entry[1])
            else:
                r_dt = datetime.date.fromisoformat(entry if isinstance(entry, str) else entry[0])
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
                _fld("dyow", dbc_codec.TYPE_U8, 4),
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
                _fld("dyow", dbc_codec.TYPE_U8, 4),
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
                _fld("dyow", dbc_codec.TYPE_U8, 4),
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
                _fld("dyow", dbc_codec.TYPE_U8, 1 if is_final else 4),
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
            _cint("nmxt", int(teams) if r_idx == 0 else 0),
            _cint("nmlg", legs),
            _fld("strl", dbc_codec.TYPE_U8, 2 if (is_final and final_neutral) else 1),
            _cint("subr", subs_rule_enum),
            _fld("nmrp", dbc_codec.TYPE_U8, 0),
        ]
        if dat2_rec is not None:
            rnd_fields.append(_fld("dat2", dbc_codec.TYPE_RECORD, dat2_rec))
        rounds.append(_litem(dbc_codec.TYPE_RECORD, rnd_fields))
        prev_stgn = stgn_id
    return rounds, fxds, (stgn_by_rem.get(rem_list[0], 6) if rem_list else 20)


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
        self.transfer_windows = []
        self.ignored_dates = []
        self.reserve_leagues = None  # e.g. {"reserve_type": 6, "enabled": True}
        self.game_start_dates = []
        self.fixture_rules = []
        self.discipline = {"yellow_limit": 5, "yellow_ban": 1, "red_ban": 1}
        self.db_patch = dbc_codec.PatchBuilder(
            title=title, author=author, description=self.description, edit_date=self.edit_date
        )

    def add_transfer_window(self, start_mmdd: str, end_mmdd: str, deadline_day: bool = False):
        self.transfer_windows.append({"start": start_mmdd, "end": end_mmdd, "deadline_day": deadline_day})

    def add_ignored_date_range(self, start_mmdd: str, end_mmdd: str, match_type: int = 1):
        """Block domestic matches during winter breaks / holidays (ifdr).
        match_type: 1=All Competitive Domestic Matches (allows winter friendlies!), 6=All Matches.
        """
        self.ignored_dates.append({"start": start_mmdd, "end": end_mmdd, "type": match_type})

    def add_super_cup(self, comp, league_comp, main_cup_comp, date_mmdd: str = "08-01",
                      extra_time_penalties: bool = True, subs_rule_enum: int = 67):
        self.super_cups.append({
            "comp_uid": fm27_db_index.resolve_uid("comp", comp),
            "league_uid": fm27_db_index.resolve_uid("comp", league_comp),
            "cup_uid": fm27_db_index.resolve_uid("comp", main_cup_comp),
            "date_mmdd": date_mmdd,
            "extra_time_penalties": extra_time_penalties,
            "subs_rule_enum": subs_rule_enum,
        })

    def add_fixture_rule(self, subs_used: int = 5, subs_bench: int = 9,
                         max_foreign_match: int = None, max_foreign_starting11: int = None,
                         max_foreign_squad: int = None,
                         min_u21_match: int = None, min_u21_first11: int = None,
                         min_homegrown_squad: int = None, max_squad_size: int = None) -> int:
        idx = len(self.fixture_rules)
        self.fixture_rules.append({
            "subs_used": subs_used,
            "subs_bench": subs_bench,
            "max_foreign_match": max_foreign_match,
            "max_foreign_starting11": max_foreign_starting11,
            "max_foreign_squad": max_foreign_squad,
            "min_u21_match": min_u21_match,
            "min_u21_first11": min_u21_first11,
            "min_homegrown_squad": min_homegrown_squad,
            "max_squad_size": max_squad_size,
        })
        return idx

    def add_division(self, comp, level: int, teams: int, rounds: int = 2,
                     promotion_places: int = 0, relegation_places: int = 0,
                     promotion_playoff_teams: int = 0, relegation_playoff_teams: int = 0,
                     playoff_two_legged_semis: bool = True,
                     split_groups: list = None,
                     sub_divisions: list = None,
                     points_win: int = 3, points_draw: int = 1,
                     tiebreakers: list = None,
                     prize_money: list = None,
                     fixture_rule_index: int = 0,
                     start_date: str = None, end_date: str = None,
                     subs_rule_enum: int = 61,
                     lower_comp=None,
                     match_days: list = None):
        comp_uid = fm27_db_index.resolve_uid("comp", comp)
        lower_uid = fm27_db_index.resolve_uid("comp", lower_comp) if lower_comp is not None else None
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
        self.divisions.append({
            "comp_uid": comp_uid,
            "level": level,
            "teams": teams,
            "rounds": rounds,
            "promotion_places": promotion_places,
            "relegation_places": relegation_places,
            "promotion_playoff_teams": promotion_playoff_teams,
            "relegation_playoff_teams": relegation_playoff_teams,
            "playoff_two_legged_semis": playoff_two_legged_semis,
            "split_groups": split_groups or [],
            "sub_divisions": norm_subs,
            "points_win": points_win,
            "points_draw": points_draw,
            "tiebreakers": tiebreakers or [3, 0, 1],  # H2H, GD, GF
            "prize_money": prize_money or [],
            "fixture_rule_index": fixture_rule_index,
            "start_date": start_date or self.season_start,
            "end_date": end_date or self.season_end,
            "subs_rule_enum": subs_rule_enum,
            "lower_comp_uid": lower_uid,
            "match_days": match_days or [{"day": 7, "time": 1500}],
        })

    def add_cup(self, comp, teams: int = 32, cup_type: int = 2,
                two_legged_semis: bool = False, extra_time_penalties: bool = True,
                fixture_rule_index: int = 0, start_date: str = None, end_date: str = None,
                subs_rule_enum: int = 67, source_divisions: list = None,
                round_dates: list = None):
        comp_uid = fm27_db_index.resolve_uid("comp", comp)
        src_uids = [fm27_db_index.resolve_uid("comp", c) for c in (source_divisions or [])]
        self.cups.append({
            "comp_uid": comp_uid,
            "teams": teams,
            "cup_type": cup_type,
            "two_legged_semis": two_legged_semis,
            "extra_time_penalties": extra_time_penalties,
            "fixture_rule_index": fixture_rule_index,
            "start_date": start_date or self.season_start,
            "end_date": end_date or self.season_end,
            "subs_rule_enum": subs_rule_enum,
            "source_div_uids": src_uids,
            "round_dates": round_dates or [],  # optional explicit ISO dates per round (or [leg1, leg2] for 2-legged)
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
        """Build a real FM27 `fxrl` fixture-rule entry matching Cyprus's verified layout."""
        sqsr = []
        if fr.get("max_foreign_starting11") is not None:
            sqsr.append(_litem(dbc_codec.TYPE_RECORD, [
                _fld("cmty", dbc_codec.TYPE_U8, 255),
                _cint("type", 398),  # all_foreign_players_in_starting_11
                _cint("valu", fr["max_foreign_starting11"]),
            ]))
        if fr.get("max_foreign_match") is not None:
            sqsr.append(_litem(dbc_codec.TYPE_RECORD, [
                _fld("cmty", dbc_codec.TYPE_U8, 255),
                _cint("type", 4),    # all_foreign_players_in_match_squad
                _cint("valu", fr["max_foreign_match"]),
            ]))
        if fr.get("min_u21_match") is not None:
            sqsr.append(_litem(dbc_codec.TYPE_RECORD, [
                _fld("cmty", dbc_codec.TYPE_U8, 255),
                _cint("type", 16),   # under_21_players_in_match_squad
                _cint("valu", fr["min_u21_match"]),
            ]))
        if fr.get("min_u21_first11") is not None:
            sqsr.append(_litem(dbc_codec.TYPE_RECORD, [
                _fld("cmty", dbc_codec.TYPE_U8, 255),
                _cint("type", 121),  # under_21_players_in_starting_11
                _cint("valu", fr["min_u21_first11"]),
            ]))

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

        # Squad registration rules (snrp) when max_squad_size or max_foreign_squad is set
        if level is not None and (fr.get("max_squad_size") or fr.get("max_foreign_squad")):
            reg_rules = []
            if fr.get("max_foreign_squad") is not None:
                reg_rules.append(_litem(dbc_codec.TYPE_RECORD, [
                    _fld("cmty", dbc_codec.TYPE_U8, 255),
                    _cint("type", 21),  # all_foreign_players_in_squad
                    _cint("valu", fr["max_foreign_squad"]),
                ]))
            if fr.get("min_homegrown_squad") is not None:
                reg_rules.append(_litem(dbc_codec.TYPE_RECORD, [
                    _fld("cmty", dbc_codec.TYPE_U8, 255),
                    _cint("type", 39),  # homegrown_players_15_21_from_nation
                    _cint("valu", fr["min_homegrown_squad"]),
                ]))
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

        for cup in self.cups:
            cmps.append(_litem(dbc_codec.TYPE_RECORD, [
                _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(cup["comp_uid"])),
            ]))
        for scup in self.super_cups:
            cmps.append(_litem(dbc_codec.TYPE_RECORD, [
                _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(scup["comp_uid"])),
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
            tw_fields = [
                _fld("stdt", dbc_codec.TYPE_RECORD, _rel_date_rec(sd, sm, self._window_year(sm))),
                _fld("endt", dbc_codec.TYPE_RECORD, _rel_date_rec(ed, em, self._window_year(em))),
                _fld("wnty", dbc_codec.TYPE_U8, 1),
                _fld("hidl", dbc_codec.TYPE_U8, 0),
                _cint("lwdl", max_lvl),
            ]
            if tw.get("deadline_day"):
                tw_fields.append(_fld("WdDa", dbc_codec.TYPE_BOOL, True))
                tw_fields.append(_fld("WbDl", dbc_codec.TYPE_U8, 0))
            trwi.append(_litem(dbc_codec.TYPE_RECORD, tw_fields))

        y_limit = int(self.discipline.get("yellow_limit", 5))
        # Official DcSq enum IDs: 2->6 (2,4,6), 3->2 (3,6,9), 4->14 (4,8,12,16), 5->21 (4,7,10,13 fallback)
        y_sequ = {2: 6, 3: 2, 4: 14}.get(y_limit, 21)
        nation_fields = [
            _fld("ftye", dbc_codec.TYPE_U8, 4),
            _cint("nati", self.nation_uid),
            _fld("PLgn", dbc_codec.TYPE_U8, 0),
            _fld("dvlv", dbc_codec.TYPE_LIST, dvlv),
            _fld("cmps", dbc_codec.TYPE_LIST, cmps),
            _fld("fxrl", dbc_codec.TYPE_LIST, fxrl),
            _fld("dsrl", dbc_codec.TYPE_LIST, [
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
            ]),
            _fld("retm", dbc_codec.TYPE_LIST, retm),
            _fld("vers", dbc_codec.TYPE_U16, 999),
            _fld("year", dbc_codec.TYPE_U16, 2000),
            _fld("sswn", dbc_codec.TYPE_LIST, sswn),
            _fld("updy", dbc_codec.TYPE_RECORD, _day_month_rec(self.update_day, self.update_month)),
            _fld("trrl", dbc_codec.TYPE_RECORD, [
                _fld("usbs", dbc_codec.TYPE_BOOL, True),
                _fld("tbnd", dbc_codec.TYPE_U16, 183),
                _fld("frtj", dbc_codec.TYPE_BOOL, False),
                _fld("lpow", dbc_codec.TYPE_BOOL, False),
                _fld("natr", dbc_codec.TYPE_BOOL, False),
                _fld("cnem", dbc_codec.TYPE_U8, 5),
                _fld("lpcr", dbc_codec.TYPE_U8, 1),
            ]),
            _fld("lnrl", dbc_codec.TYPE_NULL, None),
            _fld("trwi", dbc_codec.TYPE_LIST, trwi),
            _fld("Bran", dbc_codec.TYPE_U8, 0),
            _fld("dfdl", dbc_codec.TYPE_U8, 1),
            _fld("wdft", dbc_codec.TYPE_U16, 1700),
            _fld("mdft", dbc_codec.TYPE_U16, 1900),
            _fld("snft", dbc_codec.TYPE_U16, 1600),
        ]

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
            rsvl = []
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
                # Single-stage league (with optional Promotion Playoff Stage 1 'chpl')
                playoff_n = int(div.get("promotion_playoff_teams") or 0)
                has_promo_playoff = (playoff_n >= 2 and upper_uid is not None)
                if has_promo_playoff:
                    # Snap playoff_n to power of 2 (2, 4, 8)
                    p2 = 2
                    while p2 * 2 <= playoff_n and p2 < 8:
                        p2 *= 2
                    playoff_n = p2
                    reg_end_dt = d_end - datetime.timedelta(days=14)
                    po_start_dt = reg_end_dt + datetime.timedelta(days=4)
                else:
                    reg_end_dt = d_end

                ds_d, ds_m, ds_y = _to_base2000(d_start, self.start_dt)
                de_d, de_m, de_y = _to_base2000(reg_end_dt, self.start_dt)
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
                        for pos in range(div["teams"])
                    ]),
                    _fld("tvty", dbc_codec.TYPE_U8, 2),
                    _fld("ttac", dbc_codec.TYPE_BOOL, True),
                ]
                if przm:
                    s0.append(_fld("przm", dbc_codec.TYPE_LIST, przm))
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
                elif upper_uid and div["promotion_places"] > 0:
                    s0.append(_fld("prmr", dbc_codec.TYPE_RECORD, [
                        _cint("nrpl", div["promotion_places"]),
                        _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(upper_uid)),
                        _cint("mnpl", div["promotion_places"]),
                        _cint("mxpl", div["promotion_places"]),
                    ]))
                if lower_uid and div["relegation_places"] > 0:
                    s0.append(_fld("relr", dbc_codec.TYPE_RECORD, [
                        _cint("nrpl", div["relegation_places"]),
                        _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(lower_uid)),
                        _cint("mnpl", div["relegation_places"]),
                        _cint("mxpl", div["relegation_places"]),
                    ]))
                stages.append(_litem(dbc_codec.TYPE_RECORD, s0))

                if has_promo_playoff:
                    po_rnds, po_fxds, _ = _build_knockout_rounds_and_fxds(
                        teams=playoff_n,
                        start_dt=po_start_dt,
                        end_dt=d_end,
                        season_start_dt=self.start_dt,
                        subs_rule_enum=div["subs_rule_enum"],
                        two_legged_semis=bool(div.get("playoff_two_legged_semis", True)),
                        extra_time_penalties=True,
                        final_neutral=True,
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
            if comp_fxds:
                comp_rec.append(_fld("fxds", dbc_codec.TYPE_LIST, comp_fxds))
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

        # Domestic Cups (ftye=1, type=2, stage type=0!)
        for cup in self.cups:
            src_uids = cup["source_div_uids"] or [d["comp_uid"] for d in reversed(divs_sorted)]
            tems = [
                _litem(dbc_codec.TYPE_RECORD, [
                    _fld("id  ", dbc_codec.TYPE_U8, 1),
                    _fld("comp", dbc_codec.TYPE_RECORD, _comp_ref(suid)),
                    _fld("semt", dbc_codec.TYPE_U8, 0),
                    _cint("seed", s_idx),
                ])
                for s_idx, suid in enumerate(src_uids)
            ]
            # Calculate available team count from source divisions if not explicitly smaller
            avail_teams = sum(d["teams"] for d in divs_sorted if d["comp_uid"] in src_uids)
            cup_teams = cup["teams"]
            if avail_teams > 0 and cup_teams > avail_teams:
                # Snap down to largest power of 2 <= avail_teams so Cup never runs short of teams
                p2 = 1
                while p2 * 2 <= avail_teams:
                    p2 *= 2
                cup_teams = p2

            # Stage name IDs for knockout rounds from final backwards
            # 20=Final, 18=Semi Final, 17=Quarter Final, 7=2nd Round, 6=1st Round, 5=Qual Round
            rem_list = []
            rem = cup_teams
            while rem >= 2:
                rem_list.append(rem)
                rem //= 2
            stgn_by_rem = {2: 20, 4: 18, 8: 17, 16: 7, 32: 6, 64: 5, 128: 4}

            c_start = datetime.date.fromisoformat(cup["start_date"]) + datetime.timedelta(days=21)
            c_end = datetime.date.fromisoformat(cup["end_date"])
            num_r = len(rem_list)
            custom_rd = cup.get("round_dates") or []

            rounds = []
            fxds = []
            prev_stgn = None
            for r_idx, r_teams in enumerate(rem_list):
                stgn_id = stgn_by_rem.get(r_teams, 6 + r_idx)
                legs = 2 if (cup["two_legged_semis"] and r_teams == 4) else 1
                is_final = (r_teams == 2)
                if r_idx < len(custom_rd):
                    entry = custom_rd[r_idx]
                    if isinstance(entry, list) and len(entry) >= 2:
                        r1_dt = datetime.date.fromisoformat(entry[0])
                        r_dt = datetime.date.fromisoformat(entry[1])
                    else:
                        r_dt = datetime.date.fromisoformat(entry if isinstance(entry, str) else entry[0])
                        r1_dt = r_dt - datetime.timedelta(days=7)
                else:
                    frac = (r_idx + 1) / (num_r + 0.5)
                    r_dt = _interpolate_date(c_start, c_end, frac)
                    r1_dt = r_dt - datetime.timedelta(days=7)
                rd_d, rd_m, rd_y = _to_base2000(r_dt, self.start_dt)

                if prev_stgn is None:
                    draw_dt = r_dt - datetime.timedelta(days=10)
                    dd_d, dd_m, dd_y = _to_base2000(draw_dt, self.start_dt)
                    drdt = [
                        _fld("time", dbc_codec.TYPE_U16, 1200),
                        _fld("dyow", dbc_codec.TYPE_U8, 4),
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

                mtrl_dec = 3 if cup["extra_time_penalties"] else 2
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
                    r1_d, r1_m, r1_y = _to_base2000(r1_dt, self.start_dt)
                    fxds.append(_litem(dbc_codec.TYPE_RECORD, [
                        _fld("time", dbc_codec.TYPE_U16, 1900),
                        _fld("strl", dbc_codec.TYPE_U8, 1),
                        _fld("hidl", dbc_codec.TYPE_U8, 100),
                        _fld("lwdl", dbc_codec.TYPE_U8, 100),
                        _fld("dyow", dbc_codec.TYPE_U8, 4),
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
                        _fld("dyow", dbc_codec.TYPE_U8, 4),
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
                        _fld("dyow", dbc_codec.TYPE_U8, 1 if is_final else 4),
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
                    _cint("nmxt", cup_teams if r_idx == 0 else 0),
                    _cint("nmlg", legs),
                    _fld("strl", dbc_codec.TYPE_U8, 2 if is_final else 1),
                    _cint("subr", cup["subs_rule_enum"]),
                    _fld("nmrp", dbc_codec.TYPE_U8, 0),
                ]
                if dat2_rec is not None:
                    rnd_fields.append(_fld("dat2", dbc_codec.TYPE_RECORD, dat2_rec))
                rounds.append(_litem(dbc_codec.TYPE_RECORD, rnd_fields))
                prev_stgn = stgn_id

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
        now_ts = int(datetime.datetime.now().timestamp())
        fmf_bytes = fmf_pack.build_fmf(
            title=title_b,
            top_entries=[(title_b, b".dbc", dbc_bytes, now_ts, now_ts)],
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
        self.db_patch = dbc_codec.PatchBuilder(
            title=title, author=author, description=self.description, edit_date=self.edit_date
        )

    def add_tournament(self, comp, teams: int = 32, groups: int = 8,
                       group_rounds: int = 2, knockout_teams: int = 16,
                       comp_type: int = None, year_interval: int = None,
                       base_year: int = 2026,
                       start_date: str = None, end_date: str = None,
                       group_end_date: str = None,
                       two_legged_knockout: bool = None,
                       two_legged_semis: bool = False,
                       extra_time_penalties: bool = True,
                       subs_rule_enum: int = 67,
                       tiebreakers: list = None,
                       source_comps: list = None,
                       team_source_id: int = None,
                       continent=None,
                       round_dates: list = None,
                       host_nations: list = None):
        comp_uid = fm27_db_index.resolve_uid("comp", comp)
        default_ctype = 12 if self.scope == "continent" else 6
        default_ygap = 1 if self.scope == "continent" else 4
        default_two_leg = (self.scope == "continent")
        src_uids = [fm27_db_index.resolve_uid("comp", c) for c in (source_comps or [])]
        cont_uid = _resolve_continent_uid(continent) if continent is not None else self.continent_uid
        self.tournaments.append({
            "comp_uid": comp_uid,
            "teams": int(teams),
            "groups": int(groups),
            "group_rounds": int(group_rounds),
            "knockout_teams": int(knockout_teams),
            "comp_type": int(comp_type if comp_type is not None else default_ctype),
            "year_interval": int(year_interval if year_interval is not None else default_ygap),
            "base_year": int(base_year),
            "start_date": start_date or self.season_start,
            "end_date": end_date or self.season_end,
            "group_end_date": group_end_date,
            "two_legged_knockout": bool(default_two_leg if two_legged_knockout is None else two_legged_knockout),
            "two_legged_semis": bool(two_legged_semis),
            "extra_time_penalties": bool(extra_time_penalties),
            "subs_rule_enum": int(subs_rule_enum),
            "tiebreakers": tiebreakers or [3, 0, 1],
            "source_comp_uids": src_uids,
            "team_source_id": team_source_id,
            "continent_uid": cont_uid,
            "round_dates": round_dates or [],
            "host_nations": [fm27_db_index.resolve_uid("nation", n) for n in (host_nations or [])],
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
        y_sequ = {2: 6, 3: 2, 4: 14}.get(y_limit, 21)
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

            if t["groups"] >= 2:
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
                    two_legged_all_except_final=t["two_legged_knockout"],
                    extra_time_penalties=t["extra_time_penalties"],
                    round_dates=t["round_dates"],
                    final_neutral=True,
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
                    two_legged_all_except_final=t["two_legged_knockout"],
                    extra_time_penalties=t["extra_time_penalties"],
                    round_dates=t["round_dates"],
                    final_neutral=True,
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
                *self._build_host_fields(t),
                _fld("stgs", dbc_codec.TYPE_LIST, stages),
                _fld("fxds", dbc_codec.TYPE_LIST, fxds),
                _cint("fxri", t_idx),
                _fld("levl", dbc_codec.TYPE_U8, 0),
                _fld("dcin", dbc_codec.TYPE_U8, 0),
            ]))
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
        rec = [_fld("nati", dbc_codec.TYPE_RECORD, _nation_ref(hosts[0]))]
        for idx, uid in enumerate(hosts[1:3], start=2):
            rec.append(_fld(f"nat{idx}", dbc_codec.TYPE_RECORD, _nation_ref(uid)))
        rec.extend([
            _fld("year", dbc_codec.TYPE_U64, t["base_year"]),
            _fld("Chsl", dbc_codec.TYPE_LIST, []),
            _fld("natl", dbc_codec.TYPE_LIST, [
                _litem(dbc_codec.TYPE_RECORD, [_fld("Nnat", dbc_codec.TYPE_UID_PAIR, [u, u])])
                for u in hosts
            ]),
        ])
        return [_fld("hstn", dbc_codec.TYPE_LIST, [_litem(dbc_codec.TYPE_RECORD, rec)])]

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
        now_ts = int(datetime.datetime.now().timestamp())
        fmf_bytes = fmf_pack.build_fmf(
            title=title_b,
            top_entries=[(title_b, b".dbc", dbc_bytes, now_ts, now_ts)],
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
        stage0_has_both_splits = False
        stage0_promo_comp = None
        stage0_promo_nrpl = 0
        stage0_promo_mnpl = None
        playoff_ftac_promos = 0
        final_rank_slots = set()
        split_league_teams = 0
        all_dep_are_league_splits = True

        for s_idx, stg_item in enumerate(stgs):
            sm = _rec_map(stg_item["value"])
            stype = sm.get("type", {}).get("value")
            sid = sm.get("id  ", {}).get("value")
            ntms = sm.get("ntms", {}).get("value") or sm.get("mntm", {}).get("value") or 0
            nrds = sm.get("nrds", {}).get("value") or 0
            tems = sm.get("tems", {}).get("value", [])
            sche = sm.get("sche", {}).get("value", [])
            strq = sm.get("strq", {}).get("value", [])

            stage_refs.add(s_idx)
            if sid is not None:
                stage_refs.add(sid)

            # Stage type check: 0=Cup/Playoff, 1=League, 2=Group, 3=Group+Subgroups
            if stype not in (0, 1, 2, 3):
                _err(f"{cname}/阶段{s_idx}", f"非法阶段类型 type={stype}（应为 0=杯赛, 1=联赛, 2/3=分组）")
            if s_idx == 0 and stype not in (1, 2, 3):
                _err(f"{cname}/阶段0", f"联赛第 0 阶段 type={stype}，必须为 1（League）或 2/3（Group）")

            # CRITICAL: Teams source check (catches "找到0队，需要16队"!)
            if not tems:
                _err(f"{cname}/阶段{s_idx}", f"无法找到足够的球队来创建：tems 为空（找到 0 队，需要 {ntms} 队）")

            # Stage 0 checks
            if s_idx == 0:
                stage0_ntms = ntms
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
                for pr_tag in ("tppr", "btpr"):
                    pr = sm.get(pr_tag, {}).get("value")
                    if isinstance(pr, list):
                        pm = _rec_map(pr)
                        nrpl = pm.get("nrpl", {}).get("value", 0)
                        stgn_id = _extract_uid(pm.get("nmsn"))
                        if stgn_id is not None:
                            emitted[stgn_id] = nrpl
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
                for t_it in tems:
                    tm = _rec_map(t_it["value"])
                    tid = tm.get("id  ", {}).get("value")
                    if tid == 2:  # Qualified teams from stage
                        src_stag = tm.get("stag", {}).get("value")
                        nmsn_id = _extract_uid(tm.get("nmsn"))
                        if src_stag is not None and src_stag not in stage_refs:
                            _err(f"{cname}/阶段{s_idx}", f"tems(id=2) 引用了不存在的源阶段 {src_stag}")
                        elif nmsn_id is not None and src_stag in stage_emitted_stgn:
                            em_map = stage_emitted_stgn[src_stag]
                            if em_map and nmsn_id in em_map and em_map[nmsn_id] is not None and em_map[nmsn_id] != ntms:
                                _err(f"{cname}/阶段{s_idx}", f"分组球队数不匹配：源阶段分配 {em_map[nmsn_id]} 队，本阶段要求 ntms={ntms}")
                        if stype == 1:
                            split_league_teams += ntms

            # League schedule mini-simulation check
            if stype == 1:
                if not sche and not sm.get("fxds") and not cm.get("fxds"):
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

            # Knockout playoff stage inside a division (e.g. Promotion Playoff Stage 1 'chpl')
            if stype == 0:
                if "prmr" in sm:
                    _err(f"{cname}/阶段{s_idx}", "淘汰赛/附加赛阶段 (type=0) 不支持 prmr，官方 Editor 27 会忽略它；请改用 ftac(type=52, lfte=1)")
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
                if is_latest_ver:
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

            # Final ranking coverage
            for rk in sm.get("rank", {}).get("value", []):
                rkm = _rec_map(rk["value"])
                if "hgrk" not in rkm and "crk " in rkm:
                    final_rank_slots.add(rkm["crk "]["value"])

            # Collect promotion / relegation flows from the latest version of each division
            if is_latest_ver and stype != 0:
                prmr = sm.get("prmr", {}).get("value")
                if isinstance(prmr, list):
                    pm = _rec_map(prmr)
                    nrpl = pm.get("nrpl", {}).get("value", 0)
                    to_c = _extract_uid(pm.get("comp"))
                    if s_idx == 0:
                        stage0_promo_comp = to_c
                        stage0_promo_nrpl = nrpl or 0
                        stage0_promo_mnpl = pm.get("mnpl", {}).get("value")
                    if nrpl and nrpl > 0 and to_c is not None:
                        promo_flows[(cid, to_c)] = promo_flows.get((cid, to_c), 0) + nrpl
                relr = sm.get("relr", {}).get("value")
                if isinstance(relr, list):
                    rm = _rec_map(relr)
                    nrpl = rm.get("nrpl", {}).get("value", 0)
                    to_c = _extract_uid(rm.get("comp"))
                    if nrpl and nrpl > 0 and to_c is not None:
                        releg_flows[(cid, to_c)] = releg_flows.get((cid, to_c), 0) + nrpl

        if is_latest_ver and playoff_ftac_promos > 0 and stage0_promo_mnpl is not None:
            total_expected = stage0_promo_nrpl + playoff_ftac_promos
            if stage0_promo_mnpl < total_expected:
                _err(
                    cname,
                    f"Stage 0 prmr.mnpl={stage0_promo_mnpl} 小于总升级名额 {total_expected}（自动 {stage0_promo_nrpl} + 附加赛 {playoff_ftac_promos}），官方 Editor 27 将报升降级数目不符",
                )

        # Verify full-league split sum (when Stage 0 emits both tppr & btpr and dependent stages are leagues)
        if stage0_has_both_splits and all_dep_are_league_splits and split_league_teams > 0 and stage0_ntms > 0:
            if split_league_teams != stage0_ntms:
                _err(cname, f"分组总队数 ({split_league_teams}) 与第 0 阶段队数 ({stage0_ntms}) 不一致")
        if final_rank_slots and stage0_ntms > 0:
            expected_slots = set(range(stage0_ntms))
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
        if rel_down != pro_up:
            if rel_down > 0 and pro_up > 0:
                _warn("升降级守恒", f"{upper_n} 静态降级 {rel_down} 队 vs {lower_n} 静态升级 {pro_up} 队（若含附加赛或跨赛季扩军请复核）")
            else:
                _err("升降级守恒", f"{upper_n} 降级 {rel_down} 队 ≠ {lower_n} 升级 {pro_up} 队")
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
                # League phase inside a multi-stage cup (e.g. Greek Cup)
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
            alive = 0
            is_single_stage_cup = (len(stgs) == 1)
            for ri, r_it in enumerate(rnds):
                rm = _rec_map(r_it["value"])
                ntms = rm.get("ntms", {}).get("value", 0)
                nmmt = rm.get("nmmt", {}).get("value", 0)
                nmxt = rm.get("nmxt", {}).get("value", 0)
                nmlg = rm.get("nmlg", {}).get("value", 1)
                total_entering += nmxt
                total_matches += nmmt
                alive += nmxt
                if ntms != nmmt * 2:
                    _err(f"{cname}/阶段{s_idx}/第{ri+1}轮", f"轮次队数 ntms={ntms} ≠ 2×场次 nmmt={nmmt}")
                if alive < ntms and ri == 0 and nmxt > 0:
                    _err(f"{cname}/阶段{s_idx}/第{ri+1}轮", f"首轮入场队数 nmxt={nmxt} 小于所需队数 ntms={ntms}")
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
                    _err(cname, f"淘汰赛守恒失败：总参赛队数 {total_entering} ≠ 总场次 {total_matches} + 1")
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


def build_rules_from_spec(spec: dict, out_path: str, mode: str = "afe0") -> dict:
    scope = spec.get("scope", "nation")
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
    if "discipline" in spec:
        rb.discipline.update(spec["discipline"])
    for tw in spec.get("transfer_windows", []):
        rb.add_transfer_window(tw["start"], tw["end"], deadline_day=tw.get("deadline_day", False))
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

    # Bundle any DB changes (edits, transfers, loans, future_transfers, kits, affiliations, rivals, relations, history, languages, creates, removes)
    dbc_codec.apply_spec_to_builder(rb.db_patch, spec)
    magic, comp_mode = fmf_pack._parse_mode(mode)
    return rb.write_fmf(out_path, magic=magic, comp_mode=comp_mode)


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
