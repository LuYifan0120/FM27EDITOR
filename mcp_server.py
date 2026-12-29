#!/usr/bin/env python3
"""Lightweight MCP Server for FM27EDITOR.

Exposes the full FM27EDITOR offline toolchain (entity lookup, official schema search,
JSON Schema retrieval, DB/league/continental/international .fmf builder, 11-point rule
tester, inspector, and lossless JSON export/import) to any MCP-compatible AI client
(Claude Desktop, Claude Code, Cursor, Windsurf, Cherry Studio, Antigravity, etc.).

Design:
  - All core handlers (`tool_*`) are pure Python functions with zero dependency on the
    `mcp` SDK, so they can be imported and unit-tested directly anywhere.
  - The optional `mcp` package (`pip install mcp`) is only imported when running the
    server entrypoint (`python mcp_server.py`).
"""
import argparse
import json
import os
import shutil
import sys
from typing import Any, Dict, Optional, Union

REPO_ROOT = os.path.dirname(os.path.abspath(__file__))
TOOLS_DIR = os.path.join(REPO_ROOT, "tools")
SCHEMAS_DIR = os.path.join(REPO_ROOT, "schemas")
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import dbc_codec
import fm27_db_index
import fm27_db_verify
import fm27_editor_verify
import fm27_rca
import fm27_rules
import fm27_schema
import fm27_validate
import fmf_pack
import fmf_shortlist


# ---------------------------------------------------------------------------
# Pure Python Tool Handlers (MCP-SDK-independent & directly testable)
# ---------------------------------------------------------------------------

def tool_doctor() -> Dict[str, Any]:
    """Check Python dependencies, local FM27/Editor 27 paths, schemas, and SQLite index."""
    paths = fm27_db_index.detect_fm27_paths()
    deps = {}
    for name, mod in [("zstandard", "zstandard"), ("pycryptodome", "Crypto.Cipher.AES"), ("mcp", "mcp")]:
        try:
            __import__(mod)
            deps[name] = True
        except ImportError:
            deps[name] = False

    db_schema_exists = os.path.isfile(fm27_schema.SCHEMA_JSON_PATH)
    rules_schema_exists = os.path.isfile(fm27_rules.RULE_SCHEMA_JSON)
    checks = {
        "game_root": {"path": paths["game_root"], "exists": os.path.exists(paths["game_root"])},
        "db_dir": {"path": paths["db_dir"], "exists": os.path.exists(paths["db_dir"])},
        "editor_root": {"path": paths["editor_root"], "exists": os.path.exists(paths["editor_root"])},
        "editor_data_dir": {"path": paths["editor_data_dir"], "exists": os.path.exists(paths["editor_data_dir"])},
        "db_schema_json": {
            "path": fm27_schema.SCHEMA_JSON_PATH,
            "exists": db_schema_exists,
            "populated": db_schema_exists and fm27_schema.is_full_schema(fm27_schema.load_schema()),
        },
        "rules_schema_json": {
            "path": fm27_rules.RULE_SCHEMA_JSON,
            "exists": rules_schema_exists,
            "populated": rules_schema_exists and fm27_rules.is_full_rules_schema(fm27_rules.load_rules_schema()),
        },
        "entities_sqlite": {"path": fm27_db_index.DEFAULT_SQLITE_PATH, "exists": os.path.exists(fm27_db_index.DEFAULT_SQLITE_PATH)},
    }
    return {
        "ok": deps["zstandard"] and deps["pycryptodome"],
        "dependencies": deps,
        "paths": checks,
    }


def tool_find(kind: str, query: str, club: Optional[str] = None, limit: int = 10) -> Dict[str, Any]:
    """Search FM27 entities (EN/ZH) -> UID.

    kind: player | person | staff | club | nation | comp | city | stadium | award
    """
    valid_kinds = ("player", "person", "staff", "club", "nation", "comp", "city", "stadium", "award")
    if kind not in valid_kinds:
        return {"ok": False, "error": f"Unsupported kind {kind!r}; expected one of {valid_kinds}"}
    club_uid = fm27_db_index.resolve_uid("club", club) if club else None
    hits = fm27_db_index.lookup_entity(kind, query, limit=max(1, min(limit, 50)), club_uid=club_uid)
    return {"ok": True, "kind": kind, "query": query, "count": len(hits), "results": hits}


