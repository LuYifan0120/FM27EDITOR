#!/usr/bin/env python3
"""Unified CLI entry point for FM27EDITOR.

Provides one-stop commands for:
  - `init`    : Auto-detect local FM27 & Editor 27, extract schemas, and build offline UID SQLite index
  - `doctor`  : Check Python dependencies, game/editor paths, schema & SQLite index status
  - `find`    : Search FM27 players, staff, clubs, nations, competitions, cities, stadiums, awards (EN/ZH)
  - `schema`  : Search official FM27 database & league-rule FourCC fields
  - `build`   : Auto-detect DB patch vs League Rules (or combined!) from JSON spec, build, test, and optionally install
  - `test`    : Run integrated 11-point FM27 Rule Tester + container/binary verification on any .fmf
  - `rca`     : Calculate exact FM27 Player ERCL & Staff NRCA (attributes JSON or .fmf)
  - `inspect` : Human-readable inspection of any .fmf patch (both DB changes and league rules)
  - `ltc`     : Inspect / validate an official FM27 .ltc language catalogue
  - `editor-cli`: Drive official Editor 27 with any of its 79 built-in CLI options
  - `jsb`     : Decode / round-trip FM27 .jsb binary JSON resource files
  - `parity`  : Audit implemented headless feature parity against official Editor data
  - `dat`     : Inspect / extract an official FM27 .dat container (tad./tadc/summary)
  - `editor-events`: List / search recovered Editor 27 4CC event dispatcher tables
"""
import argparse
import json
import os
import shutil
import sys
import tempfile

REPO_ROOT = os.path.dirname(os.path.abspath(__file__))
TOOLS_DIR = os.path.join(REPO_ROOT, "tools")
sys.path.insert(0, TOOLS_DIR)

import dbc_codec
import fm27_db_index
import fm27_db_verify
import fm27_editor_cli
import fm27_editor_events
import fm27_editor_verify
import fm27_parity
import fm27_rca
import fm27_rules
import fm27_schema
import fm27_validate
import fmf_decrypt
import fmf_pack
import fmf_shortlist
import jsb_codec
import ltc_codec
import tad_codec

# Windows 控制台常为 GBK；规则报告含箭头等字符，替换不可编码字符而不是崩溃。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass


def _print_json(obj):
    print(json.dumps(obj, ensure_ascii=True, indent=2))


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

    db_schema_populated = (
        os.path.isfile(fm27_schema.SCHEMA_JSON_PATH)
        and fm27_schema.is_full_schema(fm27_schema.load_schema())
    )
    rules_schema_populated = (
        os.path.isfile(fm27_rules.RULE_SCHEMA_JSON)
        and fm27_rules.is_full_rules_schema(fm27_rules.load_rules_schema())
    )

    index_ok = True
    for label, p, ok, required, opt_hint in [
        ("FM27 Game Root", paths["game_root"], os.path.exists(paths["game_root"]), True, None),
        ("FM27 2700_fm DB", paths["db_dir"], os.path.exists(paths["db_dir"]), True, None),
        ("Editor 27 Root (optional)", paths["editor_root"], os.path.exists(paths["editor_root"]), False, "only needed for full XML schema search; core tables are built-in"),
        ("FM27 editor data/", paths["editor_data_dir"], os.path.exists(paths["editor_data_dir"]), False, "optional, auto-created on --install"),
        ("DB Schema JSON (optional)", fm27_schema.SCHEMA_JSON_PATH, db_schema_populated, False, "built-in core tables active; install Editor 27 for 2187-field search"),
        ("Rules Schema JSON (opt)", fm27_rules.RULE_SCHEMA_JSON, rules_schema_populated, False, "only needed for `fm27.py schema --scope rules`"),
        ("Entities SQLite", fm27_db_index.DEFAULT_SQLITE_PATH, os.path.exists(fm27_db_index.DEFAULT_SQLITE_PATH), True, None),
        ("FM27Simulator (optional)", fmf_pack.DEFAULT_SIM_EXE, os.path.exists(fmf_pack.DEFAULT_SIM_EXE), False, "optional, auto-skipped"),
    ]:
        if ok:
            print(f"  [OK]   {label:26s}: {p}")
        elif required:
            index_ok = False
            print(f"  [MISS] {label:26s}: {p}")
        else:
            print(f"  [OPT ] {label:26s}: not present ({opt_hint})")

    if core_ok and index_ok:
        print("Status: READY (离线核心工具链与本地索引已全部就绪)")
    elif core_ok:
        print("Status: PARTIAL (核心依赖已就绪；若缺少实体索引，请运行 `python fm27.py init`)")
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
        extracted_any = False
        for src, dst in archives:
            if not os.path.isfile(src):
                print(f"  [WARN] Not found (skipping): {src}")
                continue
            written = fmf_decrypt.extract_archive(src, dst, flat=False, quiet=True)
            extracted_any = True
            print(f"  [OK]   Extracted {os.path.basename(src)} ({len(written)} files -> {dst})")
        if extracted_any or fm27_schema.has_extracted_xmls():
            sc = fm27_schema.build_schema()
            print(f"  [OK]   DB Schema indexed: tables={len(sc['tables'])}, enums={len(sc['enums'])}, fields={len(sc['fields'])}")
        else:
            print("  [SKIP] Editor 27 DB XMLs not found; using built-in core FM27 table definitions.")
        if extracted_any or fm27_rules.has_extracted_rule_xmls():
            rsc = fm27_rules.build_rules_schema()
            print(f"  [OK]   Rules Schema indexed: xmls={rsc['xml_files']}, fields={len(rsc['fields'])}, enums={len(rsc['enums'])}")
        else:
            print("  [SKIP] Editor 27 rule-group XMLs not found; skipping fm27_rules_schema.json.")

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
        if args.kind in ("player", "person", "staff") and any("\u4e00" <= ch <= "\u9fff" for ch in args.query):
            print("Hint: FM27 people DB stores Latin names; try English/pinyin (e.g. 'Haaland', 'Wu Lei') or a UID.")


