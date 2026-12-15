"""Build and query an offline SQLite index of FM27 entities (EN + ZH-CN names -> unique_id).

Reads directly from the local Football Manager 27 database (2700_fm, read-only):
  - lang_db.dat:         Clubs (100k), Nations (251), Comps (8k), Cities (58k), Stadiums (52k), Awards (3.9k) in EN & ZH-CN
  - client_db.dat:       Person First/Second/Common name tables (name_table_extra_0/1/2.dat)
  - basic_people_db.dat: All 701,095 people (uid, person_type, nation_uid, club_uid, ca, pa, birth_year)
  - people_db.dat:       Person name IDs & full names mapped by (row_idx, db_id, unique_id)
"""
import argparse
import io
import os
import re
import sqlite3
import struct
import sys
import time
import unicodedata
import zstandard as z

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fmf_decrypt


_LATIN_EXTRA_TRANS = str.maketrans({
    "đ": "d", "Đ": "d",
    "ð": "d", "Ð": "d",
    "ł": "l", "Ł": "l",
    "ø": "o", "Ø": "o",
    "ı": "i", "İ": "i",
    "ß": "ss",
    "æ": "ae", "Æ": "ae",
    "œ": "oe", "Œ": "oe",
    "þ": "th", "Þ": "th",
})


def fold_ascii(s: str) -> str:
    """Accent-insensitive lowercase folding (e.g. 'Kylian Mbappé' -> 'kylian mbappe', 'Modrić' -> 'modric')."""
    if not s:
        return ""
    s = s.translate(_LATIN_EXTRA_TRANS)
    norm = unicodedata.normalize("NFKD", s)
    return "".join(ch for ch in norm if not unicodedata.combining(ch)).lower().strip()


# Verified canonical FM27 2700_fm aliases for common EN/ZH fan names & unlicensed club abbreviations
CANONICAL_ENTITY_ALIASES = {
    "club": {
        "real madrid": 1736, "real madrid cf": 1736, "r. madrid": 1736, "皇马": 1736, "皇家马德里": 1736,
        "atletico madrid": 1687, "atletico de madrid": 1687, "a. madrid": 1687, "马竞": 1687, "马德里竞技": 1687,
        "barcelona": 1708, "fc barcelona": 1708, "barca": 1708, "巴萨": 1708, "巴塞罗那": 1708,
        "manchester united": 680, "man utd": 680, "man united": 680, "曼联": 680,
        "manchester city": 679, "man city": 679, "曼城": 679,
        "liverpool": 676, "liverpool fc": 676, "利物浦": 676, "红军": 676,
        "arsenal": 602, "arsenal fc": 602, "阿森纳": 602, "枪手": 602,
        "chelsea": 630, "chelsea fc": 630, "切尔西": 630, "蓝军": 630,
        "tottenham": 728, "tottenham hotspur": 728, "spurs": 728, "热刺": 728, "托特纳姆热刺": 728,
        "psg": 868, "paris sg": 868, "paris saint-germain": 868, "paris saint germain": 868, "大巴黎": 868, "巴黎圣日耳曼": 868,
        "bayern": 915, "bayern munich": 915, "fc bayern": 915, "fc bayern munchen": 915, "拜仁": 915, "拜仁慕尼黑": 915,
        "dortmund": 907, "bvb": 907, "borussia dortmund": 907, "多特": 907, "多特蒙德": 907,
        "juventus": 1139, "juve": 1139, "尤文": 1139, "尤文图斯": 1139,
        "inter": 1135, "inter milan": 1135, "internazionale": 1135, "国米": 1135, "国际米兰": 1135,
        "ac milan": 1099, "milan": 1099, "ac米兰": 1099,
        "shanghai port": 23292170, "上海海港": 23292170, "海港": 23292170,
        "shanghai shenhua": 414, "上海申花": 414, "申花": 414,
        "beijing guoan": 406, "北京国安": 406, "国安": 406,
        "shandong taishan": 116403, "山东泰山": 116403, "泰山": 116403,
        "chengdu rongcheng": 23447397, "成都蓉城": 23447397, "蓉城": 23447397,
    },
    "comp": {
        "premier league": 11, "epl": 11, "english premier league": 11, "英超": 11, "英超联赛": 11,
        "la liga": 67, "laliga": 67, "spanish first division": 67, "西甲": 67, "西甲联赛": 67,
        "bundesliga": 22, "德甲": 22, "德甲联赛": 22,
        "serie a": 32, "italian serie a": 32, "意甲": 32, "意甲联赛": 32,
        "ligue 1": 16, "法甲": 16, "法甲联赛": 16,
        "ucl": 1301394, "champions league": 1301394, "uefa champions league": 1301394, "欧冠": 1301394, "欧冠联赛": 1301394,
        "uel": 1301396, "europa league": 1301396, "uefa europa league": 1301396, "欧联": 1301396, "欧联杯": 1301396,
        "world cup": 1301385, "fifa world cup": 1301385, "世界杯": 1301385,
        "csl": 130931, "chinese super league": 130931, "中超": 130931, "中超联赛": 130931,
        "中甲": 131126, "中甲联赛": 131126,
        "中乙": 130932, "中乙联赛": 130932,
        "足协杯": 135941, "中国足协杯": 135941,
        "中国超级杯": 135942, "中国超霸杯": 135942,
    },
}

# Verified FM27 2700_fm UIDs for widely used Chinese star & manager names
CANONICAL_PERSON_ALIASES = {
    "姆巴佩": 85139014, "基利安姆巴佩": 85139014,
    "哈兰德": 29179241, "埃尔林哈兰德": 29179241,
    "亚马尔": 2000256231, "拉明亚马尔": 2000256231,
    "维尼修斯": 19302146, "小熊": 19302146,
    "贝林厄姆": 29232937,
    "梅西": 7458500, "里奥梅西": 7458500,
    "c罗": 735216, "克里斯蒂亚诺罗纳尔多": 735216,
    "莫德里奇": 653054, "魔笛": 653054,
    "萨卡": 28122642,
    "佩德里": 67293495,
    "罗德里": 67217524,
    "凯恩": 28049320, "哈里凯恩": 28049320,
    "萨拉赫": 98028755,
    "德布劳内": 18004457,
    "范戴克": 37024025, "范迪克": 37024025,
    "莱万": 719601, "莱万多夫斯基": 719601,
    "维尔茨": 91193048,
    "穆西亚拉": 28124579,
    "帕尔默": 28120042,
    "武磊": 1016974,
    "王钰栋": 2000303600,
    "韦世豪": 23187219,
    "张玉宁": 23221070,
    "瓜迪奥拉": 1120,
    "安切洛蒂": 20178,
    "克洛普": 9318,
    "穆里尼奥": 4211801,
    "弗里克": 884970,
    "阿隆索": 811316, "哈维阿隆索": 811316,
    "阿尔特塔": 6701089,
    "恩里克": 1123, "路易斯恩里克": 1123,
}