def tool_club_squad(club: str, include_staff: bool = False, limit: int = 80) -> Dict[str, Any]:
    """List players (and optionally staff) contracted to a club from the local 2700_fm SQLite index."""
    res = fm27_db_index.list_club_squad(club, include_staff=include_staff, limit=max(1, min(limit, 200)))
    return {"ok": True, **res}


def tool_entity_info(kind: str, target: Any) -> Dict[str, Any]:
    """Retrieve full SQLite record details for an entity/person by UID or name."""
    valid_kinds = ("player", "person", "staff", "club", "nation", "comp", "city", "stadium", "award")
    if kind not in valid_kinds:
        return {"ok": False, "error": f"Unsupported kind {kind!r}; expected one of {valid_kinds}"}
    uid = fm27_db_index.resolve_uid(kind, target)
    detail = fm27_db_index.get_entity_detail(kind, uid)
    if not detail:
        return {"ok": False, "error": f"No {kind} found for uid={uid}"}
    return {"ok": True, "entity": detail}


def tool_merge_db_fmf(
    inputs: list,
    out_fmf: str,
    title: str,
    author: str = "FM27AI",
    description: Optional[str] = None,
    mode: str = "afe0",
    dedupe: bool = False,
    run_test: bool = True,
    check_db_uids: bool = True,
) -> Dict[str, Any]:
    """Losslessly merge multiple DB-only .fmf patches into a single .fmf and run the 11-point DB verifier."""
    res = dbc_codec.merge_db_fmf(
        inputs, out_fmf, title=title, author=author, description=description or title,
        mode=mode, dedupe=dedupe,
    )
    summary = {k: v for k, v in res.items() if not isinstance(v, (bytes, bytearray))}
    test_report = (
        fm27_db_verify.verify_db_patch(out_fmf, check_db_uids=check_db_uids, run_simulator=False)
        if run_test else None
    )
    return {
        "ok": True if test_report is None else bool(test_report.get("ok")),
        "merge": summary,
        "test": test_report,
    }


def tool_diff_db_fmf(fmf_a: str, fmf_b: str, resolve_names: bool = True) -> Dict[str, Any]:
    """Compare two DB `.fmf` patches at the semantic field/change level."""
    return dbc_codec.diff_db_fmf(fmf_a, fmf_b, resolve_names=resolve_names)


def tool_search_schema(query: str, scope: str = "all", entity: Optional[str] = None, limit: int = 25) -> Dict[str, Any]:
    """Search official FM27 database FourCC fields (`scope='db'`) and league-rule fields (`scope='rules'`)."""
    q = query.lower()
    cap = max(1, min(limit, 100))
    out: Dict[str, Any] = {"ok": True, "query": query}

    if scope in ("db", "all"):
        sc = fm27_schema.load_schema()
        source = sc.get("by_entity", {}).get(entity, []) if entity else sc["fields"].values()
        hits = [
            {
                "code": info["code"],
                "top_level": bool(info.get("top_level")),
                "entity": info.get("entity", ""),
                "type": info.get("type", ""),
                "name": info.get("name", ""),
            }
            for info in source
            if q in info["code"].lower() or q in info.get("name", "").lower() or q in info.get("category", "").lower()
        ]
        hits.sort(key=lambda x: (0 if x["top_level"] else 1, x["code"]))
        out["db_fields"] = hits[:cap]
        out["db_total"] = len(hits)

    if scope in ("rules", "all") and not entity:
        rsc = fm27_rules.load_rules_schema()
        rhits = [
            {
                "code": v["code"],
                "type": v["type"],
                "source": v["source"],
                "name": v["name"],
            }
            for v in rsc["fields"].values()
            if q in v["code"].lower() or q in v["name"].lower() or q in v["source"].lower()
        ]
        out["rule_fields"] = rhits[:cap]
        out["rule_total"] = len(rhits)
        ehits = []
        for ek, evals in rsc.get("enums", {}).items():
            if isinstance(evals, dict):
                matched = [
                    {"code": ev_code, "name": ev_name}
                    for ev_code, ev_name in evals.items()
                    if q in str(ev_code).lower() or q in str(ev_name).lower() or q in ek.lower()
                ]
            else:
                matched = [
                    {"code": str(v), "name": ""}
                    for v in evals
                    if q in str(v).lower() or q in ek.lower()
                ]
            if matched:
                ehits.append({"enum": ek, "matches": matched[:10]})
        out["rule_enums"] = ehits[:cap]
        out["rule_enum_total"] = len(ehits)

    return out