def cmd_squad(args):
    res = fm27_db_index.list_club_squad(args.club, include_staff=args.staff, limit=args.limit)
    c = res["club"]
    print(
        f"=== Squad: {c.get('name_en') or c.get('uid')} / {c.get('name_zh') or '-'} "
        f"(uid={c.get('uid')}, count={res['count']}) ==="
    )
    for m in res["members"]:
        print(
            f"  uid={m['uid']:10d} | {m['role_type']:6s} | {m['name']:24s} | CA={m['ca']:3d} PA={m['pa']:3d} "
            f"| {m['birth_year']} | {m['nation_zh'] or m['nation_en'] or '-'}"
        )


def cmd_info(args):
    uid = fm27_db_index.resolve_uid(args.kind, args.target)
    detail = fm27_db_index.get_entity_detail(args.kind, uid)
    if not detail:
        print(f"No {args.kind} found for uid={uid}")
        sys.exit(1)
    _print_json(detail)


def cmd_merge(args):
    res = dbc_codec.merge_db_fmf(
        args.inputs,
        args.out_fmf,
        title=args.title,
        author=args.author,
        description=args.description or args.title,
        mode=args.mode,
        dedupe=args.dedupe,
    )
    dd_note = f", deduped={res['deduped_count']}" if args.dedupe else ""
    print(
        f"Merged {len(args.inputs)} DB patches -> {res['out_path']} "
        f"({res['fmf_size']}B, changes={res['changes']}{dd_note})"
    )
    if not args.no_test:
        dres = fm27_db_verify.verify_db_patch(
            args.out_fmf, check_db_uids=not args.skip_uid_check, run_simulator=False
        )
        fm27_db_verify.print_db_verify_report(dres)
        if not dres["ok"]:
            sys.exit(1)


