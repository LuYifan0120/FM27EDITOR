"""Zero-dependency pre-build JSON spec validator for FM27EDITOR.

Validates both DB patch specs (`schemas/db_patch.schema.json`) and league/cup/
continental/international rule specs (`schemas/league_rules.schema.json`) before
building `.fmf` archives, catching schema typos, invalid dates/colors/FourCCs,
cross-New-Year winter-break mistakes, and promotion/relegation imbalances early.
"""
import datetime
import json
import os
import re
from typing import Any, Dict, List

import dbc_codec
import fm27_db_catalog
import fm27_db_index
import fm27_schema
import fm27_rules

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCHEMAS_DIR = os.path.join(REPO_ROOT, "schemas")

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MMDD_RE = re.compile(r"^\d{2}-\d{2}$")
_HEX_COLOR_RE = re.compile(r"^#?(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")

_RULES_KEYS = ("divisions", "cups", "super_cups", "nation", "scope", "continent", "tournaments")
_VALID_VALUE_TYPES = {
    "int", "u8", "i8", "u16", "i16", "i32", "u32", "i64", "u64",
    "float", "f32", "f64", "bool", "string", "date", "color", "null", "id32",
}
_VALID_CONTINENTS = {
    1, 2, 3, 4, 5, 6,
    "africa", "asia", "europe", "north america", "north_america", "oceania", "south america", "south_america",
    "非洲", "亚洲", "欧洲", "北美洲", "大洋洲", "南美洲",
}
_VALID_REL_KINDS = {"favourite_club", "disliked_club", "favourite_person", "disliked_person"}
_VALID_KIT_SLOTS = {
    "home", "away", "third", "gk_home", "gk_away", "gk_third",
    "主场", "客场", "第三", "门将主场", "门将客场", "门将第三", "1", "2", "3",
    "tko1", "tko2", "tko3", "tkg1", "tkg2", "tkg3",
}
_VALID_KIT_PARTS = {"shirt", "shorts", "socks", "icon", "text", "球衣", "短裤", "球袜", "图标", "文字"}


def detect_spec_kind(spec: Dict[str, Any]) -> str:
    """Return `'rules'` or `'db_patch'` using the same detection logic as `fm27.py build`."""
    return "rules" if any(k in spec for k in _RULES_KEYS) else "db_patch"


_SCHEMA_KEYS_CACHE: Dict[str, set] = {}


def _load_schema_keys(filename: str) -> set:
    if filename in _SCHEMA_KEYS_CACHE:
        return _SCHEMA_KEYS_CACHE[filename]
    path = os.path.join(SCHEMAS_DIR, filename)
    if not os.path.isfile(path):
        _SCHEMA_KEYS_CACHE[filename] = set()
        return _SCHEMA_KEYS_CACHE[filename]
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    keys = set(data.get("properties", {}).keys())
    _SCHEMA_KEYS_CACHE[filename] = keys
    return keys


def _is_valid_iso_date(val: Any) -> bool:
    if not isinstance(val, str) or not _ISO_DATE_RE.match(val):
        return False
    try:
        datetime.date.fromisoformat(val)
        return True
    except ValueError:
        return False


def _is_valid_mmdd(val: Any) -> bool:
    if not isinstance(val, str) or not _MMDD_RE.match(val):
        return False
    m, d = (int(x) for x in val.split("-"))
    try:
        datetime.date(2000, m, d)
        return True
    except ValueError:
        return False


def validate_spec(spec: Any, check_db: bool = False, sqlite_path: str = None) -> Dict[str, Any]:
    """Validate a DB patch or League/Tournament rules spec dict.

    When `check_db=True` and the local SQLite entity index exists, also verifies that
    explicit UIDs exist in FM27's database and warns on ambiguous entity names.
    Returns `{"ok": bool, "kind": str, "errors": [...], "warnings": [...]}`.
    """
    errors: List[Dict[str, str]] = []
    warnings: List[Dict[str, str]] = []

    def _err(path: str, message: str):
        errors.append({"path": path, "message": message})

    def _warn(path: str, message: str):
        warnings.append({"path": path, "message": message})

    if not isinstance(spec, dict):
        _err("$", "Spec root must be a JSON object")
        return {"ok": False, "kind": "unknown", "errors": errors, "warnings": warnings}

    kind = detect_spec_kind(spec)
    schema_file = "league_rules.schema.json" if kind == "rules" else "db_patch.schema.json"
    allowed_top_keys = _load_schema_keys(schema_file)
    if allowed_top_keys:
        for key in spec:
            if key not in allowed_top_keys:
                _warn(f"$.{key}", f"Unrecognized top-level key {key!r} (not in {schema_file})")

    title = spec.get("title")
    if not isinstance(title, str) or not title.strip():
        _err("$.title", "Missing or empty required string 'title'")

    if "edit_date" in spec and spec["edit_date"] is not None:
        if not _is_valid_iso_date(spec["edit_date"]):
            _err("$.edit_date", f"Invalid ISO date YYYY-MM-DD: {spec['edit_date']!r}")

    sp = sqlite_path if sqlite_path is not None else fm27_db_index.DEFAULT_SQLITE_PATH
    use_db = bool(check_db and sp and os.path.isfile(sp))

    # Validate DB sections (allowed in both db_patch and rules specs)
    _validate_db_sections(spec, _err, _warn, use_db=use_db, sqlite_path=sp)

    # Validate rules sections when kind == "rules"
    if kind == "rules":
        _validate_rules_sections(spec, _err, _warn, use_db=use_db, sqlite_path=sp)

    return {
        "ok": len(errors) == 0,
        "kind": kind,
        "errors": errors,
        "warnings": warnings,
    }


_TABLE_NAME_TO_DTTY = {
    v.lower(): int(k) for k, v in fm27_schema.BUILTIN_TABLES.items() if k.lstrip("-").isdigit()
}
_TABLE_NAME_TO_DTTY.update(fm27_schema.ENTITY_TO_DTTY)


def _resolve_spec_table_dtty(ed: Dict[str, Any]) -> int:
    if "table" in ed and ed["table"] is not None:
        t = ed["table"]
        if isinstance(t, int):
            return t
        s = str(t).strip().lower()
        if s.isdigit():
            return int(s)
        return _TABLE_NAME_TO_DTTY.get(s, -1)
    for k, dtty in (
        ("player", 1), ("person", 1), ("staff", 1),
        ("award", 0), ("city", 2), ("club", 3), ("continent", 5),
        ("injury", 6), ("media_source", 7), ("language", 8),
        ("national_team", 9), ("derby", 18), ("region", 19),
        ("stadium", 21), ("stage_name", 23), ("team", 24),
        ("comp", 25), ("weather", 27), ("description", 35),
        ("currency", 41), ("local_region", 47), ("agreement", 56),
    ):
        if k in ed:
            return dtty
    if "nation" in ed:
        return 9 if ed.get("field") in fm27_db_catalog.NATIONAL_TEAM_FIELDS else 10
    return 1


def _check_entity_ref(kind: str, val: Any, path: str, _err, _warn, use_db: bool, sqlite_path: str,
                      club_uid=None, seen_ambiguous: set = None, declared_refs: dict = None):
    if val is None:
        return
    if isinstance(val, str) and val.startswith("$"):
        alias = val[1:].strip()
        if not declared_refs or alias not in declared_refs:
            _err(path, f"Unresolved local $ref {val!r}; declare 'ref': {alias!r} on a create_* entry")
        return
    if not use_db:
        return
    res = fm27_db_index.check_name_resolution(kind, val, sqlite_path=sqlite_path, club_uid=club_uid)
    st = res["status"]
    if st == "uid_missing":
        _err(path, f"{kind} UID {val} does not exist in local FM27 2700_fm database")
    elif st == "not_found":
        _err(path, f"Could not find FM27 {kind} matching {val!r} in local database")
    elif st == "ambiguous":
        key = (kind, str(val), club_uid)
        if seen_ambiguous is not None:
            if key in seen_ambiguous:
                return
            seen_ambiguous.add(key)
        cands = ", ".join(
            f"{c.get('name') or c.get('name_en') or c.get('name_zh')}(uid={c['uid']})"
            for c in res["candidates"][:3]
        )
        _warn(path, f"Ambiguous {kind} name {val!r}; resolved to uid={res['uid']} among [{cands}]. Use explicit UID or club hint.")


