#!/usr/bin/env python3
"""Unified CLI entry point for FM27EDITOR.

Provides one-stop commands for:
  - `init`    : Auto-detect local FM27 & Editor 27, extract schemas, and build offline UID SQLite index
  - `doctor`  : Check Python dependencies, game/editor paths, schema & SQLite index status
  - `find`    : Search FM27 players, staff, clubs, nations, competitions, cities, stadiums, awards (EN/ZH)
  - `schema`  : Search official FM27 database & league-rule FourCC fields
  - `build`   : Auto-detect DB patch vs League Rules (or combined!) from JSON spec, build, test, and optionally install
  - `test`    : Run integrated 11-point FM27 Rule Tester + container/binary verification on any .fmf
  - `inspect` : Human-readable inspection of any .fmf patch (both DB changes and league rules)
"""
import argparse
import json
import os
import shutil
import sys

REPO_ROOT = os.path.dirname(os.path.abspath(__file__))
TOOLS_DIR = os.path.join(REPO_ROOT, "tools")
sys.path.insert(0, TOOLS_DIR)

import dbc_codec
import fm27_db_index
import fm27_rules
import fm27_schema
import fmf_decrypt
import fmf_pack

# Windows 控制台常为 GBK；规则报告含箭头等字符，替换不可编码字符而不是崩溃。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass


def cmd_doctor(_args):
    paths = fm27_db_index.detect_fm27_paths()
    print("=== FM27EDITOR Environment Doctor ===")
    core_ok = True
    for dep, mod, required in [
        ("zstandard", "zstandard", True),
        ("pycryptodome", "Crypto.Cipher.AES", True),
        ("mcp (optional)", "mcp", False),
    ]:
        try:
            __import__(mod)
            print(f"  [OK]   Dependency {dep}")
        except ImportError:
            if required:
                core_ok = False
                print(f"  [MISS] Dependency {dep} -> pip install -r requirements.txt")
            else:
                print(f"  [OPT ] Dependency {dep} -> not installed (only needed for mcp_server.py)")

    index_ok = True
    for label, p, required in [
        ("FM27 Game Root", paths["game_root"], True),
        ("FM27 2700_fm DB", paths["db_dir"], True),
        ("Editor 27 Root", paths["editor_root"], True),
        ("FM27 editor data/", paths["editor_data_dir"], False),
        ("DB Schema JSON", fm27_schema.SCHEMA_JSON_PATH, True),
        ("Rules Schema JSON", fm27_rules.RULE_SCHEMA_JSON, True),
        ("Entities SQLite", fm27_db_index.DEFAULT_SQLITE_PATH, True),
        ("FM27Simulator (optional)", fmf_pack.DEFAULT_SIM_EXE, False),
    ]:
        ok = os.path.exists(p)
        if ok:
            print(f"  [OK]   {label:26s}: {p}")
        elif required:
            index_ok = False
            print(f"  [MISS] {label:26s}: {p}")
        else:
            print(f"  [OPT ] {label:26s}: not present (optional, auto-skipped)")

    if core_ok and index_ok:
        print("Status: READY (离线核心工具链与本地索引已全部就绪)")
    elif core_ok:
        print("Status: PARTIAL (核心依赖已就绪；若缺少 Schema/SQLite，请运行 `python fm27.py init`)")
    else:
        print("Status: MISSING DEPS (请先运行 `pip install -r requirements.txt`)")