def cmd_diff(args):
    res = dbc_codec.diff_db_fmf(args.fmf_a, args.fmf_b, resolve_names=not args.no_names)
    if args.json:
        _print_json(res)
        return
    print(f"=== FM27 DB Patch Diff ===")
    print(f"  A: {res['a']['title']} ({res['a']['changes']} changes)")
    print(f"  B: {res['b']['title']} ({res['b']['changes']} changes)")
    print(
        f"  Summary: +{len(res['added'])} added, -{len(res['removed'])} removed, "
        f"~{len(res['modified'])} modified, ={res['unchanged_count']} unchanged"
    )
    for m in res["modified"]:
        ent = f" ({m['entity_name']})" if m["entity_name"] else ""
        print(f"  [~] {m['table']} uid={m['uid']}{ent} | {m['prty']}: {m['old_value']} -> {m['new_value']}")
    for a in res["added"]:
        ent = f" ({a['entity_name']})" if a["entity_name"] else ""
        print(f"  [+] {a['table']} uid={a['uid']}{ent} | {a['prty']} = {a['value']}")
    for r in res["removed"]:
        ent = f" ({r['entity_name']})" if r["entity_name"] else ""
        print(f"  [-] {r['table']} uid={r['uid']}{ent} | {r['prty']} = {r['value']}")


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
    if not args.no_test:
        vres_pre = fm27_validate.validate_spec(spec, check_db=not args.skip_uid_check)
        for w in vres_pre["warnings"]:
            print(f"  [WARN] {w['path']}: {w['message']}")
        if not vres_pre["ok"]:
            for e in vres_pre["errors"]:
                print(f"  [ERR]  {e['path']}: {e['message']}", file=sys.stderr)
            sys.exit(1)

    is_rules = fm27_validate.detect_spec_kind(spec) == "rules"
    dry_run = getattr(args, "dry_run", False)
    if dry_run:
        with tempfile.TemporaryDirectory(prefix="fm27_dry_") as td:
            tmp_out = os.path.join(td, "dry_run.fmf")
            if is_rules:
                res = fm27_rules.build_rules_from_spec(spec, tmp_out, mode=args.mode)
                tres = fm27_rules.test_rules(tmp_out, run_simulator=False)
                fm27_rules._print_test_report(tres)
                ok = tres["ok"]
                if res.get("changes", 0) > 0:
                    dres = fm27_db_verify.verify_db_patch(tmp_out, check_db_uids=not args.skip_uid_check, run_simulator=False)
                    fm27_db_verify.print_db_verify_report(dres)
                    ok = ok and dres["ok"]
            else:
                res = dbc_codec.build_from_spec(spec, tmp_out, mode=args.mode)
                dres = fm27_db_verify.verify_db_patch(tmp_out, check_db_uids=not args.skip_uid_check, run_simulator=False)
                fm27_db_verify.print_db_verify_report(dres)
                ok = dres["ok"]
            print(f"Dry-run complete (no output file written; changes={res.get('changes', 0)}).")
            sys.exit(0 if ok else 1)

    if is_rules:
        res = fm27_rules.build_rules_from_spec(spec, args.out_fmf, mode=args.mode)
        if res.get("tournaments"):
            print(
                f"Built {res.get('scope', 'tournament')} rules patch {res['out_path']} "
                f"({res['fmf_size']}B, dbc={res['dbc_size']}B, tournaments={res['tournaments']}, changes={res['changes']})"
            )
        else:
            print(
                f"Built rules patch {res['out_path']} ({res['fmf_size']}B, dbc={res['dbc_size']}B, "
                f"divisions={res['divisions']}, cups={res['cups']}, super_cups={res['super_cups']}, changes={res['changes']})"
            )
        if not args.no_test:
            tres = fm27_rules.test_rules(args.out_fmf, run_simulator=not args.no_sim)
            fm27_rules._print_test_report(tres)
            if not tres["ok"]:
                sys.exit(1)
            if res.get("changes", 0) > 0:
                dres = fm27_db_verify.verify_db_patch(
                    args.out_fmf, check_db_uids=not args.skip_uid_check, run_simulator=False
                )
                fm27_db_verify.print_db_verify_report(dres)
                if not dres["ok"]:
                    sys.exit(1)
    else:
        res = dbc_codec.build_from_spec(spec, args.out_fmf, mode=args.mode)
        print(
            f"Built DB patch {res['out_path']} ({res['fmf_size']}B, dbc={res['dbc_size']}B, "
            f"aom={res['aom_size']}B, changes={res['changes']})"
        )
        if not args.no_test:
            dres = fm27_db_verify.verify_db_patch(
                args.out_fmf, check_db_uids=not args.skip_uid_check, run_simulator=not args.no_sim
            )
            fm27_db_verify.print_db_verify_report(dres)
            if not dres["ok"]:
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
    has_rules = bool(meta.get("fles", {}).get("value")) or any(k in meta for k in ("rlgr", "ctrl", "inrl"))
    payload = {}
    if has_rules:
        res = fm27_rules.test_rules(args.fmf, run_simulator=not args.no_sim)
        payload["offline"] = res
        if not args.json:
            fm27_rules._print_test_report(res)
        ok = res["ok"]
    else:
        # Full 10-point DB patch semantic & binary verifier
        out = fm27_db_verify.verify_db_patch(
            args.fmf,
            check_db_uids=not args.skip_uid_check,
            run_simulator=not args.no_sim,
        )
        ok = out["ok"]
        payload["offline"] = out
        if not args.json:
            fm27_db_verify.print_db_verify_report(out)

    if args.verify_values:
        args.re_verify = True

    if args.re_verify and ok:
        import fm27_editor_re_verify
        expected_values = None
        if args.verify_values:
            manifest_path = args.fmf + ".values.json"
            if os.path.isfile(manifest_path):
                try:
                    with open(manifest_path, "r", encoding="utf-8") as mf:
                        expected_values = json.load(mf).get("values")
                except (OSError, ValueError) as e:
                    print(f"Warning: failed to read value manifest {manifest_path}: {e}", file=sys.stderr)
            else:
                print(f"Note: {manifest_path} not found; comparing the patch's own decoded values.", file=sys.stderr)
        rres = fm27_editor_re_verify.verify_with_editor_re(
            args.fmf,
            timeout=args.re_timeout,
            skip_offline=args.re_skip_offline,
            force=args.re_force,
            save_after_load=bool(args.verify_values),
            expected_values=expected_values,
        )
        payload["re_verify"] = rres
        if not args.json:
            print(
                f"Editor 27 RE verification: ok={rres.get('ok')} "
                f"load_ok={rres.get('load_ok')} test_rules_ok={rres.get('test_rules_ok')}"
            )
            for m in rres.get("editor_messages", [])[-10:]:
                print(f"  {m}")
            if rres.get("activated_leagues"):
                print("  activated: " + "; ".join(rres["activated_leagues"]))
            if rres.get("error"):
                print(f"  error: {rres['error']}")
            vr = rres.get("value_report")
            if vr:
                print(
                    f"  values: {vr.get('matched')}/{vr.get('checked')} matched, "
                    f"missing={vr.get('missing_count')}, mismatched={vr.get('mismatched_count')} "
                    f"(source={vr.get('source')})"
                )
                for mm in vr.get("mismatched", [])[:5]:
                    print(f"    mismatch {mm.get('key')}: expected {mm.get('expected')!r}, actual {mm.get('actual')!r}")
                for mm in vr.get("missing", [])[:5]:
                    print(f"    missing {mm.get('key')}: expected {mm.get('expected')!r}")
                rr = vr.get("rules")
                if rr and (rr.get("checked") or rr.get("mismatched_count") or rr.get("missing_count")):
                    print(
                        f"  rule values: {rr.get('matched')}/{rr.get('checked')} matched, "
                        f"missing={rr.get('missing_count')}, mismatched={rr.get('mismatched_count')} "
                        f"(extra={rr.get('extra_count')})"
                    )
                    for mm in rr.get("mismatched", [])[:5]:
                        print(f"    rule mismatch {mm.get('path')}: expected {mm.get('expected')!r}, actual {mm.get('actual')!r}")
                if vr.get("error"):
                    print(f"    value error: {vr['error']}")
        ok = bool(rres.get("ok"))

    if args.stage_editor or args.open_editor:
        st = fm27_editor_verify.stage_for_editor(
            args.fmf,
            launch=bool(args.open_editor),
            force_launch=bool(args.force_launch),
        )
        payload["staging"] = st
        if not args.json:
            if st.get("staged_path"):
                print(f"Staged to Editor 27 data dir: {st['staged_path']}")
            print(f"Editor 27: {st['launch_note']}")
    if args.json:
        _print_json(payload)
    sys.exit(0 if ok else 1)