def _validate_db_sections(spec: Dict[str, Any], _err, _warn, use_db: bool = False, sqlite_path: str = ""):
    seen_ambiguous = set()
    # Collect local symbolic `ref` declarations across create_* sections first
    declared_refs: Dict[str, str] = {}
    for sec_key, ent_kind in (
        ("create_stadiums", "stadium"),
        ("create_clubs", "club"),
        ("create_players", "person"),
        ("create_staff", "person"),
    ):
        for i, item in enumerate(spec.get(sec_key) or []):
            if isinstance(item, dict) and item.get("ref"):
                alias = str(item["ref"]).strip().lstrip("$")
                if alias in declared_refs:
                    _err(f"$.{sec_key}[{i}].ref", f"Duplicate local ref {alias!r}")
                else:
                    declared_refs[alias] = ent_kind
    for i, item in enumerate(spec.get("create_records") or []):
        if isinstance(item, dict) and item.get("ref"):
            alias = str(item["ref"]).strip().lstrip("$")
            if alias in declared_refs:
                _err(f"$.create_records[{i}].ref", f"Duplicate local ref {alias!r}")
            else:
                declared_refs[alias] = str(item.get("table", "")).strip().lower()

    def _chk(kind: str, val: Any, path: str, club_uid=None):
        _check_entity_ref(
            kind, val, path, _err, _warn, use_db, sqlite_path,
            club_uid=club_uid, seen_ambiguous=seen_ambiguous, declared_refs=declared_refs,
        )

    def _hint_club_uid(val: Any):
        if not use_db or val is None or (isinstance(val, str) and val.startswith("$")):
            return None
        return fm27_db_index.check_name_resolution("club", val, sqlite_path=sqlite_path)["uid"]

    def _check_date_order(start_val, end_val, path: str, label: str):
        if _is_valid_iso_date(start_val) and _is_valid_iso_date(end_val):
            if datetime.date.fromisoformat(start_val) >= datetime.date.fromisoformat(end_val):
                _err(path, f"{label}: start date {start_val} must be earlier than end date {end_val}")

    # High-level declarative `edit_players` and `edit_clubs` validation
    for i, ep in enumerate(spec.get("edit_players") or []):
        p = f"$.edit_players[{i}]"
        if not isinstance(ep, dict):
            _err(p, "edit_players entry must be an object")
            continue
        if "uid" not in ep and "player" not in ep and "person" not in ep:
            _err(p, "edit_players entry requires 'uid', 'player', or 'person'")
        c_hint = _hint_club_uid(ep.get("player_club"))
        if "uid" in ep:
            _chk("person", ep["uid"], f"{p}.uid")
        else:
            tgt_key = "player" if "player" in ep else "person"
            if ep.get(tgt_key) is not None:
                _chk(tgt_key, ep[tgt_key], f"{p}.{tgt_key}", club_uid=c_hint)
        if ep.get("nation_id", ep.get("nation")) is not None:
            _chk("nation", ep.get("nation_id", ep.get("nation")), f"{p}.nation")
        if ep.get("club_id", ep.get("club")) is not None:
            _chk("club", ep.get("club_id", ep.get("club")), f"{p}.club")
        for si, sn in enumerate(ep.get("second_nations") or []):
            _chk("nation", sn, f"{p}.second_nations[{si}]")
        for hi, hc in enumerate(ep.get("home_grown_clubs") or []):
            _chk("club", hc.get("club_id", hc.get("club")) if isinstance(hc, dict) else hc, f"{p}.home_grown_clubs[{hi}]")
        for hi, hn in enumerate(ep.get("home_grown_nations") or []):
            _chk("nation", hn.get("nation_id", hn.get("nation")) if isinstance(hn, dict) else hn, f"{p}.home_grown_nations[{hi}]")
        if ep.get("ca") is not None and (not isinstance(ep["ca"], int) or not (1 <= ep["ca"] <= 200)):
            _err(f"{p}.ca", f"CA must be an integer in 1..200, got {ep['ca']!r}")
        if ep.get("pa") is not None and (not isinstance(ep["pa"], int) or not (-100 <= ep["pa"] <= 200)):
            _err(f"{p}.pa", f"PA must be an integer in -100..200, got {ep['pa']!r}")
        if isinstance(ep.get("ca"), int) and isinstance(ep.get("pa"), int) and ep["pa"] > 0 and ep["ca"] > ep["pa"]:
            _err(p, f"CA ({ep['ca']}) cannot exceed fixed PA ({ep['pa']})")
        for dk in ("dob", "join_date", "contract_signed", "contract_expiry"):
            if ep.get(dk) is not None and not _is_valid_iso_date(ep[dk]):
                _err(f"{p}.{dk}", f"Invalid ISO date: {ep[dk]!r}")
        _check_date_order(ep.get("join_date"), ep.get("contract_expiry"), f"{p}.contract_expiry", "Contract dates")
        for pk, pv in (ep.get("positions") or {}).items():
            raw_k = str(pk).strip()
            pcode = dbc_codec.PatchBuilder._POS_ALIAS.get(raw_k.upper(), dbc_codec.PatchBuilder._POS_ALIAS.get(raw_k, raw_k))
            if pcode not in dbc_codec.PatchBuilder._ALL_POS_CODES:
                _err(f"{p}.positions.{pk}", f"Unknown position {pk!r}")
            elif not isinstance(pv, int) or not (1 <= pv <= 20):
                _err(f"{p}.positions.{pk}", f"Position rating must be integer 1..20, got {pv!r}")
        for ak, av in (ep.get("attributes") or {}).items():
            try:
                acode = fm27_db_catalog.resolve_player_attr_code(ak)
            except ValueError as exc:
                _err(f"{p}.attributes.{ak}", str(exc))
                continue
            finfo = fm27_db_catalog.get_field_info(acode)
            if finfo and finfo["type"] == "int" and isinstance(av, int):
                mn, mx = finfo.get("min"), finfo.get("max")
                if (mn is not None and av < mn) or (mx is not None and av > mx):
                    _err(f"{p}.attributes.{ak}", f"Attribute {ak!r} ({acode}) value {av} out of range [{mn}..{mx}]")
        for tkey in ("traits", "remove_traits"):
            for ti, tr in enumerate(ep.get(tkey) or []):
                tr_s = str(tr).strip()
                if not (len(tr_s) == 4 and tr_s.startswith("PM")) and tr_s.lower() not in dbc_codec.PatchBuilder._TRAIT_ALIAS:
                    _err(f"{p}.{tkey}[{ti}]", f"Unknown player trait {tr!r}")

    for i, ec in enumerate(spec.get("edit_clubs") or []):
        p = f"$.edit_clubs[{i}]"
        if not isinstance(ec, dict):
            _err(p, "edit_clubs entry must be an object")
            continue
        if "uid" not in ec and "club" not in ec and "club_id" not in ec:
            _err(p, "edit_clubs entry requires 'uid', 'club', or 'club_id'")
        elif "uid" in ec:
            _chk("club", ec["uid"], f"{p}.uid")
        else:
            _chk("club", ec.get("club_id", ec.get("club")), f"{p}.club")
        _chk("nation", ec.get("nation_id", ec.get("nation")), f"{p}.nation")
        _chk("city", ec.get("city_id", ec.get("city")), f"{p}.city")
        _chk("stadium", ec.get("stadium_id", ec.get("stadium")), f"{p}.stadium")
        _chk("comp", ec.get("comp_id", ec.get("comp", ec.get("division"))), f"{p}.division")
        if ec.get("reputation") is not None and (not isinstance(ec["reputation"], int) or not (0 <= ec["reputation"] <= 10000)):
            _err(f"{p}.reputation", f"Club reputation must be in 0..10000, got {ec['reputation']!r}")
        if ec.get("color") is not None and not (isinstance(ec["color"], str) and _HEX_COLOR_RE.match(ec["color"].strip())):
            _err(f"{p}.color", f"Invalid hex color: {ec['color']!r}")
        for fk, fv in (ec.get("facilities") or {}).items():
            if str(fk).strip().lower() != "all":
                try:
                    fm27_db_catalog.resolve_club_facility_code(fk)
                except ValueError as exc:
                    _err(f"{p}.facilities.{fk}", str(exc))
                    continue
            if not isinstance(fv, int) or not (1 <= fv <= 20):
                _err(f"{p}.facilities.{fk}", f"Facility rating must be integer 1..20, got {fv!r}")

    for i, es in enumerate(spec.get("edit_staff") or []):
        p = f"$.edit_staff[{i}]"
        if not isinstance(es, dict):
            _err(p, "edit_staff entry must be an object")
            continue
        if "uid" not in es and "staff" not in es and "person" not in es:
            _err(p, "edit_staff entry requires 'uid', 'staff', or 'person'")
        c_hint = _hint_club_uid(es.get("staff_club", es.get("player_club")))
        if "uid" in es:
            _chk("person", es["uid"], f"{p}.uid")
        else:
            tk = "staff" if "staff" in es else "person"
            if es.get(tk) is not None:
                _chk(tk, es[tk], f"{p}.{tk}", club_uid=c_hint)
        _chk("nation", es.get("nation_id", es.get("nation")), f"{p}.nation")
        _chk("club", es.get("club_id", es.get("club")), f"{p}.club")
        if es.get("ca") is not None and (not isinstance(es["ca"], int) or not (1 <= es["ca"] <= 200)):
            _err(f"{p}.ca", f"CA must be integer 1..200, got {es['ca']!r}")
        if es.get("pa") is not None and (not isinstance(es["pa"], int) or not (-100 <= es["pa"] <= 200)):
            _err(f"{p}.pa", f"PA must be integer -100..200, got {es['pa']!r}")
        if isinstance(es.get("ca"), int) and isinstance(es.get("pa"), int) and es["pa"] > 0 and es["ca"] > es["pa"]:
            _err(p, f"Staff CA ({es['ca']}) cannot exceed fixed PA ({es['pa']})")
        for dk in ("dob", "join_date", "contract_expiry"):
            if es.get(dk) is not None and not _is_valid_iso_date(es[dk]):
                _err(f"{p}.{dk}", f"Invalid ISO date: {es[dk]!r}")
        _check_date_order(es.get("join_date"), es.get("contract_expiry"), f"{p}.contract_expiry", "Staff contract dates")

    for i, est in enumerate(spec.get("edit_stadiums") or []):
        p = f"$.edit_stadiums[{i}]"
        if not isinstance(est, dict):
            _err(p, "edit_stadiums entry must be an object")
            continue
        if "uid" not in est and "stadium" not in est and "stadium_id" not in est:
            _err(p, "edit_stadiums entry requires 'uid', 'stadium', or 'stadium_id'")
        elif "uid" in est:
            _chk("stadium", est["uid"], f"{p}.uid")
        else:
            _chk("stadium", est.get("stadium_id", est.get("stadium")), f"{p}.stadium")
        _chk("city", est.get("city_id", est.get("city")), f"{p}.city")
        cap, seat, exp = est.get("capacity"), est.get("seating"), est.get("expansion")
        if isinstance(cap, int) and isinstance(seat, int) and seat > cap:
            _err(f"{p}.seating", f"Stadium seating ({seat}) cannot exceed capacity ({cap})")
        if isinstance(cap, int) and isinstance(exp, int) and exp < cap:
            _err(f"{p}.expansion", f"Stadium expansion ({exp}) cannot be smaller than capacity ({cap})")

    for i, ecp in enumerate(spec.get("edit_comps") or []):
        p = f"$.edit_comps[{i}]"
        if not isinstance(ecp, dict):
            _err(p, "edit_comps entry must be an object")
            continue
        if "uid" not in ecp and "comp" not in ecp and "comp_id" not in ecp:
            _err(p, "edit_comps entry requires 'uid', 'comp', or 'comp_id'")
        elif "uid" in ecp:
            _chk("comp", ecp["uid"], f"{p}.uid")
        else:
            _chk("comp", ecp.get("comp_id", ecp.get("comp")), f"{p}.comp")
        _chk("nation", ecp.get("nation_id", ecp.get("nation")), f"{p}.nation")
        if ecp.get("reputation") is not None and (not isinstance(ecp["reputation"], int) or not (0 <= ecp["reputation"] <= 200)):
            _err(f"{p}.reputation", f"Competition reputation must be in 0..200, got {ecp['reputation']!r}")

    for i, ent in enumerate(spec.get("edit_nations") or []):
        p = f"$.edit_nations[{i}]"
        if not isinstance(ent, dict):
            _err(p, "edit_nations entry must be an object")
            continue
        if "uid" not in ent and "nation" not in ent and "nation_id" not in ent:
            _err(p, "edit_nations entry requires 'uid', 'nation', or 'nation_id'")
        elif "uid" in ent:
            _chk("nation", ent["uid"], f"{p}.uid")
        else:
            _chk("nation", ent.get("nation_id", ent.get("nation")), f"{p}.nation")
        if ent.get("youth_rating") is not None and (not isinstance(ent["youth_rating"], int) or not (1 <= ent["youth_rating"] <= 200)):
            _err(f"{p}.youth_rating", f"Nation youth_rating must be in 1..200, got {ent['youth_rating']!r}")
        if ent.get("reputation") is not None and (not isinstance(ent["reputation"], int) or not (0 <= ent["reputation"] <= 10000)):
            _err(f"{p}.reputation", f"National Team reputation must be in 0..10000, got {ent['reputation']!r}")

    for i, bq in enumerate(spec.get("bulk_squad_edits") or []):
        p = f"$.bulk_squad_edits[{i}]"
        if not isinstance(bq, dict):
            _err(p, "bulk_squad_edits entry must be an object")
            continue
        if "club" not in bq and "club_id" not in bq:
            _err(p, "bulk_squad_edits entry requires 'club' or 'club_id'")
        else:
            _chk("club", bq.get("club_id", bq.get("club")), f"{p}.club")
        if bq.get("contract_expiry") is not None and not _is_valid_iso_date(bq["contract_expiry"]):
            _err(f"{p}.contract_expiry", f"Invalid ISO date: {bq['contract_expiry']!r}")
        if bq.get("pa_min") is not None and (not isinstance(bq["pa_min"], int) or not (1 <= bq["pa_min"] <= 200)):
            _err(f"{p}.pa_min", f"pa_min must be integer 1..200, got {bq['pa_min']!r}")
        if bq.get("pa") is not None and (not isinstance(bq["pa"], int) or not (-100 <= bq["pa"] <= 200)):
            _err(f"{p}.pa", f"pa must be integer -100..200, got {bq['pa']!r}")
        for ak, av in (bq.get("attributes") or {}).items():
            try:
                acode = fm27_db_catalog.resolve_player_attr_code(ak)
            except ValueError as exc:
                _err(f"{p}.attributes.{ak}", str(exc))
                continue
            finfo = fm27_db_catalog.get_field_info(acode)
            if finfo and finfo["type"] == "int" and isinstance(av, int):
                mn, mx = finfo.get("min"), finfo.get("max")
                if (mn is not None and av < mn) or (mx is not None and av > mx):
                    _err(f"{p}.attributes.{ak}", f"Attribute {ak!r} ({acode}) value {av} out of range [{mn}..{mx}]")
        for tkey in ("traits", "remove_traits"):
            for ti, tr in enumerate(bq.get(tkey) or []):
                tr_s = str(tr).strip()
                if not (len(tr_s) == 4 and tr_s.startswith("PM")) and tr_s.lower() not in dbc_codec.PatchBuilder._TRAIT_ALIAS:
                    _err(f"{p}.{tkey}[{ti}]", f"Unknown player trait {tr!r}")

    entity_keys = (
        "uid", "player", "person", "staff", "club", "nation", "comp", "city", "stadium", "award",
        "continent", "injury", "media_source", "language", "national_team", "derby", "region",
        "stage_name", "team", "weather", "description", "currency", "local_region", "agreement",
    )
    for i, ed in enumerate(spec.get("edits") or []):
        p = f"$.edits[{i}]"
        if not isinstance(ed, dict):
            _err(p, "Edit entry must be an object")
            continue
        if not any(k in ed and ed[k] is not None for k in entity_keys):
            _err(p, "Edit entry must specify 'uid' or an entity key (player/club/comp/...)")
        fld = ed.get("field")
        if not isinstance(fld, str) or len(fld.encode("latin1", "replace")) != 4:
            sugg = fm27_db_catalog.suggest_fourcc(fld) if isinstance(fld, str) else None
            hint = f" (did you mean {sugg!r}?)" if sugg else ""
            _err(f"{p}.field", f"FourCC 'field' must be a 4-character string, got {fld!r}{hint}")
        else:
            dtty = _resolve_spec_table_dtty(ed)
            finfo = fm27_db_catalog.get_field_info(fld, dtty=None if dtty == -1 else dtty)
            check_info = finfo
            if finfo is None:
                valid_dttys = fm27_db_catalog.get_field_dttys(fld)
                if valid_dttys:
                    first_info = fm27_db_catalog.get_field_info(fld, dtty=valid_dttys[0])
                    exp_name = "/".join(
                        fm27_schema.BUILTIN_TABLES.get(str(d), f"table#{d}") for d in valid_dttys
                    )
                    _err(
                        f"{p}.table",
                        f"Field {fld!r} ({first_info['name']}) belongs to table {exp_name!r} (dtty={list(valid_dttys)}), not dtty={dtty}",
                    )
                    if len(valid_dttys) == 1:
                        check_info = first_info
                else:
                    sugg = fm27_db_catalog.suggest_fourcc(fld)
                    if sugg:
                        _err(f"{p}.field", f"FourCC mismatch {fld!r}; official FM27 FourCC is {sugg!r}")
                    elif fld not in (fm27_schema.load_schema().get("fields") or {}):
                        _err(f"{p}.field", f"Unknown FourCC {fld!r} (not in official FM27 field schema)")
            if check_info is not None:
                val = ed.get("value")
                if check_info["type"] in ("int", "float") and isinstance(val, (int, float)) and not isinstance(val, bool):
                    mn, mx = check_info.get("min"), check_info.get("max")
                    if (mn is not None and val < mn) or (mx is not None and val > mx):
                        _err(f"{p}.value", f"Value {val} for {fld!r} out of valid FM27 range [{mn}..{mx}]")
                elif check_info["type"] == "date" and ed.get("date") is None and val is not None:
                    if not _is_valid_iso_date(val):
                        _err(f"{p}.value", f"Field {fld!r} expects ISO date YYYY-MM-DD, got {val!r}")
                elif check_info["type"] == "color" and ed.get("color") is None and val is not None:
                    if not (isinstance(val, str) and _HEX_COLOR_RE.match(val.strip())):
                        _err(f"{p}.value", f"Field {fld!r} expects hex color (#RRGGBB or RRGGBBAA), got {val!r}")
                elif check_info["type"].startswith("ref:") and val is not None:
                    rk = check_info["type"].split(":", 1)[1]
                    meta = fm27_db_catalog.REF_TARGET_META.get(rk)
                    if meta and meta[1]:
                        _chk(meta[1], val, f"{p}.value")
        vt = ed.get("value_type", ed.get("type"))
        if vt is not None and not isinstance(vt, int):
            if str(vt).strip().lower() not in _VALID_VALUE_TYPES:
                _err(f"{p}.value_type", f"Unsupported value_type {vt!r}")
        if ed.get("date") is not None and not _is_valid_iso_date(ed["date"]):
            _err(f"{p}.date", f"Invalid ISO date: {ed['date']!r}")
        if ed.get("color") is not None and not (isinstance(ed["color"], str) and _HEX_COLOR_RE.match(ed["color"].strip())):
            _err(f"{p}.color", f"Invalid hex color (expected #RRGGBB or RRGGBBAA): {ed['color']!r}")
        # Validate target + explicit reference arguments (including $ref and SQLite existence)
        c_hint = _hint_club_uid(ed.get("player_club"))
        if ed.get("uid") is not None:
            dtty = _resolve_spec_table_dtty(ed)
            sk = {0: "award", 1: "person", 2: "city", 3: "club", 9: "nation", 10: "nation", 21: "stadium", 25: "comp"}.get(dtty)
            if sk:
                _chk(sk, ed["uid"], f"{p}.uid")
        else:
            for ek in ("player", "person", "staff", "club", "nation", "comp", "city", "stadium", "award"):
                if ek in ed and ed[ek] is not None:
                    _chk(ek, ed[ek], f"{p}.{ek}", club_uid=c_hint)
                    break
        for rk, arg_keys in (
            ("club", ("club_id", "club_name")),
            ("nation", ("nation_id", "nation_name")),
            ("comp", ("comp_id", "comp_name")),
            ("city", ("city_id", "city_name")),
            ("stadium", ("stadium_id", "stadium_name")),
            ("award", ("award_id", "award_name")),
            ("person", ("person_id", "person_name")),
        ):
            for ak in arg_keys:
                if ed.get(ak) is not None:
                    _chk(rk, ed[ak], f"{p}.{ak}")

    for i, tr in enumerate(spec.get("transfers") or []):
        p = f"$.transfers[{i}]"
        if not isinstance(tr, dict):
            _err(p, "Transfer entry must be an object")
            continue
        if "uid" not in tr and "player" not in tr:
            _err(p, "Transfer entry requires 'uid' or 'player'")
        for dk in ("join_date", "contract_signed", "contract_expiry"):
            if tr.get(dk) is not None and not _is_valid_iso_date(tr[dk]):
                _err(f"{p}.{dk}", f"Invalid ISO date: {tr[dk]!r}")
        _check_date_order(tr.get("join_date"), tr.get("contract_expiry"), f"{p}.contract_expiry", "Transfer contract dates")
        c_hint = _hint_club_uid(tr.get("from_club"))
        if "uid" in tr:
            _chk("person", tr["uid"], f"{p}.uid")
        elif "player" in tr:
            _chk("player", tr["player"], f"{p}.player", club_uid=c_hint)
        dest = tr.get("club_id", tr.get("club"))
        if dest is not None:
            _chk("club", dest, f"{p}.club")

    for i, ln in enumerate(spec.get("loans") or []):
        p = f"$.loans[{i}]"
        if not isinstance(ln, dict):
            _err(p, "Loan entry must be an object")
            continue
        if "uid" not in ln and "player" not in ln:
            _err(p, "Loan entry requires 'uid' or 'player'")
        for dk in ("start_date", "end_date"):
            if ln.get(dk) is not None and not _is_valid_iso_date(ln[dk]):
                _err(f"{p}.{dk}", f"Invalid ISO date: {ln[dk]!r}")
        _check_date_order(ln.get("start_date"), ln.get("end_date"), f"{p}.end_date", "Loan dates")
        if ln.get("wage_pct") is not None:
            wp = ln["wage_pct"]
            if not isinstance(wp, int) or not (0 <= wp <= 100):
                _err(f"{p}.wage_pct", f"wage_pct must be an integer in 0..100, got {wp!r}")
        c_hint = _hint_club_uid(ln.get("from_club"))
        if "uid" in ln:
            _chk("person", ln["uid"], f"{p}.uid")
        elif "player" in ln:
            _chk("player", ln["player"], f"{p}.player", club_uid=c_hint)
        dest = ln.get("club_id", ln.get("club"))
        if dest is not None:
            _chk("club", dest, f"{p}.club")

    for i, ft in enumerate(spec.get("future_transfers") or []):
        p = f"$.future_transfers[{i}]"
        if not isinstance(ft, dict):
            _err(p, "Future transfer entry must be an object")
            continue
        if "uid" not in ft and "player" not in ft:
            _err(p, "Future transfer entry requires 'uid' or 'player'")
        if "club_id" not in ft and "club" not in ft:
            _err(p, "Future transfer entry requires 'club' or 'club_id'")
        if not _is_valid_iso_date(ft.get("transfer_date")):
            _err(f"{p}.transfer_date", f"Invalid or missing ISO transfer_date: {ft.get('transfer_date')!r}")
        if ft.get("contract_expiry") is not None and not _is_valid_iso_date(ft["contract_expiry"]):
            _err(f"{p}.contract_expiry", f"Invalid ISO date: {ft['contract_expiry']!r}")
        _check_date_order(ft.get("transfer_date"), ft.get("contract_expiry"), f"{p}.contract_expiry", "Future transfer dates")
        c_hint = _hint_club_uid(ft.get("from_club"))
        if "uid" in ft:
            _chk("person", ft["uid"], f"{p}.uid")
        elif "player" in ft:
            _chk("player", ft["player"], f"{p}.player", club_uid=c_hint)
        _chk("club", ft.get("club_id", ft.get("club")), f"{p}.club")

    for i, kt in enumerate(spec.get("club_kits") or []):
        p = f"$.club_kits[{i}]"
        if not isinstance(kt, dict):
            _err(p, "Kit entry must be an object")
            continue
        if "club_id" not in kt and "club" not in kt:
            _err(p, "Kit entry requires 'club' or 'club_id'")
        else:
            _chk("club", kt.get("club_id", kt.get("club")), f"{p}.club")
        slot = kt.get("kit_slot", "home")
        if str(slot).strip().lower() not in _VALID_KIT_SLOTS:
            _err(f"{p}.kit_slot", f"Invalid kit_slot: {slot!r}")
        part = kt.get("part", "shirt")
        if not str(part).isdigit() and str(part).strip().lower() not in _VALID_KIT_PARTS:
            _err(f"{p}.part", f"Invalid kit part: {part!r}")
        for ck in ("fg_color", "bg_color", "outline_color", "number_color"):
            if kt.get(ck) is not None and not (isinstance(kt[ck], str) and _HEX_COLOR_RE.match(kt[ck].strip())):
                _err(f"{p}.{ck}", f"Invalid hex color: {kt[ck]!r}")

    for i, af in enumerate(spec.get("club_affiliations") or []):
        p = f"$.club_affiliations[{i}]"
        if not isinstance(af, dict):
            _err(p, "Affiliation entry must be an object")
            continue
        _chk("club", af.get("club_id", af.get("club")), f"{p}.club")
        _chk("club", af.get("affiliated_club_id", af.get("affiliated_club")), f"{p}.affiliated_club")
        if af.get("start_date") is not None and not _is_valid_iso_date(af["start_date"]):
            _err(f"{p}.start_date", f"Invalid ISO date: {af['start_date']!r}")

    for i, rv in enumerate(spec.get("club_rivals") or []):
        p = f"$.club_rivals[{i}]"
        if not isinstance(rv, dict):
            _err(p, "Rival entry must be an object")
            continue
        _chk("club", rv.get("club_id", rv.get("club")), f"{p}.club")
        _chk("club", rv.get("rival_club_id", rv.get("rival_club")), f"{p}.rival_club")

    for i, pr in enumerate(spec.get("person_relations") or []):
        p = f"$.person_relations[{i}]"
        if not isinstance(pr, dict):
            _err(p, "Person relation entry must be an object")
            continue
        kind = pr.get("kind")
        if kind not in _VALID_REL_KINDS:
            _err(f"{p}.kind", f"Invalid relation kind {kind!r}; expected one of {sorted(_VALID_REL_KINDS)}")
        else:
            _chk("person", pr.get("uid", pr.get("person")), f"{p}.person")
            tgt_kind = "club" if "club" in kind else "person"
            _chk(tgt_kind, pr.get("target_id", pr.get("target")), f"{p}.target")

    for i, ph in enumerate(spec.get("playing_history") or []):
        p = f"$.playing_history[{i}]"
        if not isinstance(ph, dict):
            _err(p, "playing_history entry must be an object")
            continue
        _chk("player", ph.get("uid", ph.get("player")), f"{p}.player")
        _chk("club", ph.get("club_id", ph.get("club")), f"{p}.club")
        _chk("comp", ph.get("comp_id", ph.get("comp")), f"{p}.comp")

    for i, lg in enumerate(spec.get("person_languages") or []):
        p = f"$.person_languages[{i}]"
        if not isinstance(lg, dict):
            _err(p, "person_languages entry must be an object")
            continue
        _chk("person", lg.get("uid", lg.get("person")), f"{p}.person")
        if "lang_id" not in lg:
            _err(f"{p}.lang_id", "person_languages entry requires 'lang_id'")
        prof = lg.get("proficiency")
        if prof is not None and (not isinstance(prof, int) or not (1 <= prof <= 10)):
            _warn(f"{p}.proficiency", f"FM27 language proficiency uses 1..10 scale (10=fluent); {prof!r} will be clamped")

    for i, cp in enumerate(spec.get("create_players") or []):
        p = f"$.create_players[{i}]"
        if not isinstance(cp, dict):
            _err(p, "create_players entry must be an object")
            continue
        for req in ("first_name", "second_name", "dob"):
            if not cp.get(req):
                _err(f"{p}.{req}", f"Missing required field {req!r}")
        if cp.get("nation") is None and cp.get("nation_id") is None:
            _warn(f"{p}.nation", "New player has no 'nation'/'nation_id' set; Editor 27 recommends specifying nationality")
        else:
            _chk("nation", cp.get("nation_id", cp.get("nation")), f"{p}.nation")
        _chk("club", cp.get("club_id", cp.get("club")), f"{p}.club")
        _chk("city", cp.get("birth_city_id", cp.get("birth_city")), f"{p}.birth_city")
        for si, sn in enumerate(cp.get("second_nations") or []):
            _chk("nation", sn, f"{p}.second_nations[{si}]")
        for hi, hc in enumerate(cp.get("home_grown_clubs") or []):
            _chk("club", hc.get("club_id", hc.get("club")) if isinstance(hc, dict) else hc, f"{p}.home_grown_clubs[{hi}]")
        for hi, hn in enumerate(cp.get("home_grown_nations") or []):
            _chk("nation", hn.get("nation_id", hn.get("nation")) if isinstance(hn, dict) else hn, f"{p}.home_grown_nations[{hi}]")
        for fi, fc in enumerate(cp.get("favourite_clubs") or []):
            _chk("club", fc.get("club_id", fc.get("club")) if isinstance(fc, dict) else fc, f"{p}.favourite_clubs[{fi}]")
        for di, dc in enumerate(cp.get("disliked_clubs") or []):
            _chk("club", dc.get("club_id", dc.get("club")) if isinstance(dc, dict) else dc, f"{p}.disliked_clubs[{di}]")
        if cp.get("dob") and not _is_valid_iso_date(cp["dob"]):
            _err(f"{p}.dob", f"Invalid ISO dob: {cp['dob']!r}")
        if cp.get("ca") is not None and (not isinstance(cp["ca"], int) or not (1 <= cp["ca"] <= 200)):
            _err(f"{p}.ca", f"CA must be an integer in 1..200, got {cp['ca']!r}")
        if cp.get("pa") is not None and (not isinstance(cp["pa"], int) or not (-100 <= cp["pa"] <= 200)):
            _err(f"{p}.pa", f"PA must be an integer in -100..200, got {cp['pa']!r}")
        if isinstance(cp.get("ca"), int) and isinstance(cp.get("pa"), int) and cp["pa"] > 0 and cp["ca"] > cp["pa"]:
            _err(p, f"CA ({cp['ca']}) cannot exceed fixed PA ({cp['pa']})")
        for dk in ("join_date", "contract_signed", "contract_expiry"):
            if cp.get(dk) is not None and not _is_valid_iso_date(cp[dk]):
                _err(f"{p}.{dk}", f"Invalid ISO date: {cp[dk]!r}")
        _check_date_order(cp.get("join_date"), cp.get("contract_expiry"), f"{p}.contract_expiry", "Player contract dates")
        for pk, pv in (cp.get("positions") or {}).items():
            raw_k = str(pk).strip()
            pcode = dbc_codec.PatchBuilder._POS_ALIAS.get(raw_k.upper(), dbc_codec.PatchBuilder._POS_ALIAS.get(raw_k, raw_k))
            if pcode not in dbc_codec.PatchBuilder._ALL_POS_CODES:
                _err(f"{p}.positions.{pk}", f"Unknown position {pk!r}")
            elif not isinstance(pv, int) or not (1 <= pv <= 20):
                _err(f"{p}.positions.{pk}", f"Position rating must be integer 1..20, got {pv!r}")
        for ti, tr in enumerate(cp.get("traits") or []):
            tr_s = str(tr).strip()
            if not (len(tr_s) == 4 and tr_s.startswith("PM")) and tr_s.lower() not in dbc_codec.PatchBuilder._TRAIT_ALIAS:
                _err(f"{p}.traits[{ti}]", f"Unknown player trait {tr!r}")
        for ak, av in (cp.get("attributes") or {}).items():
            try:
                acode = fm27_db_catalog.resolve_player_attr_code(ak)
            except ValueError as exc:
                _err(f"{p}.attributes.{ak}", str(exc))
                continue
            finfo = fm27_db_catalog.get_field_info(acode)
            if finfo and finfo["type"] == "int" and isinstance(av, int):
                mn, mx = finfo.get("min"), finfo.get("max")
                if (mn is not None and av < mn) or (mx is not None and av > mx):
                    _err(f"{p}.attributes.{ak}", f"Attribute {ak!r} ({acode}) value {av} out of range [{mn}..{mx}]")

    for i, cs in enumerate(spec.get("create_staff") or []):
        p = f"$.create_staff[{i}]"
        if not isinstance(cs, dict):
            _err(p, "create_staff entry must be an object")
            continue
        for req in ("first_name", "second_name", "dob"):
            if not cs.get(req):
                _err(f"{p}.{req}", f"Missing required field {req!r}")
        if cs.get("dob") and not _is_valid_iso_date(cs["dob"]):
            _err(f"{p}.dob", f"Invalid ISO dob: {cs['dob']!r}")
        if isinstance(cs.get("ca"), int) and isinstance(cs.get("pa"), int) and cs["pa"] > 0 and cs["ca"] > cs["pa"]:
            _err(p, f"Staff CA ({cs['ca']}) cannot exceed fixed PA ({cs['pa']})")
        _chk("nation", cs.get("nation_id", cs.get("nation")), f"{p}.nation")
        _chk("club", cs.get("club_id", cs.get("club")), f"{p}.club")

    for i, cl in enumerate(spec.get("create_clubs") or []):
        p = f"$.create_clubs[{i}]"
        if not isinstance(cl, dict) or not cl.get("name"):
            _err(p, "create_clubs entry requires 'name'")
            continue
        _chk("nation", cl.get("nation_id", cl.get("nation")), f"{p}.nation")
        _chk("city", cl.get("city_id", cl.get("city")), f"{p}.city")
        _chk("stadium", cl.get("stadium_id", cl.get("stadium")), f"{p}.stadium")
        _chk("comp", cl.get("comp_id", cl.get("comp")), f"{p}.comp")
        for fk, fv in (cl.get("facilities") or {}).items():
            if str(fk).strip().lower() != "all":
                try:
                    fm27_db_catalog.resolve_club_facility_code(fk)
                except ValueError as exc:
                    _err(f"{p}.facilities.{fk}", str(exc))
                    continue
            if not isinstance(fv, int) or not (1 <= fv <= 20):
                _err(f"{p}.facilities.{fk}", f"Facility rating must be integer 1..20, got {fv!r}")

    for i, st in enumerate(spec.get("create_stadiums") or []):
        p = f"$.create_stadiums[{i}]"
        if not isinstance(st, dict) or not st.get("name"):
            _err(p, "create_stadiums entry requires 'name'")
            continue
        _chk("city", st.get("city_id", st.get("city")), f"{p}.city")
        cap = st.get("capacity", 30000)
        seat = st.get("seating")
        exp = st.get("expansion")
        if isinstance(cap, int) and isinstance(seat, int) and seat > cap:
            _err(f"{p}.seating", f"Stadium seating ({seat}) cannot exceed capacity ({cap})")
        if isinstance(cap, int) and isinstance(exp, int) and exp < cap:
            _err(f"{p}.expansion", f"Stadium expansion ({exp}) cannot be smaller than capacity ({cap})")

    for i, cr in enumerate(spec.get("create_records") or []):
        p = f"$.create_records[{i}]"
        if not isinstance(cr, dict):
            _err(p, "create_records entry must be an object")
            continue
        if not cr.get("table"):
            _err(f"{p}.table", "create_records entry requires 'table'")
            continue
        dtty = _resolve_spec_table_dtty(cr)
        if dtty < 0:
            _err(f"{p}.table", f"Unknown table {cr.get('table')!r}")
            continue
        flds = cr.get("fields") or {}
        if not isinstance(flds, dict):
            _err(f"{p}.fields", "'fields' must be an object mapping FourCC -> value")
            continue
        for code, val in flds.items():
            if not isinstance(code, str) or len(code.encode("latin1", "replace")) != 4:
                sugg = fm27_db_catalog.suggest_fourcc(code) if isinstance(code, str) else None
                hint = f" (did you mean {sugg!r}?)" if sugg else ""
                _err(f"{p}.fields.{code}", f"FourCC must be a 4-character string, got {code!r}{hint}")
                continue
            finfo = fm27_db_catalog.get_field_info(code, dtty=dtty)
            if finfo is None:
                valid_dttys = fm27_db_catalog.get_field_dttys(code)
                if valid_dttys:
                    exp_name = "/".join(
                        fm27_schema.BUILTIN_TABLES.get(str(d), f"table#{d}") for d in valid_dttys
                    )
                    _err(
                        f"{p}.fields.{code}",
                        f"Field {code!r} belongs to table {exp_name!r} (dtty={list(valid_dttys)}), not dtty={dtty}",
                    )
                else:
                    sugg = fm27_db_catalog.suggest_fourcc(code)
                    if sugg:
                        _err(f"{p}.fields.{code}", f"FourCC mismatch {code!r}; official FM27 FourCC is {sugg!r}")
                    elif code not in (fm27_schema.load_schema().get("fields") or {}):
                        _err(f"{p}.fields.{code}", f"Unknown FourCC {code!r}")
                continue
            v = val.get("value") if isinstance(val, dict) else val
            if finfo["type"] in ("int", "float") and isinstance(v, (int, float)) and not isinstance(v, bool):
                mn, mx = finfo.get("min"), finfo.get("max")
                if (mn is not None and v < mn) or (mx is not None and v > mx):
                    _err(f"{p}.fields.{code}", f"Value {v} for {code!r} out of valid FM27 range [{mn}..{mx}]")

    for i, rc in enumerate(spec.get("raw_changes") or []):
        p = f"$.raw_changes[{i}]"
        if not isinstance(rc, dict):
            _err(p, "raw_changes entry must be an object")
            continue
        if rc.get("table") is None and rc.get("dtty") is None:
            _err(f"{p}.table", "raw_changes entry requires 'table' or 'dtty'")
        else:
            dtty = _resolve_spec_table_dtty(rc if rc.get("table") is not None else {"table": rc.get("dtty")})
            if dtty < 0:
                _err(f"{p}.table", f"Unknown table {rc.get('table', rc.get('dtty'))!r}")
        field = rc.get("field", rc.get("prty"))
        if not isinstance(field, str) or len(field.encode("latin1", "replace")) != 4:
            sugg = fm27_db_catalog.suggest_fourcc(field) if isinstance(field, str) else None
            hint = f" (did you mean {sugg!r}?)" if sugg else ""
            _err(f"{p}.field", f"FourCC 'field' must be a 4-character string, got {field!r}{hint}")
        if rc.get("uid") is None:
            _err(f"{p}.uid", "raw_changes entry requires 'uid'")
        if isinstance(rc.get("nwvl"), dict):
            type_val = rc["nwvl"].get("type")
        else:
            type_val = rc.get("value_type", rc.get("type"))
        if type_val is not None:
            try:
                dbc_codec._raw_tlv_type_code(type_val)
            except ValueError as exc:
                _err(f"{p}.type", str(exc))
        if rc.get("old_value_type") is not None:
            try:
                dbc_codec._raw_tlv_type_code(rc["old_value_type"])
            except ValueError as exc:
                _err(f"{p}.old_value_type", str(exc))
        for ef in rc.get("extra_fields") or []:
            try:
                dbc_codec._normalize_tlv_field_dict(ef)
            except ValueError as exc:
                _err(f"{p}.extra_fields", str(exc))

    for i, rm in enumerate(spec.get("remove_records") or []):
        p = f"$.remove_records[{i}]"
        if not isinstance(rm, dict):
            _err(p, "remove_records entry must be an object")
            continue
        if rm.get("uid") is not None:
            dtty = _resolve_spec_table_dtty(rm)
            sk = {0: "award", 1: "person", 2: "city", 3: "club", 9: "nation", 10: "nation", 21: "stadium", 25: "comp"}.get(dtty)
            if sk:
                _chk(sk, rm["uid"], f"{p}.uid")
        else:
            for rk in ("player", "person", "staff", "club", "comp", "stadium", "city", "award", "nation"):
                if rk in rm and rm[rk] is not None:
                    _chk(rk, rm[rk], f"{p}.{rk}")
                    break