def tool_get_json_schema(kind: str = "db_patch") -> Dict[str, Any]:
    """Return the official JSON Schema for `db_patch` or `league_rules`."""
    mapping = {
        "db_patch": os.path.join(SCHEMAS_DIR, "db_patch.schema.json"),
        "league_rules": os.path.join(SCHEMAS_DIR, "league_rules.schema.json"),
    }
    if kind not in mapping:
        return {"ok": False, "error": f"Unknown schema kind {kind!r}; expected 'db_patch' or 'league_rules'"}
    path = mapping[kind]
    with open(path, encoding="utf-8") as f:
        schema = json.load(f)
    return {"ok": True, "kind": kind, "path": path, "schema": schema}


def tool_validate_spec(
    spec: Optional[Dict[str, Any]] = None,
    spec_path: Optional[str] = None,
    check_db: bool = True,
) -> Dict[str, Any]:
    """Pre-build validate a DB patch or league/cup/tournament rules spec dict or JSON file."""
    if spec is None and spec_path is None:
        return {"ok": False, "error": "Provide either `spec` (dict) or `spec_path` (path to JSON file)."}
    if spec is None:
        with open(spec_path, encoding="utf-8") as f:
            spec = json.load(f)
    return fm27_validate.validate_spec(spec, check_db=check_db)


def tool_build_fmf(
    out_fmf: str,
    spec: Optional[Dict[str, Any]] = None,
    spec_path: Optional[str] = None,
    mode: str = "afe0",
    run_test: bool = True,
    run_simulator: bool = False,
    check_db_uids: bool = True,
    install: bool = False,
) -> Dict[str, Any]:
    """Build a DB patch or League/Cup/Continental/International rules .fmf from a spec dict or JSON file."""
    if spec is None and spec_path is None:
        return {"ok": False, "error": "Provide either `spec` (dict) or `spec_path` (path to JSON file)."}
    if spec is None:
        with open(spec_path, encoding="utf-8") as f:
            spec = json.load(f)

    if run_test:
        pre_val = fm27_validate.validate_spec(spec, check_db=check_db_uids)
        if not pre_val["ok"]:
            return {
                "ok": False,
                "error": "Spec validation failed before build; fix errors and retry.",
                "validation": pre_val,
            }

    is_rules = fm27_validate.detect_spec_kind(spec) == "rules"
    if is_rules:
        res = fm27_rules.build_rules_from_spec(spec, out_fmf, mode=mode)
    else:
        res = dbc_codec.build_from_spec(spec, out_fmf, mode=mode)

    # Strip raw bytes from JSON response
    summary = {k: v for k, v in res.items() if not isinstance(v, (bytes, bytearray))}
    summary["kind"] = "rules" if is_rules else "db_patch"

    test_report = None
    if run_test:
        test_report = tool_test_fmf(out_fmf, run_simulator=run_simulator, check_db_uids=check_db_uids)

    installed_path = None
    if install and (test_report is None or test_report.get("ok")):
        ed_dir = fm27_db_index.detect_fm27_paths()["editor_data_dir"]
        os.makedirs(ed_dir, exist_ok=True)
        installed_path = os.path.join(ed_dir, os.path.basename(out_fmf))
        if os.path.abspath(out_fmf).lower() != os.path.abspath(installed_path).lower():
            shutil.copy2(out_fmf, installed_path)

    return {
        "ok": True if test_report is None else bool(test_report.get("ok")),
        "build": summary,
        "test": test_report,
        "installed_path": installed_path,
    }


