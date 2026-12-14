"""10-point semantic verifier for FM27 database patches (.fmf / .dbc).

Complements `fm27_rules.test_rules()` so DB patches get the same level of deep
structural, type, range, lifecycle, and live-UID verification as league rules:
  1. Container + .dbc / details.aom 100% lossless byte-for-byte roundtrip
  2. Header & metadata invariants (9-byte header, dchc == len(changes), EdDt)
  3. Signed compact-int safety (catches U8 negative overflow on positive fields)
  4. Table (dtty) <-> FourCC (prty) compatibility (e.g. NYRt on table 9, not 10)
  5. FourCC (prty) <-> Binary value type & ref sub-tag (Ttea/Nnat/comp/...)
  6. Value bounds verification (CA/PA/attributes/positions/facilities/rep/color/date)
  7. ADDR / REMR lifecycle & UID collision check (no edit-before-ADDR, no DB collision)
  8. List operation (lsop=0/1) structural integrity
  9. Live SQLite entity UID existence & table-match verification (when index exists)
 10. Contradictory duplicate scalar edit detection
"""
import datetime
import os
import sqlite3
import struct
from typing import Any, Dict, List, Optional, Set, Tuple

import dbc_codec
import fm27_db_catalog
import fm27_db_index

_INT_TYPES = {
    dbc_codec.TYPE_I8, dbc_codec.TYPE_U8,
    dbc_codec.TYPE_I16, dbc_codec.TYPE_U16,
    dbc_codec.TYPE_I32, dbc_codec.TYPE_U32,
    dbc_codec.TYPE_I64, dbc_codec.TYPE_U64,
}

_DTTY_TO_SQLITE_KIND = {
    0: "award",
    1: "person",
    2: "city",
    3: "club",
    9: "nation",
    10: "nation",
    21: "stadium",
    25: "comp",
}

_REF_TAG_TO_SQLITE_KIND = {
    "Ttea": "club",
    "Cclu": "club",
    "Nnat": "nation",
    "comp": "comp",
    "city": "city",
    "stad": "stadium",
    "awrd": "award",
    "Pers": "person",
}


class _UIDChecker:
    """Read-only SQLite UID existence cache (closed cleanly in `close()`)."""

    def __init__(self, sqlite_path: str):
        self.enabled = bool(sqlite_path and os.path.isfile(sqlite_path))
        self.conn = sqlite3.connect(sqlite_path) if self.enabled else None
        self._cache: Dict[Tuple[str, int], bool] = {}

    def exists(self, kind: str, uid: int) -> bool:
        if not self.enabled or kind is None or uid is None:
            return True
        key = (kind, int(uid))
        if key in self._cache:
            return self._cache[key]
        if kind == "person":
            row = self.conn.execute("SELECT 1 FROM people WHERE uid = ?", (int(uid),)).fetchone()
        else:
            row = self.conn.execute(
                "SELECT 1 FROM entities WHERE kind = ? AND uid = ?", (kind, int(uid))
            ).fetchone()
        ok = row is not None
        self._cache[key] = ok
        return ok

    def close(self):
        if self.conn is not None:
            self.conn.close()
            self.conn = None


def _fmap(fields: list) -> dict:
    return {f["tag"]: f for f in (fields or []) if isinstance(f, dict) and "tag" in f}


def _valid_iso_date(val: Any) -> bool:
    if not isinstance(val, dict):
        return False
    iso = val.get("iso")
    if not iso:
        return False
    try:
        datetime.date.fromisoformat(iso)
        return True
    except ValueError:
        return False