def cmd_init(args):
    paths = fm27_db_index.detect_fm27_paths()
    ed_root = args.editor_root or paths["editor_root"]
    db_dir = args.db_dir or paths["db_dir"]

    print(f"Editor 27 Root: {ed_root}")
    print(f"FM27 2700_fm  : {db_dir}")

    # 1. Extract official Editor 27 XMLs
    if not args.skip_schema:
        archives = [
            (os.path.join(ed_root, "shared", "data", "editor.fmf"), os.path.join(REPO_ROOT, "work", "schema", "editor")),
            (os.path.join(ed_root, "data", "format.fmf"), os.path.join(REPO_ROOT, "work", "schema", "format")),
            (os.path.join(ed_root, "data", "basic comps.fmf"), os.path.join(REPO_ROOT, "work", "schema", "basic_comps")),
        ]
        for src, dst in archives:
            if not os.path.isfile(src):
                print(f"  [WARN] Not found (skipping): {src}")
                continue
            written = fmf_decrypt.extract_archive(src, dst, flat=False, quiet=True)
            print(f"  [OK]   Extracted {os.path.basename(src)} ({len(written)} files -> {dst})")
        sc = fm27_schema.build_schema()
        print(f"  [OK]   DB Schema indexed: tables={len(sc['tables'])}, enums={len(sc['enums'])}, fields={len(sc['fields'])}")
        rsc = fm27_rules.build_rules_schema()
        print(f"  [OK]   Rules Schema indexed: xmls={rsc['xml_files']}, fields={len(rsc['fields'])}, enums={len(rsc['enums'])}")

    # 2. Build offline entity SQLite index
    if not args.skip_db:
        if not os.path.isdir(db_dir):
            print(f"  [ERR]  FM27 2700_fm database dir not found: {db_dir}")
            sys.exit(1)
        fm27_db_index.build_index(db_dir, fm27_db_index.DEFAULT_SQLITE_PATH)


def cmd_find(args):
    club_uid = fm27_db_index.resolve_uid("club", args.club) if args.club else None
    hits = fm27_db_index.lookup_entity(args.kind, args.query, limit=args.limit, club_uid=club_uid)
    for h in hits:
        if args.kind in ("player", "person", "staff"):
            print(
                f"  uid={h['uid']:10d} | {h['name']:24s} | CA={h['ca']:3d} PA={h['pa']:3d} "
                f"| {h['birth_year']} | {h['club_en'] or h['club_zh'] or '-':20s} | {h['nation_zh'] or h['nation_en'] or '-'}"
            )
        else:
            print(
                f"  uid={h['uid']:10d} | EN={h['name_en']} ({h['short_en']}) | ZH={h['name_zh']} ({h['short_zh']})"
            )
    if not hits:
        print("No matches found.")


def cmd_schema(args):
    q = args.query.lower()
    if args.scope in ("db", "all"):
        sc = fm27_schema.load_schema()
        source = sc.get("by_entity", {}).get(args.entity, []) if args.entity else sc["fields"].values()
        hits = [
            info for info in source
            if q in info["code"].lower() or q in info.get("name", "").lower() or q in info.get("category", "").lower()
        ]
        hits.sort(key=lambda x: (0 if x.get("top_level") else 1, x["code"]))
        print(f"=== Database Fields ({len(hits)} hits) ===")
        for h in hits[:args.limit]:
            tl = "TOP" if h.get("top_level") else "sub"
            print(f"  {h['code']:6s} | {tl:3s} | {h['entity']:14s} | {h['type']:14s} | {h['name']}")
    if args.scope in ("rules", "all") and not args.entity:
        rsc = fm27_rules.load_rules_schema()
        rhits = [
            v for v in rsc["fields"].values()
            if q in v["code"].lower() or q in v["name"].lower() or q in v["source"].lower()
        ]
        for enum_id, values in rsc.get("enums", {}).items():
            for ev_code, ev_name in values.items():
                if q in ev_code.lower() or q in ev_name.lower() or q in enum_id.lower():
                    rhits.append({
                        "code": ev_code,
                        "name": ev_name,
                        "type": "enum",
                        "source": f"enums.xml#{enum_id}",
                    })
        print(f"=== League Rule Fields ({len(rhits)} hits) ===")
        for h in rhits[:args.limit]:
            print(f"  {h['code']:8s} | {h['type']:12s} | {h['source']:36s} | {h['name']}")