def tool_test_fmf(fmf_path: str, run_simulator: bool = False, check_db_uids: bool = True) -> Dict[str, Any]:
    """Run the 11-point FM27 Rule Tester (for rules files) or 10-point DB Patch Verifier (for DB patches)."""
    bundle = dbc_codec.extract_fmf_docs(fmf_path)
    meta = {f["tag"]: f for f in bundle["dbc"]["meta"]}
    has_rules = bool(meta.get("fles", {}).get("value")) or any(k in meta for k in ("rlgr", "ctrl", "inrl"))
    if has_rules:
        res = fm27_rules.test_rules(fmf_path, run_simulator=run_simulator)
        if bundle["dbc"].get("changes"):
            db_res = fm27_db_verify.verify_db_patch(
                fmf_path, check_db_uids=check_db_uids, run_simulator=False
            )
            res["db_verify"] = db_res
            res["ok"] = bool(res["ok"] and db_res["ok"])
        return res

    return fm27_db_verify.verify_db_patch(
        fmf_path, check_db_uids=check_db_uids, run_simulator=run_simulator
    )


def tool_re_verify_fmf(
    fmf_path: str,
    timeout: int = 180,
    run_rules_test: bool = True,
    skip_offline: bool = False,
    force: bool = False,
    verify_values: bool = False,
    baseline_fmf: Optional[str] = None,
) -> Dict[str, Any]:
    """Load an .fmf in official Editor 27 via pure in-process RE, run Test Rules, and optionally verify every saved value."""
    import fm27_editor_re_verify

    expected_values = None
    if verify_values:
        manifest_path = fmf_path + ".values.json"
        if os.path.isfile(manifest_path):
            with open(manifest_path, "r", encoding="utf-8") as mf:
                expected_values = json.load(mf).get("values")

    if baseline_fmf:
        return fm27_editor_re_verify.verify_with_baseline_diff(
            fmf_path,
            baseline_fmf,
            timeout=timeout,
            force=force,
            save_after_load=verify_values,
            expected_values=expected_values,
        )
    else:
        return fm27_editor_re_verify.verify_with_editor_re(
            fmf_path,
            timeout=timeout,
            run_rules_test=run_rules_test,
            skip_offline=skip_offline,
            force=force,
            save_after_load=verify_values,
            expected_values=expected_values,
        )


def tool_inspect_fmf(fmf_path: str, limit: int = 30) -> Dict[str, Any]:
    """Inspect metadata and a bounded summary of any DB, rules, or shortlist .fmf."""
    if fmf_shortlist.is_shortlist_fmf(fmf_path):
        return fmf_shortlist.inspect_shortlist_fmf(fmf_path, limit=limit)
    bundle = dbc_codec.extract_fmf_docs(fmf_path)
    dbc = bundle["dbc"]
    meta = {f["tag"]: f for f in dbc["meta"]}
    fles = meta.get("fles", {}).get("value", [])

    sample_changes = []
    for ch in dbc["changes"][:max(0, min(limit, 100))]:
        cm = {f["tag"]: f["value"] for f in ch}
        prty = cm.get("prty")
        prty_str = prty.to_bytes(4, "big").decode("latin1") if isinstance(prty, int) and 0 < prty < 0x100000000 else str(prty)
        sample_changes.append({
            "dtty": cm.get("dtty"),
            "duni": cm.get("duni"),
            "prty": prty_str,
            "nwvl": cm.get("nwvl"),
        })

    rule_files = []
    for idx, fitem in enumerate(fles):
        fm = {f["tag"]: f for f in fitem["value"]}
        rule_files.append({
            "index": idx,
            "ftye": fm.get("ftye", {}).get("value"),
            "type": fm.get("type", {}).get("value"),
            "comp_uid": fm27_rules._extract_uid(fm.get("comp")),
            "level": fm.get("levl", {}).get("value"),
            "inactive": bool(fm.get("inac", {}).get("value", False)),
            "stages": len(fm.get("stgs", {}).get("value", [])),
        })

    return {
        "ok": True,
        "title": bundle["title"],
        "author": bundle["aom"].get("author", ""),
        "total_changes": len(dbc["changes"]),
        "sample_changes": sample_changes,
        "has_rlgr": "rlgr" in meta,
        "has_ctrl": "ctrl" in meta,
        "has_inrl": "inrl" in meta,
        "fles_count": len(fles),
        "rule_files": rule_files,
    }


