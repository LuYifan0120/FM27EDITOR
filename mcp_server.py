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
from typing import Any, Dict, Optional

REPO_ROOT = os.path.dirname(os.path.abspath(__file__))
TOOLS_DIR = os.path.join(REPO_ROOT, "tools")
SCHEMAS_DIR = os.path.join(REPO_ROOT, "schemas")
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import dbc_codec
import fm27_db_index
import fm27_rules
import fm27_schema
import fmf_pack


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

    checks = {
        "game_root": {"path": paths["game_root"], "exists": os.path.exists(paths["game_root"])},
        "db_dir": {"path": paths["db_dir"], "exists": os.path.exists(paths["db_dir"])},
        "editor_root": {"path": paths["editor_root"], "exists": os.path.exists(paths["editor_root"])},
        "editor_data_dir": {"path": paths["editor_data_dir"], "exists": os.path.exists(paths["editor_data_dir"])},
        "db_schema_json": {"path": fm27_schema.SCHEMA_JSON_PATH, "exists": os.path.exists(fm27_schema.SCHEMA_JSON_PATH)},
        "rules_schema_json": {"path": fm27_rules.RULE_SCHEMA_JSON, "exists": os.path.exists(fm27_rules.RULE_SCHEMA_JSON)},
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
            matched = [v for v in evals if q in str(v).lower() or q in ek.lower()]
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


def tool_build_fmf(
    out_fmf: str,
    spec: Optional[Dict[str, Any]] = None,
    spec_path: Optional[str] = None,
    mode: str = "afe0",
    run_test: bool = True,
    run_simulator: bool = False,
    install: bool = False,
) -> Dict[str, Any]:
    """Build a DB patch or League/Cup/Continental/International rules .fmf from a spec dict or JSON file."""
    if spec is None and spec_path is None:
        return {"ok": False, "error": "Provide either `spec` (dict) or `spec_path` (path to JSON file)."}
    if spec is None:
        with open(spec_path, encoding="utf-8") as f:
            spec = json.load(f)

    is_rules = any(k in spec for k in ("divisions", "cups", "super_cups", "nation", "scope", "continent", "tournaments"))
    if is_rules:
        res = fm27_rules.build_rules_from_spec(spec, out_fmf, mode=mode)
    else:
        res = dbc_codec.build_from_spec(spec, out_fmf, mode=mode)

    # Strip raw bytes from JSON response
    summary = {k: v for k, v in res.items() if not isinstance(v, (bytes, bytearray))}
    summary["kind"] = "rules" if is_rules else "db_patch"

    test_report = None
    if run_test:
        test_report = tool_test_fmf(out_fmf, run_simulator=run_simulator)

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


def tool_test_fmf(fmf_path: str, run_simulator: bool = False) -> Dict[str, Any]:
    """Run the 11-point FM27 Rule Tester (for rules files) or lossless round-trip verification (for DB patches)."""
    bundle = dbc_codec.extract_fmf_docs(fmf_path)
    meta = {f["tag"]: f for f in bundle["dbc"]["meta"]}
    has_rules = bool(meta.get("fles", {}).get("value")) or ("rlgr" in meta)
    if has_rules:
        return fm27_rules.test_rules(fmf_path, run_simulator=run_simulator)

    raw1 = dbc_codec.encode_dbc_raw(bundle["dbc"])
    raw2 = dbc_codec.encode_dbc_raw(dbc_codec.parse_dbc_raw(raw1))
    rt_ok = (raw1 == raw2)
    sim_res = fmf_pack.verify_with_simulator(fmf_path) if run_simulator else None
    return {
        "ok": rt_ok and (sim_res is None or bool(sim_res.get("ok"))),
        "title": bundle["title"],
        "changes": len(bundle["dbc"]["changes"]),
        "lossless_roundtrip": rt_ok,
        "simulator": sim_res,
    }


def tool_inspect_fmf(fmf_path: str, limit: int = 30) -> Dict[str, Any]:
    """Inspect metadata, summary of DB changes, and rule files inside any .fmf archive."""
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
        "fles_count": len(fles),
        "rule_files": rule_files,
    }


def tool_roundtrip_json(action: str, src_path: str, out_path: str, mode: str = "afe0") -> Dict[str, Any]:
    """Losslessly export a .fmf to JSON (`action='export'`) or pack a JSON back to .fmf (`action='import'`)."""
    if action == "export":
        bundle = dbc_codec.extract_fmf_docs(src_path)
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(bundle, f, ensure_ascii=False, indent=2)
        return {"ok": True, "action": "export", "out_path": out_path, "changes": len(bundle["dbc"]["changes"])}
    if action == "import":
        with open(src_path, encoding="utf-8") as f:
            bundle = json.load(f)
        res = dbc_codec.pack_from_lossless_json(bundle, out_path, mode=mode)
        summary = {k: v for k, v in res.items() if not isinstance(v, (bytes, bytearray))}
        return {"ok": True, "action": "import", **summary}
    return {"ok": False, "error": f"Unsupported action {action!r}; expected 'export' or 'import'"}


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
    mcp.tool(name="fm27_search_schema")(tool_search_schema)
    mcp.tool(name="fm27_get_json_schema")(tool_get_json_schema)
    mcp.tool(name="fm27_build_fmf")(tool_build_fmf)
    mcp.tool(name="fm27_test_fmf")(tool_test_fmf)
    mcp.tool(name="fm27_inspect_fmf")(tool_inspect_fmf)
    mcp.tool(name="fm27_roundtrip_json")(tool_roundtrip_json)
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