def detect_steam_libraries() -> list:
    """Discover Steam library folders across drives via libraryfolders.vdf + common defaults."""
    candidates = []
    for env_k in ("STEAM_DIR", "ProgramFiles(x86)", "ProgramFiles"):
        base = os.environ.get(env_k)
        if base:
            candidates.append(os.path.join(base, "Steam") if env_k != "STEAM_DIR" else base)
    for drive in ("C:", "D:", "E:", "F:", "G:"):
        candidates.extend([
            os.path.join(drive + os.sep, "Steam"),
            os.path.join(drive + os.sep, "SteamLibrary"),
            os.path.join(drive + os.sep, "Program Files (x86)", "Steam"),
        ])
    libs = []
    seen = set()

    def _add(p):
        ap = os.path.abspath(p)
        if ap.lower() not in seen and os.path.isdir(ap):
            seen.add(ap.lower())
            libs.append(ap)

    for c in candidates:
        _add(c)
        vdf = os.path.join(c, "steamapps", "libraryfolders.vdf")
        if os.path.isfile(vdf):
            try:
                with open(vdf, encoding="utf-8", errors="ignore") as vf:
                    txt = vf.read()
                for m in re.finditer(r'"path"\s+"([^"]+)"', txt):
                    _add(m.group(1).replace("\\\\", "\\"))
            except OSError:
                pass
    return libs


def detect_fm27_paths() -> dict:
    """Auto-detect local Football Manager 27 game root, 2700_fm database dir, and Editor 27 root."""
    game_root = os.environ.get("FM27_GAME_ROOT")
    editor_root = os.environ.get("FM27_EDITOR_ROOT")
    libs = detect_steam_libraries()
    if not game_root or not os.path.isdir(game_root):
        for lib in libs:
            cand = os.path.join(lib, "steamapps", "common", "Football Manager 27")
            if os.path.isdir(cand):
                game_root = cand
                break
    if not editor_root or not os.path.isdir(editor_root):
        for lib in libs:
            cand = os.path.join(lib, "steamapps", "common", "Football Manager 27 Editor")
            if os.path.isdir(cand):
                editor_root = cand
                break
    game_root = game_root or r"C:\Program Files (x86)\Steam\steamapps\common\Football Manager 27"
    editor_root = editor_root or r"C:\Program Files (x86)\Steam\steamapps\common\Football Manager 27 Editor"
    db_dir = os.path.join(game_root, "shared", "data", "database", "db", "2700", "2700_fm")
    if not os.path.isdir(db_dir):
        ed_db_dir = os.path.join(editor_root, "shared", "data", "database", "db", "2700", "2700_fm")
        if os.path.isdir(ed_db_dir):
            db_dir = ed_db_dir
    return {
        "game_root": game_root,
        "editor_root": editor_root,
        "db_dir": db_dir,
        "editor_data_dir": os.path.expanduser(r"~\Documents\Sports Interactive\Football Manager 27\editor data"),
    }


_DETECTED = detect_fm27_paths()
DEFAULT_DB_DIR = _DETECTED["db_dir"]
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_SQLITE_PATH = os.path.join(REPO_ROOT, "work", "db", "fm27_entities.sqlite")
NULL_DATE = b"\x01\x00\x6c\x07"


def _load_embedded_fmf(path: str) -> dict:
    with open(path, "rb") as f:
        b = f.read()
    fmf = b[12:]
    toff = 9 + struct.unpack_from("<Q", fmf, 9)[0]
    cm = fmf[25]
    toc = z.ZstdDecompressor().stream_reader(
        io.BytesIO(fmf[toff + 9:]), read_across_frames=True
    ).read()
    root, _ = fmf_decrypt._parse_folder_node(toc, 0)
    pl = fmf[26:toff]
    out = {}
    for _rel_dir, name, ext, rel, span, raw, _t1, _t2 in fmf_decrypt._flatten_tree(root):
        out[(name + ext).decode("utf-8", "replace")] = (rel, span, raw, cm, pl)
    return out


def _get_entry(idx: dict, key: str) -> bytes:
    rel, span, raw, cm, pl = idx[key]
    return fmf_decrypt.decrypt_entry(pl[rel:rel + span], raw, encrypted=False, comp_mode=cm)


def _rdstr(b: bytes, o: int):
    n = struct.unpack_from("<I", b, o)[0]
    return b[o + 4:o + 4 + n].decode("utf-8", "replace"), o + 4 + n


def _parse_clubs(d: bytes) -> dict:
    cnt = struct.unpack_from("<I", d, 8)[0]; o = 12; rows = {}
    for _ in range(cnt):
        uid = struct.unpack_from("<I", d, o)[0]; o += 4
        full, o = _rdstr(d, o); o += 1
        short, o = _rdstr(d, o); o += 1
        _six, o = _rdstr(d, o)
        three, o = _rdstr(d, o)
        _alt, o = _rdstr(d, o); o += 1
        _nick, o = _rdstr(d, o)
        o += 4
        _extra, o = _rdstr(d, o)
        rows[uid] = (full, short, three)
    return rows


def _parse_nations(d: bytes) -> dict:
    """Parse lang_db nations table (`9.dat`), supporting both 5-string (with nickname) and legacy 4-string layouts."""
    cnt = struct.unpack_from("<I", d, 8)[0]
    for has_nickname in (True, False):
        o = 12
        rows = {}
        try:
            for _ in range(cnt):
                uid = struct.unpack_from("<I", d, o)[0]; o += 4
                name, o = _rdstr(d, o); o += 1
                short, o = _rdstr(d, o); o += 1
                three, o = _rdstr(d, o)
                _nat, o = _rdstr(d, o); o += 1
                if has_nickname:
                    _nick, o = _rdstr(d, o); o += 1
                rows[uid] = (name, short, three)
            if o == len(d):
                return rows
        except (struct.error, IndexError):
            continue
    raise ValueError(f"Unable to parse nations table (cnt={cnt}, len={len(d)})")