def cmd_build(args):
    with open(args.spec_json, encoding="utf-8") as f:
        spec = json.load(f)
    is_rules = any(k in spec for k in ("divisions", "cups", "super_cups", "nation", "scope", "continent", "tournaments"))
    if is_rules:
        res = fm27_rules.build_rules_from_spec(spec, args.out_fmf, mode=args.mode)
        print(
            f"Built rules patch {res['out_path']} ({res['fmf_size']}B, dbc={res['dbc_size']}B, "
            f"divisions={res['divisions']}, cups={res['cups']}, super_cups={res['super_cups']}, changes={res['changes']})"
        )
        if not args.no_test:
            tres = fm27_rules.test_rules(args.out_fmf, run_simulator=not args.no_sim)
            fm27_rules._print_test_report(tres)
            if not tres["ok"]:
                sys.exit(1)
    else:
        res = dbc_codec.build_from_spec(spec, args.out_fmf, mode=args.mode)
        print(
            f"Built DB patch {res['out_path']} ({res['fmf_size']}B, dbc={res['dbc_size']}B, "
            f"aom={res['aom_size']}B, changes={res['changes']})"
        )
        if not args.no_test and not args.no_sim:
            vres = fmf_pack.verify_with_simulator(
                args.out_fmf, expected_raw=res["dbc_bytes"], expected_details=res["aom_bytes"]
            )
            if vres.get("skipped"):
                print(f"  [SKIP] Native simulator verification: {vres['reason']}")
            elif vres.get("ok"):
                print(f"  [OK]   FM27Simulator native verification passed (exit={vres['exit_code']}, raw_match=True)")
            else:
                print(json.dumps(vres, indent=2))
                sys.exit(1)

    if args.install:
        ed_dir = fm27_db_index.detect_fm27_paths()["editor_data_dir"]
        os.makedirs(ed_dir, exist_ok=True)
        dst = os.path.join(ed_dir, os.path.basename(args.out_fmf))
        shutil.copy2(args.out_fmf, dst)
        print(f"Installed to {dst}")


def cmd_test(args):
    bundle = dbc_codec.extract_fmf_docs(args.fmf)
    meta = {f["tag"]: f for f in bundle["dbc"]["meta"]}
    has_rules = bool(meta.get("fles", {}).get("value")) or ("rlgr" in meta)
    if has_rules:
        res = fm27_rules.test_rules(args.fmf, run_simulator=not args.no_sim)
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            fm27_rules._print_test_report(res)
        ok = res["ok"]
    else:
        # DB-only patch verification: lossless round-trip + optional simulator
        raw1 = dbc_codec.encode_dbc_raw(bundle["dbc"])
        doc2 = dbc_codec.parse_dbc_raw(raw1)
        raw2 = dbc_codec.encode_dbc_raw(doc2)
        rt_ok = (raw1 == raw2)
        sim_res = None if args.no_sim else fmf_pack.verify_with_simulator(args.fmf)
        ok = rt_ok and (sim_res is None or sim_res.get("ok"))
        out = {
            "ok": ok,
            "title": bundle["title"],
            "changes": len(bundle["dbc"]["changes"]),
            "lossless_roundtrip": rt_ok,
            "simulator": sim_res,
        }
        if args.json:
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            print(f"=== FM27 DB Patch Test: {'PASS (通过)' if ok else 'FAIL (失败)'} ===")
            print(f"  [OK]   Archive: {bundle['title']} (changes={out['changes']}, lossless_roundtrip={rt_ok})")
            if sim_res:
                if sim_res.get("skipped"):
                    print(f"  [SKIP] FM27Simulator: {sim_res['reason']}")
                else:
                    tag = "[OK]  " if sim_res["ok"] else "[ERR] "
                    print(f"  {tag} FM27Simulator: ok={sim_res['ok']}, exit={sim_res.get('exit_code')}, fmf_open={sim_res.get('fmf_open')}")

    if args.open_editor:
        import subprocess
        ed_dir = fm27_db_index.detect_fm27_paths()["editor_data_dir"]
        os.makedirs(ed_dir, exist_ok=True)
        dst = os.path.join(ed_dir, os.path.basename(args.fmf))
        if os.path.abspath(args.fmf).lower() != os.path.abspath(dst).lower():
            shutil.copy2(args.fmf, dst)
            print(f"Copied to {dst}")
        if os.path.exists(fm27_rules.EDITOR_EXE_PATH):
            subprocess.Popen([fm27_rules.EDITOR_EXE_PATH])
            print("Launched official Editor 27.")
    sys.exit(0 if ok else 1)