def cmd_official(args):
    if args.baseline:
        res = fm27_editor_verify.get_nation_baseline(args.query)
        if args.json:
            _print_json(res)
            return
        if not res["ok"]:
            print(f"fm27: {res['error']}", file=sys.stderr)
            sys.exit(1)
        print(f"=== Official basic_comps baseline: {res['file']} (nation_uid={res['nation_uid']}) ===")
        for r in res["required_teams"]:
            print(f"  {r['comp_uid']:>10d} | {r['min_teams']:>3d}..{r['max_teams']:<3d} | {r['comp_name']}")
        return

    if args.inspect:
        res = fm27_editor_verify.inspect_official_comp(args.query)
        if args.json:
            _print_json(res)
            return
        if not res["ok"]:
            print(f"fm27: {res['error']}", file=sys.stderr)
            sys.exit(1)
        s = res["summary"]
        print(f"=== Official SI Competition: {res['file']} ({res['parsed_bytes']}/{res['total_bytes']}B) ===")
        print(f"  ftye={s['ftye']} comp={s['comp_uid']} nation={s['nation_uid']} type={s['type']} level={s['level']} ygap={s['ygap']} fxrl={s['fxrl_count']}")
        for st in s["stages"]:
            extra = []
            if st.get("has_cftp"):
                extra.append(f"cftp={st['cftp_matchdays']}md")
            for k in ("prmr", "relr", "tppr", "btpr"):
                if k in st:
                    extra.append(f"{k}={st[k]}")
            print(f"  stage[{st['index']}] id={st['id']!r} type={st['type']} ntms={st['teams']} nrds={st['rounds']} ngps={st['groups']} {' '.join(extra)}")
            for ri, cr in enumerate(st.get("cup_rounds") or []):
                print(f"    rnd[{ri}] stnm={cr['stnm']} ntms={cr['ntms']} nmxt={cr['nmxt']} nmmt={cr['nmmt']} nmlg={cr['nmlg']}")
        return

    res = fm27_editor_verify.search_official_comps(args.query, limit=args.limit)
    if args.json:
        _print_json(res)
        return
    if not res["ok"]:
        print(f"fm27: {res['error']}", file=sys.stderr)
        sys.exit(1)
    for m in res["matches"]:
        print(f"  {m}")
    print(f"Total matches: {res['total_matches']} (of {res['total_files']} official SI comps)")