def _parse_comps(d: bytes) -> dict:
    cnt = struct.unpack_from("<I", d, 8)[0]; o = 12; rows = {}
    for _ in range(cnt):
        uid = struct.unpack_from("<I", d, o)[0]; o += 4
        name, o = _rdstr(d, o); o += 1
        short, o = _rdstr(d, o); o += 1
        three, o = _rdstr(d, o); o += 1
        rows[uid] = (name, short, three)
    return rows


def _parse_cities(d: bytes) -> dict:
    cnt = struct.unpack_from("<I", d, 8)[0]; o = 12; rows = {}
    for _ in range(cnt):
        uid = struct.unpack_from("<I", d, o)[0]; o += 4
        name, o = _rdstr(d, o); o += 2
        rows[uid] = (name, name, "")
    return rows


def _parse_stadiums(d: bytes) -> dict:
    cnt = struct.unpack_from("<I", d, 8)[0]; o = 12; rows = {}
    for _ in range(cnt):
        uid = struct.unpack_from("<I", d, o)[0]; o += 4
        name, o = _rdstr(d, o)
        alt, o = _rdstr(d, o); o += 3
        rows[uid] = (name, alt or name, "")
    return rows


def _parse_awards(d: bytes) -> dict:
    cnt = struct.unpack_from("<I", d, 8)[0]; o = 12; rows = {}
    for _ in range(cnt):
        uid = struct.unpack_from("<I", d, o)[0]; o += 4
        name, o = _rdstr(d, o); o += 1
        short, o = _rdstr(d, o); o += 2
        rows[uid] = (name, short, "")
    return rows


def _parse_basic_people(db_dir: str) -> list:
    with open(os.path.join(db_dir, "basic_people_db.dat"), "rb") as f:
        bp_data = f.read()
    bp_raw = z.ZstdDecompressor().stream_reader(
        io.BytesIO(bp_data[12:]),
        read_across_frames=True,
    ).read()
    pcnt = struct.unpack_from("<I", bp_raw, 0)[0]
    o = 5
    rows = []
    for i in range(pcnt):
        if bp_raw[o] == 0x11:
            psty = bp_raw[o + 1]
            if psty in (1, 2, 3):
                ridx = struct.unpack_from("<I", bp_raw, o + 72)[0]
                rlen = 84 if ridx == i else 81
                ridx, _dbid, uid = struct.unpack_from("<III", bp_raw, o + rlen - 12)
                nat_uid = struct.unpack_from("<I", bp_raw, o + 6)[0]
                club_uid = struct.unpack_from("<I", bp_raw, o + 14)[0]
                ca = struct.unpack_from("<H", bp_raw, o + 44)[0]
                pa = struct.unpack_from("<H", bp_raw, o + 50)[0]
                yr = struct.unpack_from("<H", bp_raw, o + 52)[0]
                rows.append((ridx, uid, psty, nat_uid, club_uid, ca, pa, yr))
                o += rlen
            elif psty == 4:
                ridx, _dbid, uid = struct.unpack_from("<III", bp_raw, o + 22)
                nat_uid = struct.unpack_from("<I", bp_raw, o + 6)[0]
                rows.append((ridx, uid, psty, nat_uid, 0xFFFFFFFF, 0, 0, 0))
                o += 34
            elif psty == 5:
                ridx, _dbid, uid = struct.unpack_from("<III", bp_raw, o + 10)
                rows.append((ridx, uid, psty, 0xFFFFFFFF, 0xFFFFFFFF, 0, 0, 0))
                o += 22
            else:
                p = bp_raw.find(struct.pack("<I", i), o + 10, o + 120)
                ridx, _dbid, uid = struct.unpack_from("<III", bp_raw, p)
                rows.append((ridx, uid, psty, 0xFFFFFFFF, 0xFFFFFFFF, 0, 0, 0))
                o = p + 12
        else:
            p = bp_raw.find(struct.pack("<I", i), o + 10, o + 120)
            ridx, _dbid, uid = struct.unpack_from("<III", bp_raw, p)
            rows.append((ridx, uid, 0, 0xFFFFFFFF, 0xFFFFFFFF, 0, 0, 0))
            o = p + 12
    return rows


def _extract_people_names(db_dir: str, basic_rows: list, names: dict) -> dict:
    """Pure-Python O(M) single-pass scan of people_db.dat (~4s, zero extra dependencies)."""
    with open(os.path.join(db_dir, "people_db.dat"), "rb") as f:
        pp_data = f.read()
    pp_raw = z.ZstdDecompressor().stream_reader(
        io.BytesIO(pp_data[12:]),
        read_across_frames=True,
    ).read()
    pcnt = len(basic_rows)
    uid_lut = [0] * pcnt
    for ridx, uid, _psty, _nat, _club, _ca, _pa, _yr in basic_rows:
        if ridx < pcnt:
            uid_lut[ridx] = uid

    n0, n1, n2 = names[0], names[1], names[2]
    max0, max1, max2 = len(n0), len(n1), len(n2)
    unpack_hdr = struct.Struct("<IBIBIBI").unpack_from
    unpack_3i = struct.Struct("<III").unpack_from

    ANCHOR = b"\xff\xff\xff\xff\xff\xff\xff\xff\x01\x00\x6c\x07"
    Z4 = b"\x00\x00\x00\x00"
    total = len(pp_raw)
    out = {}
    pos = 0

    while True:
        pos = pp_raw.find(ANCHOR, pos)
        if pos == -1:
            break
        cand = pos + 21  # 12B anchor + 9B flags/ids
        pos += 12
        if cand + 19 > total:
            continue
        fn_id, z1, sn_id, z2, cn_id, z3, slen = unpack_hdr(pp_raw, cand)
        if not (
            z1 == 0 and z2 == 0 and z3 == 0
            and (fn_id == 0xFFFFFFFF or fn_id < max0)
            and (sn_id == 0xFFFFFFFF or sn_id < max1)
            and (cn_id == 0xFFFFFFFF or cn_id < max2)
            and slen < 120
        ):
            continue
        # Scan forward up to 1600B for 00 00 00 00 followed by (ridx, uid, uid)
        scan_s = cand + 19 + slen
        scan_e = min(total - 12, scan_s + 1600)
        zpos = scan_s
        found_ridx = -1
        while True:
            zpos = pp_raw.find(Z4, zpos, scan_e)
            if zpos == -1:
                break
            # Skip to end of zero run (and check last 4 offsets in case ridx has leading 0 byte? No, LE!)
            p = zpos + 4
            while p < scan_e and pp_raw[p] == 0:
                p += 1
            # Check p (standard) and p-1, p-2, p-3 (in case ridx low byte(s) are 0x00, e.g. ridx=256!)
            for q in (p, p - 1, p - 2, p - 3):
                if q >= zpos + 4 and q + 12 <= total:
                    ridx, dbid, uid = unpack_3i(pp_raw, q)
                    if ridx < pcnt and dbid == uid and dbid > 0 and uid_lut[ridx] == uid:
                        found_ridx = ridx
                        break
            if found_ridx != -1:
                break
            zpos = p
        if found_ridx != -1:
            # Always keep the CLOSEST preceding name header to (ridx, uid, uid),
            # so a previous person whose record lacked Z4 can never shadow this person!
            fn_s = n0.get(fn_id, "")
            sn_s = n1.get(sn_id, "")
            cn_s = n2.get(cn_id, "")
            full_s = (
                pp_raw[cand + 19:cand + 19 + slen].decode("utf-8", "replace")
                if slen else ""
            )
            out[found_ridx] = (fn_s, sn_s, cn_s, full_s)
    return out