def verify_db_patch(
    fmf_path: str,
    check_db_uids: bool = True,
    sqlite_path: Optional[str] = None,
    run_simulator: bool = False,
) -> Dict[str, Any]:
    """Run the 10-point semantic verifier on a DB patch (or DB changes inside a rules `.fmf`)."""
    errors: List[Dict[str, str]] = []
    warnings: List[Dict[str, str]] = []
    checks: List[Dict[str, Any]] = []

    def _err(scope: str, message: str):
        errors.append({"scope": scope, "message": message})

    def _warn(scope: str, message: str):
        warnings.append({"scope": scope, "message": message})

    def _pass(name: str, detail: str):
        checks.append({"check": name, "ok": True, "detail": detail})

    # 1. Extract & lossless roundtrip
    try:
        bundle = dbc_codec.extract_fmf_docs(fmf_path)
    except Exception as exc:
        _err("容器解析", f"无法解析 .fmf/.dbc: {exc}")
        return {
            "ok": False,
            "lossless_roundtrip": False,
            "errors": errors,
            "warnings": warnings,
            "checks": checks,
            "simulator": None,
        }

    dbc = bundle.get("dbc")
    if not dbc:
        _err("容器解析", "归档中未找到 .dbc 文件")
        return {
            "ok": False,
            "lossless_roundtrip": False,
            "errors": errors,
            "warnings": warnings,
            "checks": checks,
            "simulator": None,
        }

    raw1 = dbc_codec.encode_dbc_raw(dbc)
    raw2 = dbc_codec.encode_dbc_raw(dbc_codec.parse_dbc_raw(raw1))
    rt_ok = (raw1 == raw2)
    aom_ok = True
    if bundle.get("aom"):
        a1 = dbc_codec.encode_aom(bundle["aom"])
        a2 = dbc_codec.encode_aom(dbc_codec.parse_aom(a1))
        aom_ok = (a1 == a2)
    if not rt_ok or not aom_ok:
        _err("无损往返", f"二进制往返不一致 (dbc={rt_ok}, aom={aom_ok})")
    else:
        _pass("容器与无损往返", f"'{bundle['title']}' .dbc ({len(raw1)}B) & details.aom 100% 无损一致")

    # 2. Header & summary/meta consistency
    changes = dbc.get("changes", [])
    summary = _fmap(dbc.get("summary", []))
    meta = _fmap(dbc.get("meta", []))
    hdr_hex = dbc.get("header_hex", dbc_codec.DBC_MAGIC.hex())
    if len(bytes.fromhex(hdr_hex)) != 9:
        _err("头部校验", f".dbc header 必须为 9 字节，实际 {len(bytes.fromhex(hdr_hex))}")
    dchc = summary.get("dchc", {}).get("value")
    if dchc is not None and dchc != len(changes):
        _err("元数据一致", f"summary.dchc={dchc} 与实际变更条数 {len(changes)} 不一致")
    ed_dt = meta.get("EdDt", {}).get("value")
    if ed_dt is not None and not _valid_iso_date(ed_dt):
        _err("元数据一致", f"meta.EdDt 日期非法: {ed_dt!r}")
    if not bundle.get("title"):
        _warn("元数据一致", "归档标题为空")
    _pass("头部与元数据校验", f"changes={len(changes)}, dchc={dchc}, svvs={meta.get('svvs', {}).get('value')!r}")

    # 3-10. Walk all DB changes in order
    sp = sqlite_path if sqlite_path is not None else fm27_db_index.DEFAULT_SQLITE_PATH
    uid_checker = _UIDChecker(sp if check_db_uids else "")

    created_records: Dict[Tuple[int, int], int] = {}   # (dtty, uid) -> created db_id
    removed_records: Set[Tuple[int, int]] = set()      # (dtty, uid) removed via REMR
    created_list_keys: Set[Tuple[int, int, str]] = set()  # (dtty, uid, list_tag) seen lsop=0
    scalar_edits: Dict[Tuple[int, int, str], Any] = {}
    uid_checked_count = 0
    catalog_checked_count = 0
    list_ops_count = 0
    addr_count = 0

    try:
        for idx, ch in enumerate(changes):
            cm = _fmap(ch)
            dtty = cm.get("dtty", {}).get("value")
            duni = cm.get("duni", {}).get("value")
            prty_raw = cm.get("prty", {}).get("value")
            nw = cm.get("nwvl")
            scope = f"changes[{idx}]"

            if not isinstance(dtty, int):
                _err(scope, f"缺少有效整型 dtty: {dtty!r}")
                continue
            if not (isinstance(duni, list) and len(duni) == 2 and all(isinstance(x, int) for x in duni)):
                _err(scope, f"duni 必须为 [db_id, uid] 双整数对，实际 {duni!r}")
                continue
            db_id, uid = duni[0], duni[1]
            if not isinstance(prty_raw, int):
                _err(scope, f"prty 必须为 u32 FourCC，实际 {prty_raw!r}")
                continue
            prty = dbc_codec.u32_to_fourcc(prty_raw)
            if nw is None:
                _err(f"{scope}({prty})", "缺少 nwvl 字段")
                continue

            nw_t = nw["type"]
            nw_v = nw["value"]

            # 7. ADDR / REMR lifecycle checks
            if dtty == 55 and prty in ("ADDR", "REMR"):
                if nw_t != dbc_codec.TYPE_RECORD or not isinstance(nw_v, list):
                    _err(f"{scope}({prty})", f"{prty} 的 nwvl 必须为 TYPE_RECORD")
                    continue
                nm = _fmap(nw_v)
                tgt_dtty = nm.get("dtty", {}).get("value")
                tgt_duni = nm.get("duni", {}).get("value")
                if not isinstance(tgt_dtty, int) or not (isinstance(tgt_duni, list) and len(tgt_duni) == 2):
                    _err(f"{scope}({prty})", f"{prty} 缺少目标 dtty/duni: dtty={tgt_dtty!r}, duni={tgt_duni!r}")
                    continue
                tgt_db_id, tgt_uid = tgt_duni[0], tgt_duni[1]
                key = (tgt_dtty, tgt_uid)
                if prty == "ADDR":
                    addr_count += 1
                    if key in created_records:
                        _err(f"{scope}(ADDR)", f"重复创建同一记录 (dtty={tgt_dtty}, uid={tgt_uid})")
                    created_records[key] = tgt_db_id
                    skind = _DTTY_TO_SQLITE_KIND.get(tgt_dtty)
                    if uid_checker.enabled and skind and uid_checker.exists(skind, tgt_uid):
                        _err(f"{scope}(ADDR)", f"新建记录 uid={tgt_uid} (dtty={tgt_dtty}) 与 FM27 原库已有 UID 冲突")
                else:
                    removed_records.add(key)
                    skind = _DTTY_TO_SQLITE_KIND.get(tgt_dtty)
                    if uid_checker.enabled and skind and key not in created_records:
                        uid_checked_count += 1
                        if not uid_checker.exists(skind, tgt_uid):
                            _err(f"{scope}(REMR)", f"尝试删除不存在的 {skind} uid={tgt_uid}")
                continue

            # Check target UID exists (unless created by ADDR earlier) & db_id matches ADDR
            target_key = (dtty, uid)
            if target_key in created_records and db_id != created_records[target_key]:
                _err(
                    f"{scope}({prty})",
                    f"新建记录 (dtty={dtty}, uid={uid}) 编辑时 db_id={db_id} 与 ADDR 的 db_id={created_records[target_key]} 不一致",
                )
            if target_key in removed_records:
                _err(f"{scope}({prty})", f"记录 (dtty={dtty}, uid={uid}) 已被 REMR 删除，不能继续编辑")
            skind = _DTTY_TO_SQLITE_KIND.get(dtty)
            if uid_checker.enabled and skind and target_key not in created_records:
                uid_checked_count += 1
                if not uid_checker.exists(skind, uid):
                    _err(
                        f"{scope}({prty})",
                        f"目标记录不存在于 FM27 数据库中：{skind} uid={uid} (dtty={dtty})，且此前未通过 ADDR 创建",
                    )

            # 4-6. Check catalog compatibility (dtty, binary type, ref tags, value bounds)
            finfo = fm27_db_catalog.get_field_info(prty, dtty=dtty)
            if finfo is None:
                valid_dttys = fm27_db_catalog.get_field_dttys(prty)
                if valid_dttys:
                    first_info = fm27_db_catalog.get_field_info(prty, dtty=valid_dttys[0])
                    _err(
                        f"{scope}({prty})",
                        f"表类型不匹配：字段 {prty} ({first_info['name']}) 属于 dtty={list(valid_dttys)} ({first_info['entity']})，实际写入 dtty={dtty}",
                    )
                    continue
                suggestion = fm27_db_catalog.suggest_fourcc(prty)
                if suggestion:
                    _err(f"{scope}({prty})", f"FourCC 大小写错误：{prty!r}，官方应为 {suggestion!r}")
                continue

            catalog_checked_count += 1
            ftype = finfo["type"]

            # 8. List operation verification
            if ftype == "list":
                list_ops_count += 1
                if nw_t != dbc_codec.TYPE_RECORD or not isinstance(nw_v, list):
                    _err(f"{scope}({prty})", f"列表操作 {prty} 的 nwvl 必须为 TYPE_RECORD")
                    continue
                lm = _fmap(nw_v)
                lsop = lm.get("lsop", {}).get("value")
                if lsop not in (0, 1, 2, 4):
                    _err(f"{scope}({prty})", f"列表操作 lsop={lsop!r} 非法（应为 0/1/2/4）")
                    continue
                lkey = (dtty, uid, prty)
                if lsop == 0:
                    created_list_keys.add(lkey)
                elif lsop == 1:
                    if lkey not in created_list_keys:
                        _warn(f"{scope}({prty})", f"lsop=1 编辑列表项前未见同一记录的 lsop=0")
                    if "id  " not in lm or "valu" not in lm:
                        _err(f"{scope}({prty})", "lsop=1 缺少必需的 id  或 valu 字段")
                    else:
                        v_item = lm["valu"]
                        if v_item["type"] == dbc_codec.TYPE_COLOR:
                            _check_color_val(v_item["value"], f"{scope}({prty})", _err)
                        elif v_item["type"] == dbc_codec.TYPE_DATE:
                            if not _valid_iso_date(v_item["value"]):
                                _err(f"{scope}({prty})", f"列表项日期非法: {v_item['value']!r}")
                        elif v_item["type"] == dbc_codec.TYPE_RECORD and isinstance(v_item["value"], list):
                            _check_ref_record(
                                v_item["value"], None, f"{scope}({prty})",
                                uid_checker, created_records, _err,
                            )
                        # Check known list subfield ranges
                        sub_id = lm["id  "]["value"]
                        sub_code = dbc_codec.u32_to_fourcc(sub_id) if isinstance(sub_id, int) else ""
                        if prty == "PElg" and sub_code == "prof" and isinstance(v_item["value"], int):
                            if not (0 <= v_item["value"] <= 10):
                                _err(f"{scope}(PElg.prof)", f"语言熟练度 prof={v_item['value']} 超出官方范围 0..10")
                        if sub_code == "leve" and isinstance(v_item["value"], int):
                            if not (1 <= v_item["value"] <= 100):
                                _err(f"{scope}({prty}.leve)", f"关系强度 leve={v_item['value']} 超出范围 1..100")
                continue

            # Reference fields (ref:club, ref:nation, ...)
            if ftype.startswith("ref:"):
                ref_kind = ftype.split(":", 1)[1]
                expected_tag, lk, _td = fm27_db_catalog.REF_TARGET_META[ref_kind]
                allowed_tags = ("Ttea", "Cclu") if expected_tag == "Ttea" else expected_tag
                if nw_t == dbc_codec.TYPE_NULL:
                    if not finfo.get("nullable"):
                        _warn(f"{scope}({prty})", f"字段 {prty} 写入了 null，请确认是否意图清空引用")
                elif nw_t != dbc_codec.TYPE_RECORD or not isinstance(nw_v, list):
                    _err(
                        f"{scope}({prty})",
                        f"引用字段 {prty} ({ftype}) 必须编码为 TYPE_RECORD({expected_tag})，实际类型 0x{nw_t:02x}",
                    )
                else:
                    if _check_ref_record(
                        nw_v, allowed_tags, f"{scope}({prty})", uid_checker, created_records, _err,
                        check_sqlite=(lk is not None),
                    ):
                        uid_checked_count += 1
            elif ftype == "date":
                if nw_t != dbc_codec.TYPE_DATE or not _valid_iso_date(nw_v):
                    _err(f"{scope}({prty})", f"日期字段 {prty} 必须为合法 TYPE_DATE，实际 type=0x{nw_t:02x}, val={nw_v!r}")
            elif ftype == "color":
                if nw_t != dbc_codec.TYPE_COLOR:
                    _err(f"{scope}({prty})", f"颜色字段 {prty} 必须为 TYPE_COLOR，实际 type=0x{nw_t:02x}")
                else:
                    _check_color_val(nw_v, f"{scope}({prty})", _err)
            elif ftype == "bool":
                if nw_t != dbc_codec.TYPE_BOOL:
                    _err(f"{scope}({prty})", f"布尔字段 {prty} 必须为 TYPE_BOOL，实际 type=0x{nw_t:02x}")
            elif ftype == "string":
                if nw_t != dbc_codec.TYPE_STRING:
                    _err(f"{scope}({prty})", f"字符串字段 {prty} 必须为 TYPE_STRING，实际 type=0x{nw_t:02x}")
            elif ftype == "float":
                ok_f = (
                    (nw_t in (dbc_codec.TYPE_F32, dbc_codec.TYPE_F64) and isinstance(nw_v, (int, float)) and not isinstance(nw_v, bool))
                    or (nw_t == dbc_codec.TYPE_COLOR and isinstance(nw_v, str) and len(nw_v) == 8)
                )
                if not ok_f:
                    _err(f"{scope}({prty})", f"浮点字段 {prty} 必须为 F32/F64 编码，实际 type=0x{nw_t:02x}, val={nw_v!r}")
                else:
                    if nw_t == dbc_codec.TYPE_COLOR:
                        b = bytes.fromhex(nw_v)
                        chk_v = struct.unpack("<f", bytes((b[2], b[1], b[0], b[3])))[0]
                    else:
                        chk_v = nw_v
                    mn, mx = finfo.get("min"), finfo.get("max")
                    if (mn is not None and chk_v < mn) or (mx is not None and chk_v > mx):
                        _err(f"{scope}({prty})", f"数值 {chk_v} 超出官方范围 [{mn}..{mx}]")
            elif ftype == "int":
                if nw_t not in _INT_TYPES or not isinstance(nw_v, int):
                    _err(f"{scope}({prty})", f"整数字段 {prty} 必须为整型编码，实际 type=0x{nw_t:02x}, val={nw_v!r}")
                else:
                    mn, mx = finfo.get("min"), finfo.get("max")
                    # Signed compact-int safety check (Check 3)
                    if mn is not None and mn >= 0 and nw_v < 0:
                        _err(
                            f"{scope}({prty})",
                            f"整数字段 {prty} 解码为负数 {nw_v}（疑似 TYPE_U8 溢出，正数 >=128 必须使用 TYPE_U16）",
                        )
                    elif finfo.get("allow_neg_pa") and nw_v == 0:
                        _warn(f"{scope}(PPAB)", "PA=0 表示由游戏随机生成潜力；如需固定或区间潜力请使用 1..200 或 -100..-1")
                    elif (mn is not None and nw_v < mn) or (mx is not None and nw_v > mx):
                        _err(f"{scope}({prty})", f"数值 {nw_v} 超出官方范围 [{mn}..{mx}]")

            # 10. Contradictory duplicate scalar edit detection
            skey = (dtty, uid, prty)
            if skey in scalar_edits and scalar_edits[skey] != (nw_t, nw_v):
                _warn(f"{scope}({prty})", f"同一记录 (dtty={dtty}, uid={uid}) 的字段 {prty} 被重复修改为不同值")
            scalar_edits[skey] = (nw_t, nw_v)

        # 11. Cross-field semantic consistency per record (CA<=PA, stadium capacity, date ordering, loan pairing)
        by_record: Dict[Tuple[int, int], Dict[str, Any]] = {}
        for (r_dtty, r_uid, r_prty), (_rt, r_val) in scalar_edits.items():
            by_record.setdefault((r_dtty, r_uid), {})[r_prty] = r_val

        for (r_dtty, r_uid), rmap in by_record.items():
            if r_dtty == 1:
                ca_v = rmap.get("PCAB")
                pa_v = rmap.get("PPAB")
                if isinstance(ca_v, int) and isinstance(pa_v, int) and pa_v > 0 and ca_v > pa_v:
                    _err(
                        f"Person({r_uid})",
                        f"CA ({ca_v}) 大于固定 PA ({pa_v})，FM27 开档后会立即削减该球员能力",
                    )
                for s_code, e_code, label in [
                    ("PLsd", "PLed", "租借日期 PLsd/PLed"),
                    ("Pcjd", "Pcex", "合同日期 Pcjd/Pcex"),
                    ("PFdt", "PFed", "未来转会日期 PFdt/PFed"),
                ]:
                    sv = rmap.get(s_code)
                    ev = rmap.get(e_code)
                    if _valid_iso_date(sv) and _valid_iso_date(ev):
                        if datetime.date.fromisoformat(sv["iso"]) >= datetime.date.fromisoformat(ev["iso"]):
                            _err(f"Person({r_uid})", f"{label} 倒挂：{sv['iso']} >= {ev['iso']}")
                if rmap.get("Pion") is True and "PLcl" not in rmap:
                    _warn(f"Person({r_uid})", "设置了 Pion=True 但未同时设置租借去向俱乐部 PLcl")
            elif r_dtty == 21:
                cap = rmap.get("Scpy")
                seat = rmap.get("Sscy")
                exp = rmap.get("Secy")
                if isinstance(cap, int) and isinstance(seat, int) and seat > cap:
                    _err(f"Stadium({r_uid})", f"坐席容量 Sscy={seat} 大于球场总容量 Scpy={cap}")
                if isinstance(cap, int) and isinstance(exp, int) and exp < cap:
                    _err(f"Stadium({r_uid})", f"扩建上限 Secy={exp} 小于当前容量 Scpy={cap}")
    finally:
        uid_checker.close()

    _pass(
        "语义与边界校验",
        f"校验 {catalog_checked_count} 项已知字段, {list_ops_count} 项列表操作, {addr_count} 条新建记录",
    )
    if uid_checker.enabled:
        _pass("实库 UID 校验", f"对照本地 2700_fm SQLite 核验 {uid_checked_count} 个实体 UID")
    else:
        _pass("实库 UID 校验", "未启用或本地 SQLite 索引未构建（跳过实库核验）")

    sim_res = None
    if run_simulator:
        import fmf_pack
        sim_res = fmf_pack.verify_with_simulator(fmf_path)
        if sim_res.get("skipped"):
            _pass("FM27Simulator 原生校验", f"跳过（{sim_res.get('reason', '未安装可选模拟器')}）")
        elif sim_res.get("ok"):
            _pass("FM27Simulator 原生校验", f"exit={sim_res['exit_code']}, fmf_open={sim_res.get('fmf_open')}")
        else:
            _err("FM27Simulator 原生校验", f"原生引擎未接受 .fmf: {sim_res}")

    ok = len(errors) == 0
    return {
        "ok": ok,
        "title": bundle["title"],
        "changes": len(changes),
        "lossless_roundtrip": rt_ok and aom_ok,
        "errors": errors,
        "warnings": warnings,
        "checks": checks,
        "simulator": sim_res,
    }