def cmd_preset(args):
    if args.list or not args.name:
        for p in fm27_editor_verify.list_presets():
            print(f"  {p['name']:20s} | {p['description']}")
        return
    spec = fm27_editor_verify.generate_preset(args.name)
    txt = json.dumps(spec, ensure_ascii=False, indent=2)
    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(txt + "\n")
        print(f"Wrote preset {args.name!r} -> {args.out}")
    else:
        print(txt)


def cmd_rules_coverage(args):
    res = fm27_rules.rules_coverage()
    if args.json:
        _print_json(res)
        return
    print(f"Built: {', '.join(res['built']) or '(none)'}")
    if res["failed"]:
        print(f"Failed: {len(res['failed'])}")
    print(
        f"Emitted tags: {res['emitted_tag_count']} / official feature fields: "
        f"{res['feature_field_count']} (4-char DBC tags: {res['tag4_count']})"
    )
    print(f"Missing 4-char DBC fields: {res['missing_4char_count']}")
    for src, cnt in res["missing_by_source"].items():
        print(f"  {cnt:3d}  {src}")
    for item in res["missing_4char"][:40]:
        print(f"  {item['tag']:4s} {str(item['type']):22s} {str(item['name'])[:55]}  [{item['source']}]")
    print(
        f"Long UI names mapped: {res.get('long_ui_mapped_count', 0)}/{res['long_ui_count']} "
        f"(unmapped: {res['long_ui_count'] - res.get('long_ui_mapped_count', 0)})"
    )


def cmd_inspect(args):
    if fmf_shortlist.is_shortlist_fmf(args.fmf):
        fmf_shortlist.cmd_inspect(args.fmf, limit=args.limit)
        return
    dbc_codec.cmd_inspect(args.fmf, limit=args.limit)
    bundle = dbc_codec.extract_fmf_docs(args.fmf)
    meta = {f["tag"]: f for f in bundle["dbc"]["meta"]}
    if meta.get("fles", {}).get("value") or any(k in meta for k in ("rlgr", "ctrl", "inrl")):
        print("\n--- League / Cup Rules ---")
        fm27_rules.cmd_inspect_rules(args.fmf, max_depth=args.depth, max_items=args.items)