def cmd_inspect(args):
    dbc_codec.cmd_inspect(args.fmf, limit=args.limit)
    bundle = dbc_codec.extract_fmf_docs(args.fmf)
    meta = {f["tag"]: f for f in bundle["dbc"]["meta"]}
    if meta.get("fles", {}).get("value") or "rlgr" in meta:
        print("\n--- League / Cup Rules ---")
        fm27_rules.cmd_inspect_rules(args.fmf, max_depth=args.depth, max_items=args.items)


def main():
    ap = argparse.ArgumentParser(prog="fm27", description="FM27EDITOR unified offline patch & league-rules CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("doctor", help="Check local FM27 / Editor 27 paths, dependencies, and index status")

    p_init = sub.add_parser("init", help="Auto-extract official schemas and build offline UID SQLite index")
    p_init.add_argument("--editor-root", default=None)
    p_init.add_argument("--db-dir", default=None)
    p_init.add_argument("--skip-schema", action="store_true")
    p_init.add_argument("--skip-db", action="store_true")

    p_find = sub.add_parser("find", help="Search entities (EN / ZH-CN) -> UID")
    p_find.add_argument("kind", choices=["player", "person", "staff", "club", "nation", "comp", "city", "stadium", "award"])
    p_find.add_argument("query")
    p_find.add_argument("--club", default=None)
    p_find.add_argument("--limit", type=int, default=10)

    p_sc = sub.add_parser("schema", help="Search official DB and league-rule FourCC fields")
    p_sc.add_argument("query")
    p_sc.add_argument("--scope", default="all", choices=["all", "db", "rules"])
    p_sc.add_argument("--entity", default=None)
    p_sc.add_argument("--limit", type=int, default=25)

    p_bld = sub.add_parser("build", help="Build DB patch or League Rules .fmf from JSON spec")
    p_bld.add_argument("spec_json")
    p_bld.add_argument("out_fmf")
    p_bld.add_argument("--mode", default="afe0", choices=["afe0", "afe3", "fmf0", "fmf3"])
    p_bld.add_argument("--no-test", action="store_true", help="Skip automatic post-build test")
    p_bld.add_argument("--no-sim", action="store_true", help="Skip optional FM27Simulator native check")
    p_bld.add_argument("--install", action="store_true", help="Also copy built .fmf into FM27 editor data/")

    p_tst = sub.add_parser("test", help="Test any .fmf patch (DB lossless check or 11-point League Rule Tester)")
    p_tst.add_argument("fmf")
    p_tst.add_argument("--no-sim", action="store_true")
    p_tst.add_argument("--json", action="store_true")
    p_tst.add_argument("--open-editor", action="store_true")

    p_ins = sub.add_parser("inspect", help="Inspect changes and rules inside any .fmf")
    p_ins.add_argument("fmf")
    p_ins.add_argument("--limit", type=int, default=30)
    p_ins.add_argument("--depth", type=int, default=3)
    p_ins.add_argument("--items", type=int, default=4)

    args = ap.parse_args()
    try:
        {
            "doctor": cmd_doctor,
            "init": cmd_init,
            "find": cmd_find,
            "schema": cmd_schema,
            "build": cmd_build,
            "test": cmd_test,
            "inspect": cmd_inspect,
        }[args.cmd](args)
    except (FileNotFoundError, ValueError) as e:
        print(f"fm27: error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