def build_index(db_dir: str = DEFAULT_DB_DIR, out_sqlite: str = DEFAULT_SQLITE_PATH):
    t0 = time.time()
    os.makedirs(os.path.dirname(out_sqlite), exist_ok=True)
    if os.path.exists(out_sqlite):
        os.remove(out_sqlite)

    print("Loading lang_db.dat and client_db.dat...")
    lng = _load_embedded_fmf(os.path.join(db_dir, "lang_db.dat"))
    cli = _load_embedded_fmf(os.path.join(db_dir, "client_db.dat"))

    # Parse EN (8) and ZH-CN (1000002) entity tables
    table_specs = [
        ("club", 3, "3.dat", _parse_clubs),
        ("nation", 10, "9.dat", _parse_nations),
        ("comp", 25, "25.dat", _parse_comps),
        ("city", 2, "2.dat", _parse_cities),
        ("stadium", 21, "21.dat", _parse_stadiums),
        ("award", 0, "0.dat", _parse_awards),
    ]

    conn = sqlite3.connect(out_sqlite)
    try:
        cur = conn.cursor()
        cur.executescript("""
            PRAGMA journal_mode = OFF;
            PRAGMA synchronous = OFF;
            CREATE TABLE entities (
                kind TEXT NOT NULL,
                dtty INTEGER NOT NULL,
                uid INTEGER NOT NULL,
                name_en TEXT,
                short_en TEXT,
                code TEXT,
                name_zh TEXT,
                short_zh TEXT,
                name_fold TEXT,
                short_fold TEXT,
                PRIMARY KEY (kind, uid)
            );
            CREATE TABLE people (
                uid INTEGER PRIMARY KEY,
                row_idx INTEGER,
                psty INTEGER,
                first_name TEXT,
                second_name TEXT,
                common_name TEXT,
                full_name TEXT,
                display_name TEXT,
                disp_fold TEXT,
                full_fold TEXT,
                sn_fold TEXT,
                nation_uid INTEGER,
                club_uid INTEGER,
                ca INTEGER,
                pa INTEGER,
                birth_year INTEGER
            );
        """)

        for kind, dtty, suffix, fn_parse in table_specs:
            en_map = fn_parse(_get_entry(lng, f"8_{suffix}"))
            zh_map = fn_parse(_get_entry(lng, f"1000002_{suffix}"))
            batch = []
            for uid, (en_full, en_short, code) in en_map.items():
                zh_full, zh_short, _ = zh_map.get(uid, ("", "", ""))
                batch.append((
                    kind, dtty, uid, en_full, en_short, code, zh_full, zh_short,
                    fold_ascii(en_full), fold_ascii(en_short),
                ))
            cur.executemany("INSERT OR REPLACE INTO entities VALUES (?,?,?,?,?,?,?,?,?,?)", batch)
            print(f"  Indexed {kind:8s}: {len(batch):7d} rows ({time.time()-t0:.1f}s)")

        # Load person name tables
        names = {}
        for idx_i in (0, 1, 2):
            d = _get_entry(cli, f"name_table_extra_{idx_i}.dat")
            cnt = struct.unpack_from("<I", d, 8)[0]; o = 12; tbl = {}
            for _ in range(cnt):
                nid = struct.unpack_from("<I", d, o)[0]; o += 4
                s, o = _rdstr(d, o)
                tbl[nid] = s
            names[idx_i] = tbl
        print(f"  Loaded person name tables ({time.time()-t0:.1f}s)")

        basic_rows = _parse_basic_people(db_dir)
        print(f"  Parsed basic_people_db.dat: {len(basic_rows)} people ({time.time()-t0:.1f}s)")

        pnames = _extract_people_names(db_dir, basic_rows, names)
        print(f"  Extracted people_db.dat names: {len(pnames)} named people ({time.time()-t0:.1f}s)")

        pbatch = []
        for ridx, uid, psty, nat_uid, club_uid, ca, pa, yr in basic_rows:
            fn_s, sn_s, cn_s, full_s = pnames.get(ridx, ("", "", "", ""))
            disp = cn_s or (f"{fn_s} {sn_s}".strip()) or full_s
            pbatch.append((
                uid, ridx, psty, fn_s, sn_s, cn_s, full_s, disp,
                fold_ascii(disp), fold_ascii(full_s), fold_ascii(sn_s),
                None if nat_uid == 0xFFFFFFFF else nat_uid,
                None if club_uid == 0xFFFFFFFF else club_uid,
                ca if ca <= 200 else 0,
                pa if pa <= 200 else 0,
                yr,
            ))
        cur.executemany("INSERT OR REPLACE INTO people VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", pbatch)

        print("  Building indexes...")
        cur.executescript("""
            CREATE INDEX idx_ent_en ON entities(kind, name_en COLLATE NOCASE);
            CREATE INDEX idx_ent_sh ON entities(kind, short_en COLLATE NOCASE);
            CREATE INDEX idx_ent_fold ON entities(kind, name_fold);
            CREATE INDEX idx_ent_shf ON entities(kind, short_fold);
            CREATE INDEX idx_ent_zh ON entities(kind, name_zh);
            CREATE INDEX idx_ent_shz ON entities(kind, short_zh);
            CREATE INDEX idx_ppl_disp ON people(display_name COLLATE NOCASE);
            CREATE INDEX idx_ppl_full ON people(full_name COLLATE NOCASE);
            CREATE INDEX idx_ppl_dfold ON people(disp_fold);
            CREATE INDEX idx_ppl_ffold ON people(full_fold);
            CREATE INDEX idx_ppl_sfold ON people(sn_fold);
            CREATE INDEX idx_ppl_sn ON people(second_name COLLATE NOCASE);
            CREATE INDEX idx_ppl_club ON people(club_uid);
            CREATE INDEX idx_ppl_ca ON people(ca DESC);
        """)
        conn.commit()
    finally:
        conn.close()
    print(f"Done! Built {out_sqlite} ({os.path.getsize(out_sqlite)/(1024*1024):.1f} MB) in {time.time()-t0:.1f}s")