def cmd_validate(args):
    with open(args.spec_json, encoding="utf-8") as f:
        spec = json.load(f)
    res = fm27_validate.validate_spec(spec, check_db=not args.skip_uid_check)
    if args.json:
        _print_json(res)
    else:
        status = "PASS (通过)" if res["ok"] else "FAIL (失败)"
        print(f"=== FM27 Spec Validator ({res['kind']}): {status} ===")
        for w in res["warnings"]:
            print(f"  [WARN] {w['path']}: {w['message']}")
        for e in res["errors"]:
            print(f"  [ERR]  {e['path']}: {e['message']}")
        print(f"Summary: {len(res['warnings'])} warnings, {len(res['errors'])} errors")
    sys.exit(0 if res["ok"] else 1)


def cmd_export_json(args):
    if fmf_shortlist.is_shortlist_fmf(args.fmf):
        bundle = fmf_shortlist.extract_shortlist_fmf(args.fmf)
        summary = f"players={len(bundle['slf']['uids'])}, handler={bundle['handler']}"
    else:
        bundle = dbc_codec.extract_fmf_docs(args.fmf)
        summary = f"changes={len(bundle['dbc']['changes'])}"
    os.makedirs(os.path.dirname(os.path.abspath(args.out_json)), exist_ok=True)
    with open(args.out_json, "w", encoding="utf-8") as f:
        json.dump(bundle, f, ensure_ascii=False, indent=2)
    print(f"Exported {args.fmf} -> {args.out_json} ({summary})")


def cmd_import_json(args):
    with open(args.in_json, encoding="utf-8") as f:
        bundle = json.load(f)
    if fmf_shortlist.is_shortlist_bundle(bundle):
        res = fmf_shortlist.pack_shortlist_fmf(bundle, args.out_fmf, mode=args.mode)
        print(
            f"Packed {res['out_path']} ({res['fmf_size']}B, "
            f"slf={res['slf_size']}B, aom={res['aom_size']}B, players={res['players']})"
        )
        return
    res = dbc_codec.pack_from_lossless_json(bundle, args.out_fmf, mode=args.mode)
    print(f"Packed {res['out_path']} ({res['fmf_size']}B, dbc={res['dbc_size']}B, aom={res['aom_size']}B)")


def cmd_rca(args):
    res, force_json = fm27_rca.evaluate_cli_args(args)
    if force_json:
        _print_json(res)
    else:
        print(fm27_rca.format_rca_text(res))


def cmd_ltc(args):
    ltc_codec.main([args.ltc] + (["--json", args.out_json] if args.out_json else [])
                   + ["--limit", str(args.limit)])


def cmd_editor_cli(args):
    fm27_editor_cli.cli_main(args.editor_cli_args)


def cmd_jsb(args):
    argv = [args.jsb]
    if args.out_json:
        argv += ["--json", args.out_json]
    if args.roundtrip:
        argv.append("--roundtrip")
    jsb_codec.main(argv)


def cmd_parity(args):
    fm27_parity.main(["--json"] if args.json else [])


def cmd_editor_events(args):
    argv = []
    if args.dispatcher:
        argv += ["--dispatcher", args.dispatcher]
    if args.search:
        argv += ["--search", args.search]
    if args.json:
        argv.append("--json")
    fm27_editor_events.main(argv)


def cmd_dat(args):
    argv = [args.dat]
    if args.out:
        argv += ["--out", args.out]
    if args.max_payload is not None:
        argv += ["--max-payload", str(args.max_payload)]
    if args.json:
        argv.append("--json")
    tad_codec.main(argv)