def tool_roundtrip_json(action: str, src_path: str, out_path: str, mode: str = "afe0") -> Dict[str, Any]:
    """Losslessly export a .fmf to JSON (`action='export'`) or pack a JSON back to .fmf (`action='import'`)."""
    if action == "export":
        if fmf_shortlist.is_shortlist_fmf(src_path):
            bundle = fmf_shortlist.extract_shortlist_fmf(src_path)
            summary = {"kind": "shortlist", "players": len(bundle["slf"]["uids"])}
        else:
            bundle = dbc_codec.extract_fmf_docs(src_path)
            summary = {"changes": len(bundle["dbc"]["changes"])}
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(bundle, f, ensure_ascii=False, indent=2)
        return {"ok": True, "action": "export", "out_path": out_path, **summary}
    if action == "import":
        with open(src_path, encoding="utf-8") as f:
            bundle = json.load(f)
        if fmf_shortlist.is_shortlist_bundle(bundle):
            res = fmf_shortlist.pack_shortlist_fmf(bundle, out_path, mode=mode)
        else:
            res = dbc_codec.pack_from_lossless_json(bundle, out_path, mode=mode)
        summary = {k: v for k, v in res.items() if not isinstance(v, (bytes, bytearray))}
        return {"ok": True, "action": "import", **summary}
    return {"ok": False, "error": f"Unsupported action {action!r}; expected 'export' or 'import'"}


def tool_official_comp(query: str, mode: str = "search", limit: int = 20) -> Dict[str, Any]:
    """Search or inspect official SI FM27 competition rules (`sicomps/comps.dbc`) or `basic_comps` baselines.

    `mode`: `'search'` (filenames), `'inspect'` (decode first match), or `'baseline'` (nation team counts).
    """
    if mode == "baseline":
        return fm27_editor_verify.get_nation_baseline(query)
    if mode == "inspect":
        return fm27_editor_verify.inspect_official_comp(query)
    return fm27_editor_verify.search_official_comps(query, limit=limit)


def tool_rule_preset(name: str = None) -> Dict[str, Any]:
    """List available league/advanced rule presets (`name=None`) or return a ready-to-build JSON spec."""
    if not name:
        return {"ok": True, "presets": fm27_editor_verify.list_presets()}
    try:
        return {"ok": True, "name": name, "spec": fm27_editor_verify.generate_preset(name)}
    except ValueError as e:
        return {"ok": False, "error": str(e)}