def _has_fold_columns(conn: sqlite3.Connection, table: str, col: str) -> bool:
    cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    return col in cols


def _canonical_alias_uid(kind: str, query: str):
    q = query.strip()
    if kind in ("player", "person", "staff"):
        key = q.lower().replace("·", "").replace(" ", "")
        return CANONICAL_PERSON_ALIASES.get(key)
    tbl = CANONICAL_ENTITY_ALIASES.get(kind)
    if not tbl:
        return None
    return tbl.get(q.lower()) or tbl.get(fold_ascii(q))


def lookup_entity(kind: str, query: str, sqlite_path: str = DEFAULT_SQLITE_PATH,
                  limit: int = 10, club_uid: int = None) -> list:
    if not os.path.exists(sqlite_path):
        raise FileNotFoundError(f"Index not built yet: {sqlite_path}. Run: python tools/fm27_db_index.py build")
    conn = sqlite3.connect(sqlite_path)
    try:
        cur = conn.cursor()
        q = query.strip()
        qf = fold_ascii(q)

        if kind in ("player", "person", "staff"):
            if kind == "player":
                psty_filter = "AND p.psty IN (2, 3)"
            elif kind == "staff":
                psty_filter = "AND p.psty IN (1, 3)"
            else:
                psty_filter = ""
            club_filter = f"AND p.club_uid = {int(club_uid)}" if club_uid is not None else ""

            alias_uid = _canonical_alias_uid(kind, q)
            if alias_uid is not None:
                arow = cur.execute(
                    f"""
                    SELECT p.uid, p.display_name, p.full_name, p.ca, p.pa, p.birth_year,
                           c.short_en, c.short_zh, n.name_en, n.name_zh, p.club_uid, p.nation_uid, p.psty
                    FROM people p
                    LEFT JOIN entities c ON c.kind = 'club' AND c.uid = p.club_uid
                    LEFT JOIN entities n ON n.kind = 'nation' AND n.uid = p.nation_uid
                    WHERE p.uid = ? {psty_filter} {club_filter}
                    """,
                    (alias_uid,),
                ).fetchone()
                if arow:
                    return [{
                        "uid": arow[0], "name": arow[1], "full_name": arow[2], "ca": arow[3], "pa": arow[4],
                        "birth_year": arow[5], "club_en": arow[6], "club_zh": arow[7],
                        "nation_en": arow[8], "nation_zh": arow[9], "club_uid": arow[10],
                        "nation_uid": arow[11], "psty": arow[12],
                    }]

            has_fold = _has_fold_columns(conn, "people", "disp_fold")
            if not has_fold:
                conn.create_function("fm_fold", 1, fold_ascii)
                df_expr, ff_expr, sf_expr = "fm_fold(p.display_name)", "fm_fold(p.full_name)", "fm_fold(p.second_name)"
            else:
                df_expr, ff_expr, sf_expr = "p.disp_fold", "p.full_fold", "p.sn_fold"

            # Single-word queries (e.g. 'Mbappe', 'Modric', 'Vinicius', 'Haaland') rank exact
            # mononym/surname/first-word matches equally and sort by CA DESC so world-class stars rank #1.
            if " " not in qf:
                rank_sql = f"""
                    CASE
                      WHEN {df_expr} = ? OR {ff_expr} = ? OR {sf_expr} = ? OR {df_expr} LIKE ? THEN 0
                      ELSE 1
                    END AS rank
                """
                rank_params = (qf, qf, qf, f"{qf} %")
            else:
                rank_sql = f"""
                    CASE
                      WHEN {df_expr} = ? THEN 0
                      WHEN {ff_expr} = ? THEN 1
                      WHEN {sf_expr} = ? THEN 2
                      ELSE 3
                    END AS rank
                """
                rank_params = (qf, qf, qf)

            sql = f"""
                SELECT p.uid, p.display_name, p.full_name, p.ca, p.pa, p.birth_year,
                       c.short_en, c.short_zh, n.name_en, n.name_zh, p.club_uid, p.nation_uid, p.psty,
                       {rank_sql}
                FROM people p
                LEFT JOIN entities c ON c.kind = 'club' AND c.uid = p.club_uid
                LEFT JOIN entities n ON n.kind = 'nation' AND n.uid = p.nation_uid
                WHERE ({df_expr} LIKE ? OR {ff_expr} LIKE ? OR {sf_expr} LIKE ?) {psty_filter} {club_filter}
                ORDER BY rank ASC, p.ca DESC, p.uid ASC
                LIMIT ?
            """
            like = f"%{qf}%"
            rows = cur.execute(sql, (*rank_params, like, like, like, limit)).fetchall()
            return [
                {
                    "uid": r[0], "name": r[1], "full_name": r[2], "ca": r[3], "pa": r[4],
                    "birth_year": r[5], "club_en": r[6], "club_zh": r[7],
                    "nation_en": r[8], "nation_zh": r[9], "club_uid": r[10],
                    "nation_uid": r[11], "psty": r[12],
                }
                for r in rows
            ]
        else:
            ent_kind = "nation" if kind == "national_team" else kind
            alias_uid = _canonical_alias_uid(ent_kind, q)
            out = []
            seen_uids = set()
            if alias_uid is not None:
                arow = cur.execute(
                    "SELECT uid, name_en, short_en, code, name_zh, short_zh FROM entities WHERE kind = ? AND uid = ?",
                    (ent_kind, alias_uid),
                ).fetchone()
                if arow:
                    seen_uids.add(arow[0])
                    out.append({
                        "uid": arow[0], "name_en": arow[1], "short_en": arow[2], "code": arow[3],
                        "name_zh": arow[4], "short_zh": arow[5],
                    })
                    if len(out) >= limit:
                        return out

            has_fold = _has_fold_columns(conn, "entities", "name_fold")
            if not has_fold:
                conn.create_function("fm_fold", 1, fold_ascii)
                nf_expr, sf_expr = "fm_fold(name_en)", "fm_fold(short_en)"
            else:
                nf_expr, sf_expr = "name_fold", "short_fold"

            # Prefer canonical men's UIDs (< 2_000_000_000) and exact matches over fuzzy/women's duplicates
            sql = f"""
                SELECT uid, name_en, short_en, code, name_zh, short_zh,
                       CASE
                         WHEN ({nf_expr} = ? OR {sf_expr} = ? OR name_zh = ? OR short_zh = ?) AND uid < 2000000000 THEN 0
                         WHEN {nf_expr} = ? OR {sf_expr} = ? OR name_zh = ? OR short_zh = ? THEN 1
                         WHEN uid < 2000000000 THEN 2
                         ELSE 3
                       END AS rank
                FROM entities
                WHERE kind = ?
                  AND ({nf_expr} LIKE ? OR {sf_expr} LIKE ? OR name_zh LIKE ? OR short_zh LIKE ?)
                ORDER BY rank ASC, uid ASC
                LIMIT ?
            """
            like_f = f"%{qf}%"
            like_z = f"%{q}%"
            rows = cur.execute(
                sql,
                (qf, qf, q, q, qf, qf, q, q, ent_kind, like_f, like_f, like_z, like_z, limit + len(seen_uids)),
            ).fetchall()
            for r in rows:
                if r[0] in seen_uids:
                    continue
                seen_uids.add(r[0])
                out.append({
                    "uid": r[0], "name_en": r[1], "short_en": r[2], "code": r[3],
                    "name_zh": r[4], "short_zh": r[5],
                })
                if len(out) >= limit:
                    break
            return out
    finally:
        conn.close()