def main():
    # `editor-cli` forwards arbitrary official editor option tokens (including
    # option-like `-name=value` / `--list` forms), so bypass the outer parser.
    if len(sys.argv) >= 2 and sys.argv[1] == "editor-cli":
        fm27_editor_cli.cli_main(sys.argv[2:])
        return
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
    p_bld.add_argument("--mode", default="afe0", choices=["afe0", "afe3", "afe4", "fmf0", "fmf3", "fmf4"])
    p_bld.add_argument("--no-test", action="store_true", help="Skip automatic pre/post-build validation & test")
    p_bld.add_argument("--no-sim", action="store_true", help="Skip optional FM27Simulator native check")
    p_bld.add_argument("--skip-uid-check", action="store_true", help="Skip SQLite entity UID existence check")
    p_bld.add_argument("--dry-run", action="store_true", help="Validate, compile, and verify in memory without writing out_fmf")
    p_bld.add_argument("--install", action="store_true", help="Also copy built .fmf into FM27 editor data/")

    p_sq = sub.add_parser("squad", help="List all players (and optionally staff) in a club from 2700_fm SQLite")
    p_sq.add_argument("club", help="Club name (EN/ZH/alias) or UID")
    p_sq.add_argument("--staff", action="store_true", help="Include club staff alongside players")
    p_sq.add_argument("--limit", type=int, default=80)

    p_inf = sub.add_parser("info", help="Show full local SQLite record for an entity or person")
    p_inf.add_argument("kind", choices=["player", "person", "staff", "club", "nation", "comp", "city", "stadium", "award"])
    p_inf.add_argument("target", help="Entity UID or name")

    p_mrg = sub.add_parser("merge", help="Merge multiple DB-only .fmf patches into one and verify")
    p_mrg.add_argument("out_fmf")
    p_mrg.add_argument("inputs", nargs="+", help="Two or more DB .fmf paths to merge")
    p_mrg.add_argument("--title", required=True)
    p_mrg.add_argument("--author", default="FM27AI")
    p_mrg.add_argument("--description", default=None)
    p_mrg.add_argument("--mode", default="afe0", choices=["afe0", "afe3", "afe4", "fmf0", "fmf3", "fmf4"])
    p_mrg.add_argument("--dedupe", action="store_true", help="Keep last write for duplicate scalar (dtty, duni, prty) edits")
    p_mrg.add_argument("--no-test", action="store_true")
    p_mrg.add_argument("--skip-uid-check", action="store_true")

    p_dif = sub.add_parser("diff", help="Show semantic field-level diff between two DB .fmf patches")
    p_dif.add_argument("fmf_a")
    p_dif.add_argument("fmf_b")
    p_dif.add_argument("--no-names", action="store_true", help="Do not resolve entity UIDs via SQLite")
    p_dif.add_argument("--json", action="store_true")

    p_tst = sub.add_parser("test", help="Test any .fmf patch (10-point DB Verifier or 11-point League Rule Tester)")
    p_tst.add_argument("fmf")
    p_tst.add_argument("--no-sim", action="store_true")
    p_tst.add_argument("--skip-uid-check", action="store_true", help="Skip SQLite entity UID existence check")
    p_tst.add_argument("--json", action="store_true")
    p_tst.add_argument("--stage-editor", action="store_true", help="Copy verified .fmf into Editor 27 editor data/ without launching GUI")
    p_tst.add_argument("--open-editor", action="store_true", help="Stage verified .fmf and launch official Editor 27 (skipped if FM27 is running unless --force-launch)")
    p_tst.add_argument("--force-launch", action="store_true", help="Launch Editor 27 even if FM27 game is currently running")
    p_tst.add_argument("--re-verify", action="store_true", help="Load and Test Rules inside official Editor 27 via pure in-process RE (no GUI automation)")
    p_tst.add_argument("--re-timeout", type=int, default=180, help="Timeout in seconds for --re-verify (default: 180)")
    p_tst.add_argument("--re-skip-offline", action="store_true", help="Skip the RE verifier's own offline checks and test directly in Editor 27")
    p_tst.add_argument("--re-force", action="store_true", help="Allow --re-verify to launch Editor 27 even if FM27/Editor is already running")
    p_tst.add_argument("--verify-values", action="store_true", help="Save Editor Data in official Editor 27 and compare every intended value (implies --re-verify; auto-loads <fmf>.values.json)")

    p_off = sub.add_parser("official", help="Search/inspect official SI FM27 competition rules (sicomps/comps.dbc) & basic_comps baselines")
    p_off.add_argument("query", nargs="?", default="")
    p_off.add_argument("--inspect", action="store_true", help="Decode and summarize the first matching official .dbc rule")
    p_off.add_argument("--baseline", action="store_true", help="Show official basic_comps/*.xml team-count baseline for a nation code (e.g. chn/ger/eng) or UID")
    p_off.add_argument("--limit", type=int, default=25)
    p_off.add_argument("--json", action="store_true")

    p_cov = sub.add_parser("rules-coverage", help="Report official rule fields not yet emitted by presets/builders")
    p_cov.add_argument("--json", action="store_true")
    p_pre = sub.add_parser("preset", help="List or scaffold guaranteed-valid League & Advanced Rules JSON presets")
    p_pre.add_argument("name", nargs="?", default=None, help="Preset name (pyramid/relegation_playoff/split/staggered_cup/ucl_swiss/world_cup)")
    p_pre.add_argument("--list", action="store_true", help="List available rule presets")
    p_pre.add_argument("--out", default=None, help="Write preset JSON to file instead of stdout")

    p_ins = sub.add_parser("inspect", help="Inspect changes and rules inside any .fmf")
    p_ins.add_argument("fmf")
    p_ins.add_argument("--limit", type=int, default=30)
    p_ins.add_argument("--depth", type=int, default=3)
    p_ins.add_argument("--items", type=int, default=4)

    p_val = sub.add_parser("validate", help="Pre-build validate a DB patch or league-rules JSON spec")
    p_val.add_argument("spec_json")
    p_val.add_argument("--skip-uid-check", action="store_true", help="Skip SQLite entity UID & name checks")
    p_val.add_argument("--json", action="store_true")

    p_exp = sub.add_parser("export-json", help="Losslessly export any .fmf (.dbc + details.aom) to JSON")
    p_exp.add_argument("fmf")
    p_exp.add_argument("out_json")

    p_imp = sub.add_parser("import-json", help="Pack a lossless JSON export back into an .fmf archive")
    p_imp.add_argument("in_json")
    p_imp.add_argument("out_fmf")
    p_imp.add_argument("--mode", default="afe0", choices=["afe0", "afe3", "afe4", "fmf0", "fmf3", "fmf4"])

    p_rca = fm27_rca.add_rca_cli_arguments(
        sub.add_parser("rca", help="Calculate exact FM27 Player ERCL / Staff NRCA from attributes JSON or .fmf")
    )

    p_ltc = sub.add_parser("ltc", help="Inspect / validate an official FM27 .ltc language catalogue")
    p_ltc.add_argument("ltc")
    p_ltc.add_argument("--json", dest="out_json", default=None)
    p_ltc.add_argument("--limit", type=int, default=5)

    p_ev = sub.add_parser("editor-events", help="List / search recovered Editor 27 4CC event dispatch tables")
    p_ev.add_argument("--dispatcher", choices=["handle_event", "record_command_dispatch"], default=None)
    p_ev.add_argument("--search", default=None)
    p_ev.add_argument("--json", action="store_true")

    p_dat = sub.add_parser("dat", help="Inspect / extract an official FM27 .dat container")
    p_dat.add_argument("dat")
    p_dat.add_argument("--out", default=None)
    p_dat.add_argument("--max-payload", type=int, default=None)
    p_dat.add_argument("--json", action="store_true")

    p_par = sub.add_parser("parity", help="Audit implemented headless feature parity against official Editor data")
    p_par.add_argument("--json", action="store_true")

    p_jsb = sub.add_parser("jsb", help="Decode / round-trip official FM27 .jsb binary JSON files")
    p_jsb.add_argument("jsb")
    p_jsb.add_argument("--json", dest="out_json", default=None)
    p_jsb.add_argument("--roundtrip", action="store_true")

    p_ecli = sub.add_parser(
        "editor-cli", help="Drive official Editor 27 with any of its 79 built-in CLI options"
    )
    p_ecli.add_argument(
        "editor_cli_args", nargs=argparse.REMAINDER,
        help="run_fm_test | random_seed=12345 | --list | --dry-run | --json ...",
    )

    args = ap.parse_args()
    try:
        {
            "doctor": cmd_doctor,
            "init": cmd_init,
            "find": cmd_find,
            "squad": cmd_squad,
            "info": cmd_info,
            "merge": cmd_merge,
            "diff": cmd_diff,
            "schema": cmd_schema,
            "build": cmd_build,
            "test": cmd_test,
            "official": cmd_official,
            "preset": cmd_preset,
            "rules-coverage": cmd_rules_coverage,
            "inspect": cmd_inspect,
            "validate": cmd_validate,
            "export-json": cmd_export_json,
            "import-json": cmd_import_json,
            "rca": cmd_rca,
            "ltc": cmd_ltc,
            "editor-cli": cmd_editor_cli,
            "jsb": cmd_jsb,
            "parity": cmd_parity,
            "dat": cmd_dat,
            "editor-events": cmd_editor_events,
        }[args.cmd](args)
    except (FileNotFoundError, ValueError) as e:
        print(f"fm27: error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