def _validate_rules_sections(spec: Dict[str, Any], _err, _warn, use_db: bool = False, sqlite_path: str = ""):
    scope = spec.get("scope", "nation")
    if scope not in ("nation", "continent", "international"):
        _err("$.scope", f"Invalid scope {scope!r}; expected 'nation', 'continent', or 'international'")
        return

    seen_ambiguous = set()
    def _chk_rule_ref(kind: str, val: Any, path: str):
        _check_entity_ref(kind, val, path, _err, _warn, use_db, sqlite_path, seen_ambiguous=seen_ambiguous)

    if scope == "nation" and "tournaments" in spec and "nation" not in spec:
        scope = "continent" if spec.get("continent") is not None else "international"

    for dk in ("season_start", "season_end"):
        if spec.get(dk) is not None and not _is_valid_iso_date(spec[dk]):
            _err(f"$.{dk}", f"Invalid ISO date: {spec[dk]!r}")
    if _is_valid_iso_date(spec.get("season_start")) and _is_valid_iso_date(spec.get("season_end")):
        if datetime.date.fromisoformat(spec["season_start"]) >= datetime.date.fromisoformat(spec["season_end"]):
            _err("$.season_start", "season_start must be earlier than season_end")

    if spec.get("season_update_day") is not None and not _is_valid_mmdd(spec["season_update_day"]):
        _err("$.season_update_day", f"Expected MM-DD format, got {spec['season_update_day']!r}")

    for i, dt in enumerate(spec.get("game_start_dates") or []):
        if not _is_valid_iso_date(dt):
            _err(f"$.game_start_dates[{i}]", f"Invalid ISO date: {dt!r}")

    for key in ("transfer_windows", "ignored_dates"):
        for i, rng in enumerate(spec.get(key) or []):
            p = f"$.{key}[{i}]"
            if not isinstance(rng, dict):
                _err(p, "Date range must be an object with 'start' and 'end'")
                continue
            s_ok = _is_valid_mmdd(rng.get("start"))
            e_ok = _is_valid_mmdd(rng.get("end"))
            if not s_ok:
                _err(f"{p}.start", f"Expected MM-DD format, got {rng.get('start')!r}")
            if not e_ok:
                _err(f"{p}.end", f"Expected MM-DD format, got {rng.get('end')!r}")
            if s_ok and e_ok:
                sm, sd = (int(x) for x in rng["start"].split("-"))
                em, ed = (int(x) for x in rng["end"].split("-"))
                if (sm, sd) > (em, ed):
                    if key == "ignored_dates":
                        _err(p, f"Cross-New-Year ignored_dates ({rng['start']}..{rng['end']}) must be split into two ranges (e.g. 12-xx..12-31 and 01-01..02-xx)")
                    else:
                        _err(p, f"Date range start ({rng['start']}) is after end ({rng['end']})")

    has_base_fmf = bool(spec.get("base_fmf") or spec.get("from_fmf"))
    if has_base_fmf:
        base_raw = spec.get("base_fmf") or spec.get("from_fmf")
        base_cand = base_raw if os.path.isabs(base_raw) else os.path.join(REPO_ROOT, base_raw)
        if not os.path.isfile(base_cand):
            _err("$.base_fmf", f"base_fmf file not found: {base_raw!r}")

    if scope == "nation":
        if spec.get("nation") is None and not has_base_fmf:
            _err("$.nation", "Nation rules (scope='nation') require 'nation' name or UID")
        elif spec.get("nation") is not None:
            _chk_rule_ref("nation", spec["nation"], "$.nation")
        divs = spec.get("divisions") or []
        by_level: Dict[int, List[Dict[str, Any]]] = {}
        for i, d in enumerate(divs):
            p = f"$.divisions[{i}]"
            if not isinstance(d, dict):
                _err(p, "Division entry must be an object")
                continue
            if "comp" not in d:
                _err(f"{p}.comp", "Division requires 'comp'")
            else:
                _chk_rule_ref("comp", d["comp"], f"{p}.comp")
            if d.get("lower_comp") is not None:
                _chk_rule_ref("comp", d["lower_comp"], f"{p}.lower_comp")
            lvl = d.get("level")
            if not isinstance(lvl, int) or lvl < 0:
                _err(f"{p}.level", f"Division level must be an integer >= 0, got {lvl!r}")
            else:
                by_level.setdefault(lvl, []).append(d)
            teams = d.get("teams")
            if not isinstance(teams, int) or teams < 2:
                _err(f"{p}.teams", f"Division teams must be an integer >= 2, got {teams!r}")
            po = d.get("promotion_playoff_teams", 0)
            if po not in (0, 2, 4, 8):
                _err(f"{p}.promotion_playoff_teams", f"promotion_playoff_teams must be 0, 2, 4, or 8, got {po!r}")
            rpp = d.get("relegation_playoff_places", 0)
            if not isinstance(rpp, int) or rpp < 0 or rpp > 8:
                _err(f"{p}.relegation_playoff_places", f"relegation_playoff_places must be integer 0..8, got {rpp!r}")
            for pi_i, pd in enumerate(d.get("points_deductions") or []):
                pp = f"{p}.points_deductions[{pi_i}]"
                if not isinstance(pd, dict) or (pd.get("club") is None and pd.get("club_id") is None):
                    _err(pp, "points_deductions entry requires 'club' or 'club_id'")
                elif not isinstance(pd.get("points"), int) or pd["points"] <= 0:
                    _err(f"{pp}.points", f"points deduction must be a positive integer, got {pd.get('points')!r}")
            for tb_i, tb in enumerate(d.get("tiebreakers") or []):
                if isinstance(tb, str):
                    s = tb.strip()
                    if not s.isdigit() and s.lower() not in (
                        "gd", "goal_difference", "gf", "goals_for", "wins", "games_won",
                        "h2h", "own_match", "away_goals", "goals_for_away", "seeding",
                        "coefficient", "uefa_club_coefficient", "h2h_finished", "own_match_when_finished",
                        "h2h_away_goals", "goals_for_away_own_match", "away_wins", "games_won_away",
                        "h2h_gd", "goal_difference_own_match", "fair_play", "discipline",
                        "discipline_red_2_yellow_1", "ga", "goals_against", "h2h_gf",
                        "goals_for_own_match", "h2h_wins", "goal_won_own_match",
                    ) and s not in (
                        "净胜球", "进球数", "总进球", "胜场", "胜场数", "胜负关系", "相互战绩",
                        "客场进球", "种子排名", "欧战积分", "客场胜场", "胜负关系净胜球",
                        "公平竞赛", "失球数", "胜负关系进球", "胜负关系胜场",
                    ):
                        _err(f"{p}.tiebreakers[{tb_i}]", f"Unknown tiebreaker alias {tb!r}")
            for dk in ("start_date", "end_date"):
                if d.get(dk) is not None and not _is_valid_iso_date(d[dk]):
                    _err(f"{p}.{dk}", f"Invalid ISO date: {d[dk]!r}")
            ap = d.get("average_points")
            if ap is not None:
                if not isinstance(ap, dict):
                    _err(f"{p}.average_points", "must be an object")
                else:
                    if not isinstance(ap.get("index", 0), int) or ap.get("index", 0) < 0:
                        _err(f"{p}.average_points.index", "must be an integer >= 0")
                    if ap.get("type", 0) not in (0, 1):
                        _err(f"{p}.average_points.type", "must be 0 (Average Points) or 1 (Summed Points)")
                    yrs = ap.get("years", 2)
                    if not isinstance(yrs, int) or not 1 <= yrs <= 4:
                        _err(f"{p}.average_points.years", f"must be an integer 1..4, got {yrs!r}")
            pp = d.get("promotion_playoffs")
            if pp is not None:
                if not isinstance(pp, dict):
                    _err(f"{p}.promotion_playoffs", "must be an object")
                else:
                    if not isinstance(pp.get("index", 0), int) or pp.get("index", 0) < 0:
                        _err(f"{p}.promotion_playoffs.index", "must be an integer >= 0")
                    if pp.get("end_date") is not None and not _is_valid_iso_date(pp["end_date"]):
                        _err(f"{p}.promotion_playoffs.end_date", f"Invalid ISO date: {pp['end_date']!r}")
                    nprt = pp.get("number_promoted_teams", 2)
                    if not isinstance(nprt, int) or not 1 <= nprt <= 3:
                        _err(f"{p}.promotion_playoffs.number_promoted_teams", f"must be 1..3, got {nprt!r}")
                    for lk in ("semi_final_legs", "final_legs"):
                        lv = pp.get(lk, 2 if lk == "semi_final_legs" else 1)
                        if not isinstance(lv, int) or not 1 <= lv <= 2:
                            _err(f"{p}.promotion_playoffs.{lk}", f"must be 1..2, got {lv!r}")
            oc = d.get("opening_closing")
            if oc is not None:
                if not isinstance(oc, dict):
                    _err(f"{p}.opening_closing", "must be an object")
                else:
                    for ck in ("comp_1", "comp_2"):
                        if oc.get(ck) is None:
                            _err(f"{p}.opening_closing.{ck}", "required")
                    for dk in ("start_date", "end_date"):
                        if oc.get(dk) is None:
                            _err(f"{p}.opening_closing.{dk}", "required")
                        elif not _is_valid_iso_date(oc[dk]):
                            _err(f"{p}.opening_closing.{dk}", f"Invalid ISO date: {oc[dk]!r}")
                    if (
                        isinstance(oc.get("start_date"), str) and isinstance(oc.get("end_date"), str)
                        and _is_valid_iso_date(oc["start_date"]) and _is_valid_iso_date(oc["end_date"])
                        and oc["start_date"] >= oc["end_date"]
                    ):
                        _err(f"{p}.opening_closing", "start_date must be earlier than end_date")
            fg = d.get("fixture_schedule_across_groups")
            if fg is not None:
                if not isinstance(fg, dict):
                    _err(f"{p}.fixture_schedule_across_groups", "must be an object")
                else:
                    if not isinstance(fg.get("index", 0), int) or fg.get("index", 0) < 0:
                        _err(f"{p}.fixture_schedule_across_groups.index", "must be an integer >= 0")
                    if not isinstance(fg.get("number_matches", 0), int) or fg.get("number_matches", 0) < 0:
                        _err(f"{p}.fixture_schedule_across_groups.number_matches", "must be an integer >= 0")
                    for gi, g in enumerate(fg.get("groups") or []):
                        gp = f"{p}.fixture_schedule_across_groups.groups[{gi}]"
                        if not isinstance(g, dict):
                            _err(gp, "must be an object")
                            continue
                        for k in ("group_index", "other_group_index", "number_teams", "number_rounds"):
                            if not isinstance(g.get(k, 0), int) or g.get(k, 0) < 0:
                                _err(f"{gp}.{k}", "must be an integer >= 0")
                    if (
                        fg.get("groups") and fg.get("build_stages", True)
                        and not d.get("split_groups") and not d.get("sub_divisions")
                        and not d.get("promotion_playoff_teams") and not d.get("relegation_playoff_places")
                        and not d.get("opening_closing")
                    ):
                        max_gid = max(
                            [int(g.get("group_index", 0)) for g in fg["groups"]]
                            + [int(g.get("other_group_index", 0)) for g in fg["groups"]]
                        )
                        ngps = max(2, int(fg.get("num_groups", max_gid + 1)))
                        if isinstance(d.get("promotion_places"), int) and d["promotion_places"] > 0 and (d["promotion_places"] % ngps) != 0:
                            _err(f"{p}.promotion_places", f"Group stage ({ngps} groups) requires promotion_places to be divisible by {ngps}")
                        if isinstance(d.get("relegation_places"), int) and d["relegation_places"] > 0 and d.get("lower_comp") and (d["relegation_places"] % ngps) != 0:
                            _err(f"{p}.relegation_places", f"Group stage ({ngps} groups) requires relegation_places to be divisible by {ngps}")
            if d.get("sub_divisions"):
                for si, sd in enumerate(d["sub_divisions"]):
                    if not isinstance(sd, dict) or "comp" not in sd:
                        _err(f"{p}.sub_divisions[{si}]", "Sub-division requires 'comp'")
                    else:
                        _chk_rule_ref("comp", sd["comp"], f"{p}.sub_divisions[{si}].comp")
                        if sd.get("lower_comp") is not None:
                            _chk_rule_ref("comp", sd["lower_comp"], f"{p}.sub_divisions[{si}].lower_comp")

        # Pre-build pyramid promotion/relegation conservation check
        ordered_levels = sorted(by_level.keys())
        for idx in range(len(ordered_levels) - 1):
            up_lvl, lo_lvl = ordered_levels[idx], ordered_levels[idx + 1]
            rel_down = 0
            for d in by_level[up_lvl]:
                if d.get("sub_divisions"):
                    rel_down += sum(int(sd.get("relegation_places", 0)) for sd in d["sub_divisions"])
                else:
                    rel_down += int(d.get("relegation_places", 0))
            pro_up = 0
            for d in by_level[lo_lvl]:
                if d.get("sub_divisions"):
                    pro_up += sum(int(sd.get("promotion_places", 0)) for sd in d["sub_divisions"])
                else:
                    pro_up += int(d.get("promotion_places", 0))
                    if int(d.get("promotion_playoff_teams", 0)) >= 2 or (
                        isinstance(d.get("promotion_playoffs"), dict)
                        and isinstance(d.get("level"), int) and d["level"] > 0
                        and not d.get("sub_divisions")
                        and not d.get("split_groups")
                    ):
                        pro_up += 1
            if rel_down != pro_up:
                _err(
                    f"$.divisions(level {up_lvl}->{lo_lvl})",
                    f"Promotion/relegation mismatch: level {up_lvl} relegates {rel_down} != level {lo_lvl} promotes {pro_up}",
                )

        if ordered_levels:
            bottom_divs = by_level[ordered_levels[-1]]
            for d in bottom_divs:
                if int(d.get("relegation_places", 0)) > 0 and not d.get("lower_comp") and not d.get("sub_divisions"):
                    _warn("$.divisions", f"Bottom active division {d.get('comp')!r} relegates teams without specifying 'lower_comp'")

        for i, c in enumerate(spec.get("cups") or []):
            p = f"$.cups[{i}]"
            if not isinstance(c, dict) or "comp" not in c:
                _err(p, "Cup entry requires 'comp'")
                continue
            _chk_rule_ref("comp", c["comp"], f"{p}.comp")
            er_list = c.get("entry_rounds") or []
            if er_list:
                alive = 0
                for eri, er in enumerate(er_list):
                    ep = f"{p}.entry_rounds[{eri}]"
                    if not isinstance(er, dict) or not isinstance(er.get("teams"), int):
                        _err(ep, "entry_rounds item must be an object with integer 'teams'")
                        break
                    rt = er["teams"]
                    rn = er.get("new_teams", rt if eri == 0 else 0)
                    if not isinstance(rn, int) or rn < 0 or alive + rn != rt:
                        _err(ep, f"Staggered cup conservation error: alive({alive}) + new_teams({rn}) != teams({rt})")
                        break
                    if rt < 2 or (rt % 2) != 0:
                        _err(ep, f"entry_rounds teams must be even >= 2, got {rt}")
                        break
                    alive = rt // 2
                else:
                    if alive >= 2 and (alive & (alive - 1)) != 0:
                        _err(f"{p}.entry_rounds", f"Remaining {alive} teams after entry_rounds is not a power of 2")
            else:
                ct = c.get("teams", 32)
                if not isinstance(ct, int) or ct < 2:
                    _err(f"{p}.teams", f"Cup teams must be >= 2, got {ct!r}")
                elif (ct & (ct - 1)) != 0:
                    _warn(f"{p}.teams", f"Cup teams={ct} is not a power of 2 (recommended: 8/16/32/64)")
            for dk in ("start_date", "end_date"):
                if c.get(dk) is not None and not _is_valid_iso_date(c[dk]):
                    _err(f"{p}.{dk}", f"Invalid ISO date: {c[dk]!r}")

        for i, sc in enumerate(spec.get("super_cups") or []):
            p = f"$.super_cups[{i}]"
            if not isinstance(sc, dict):
                _err(p, "Super cup entry must be an object")
                continue
            for req in ("comp", "league_comp", "main_cup_comp"):
                if req not in sc:
                    _err(f"{p}.{req}", f"Super cup requires {req!r}")
            if sc.get("date_mmdd") is not None and not _is_valid_mmdd(sc["date_mmdd"]):
                _err(f"{p}.date_mmdd", f"Expected MM-DD format, got {sc['date_mmdd']!r}")

    else:
        if scope == "continent":
            cont = spec.get("continent")
            norm_cont = cont.strip().lower() if isinstance(cont, str) else cont
            if cont is None or norm_cont not in _VALID_CONTINENTS:
                _err("$.continent", f"Invalid or missing continent {cont!r} (expected 1..6 or continent name)")
        tours = spec.get("tournaments") or []
        if not tours:
            _err("$.tournaments", f"{scope} rules require at least one entry in 'tournaments'")
        for i, t in enumerate(tours):
            p = f"$.tournaments[{i}]"
            if not isinstance(t, dict) or "comp" not in t:
                _err(p, "Tournament entry requires 'comp'")
                continue
            _chk_rule_ref("comp", t["comp"], f"{p}.comp")
            teams = t.get("teams", 32)
            groups = t.get("groups", 8)
            fmt = str(t.get("format", "auto")).strip().lower()
            if fmt not in ("auto", "groups_knockout", "knockout", "league_phase", "swiss"):
                _err(f"{p}.format", f"Invalid tournament format {fmt!r} (expected auto/groups_knockout/knockout/league_phase/swiss)")
            if not isinstance(teams, int) or teams < 2:
                _err(f"{p}.teams", f"Tournament teams must be >= 2, got {teams!r}")
            if fmt in ("league_phase", "swiss"):
                lpm = t.get("league_phase_matches", 8)
                dko = t.get("direct_knockout_teams", 8)
                pko = t.get("playoff_knockout_teams", 16)
                if isinstance(teams, int) and (teams < 4 or (teams % 2) != 0):
                    _err(f"{p}.teams", f"League phase / Swiss requires even teams >= 4, got {teams!r}")
                if not isinstance(lpm, int) or lpm < 2 or (lpm % 2) != 0 or (isinstance(teams, int) and lpm >= teams):
                    _err(f"{p}.league_phase_matches", f"league_phase_matches must be an even integer in 2..{teams-2 if isinstance(teams, int) else 'N-2'}, got {lpm!r}")
                if isinstance(dko, int) and isinstance(pko, int):
                    if isinstance(teams, int) and dko + pko > teams:
                        _err(p, f"direct_knockout_teams ({dko}) + playoff_knockout_teams ({pko}) exceeds teams ({teams})")
                    if pko > 0 and (pko % 2) != 0:
                        _err(f"{p}.playoff_knockout_teams", f"playoff_knockout_teams must be even, got {pko!r}")
                    r16 = dko + (pko // 2)
                    if r16 < 2 or (r16 & (r16 - 1)) != 0:
                        _err(p, f"direct_knockout_teams + playoff_knockout_teams//2 = {r16} must be a power of 2 (e.g. 8/16/32)")
            elif isinstance(groups, int) and groups >= 2 and isinstance(teams, int) and teams < groups * 2:
                _err(f"{p}.groups", f"Tournament teams={teams} is too small for {groups} groups (min {groups * 2})")
            for dk in ("start_date", "end_date", "group_end_date"):
                if t.get(dk) is not None and not _is_valid_iso_date(t[dk]):
                    _err(f"{p}.{dk}", f"Invalid ISO date: {t[dk]!r}")

    def _check_raw_override(o, p, require_path=True):
        if not isinstance(o, dict):
            _err(p, "must be an object")
            return
        if "tag" not in o and "op" not in o and len(o) == 1:
            k, v = next(iter(o.items()))
            o = {"tag": k, "value": v}
        op = str(o.get("op", "set")).strip().lower()
        if op not in ("set", "append", "remove", "delete"):
            _err(f"{p}.op", f"Invalid op {op!r}; expected 'set', 'append', 'remove', or 'delete'")
            return
        if require_path:
            path = o.get("path")
            if not isinstance(path, str) or not path:
                _err(f"{p}.path", "must be a non-empty string")
        tag = o.get("tag")
        if op in ("remove", "delete") and tag is None and require_path:
            return
        if op == "append" and tag is None and require_path:
            return
        if not isinstance(tag, str) or not tag:
            _err(f"{p}.tag", "must be a 4-char DBC tag or a known official UI field name")
            return
        if op in ("remove", "delete"):
            try:
                fm27_rules.resolve_rule_field(tag)
            except Exception as e:
                _err(f"{p}.tag", str(e))
            return
        try:
            fm27_rules.encode_raw_rule_field(
                tag, o.get("value"),
                value_type=o.get("value_type") or o.get("type"),
                ref_tag=o.get("ref_tag"),
            )
        except Exception as e:
            _err(p, str(e))

    tr_rules = spec.get("transfer_rules")
    if tr_rules is not None:
        if not isinstance(tr_rules, dict):
            _err("$.transfer_rules", "transfer_rules must be an object")
        else:
            for k in ("transfer_ban_days", "non_eu_players", "loan_players_counted_as_bought"):
                v = tr_rules.get(k)
                if v is not None and (not isinstance(v, int) or isinstance(v, bool) or v < 0):
                    _err(f"$.transfer_rules.{k}", f"must be a non-negative integer, got {v!r}")
            for j, o in enumerate(tr_rules.get("extra_fields", []) or []):
                _check_raw_override(o, f"$.transfer_rules.extra_fields[{j}]", require_path=False)

    ln_rules = spec.get("loan_rules")
    if ln_rules is not None:
        if not isinstance(ln_rules, list):
            _err("$.loan_rules", "loan_rules must be an array of rule objects")
        else:
            for li, lr in enumerate(ln_rules):
                lp = f"$.loan_rules[{li}]"
                if not isinstance(lr, dict):
                    _err(lp, "loan_rules item must be an object")
                    continue
                for j, o in enumerate(lr.get("extra_fields", []) or []):
                    _check_raw_override(o, f"{lp}.extra_fields[{j}]", require_path=False)

    for aci, ac in enumerate(spec.get("advanced_comps", []) or []):
        ap = f"$.advanced_comps[{aci}]"
        if not isinstance(ac, dict) or (ac.get("comp") is None and ac.get("comp_uid") is None):
            _err(ap, "advanced_comps item must be an object with 'comp'")
            continue
        stgs = ac.get("stages") or []
        valid_stage_indices = {int(s.get("index", si)) for si, s in enumerate(stgs) if isinstance(s, dict)}
        for si, stg in enumerate(stgs):
            sp = f"{ap}.stages[{si}]"
            if not isinstance(stg, dict):
                _err(sp, "stage must be an object")
                continue
            st = stg.get("type")
            if st is not None and st not in (0, 1, 2, 3, 8):
                _err(f"{sp}.type", f"stage type must be 0..3 or 8, got {st!r}")
            for rk in ("requirements", "strq"):
                for ri, rq in enumerate(stg.get(rk) or []):
                    if isinstance(rq, dict):
                        sidx_ref = rq.get("stage_index", rq.get("stgi"))
                        if isinstance(sidx_ref, int) and sidx_ref not in valid_stage_indices:
                            _err(f"{sp}.{rk}[{ri}].stage_index", f"unknown stage index {sidx_ref} (valid: {sorted(valid_stage_indices)})")
            for j, o in enumerate(stg.get("extra_fields", []) or []):
                _check_raw_override(o, f"{sp}.extra_fields[{j}]", require_path=False)

    for i, fr in enumerate(spec.get("fixture_rules", []) or []):
        p = f"$.fixture_rules[{i}]"
        if not isinstance(fr, dict):
            _err(p, "Fixture rule must be an object")
            continue
        for k in ("max_subs", "period", "priority"):
            v = fr.get(k)
            if v is not None and (not isinstance(v, int) or isinstance(v, bool)):
                _err(f"{p}.{k}", f"must be an integer, got {v!r}")

    for i, o in enumerate(spec.get("advanced_overrides", []) or []):
        _check_raw_override(o, f"$.advanced_overrides[{i}]")
    for j, o in enumerate(spec.get("root_extra_fields", []) or []):
        _check_raw_override(o, f"$.root_extra_fields[{j}]", require_path=False)
    for sec in ("fixture_rules", "divisions", "cups", "super_cups", "tournaments", "advanced_comps"):
        for i, ent in enumerate(spec.get(sec, []) or []):
            if not isinstance(ent, dict):
                continue
            for j, o in enumerate(ent.get("extra_fields", []) or []):
                _check_raw_override(o, f"$.{sec}[{i}].extra_fields[{j}]", require_path=False)