def get_entity_detail(kind: str, uid: int, sqlite_path: str = DEFAULT_SQLITE_PATH) -> dict:
    """Return full SQLite record for an entity or person UID, or None if not found."""
    if not os.path.isfile(sqlite_path):
        raise FileNotFoundError(f"Index not built yet: {sqlite_path}. Run: python fm27.py init")
    conn = sqlite3.connect(sqlite_path)
    try:
        cur = conn.cursor()
        if kind in ("player", "person", "staff"):
            r = cur.execute(
                """
                SELECT p.uid, p.display_name, p.full_name, p.first_name, p.second_name, p.common_name,
                       p.ca, p.pa, p.birth_year, p.psty, p.club_uid, p.nation_uid,
                       c.name_en, c.name_zh, n.name_en, n.name_zh
                FROM people p
                LEFT JOIN entities c ON c.kind = 'club' AND c.uid = p.club_uid
                LEFT JOIN entities n ON n.kind = 'nation' AND n.uid = p.nation_uid
                WHERE p.uid = ?
                """,
                (int(uid),),
            ).fetchone()
            if not r:
                return None
            return {
                "kind": "person", "uid": r[0], "name": r[1], "full_name": r[2],
                "first_name": r[3], "second_name": r[4], "common_name": r[5],
                "ca": r[6], "pa": r[7], "birth_year": r[8], "psty": r[9],
                "club_uid": r[10], "nation_uid": r[11],
                "club_en": r[12], "club_zh": r[13], "nation_en": r[14], "nation_zh": r[15],
            }
        ent_kind = "nation" if kind == "national_team" else kind
        r = cur.execute(
            "SELECT uid, dtty, name_en, short_en, code, name_zh, short_zh FROM entities WHERE kind = ? AND uid = ?",
            (ent_kind, int(uid)),
        ).fetchone()
        if not r:
            return None
        return {
            "kind": ent_kind, "uid": r[0], "dtty": r[1],
            "name_en": r[2], "short_en": r[3], "code": r[4],
            "name_zh": r[5], "short_zh": r[6],
        }
    finally:
        conn.close()


def list_club_squad(club_name_or_uid, include_staff: bool = False, limit: int = 100,
                    sqlite_path: str = DEFAULT_SQLITE_PATH) -> dict:
    """List all players (and optionally staff) currently contracted to a club in 2700_fm SQLite."""
    club_uid = resolve_uid("club", club_name_or_uid, sqlite_path=sqlite_path)
    club_info = get_entity_detail("club", club_uid, sqlite_path=sqlite_path)
    conn = sqlite3.connect(sqlite_path)
    try:
        psty_sql = "AND p.psty IN (1, 2, 3)" if include_staff else "AND p.psty IN (2, 3)"
        rows = conn.execute(
            f"""
            SELECT p.uid, p.display_name, p.full_name, p.ca, p.pa, p.birth_year, p.psty,
                   n.name_en, n.name_zh, p.nation_uid
            FROM people p
            LEFT JOIN entities n ON n.kind = 'nation' AND n.uid = p.nation_uid
            WHERE p.club_uid = ? {psty_sql}
            ORDER BY CASE WHEN p.psty IN (2, 3) THEN 0 ELSE 1 END, p.ca DESC, p.uid ASC
            LIMIT ?
            """,
            (club_uid, limit),
        ).fetchall()
        members = [
            {
                "uid": r[0], "name": r[1], "full_name": r[2], "ca": r[3], "pa": r[4],
                "birth_year": r[5], "psty": r[6],
                "role_type": "player" if r[6] in (2, 3) else "staff",
                "nation_en": r[7], "nation_zh": r[8], "nation_uid": r[9],
            }
            for r in rows
        ]
        return {"club": club_info or {"uid": club_uid}, "count": len(members), "members": members}
    finally:
        conn.close()


def entity_exists(kind: str, uid: int, sqlite_path: str = DEFAULT_SQLITE_PATH) -> bool:
    """Return True if `uid` exists in the given entity kind (`player`/`person`/`staff`/`club`/...) in SQLite."""
    if not os.path.isfile(sqlite_path):
        return True
    conn = sqlite3.connect(sqlite_path)
    try:
        if kind in ("player", "person", "staff"):
            row = conn.execute("SELECT 1 FROM people WHERE uid = ?", (int(uid),)).fetchone()
        else:
            ent_kind = "nation" if kind == "national_team" else kind
            row = conn.execute(
                "SELECT 1 FROM entities WHERE kind = ? AND uid = ?", (ent_kind, int(uid))
            ).fetchone()
        return row is not None
    finally:
        conn.close()