def _check_color_val(val: Any, scope: str, _err):
    if not isinstance(val, str) or len(val) != 8:
        _err(scope, f"颜色值必须为 8 位十六进制（4 字节），实际 {val!r}")
        return
    try:
        bytes.fromhex(val)
    except ValueError:
        _err(scope, f"颜色值含非法十六进制字符: {val!r}")


def _check_ref_record(
    rec_fields: list,
    expected_tag: Optional[Any],
    scope: str,
    uid_checker: _UIDChecker,
    created_records: Set[Tuple[int, int]],
    _err,
    check_sqlite: bool = True,
) -> bool:
    rm = _fmap(rec_fields)
    if expected_tag is not None:
        tags_ok = (expected_tag,) if isinstance(expected_tag, str) else tuple(expected_tag)
        if not any(t in rm for t in tags_ok):
            _err(scope, f"引用记录缺少必需子标签 {tags_ok!r}，实际标签 {list(rm.keys())}")
            return False
    checked = False
    for tag, skind in _REF_TAG_TO_SQLITE_KIND.items():
        if tag not in rm:
            continue
        pair = rm[tag]["value"]
        if not (isinstance(pair, list) and len(pair) == 2 and all(isinstance(x, int) for x in pair)):
            _err(scope, f"引用标签 {tag} 必须为 [db_id, uid] 双整数对，实际 {pair!r}")
            continue
        ref_uid = pair[1]
        ref_dtty = next((d for k, (t, _lk, d) in fm27_db_catalog.REF_TARGET_META.items() if t == tag), None)
        if check_sqlite and uid_checker.enabled and (ref_dtty, ref_uid) not in created_records:
            checked = True
            if not uid_checker.exists(skind, ref_uid):
                _err(scope, f"引用的 {skind} uid={ref_uid} ({tag}) 不存在于 FM27 数据库中")
    return checked


def print_db_verify_report(res: Dict[str, Any]):
    status = "PASS (通过)" if res["ok"] else "FAIL (失败)"
    print(f"=== FM27 DB Patch Verifier: {status} ===")
    if "title" in res:
        print(f"File: {res['title']} | Changes: {res.get('changes', 0)}")
    for c in res.get("checks", []):
        print(f"  [OK]   {c['check']}: {c['detail']}")
    for w in res.get("warnings", []):
        print(f"  [WARN] [{w['scope']}] {w['message']}")
    for e in res.get("errors", []):
        print(f"  [ERR]  [{e['scope']}] {e['message']}")
    print(
        f"Summary: {len(res.get('checks', []))} passed, "
        f"{len(res.get('warnings', []))} warnings, {len(res.get('errors', []))} errors"
    )