def tool_calculate_rca(
    kind: str = "player",
    person: Optional[Union[int, str]] = None,
    positions: Optional[Dict[str, int]] = None,
    attributes: Optional[Dict[str, int]] = None,
    position: Optional[str] = None,
    roles: Optional[Dict[str, int]] = None,
    role: Optional[str] = None,
    ca: Optional[int] = None,
    left_foot: Optional[int] = None,
    right_foot: Optional[int] = None,
    scale: str = "20",
    default_attr: int = 1,
    ignore_missing: bool = False,
    fmf_path: Optional[str] = None,
    db_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """Calculate exact FM27 Player ERCL or Staff NRCA, best position/role fit, and CA delta.

    Pass ``person`` (EN/ZH name or UID) to evaluate a real player/staff from local ``2700_fm/people_db.dat``
    (optionally overlaid with ``positions``/``roles``/``attributes``/``ca``), ``fmf_path`` to inspect
    an ``.fmf`` patch (automatically overlaid on ``2700_fm``), or explicit ``positions``/``roles`` & ``attributes``.
    """
    try:
        if fmf_path:
            return fm27_rca.calculate_fmf_players_rca(
                fmf_path,
                default_attr=default_attr if default_attr != 1 else 10,
                ignore_missing=ignore_missing,
                db_dir=db_dir,
            )
        if person is not None:
            ov = {
                k: v for k, v in {
                    "positions": positions, "roles": roles, "attributes": attributes,
                    "ca": ca, "left_foot": left_foot, "right_foot": right_foot,
                }.items() if v is not None
            }
            return fm27_rca.calculate_db_person_rca(
                person,
                kind="staff" if (kind == "staff" or roles is not None or role is not None) else "person",
                position=position,
                role=role,
                overrides=ov or None,
                db_dir=db_dir,
            )
        if kind == "staff" or roles is not None or role is not None:
            return fm27_rca.calculate_staff_rca(
                roles=roles,
                attributes=attributes,
                role=role,
                ca=ca,
                scale=scale,
                default_attr=default_attr,
                ignore_missing=ignore_missing,
            )
        return fm27_rca.calculate_player_rca(
            positions=positions,
            attributes=attributes,
            position=position,
            ca=ca,
            left_foot=left_foot,
            right_foot=right_foot,
            scale=scale,
            default_attr=default_attr,
            ignore_missing=ignore_missing,
        )
    except (FileNotFoundError, ValueError) as e:
        return {"ok": False, "error": str(e)}


# ---------------------------------------------------------------------------
# Optional MCP Server Binding (only imported when launched as an MCP server)
# ---------------------------------------------------------------------------

def create_mcp_server():
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError as exc:
        raise RuntimeError(
            "Optional package `mcp` is not installed. Run `pip install mcp` to launch the MCP server, "
            "or use `python fm27.py ...` CLI directly without installing `mcp`."
        ) from exc

    mcp = FastMCP("fm27-editor")
    mcp.tool(name="fm27_doctor")(tool_doctor)
    mcp.tool(name="fm27_find")(tool_find)
    mcp.tool(name="fm27_club_squad")(tool_club_squad)
    mcp.tool(name="fm27_entity_info")(tool_entity_info)
    mcp.tool(name="fm27_search_schema")(tool_search_schema)
    mcp.tool(name="fm27_get_json_schema")(tool_get_json_schema)
    mcp.tool(name="fm27_validate_spec")(tool_validate_spec)
    mcp.tool(name="fm27_build_fmf")(tool_build_fmf)
    mcp.tool(name="fm27_merge_db_fmf")(tool_merge_db_fmf)
    mcp.tool(name="fm27_diff_db_fmf")(tool_diff_db_fmf)
    mcp.tool(name="fm27_test_fmf")(tool_test_fmf)
    mcp.tool(name="fm27_re_verify_fmf")(tool_re_verify_fmf)
    mcp.tool(name="fm27_inspect_fmf")(tool_inspect_fmf)
    mcp.tool(name="fm27_roundtrip_json")(tool_roundtrip_json)
    mcp.tool(name="fm27_official_comp")(tool_official_comp)
    mcp.tool(name="fm27_rule_preset")(tool_rule_preset)
    mcp.tool(name="fm27_calculate_rca")(tool_calculate_rca)
    return mcp


def main():
    ap = argparse.ArgumentParser(description="FM27EDITOR MCP Server")
    ap.add_argument("--transport", default="stdio", choices=["stdio", "sse", "streamable-http"])
    args = ap.parse_args()
    try:
        server = create_mcp_server()
    except RuntimeError as e:
        print(str(e), file=sys.stderr)
        sys.exit(1)
    server.run(transport=args.transport)


if __name__ == "__main__":
    main()