def check_name_resolution(kind: str, name_or_id, sqlite_path: str = DEFAULT_SQLITE_PATH,
                          club_uid: int = None) -> dict:
    """Resolve an entity name or UID and report exact/fuzzy/ambiguous/missing status."""
    if isinstance(name_or_id, int):
        exists = entity_exists(kind, name_or_id, sqlite_path=sqlite_path)
        return {"status": "uid_ok" if exists else "uid_missing", "uid": name_or_id, "candidates": []}
    s = str(name_or_id).strip()
    if s.lstrip("-").isdigit():
        uid = int(s)
        exists = entity_exists(kind, uid, sqlite_path=sqlite_path)
        return {"status": "uid_ok" if exists else "uid_missing", "uid": uid, "candidates": []}
    if not os.path.isfile(sqlite_path):
        return {"status": "no_index", "uid": None, "candidates": []}
    ent_kind = "nation" if kind == "national_team" else kind
    alias_uid = _canonical_alias_uid(ent_kind, s)
    if alias_uid is not None and entity_exists(ent_kind, alias_uid, sqlite_path=sqlite_path):
        return {"status": "exact", "uid": alias_uid, "candidates": []}
    hits = lookup_entity(kind, s, sqlite_path=sqlite_path, limit=5, club_uid=club_uid)
    if not hits:
        return {"status": "not_found", "uid": None, "candidates": []}
    qf = fold_ascii(s)
    if kind in ("player", "person", "staff"):
        exact = [h for h in hits if fold_ascii(h["name"] or "") == qf or fold_ascii(h["full_name"] or "") == qf]
        if len(exact) == 1 and hits[0]["uid"] == exact[0]["uid"]:
            return {"status": "exact", "uid": exact[0]["uid"], "candidates": hits[:3]}
        if len(hits) == 1:
            return {"status": "fuzzy_unique", "uid": hits[0]["uid"], "candidates": hits}
        return {"status": "ambiguous", "uid": hits[0]["uid"], "candidates": hits[:3]}
    else:
        exact = [
            h for h in hits
            if fold_ascii(h["name_en"] or "") == qf
            or fold_ascii(h["short_en"] or "") == qf
            or (h["name_zh"] or "") == s
            or (h["short_zh"] or "") == s
        ]
        # Filter exact hits to canonical men's UIDs when both men's and women's (2e9+) exist
        exact_men = [h for h in exact if h["uid"] < 2000000000]
        if len(exact_men) == 1:
            return {"status": "exact", "uid": exact_men[0]["uid"], "candidates": hits[:3]}
        if len(exact) == 1:
            return {"status": "exact", "uid": exact[0]["uid"], "candidates": hits[:3]}
        if len(exact) > 1:
            return {"status": "ambiguous", "uid": exact[0]["uid"], "candidates": exact[:3]}
        if len(hits) == 1:
            return {"status": "fuzzy_unique", "uid": hits[0]["uid"], "candidates": hits}
        return {"status": "ambiguous", "uid": hits[0]["uid"], "candidates": hits[:3]}


_PEOPLE_ANCHOR = b"\xff\xff\xff\xff\xff\xff\xff\xff\x01\x00\x6c\x07"
_NP_PSTY3_MARKER = b"\xff\xff\xff\xff\xff\xff\xff\x00\x00"
_BASIC_PEOPLE_CACHE: dict = {}


def _is_valid_attr_vec(seq) -> bool:
    return all(b <= 20 or b >= 252 for b in seq)


def parse_people_record_slice(buf: bytes, idx: int, ridx: int, psty: int) -> dict:
    """Decode Player (69B) and/or NonPlayer (52B + jobs15) fields from ``people_db.dat`` around ``idx``.

    ``idx`` is the byte offset of ``struct.pack('<III', ridx, uid, uid)`` inside ``buf``.
    Returns ``None`` if the slice does not contain a valid ``psty in (1, 2, 3)`` layout.
    """
    if psty not in (1, 2, 3) or idx < 12 or idx + 12 > len(buf):
        return None
    pat_ridx = struct.pack("<I", ridx)
    s0 = max(12, idx - 4096)
    p_start = None
    sp = s0
    while sp < idx - 20:
        sp = buf.find(pat_ridx, sp, idx - 20)
        if sp == -1:
            break
        if buf[sp - 8:sp - 4] == buf[sp - 4:sp] and buf[sp - 8:sp - 4] != b"\x00\x00\x00\x00" and buf[sp + 4] == psty:
            p_start = sp
            break
        sp += 1
    if p_start is None:
        return None

    out: dict = {"ridx": ridx, "psty": psty}
    if psty in (2, 3):
        if p_start + 104 > idx:
            return None
        pos15 = list(buf[p_start + 35:p_start + 50])
        atr54 = list(buf[p_start + 50:p_start + 104])
        if not (_is_valid_attr_vec(pos15) and _is_valid_attr_vec(atr54)):
            return None
        ca_p, pa_p = struct.unpack_from("<HH", buf, p_start + 11)
        out["player"] = {
            "ca": ca_p,
            "pa": pa_p,
            "positions": pos15,
            "attributes": atr54,
        }

    if psty in (1, 3):
        if psty == 1:
            cn = buf[p_start + 5]
            off_52 = p_start + 27 + 7 * cn
            if off_52 + 52 > idx or buf[off_52 - 1] != 12:
                return None
            ca_np, pa_np = struct.unpack_from("<HH", buf, off_52 - 14)
            np52 = list(buf[off_52:off_52 + 52])
        else:
            seg_start = p_start + 104
            seg = buf[seg_start:idx]
            pos = len(seg)
            off_np = -1
            while True:
                hit = seg.rfind(_NP_PSTY3_MARKER, 0, pos)
                if hit == -1:
                    break
                if hit + 81 <= len(seg) and seg[hit + 28] == 12 and _is_valid_attr_vec(seg[hit + 29:hit + 81]):
                    off_np = hit
                    break
                pos = hit
            if off_np == -1:
                return None
            ca_np, pa_np = struct.unpack_from("<HH", seg, off_np + 15)
            np52 = list(seg[off_np + 29:off_np + 81])
        if not _is_valid_attr_vec(np52):
            return None

        a_off = buf.rfind(_PEOPLE_ANCHOR, max(0, idx - 2500), idx)
        if (
            a_off >= 33
            and buf[a_off - 33] == 1
            and buf[a_off - 17:a_off - 13] == b"\x00\x00\x00\x00"
            and all(b <= 20 for b in buf[a_off - 32:a_off - 17])
        ):
            jdb = list(buf[a_off - 32:a_off - 17])
            jobs_16 = jdb[:7] + [0] + jdb[7:15]
        else:
            jobs_16 = [0] * 16

        out["non_player"] = {
            "ca": ca_np,
            "pa": pa_np,
            "jobs_16": jobs_16,
            "attributes": np52,
        }

    return out


def _get_basic_people_lut(db_dir: str) -> dict:
    bp_path = os.path.join(db_dir, "basic_people_db.dat")
    mtime = os.path.getmtime(bp_path)
    cached = _BASIC_PEOPLE_CACHE.get(db_dir)
    if cached and cached[0] == mtime:
        return cached[1]
    rows = _parse_basic_people(db_dir)
    by_uid = {uid: row for row in rows if (uid := row[1]) > 0}
    _BASIC_PEOPLE_CACHE[db_dir] = (mtime, by_uid)
    return by_uid


def read_db_people_attributes(uids, db_dir: str = None) -> dict:
    """Load exact base Player/NonPlayer vectors from ``2700_fm/people_db.dat`` for ``uids``.

    Degrades cleanly to ``{}`` when ``basic_people_db.dat`` or ``people_db.dat`` is absent
    (e.g., offline CI environments without FM27 installed).
    """
    target_uids = sorted({int(u) for u in uids if u is not None})
    if not target_uids:
        return {}
    use_dir = db_dir or DEFAULT_DB_DIR
    bp_path = os.path.join(use_dir, "basic_people_db.dat")
    pp_path = os.path.join(use_dir, "people_db.dat")
    if not (os.path.isfile(bp_path) and os.path.isfile(pp_path)):
        return {}

    by_uid = _get_basic_people_lut(use_dir)
    targets = []
    for u in target_uids:
        row = by_uid.get(u)
        if row and row[2] in (1, 2, 3):
            targets.append(row)
    if not targets:
        return {}

    with open(pp_path, "rb") as f:
        pp_data = f.read()
    pp_raw = z.ZstdDecompressor().stream_reader(io.BytesIO(pp_data[12:]), read_across_frames=True).read()

    out = {}
    if len(targets) <= 30:
        for ridx, uid, psty, nat_uid, club_uid, ca, pa, yr in targets:
            idx = pp_raw.find(struct.pack("<III", ridx, uid, uid))
            if idx == -1:
                continue
            parsed = parse_people_record_slice(pp_raw, idx, ridx, psty)
            if parsed:
                parsed.update({
                    "uid": uid, "basic_ca": ca, "basic_pa": pa,
                    "nation_uid": nat_uid, "club_uid": club_uid, "birth_year": yr,
                })
                out[uid] = parsed
        return out

    # Single-pass scan for large batch requests (>30 UIDs)
    target_by_ridx = {row[0]: row for row in targets}
    unpack_3i = struct.Struct("<III").unpack_from
    Z4 = b"\x00\x00\x00\x00"
    total = len(pp_raw)
    pos = 0
    remaining = len(target_by_ridx)
    while remaining > 0:
        pos = pp_raw.find(_PEOPLE_ANCHOR, pos)
        if pos == -1:
            break
        cand = pos + 21
        pos += 12
        if cand + 19 > total:
            continue
        slen = struct.unpack_from("<I", pp_raw, cand + 15)[0]
        if slen >= 120:
            continue
        scan_s = cand + 19 + slen
        scan_e = min(total - 12, scan_s + 1600)
        zpos = scan_s
        while True:
            zpos = pp_raw.find(Z4, zpos, scan_e)
            if zpos == -1:
                break
            p = zpos + 4
            while p < scan_e and pp_raw[p] == 0:
                p += 1
            hit_row = None
            hit_idx = -1
            for q in (p, p - 1, p - 2, p - 3):
                if q >= zpos + 4 and q + 12 <= total:
                    rx, dbid, uid = unpack_3i(pp_raw, q)
                    row = target_by_ridx.get(rx)
                    if row and dbid == uid and row[1] == uid:
                        hit_row = row
                        hit_idx = q
                        break
            if hit_row:
                ridx, uid, psty, nat_uid, club_uid, ca, pa, yr = hit_row
                parsed = parse_people_record_slice(pp_raw, hit_idx, ridx, psty)
                if parsed:
                    parsed.update({
                        "uid": uid, "basic_ca": ca, "basic_pa": pa,
                        "nation_uid": nat_uid, "club_uid": club_uid, "birth_year": yr,
                    })
                    out[uid] = parsed
                    remaining -= 1
                break
            zpos = p
    return out


def resolve_uid(kind: str, name_or_id, sqlite_path: str = DEFAULT_SQLITE_PATH,
                club_uid: int = None) -> int:
    if isinstance(name_or_id, int):
        return name_or_id
    s = str(name_or_id).strip()
    if s.lstrip("-").isdigit():
        return int(s)
    hits = lookup_entity(kind, s, sqlite_path=sqlite_path, limit=3, club_uid=club_uid)
    if not hits:
        raise ValueError(f"Could not find FM27 {kind} matching {name_or_id!r}")
    return hits[0]["uid"]


def main():
    ap = argparse.ArgumentParser(description="FM27 offline entity UID index builder & lookup")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_b = sub.add_parser("build", help="Build work/db/fm27_entities.sqlite from local FM27 2700_fm")
    p_b.add_argument("--db-dir", default=DEFAULT_DB_DIR)
    p_b.add_argument("--out", default=DEFAULT_SQLITE_PATH)

    p_f = sub.add_parser("find", help="Search entities by EN or ZH-CN name")
    p_f.add_argument("kind", choices=["player", "person", "staff", "club", "nation", "comp", "city", "stadium", "award"])
    p_f.add_argument("query")
    p_f.add_argument("--club", default=None, help="Filter player/person search by club name or UID")
    p_f.add_argument("--limit", type=int, default=10)

    args = ap.parse_args()
    if args.cmd == "build":
        build_index(args.db_dir, args.out)
    elif args.cmd == "find":
        club_uid = resolve_uid("club", args.club) if args.club else None
        hits = lookup_entity(args.kind, args.query, limit=args.limit, club_uid=club_uid)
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


if __name__ == "__main__":
    main()
