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
import sqlite3
import struct
import sys
import time
import zstandard as z

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fmf_decrypt

import re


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
    b = open(path, "rb").read()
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
    cnt = struct.unpack_from("<I", d, 8)[0]; o = 12; rows = {}
    for _ in range(cnt):
        uid = struct.unpack_from("<I", d, o)[0]; o += 4
        name, o = _rdstr(d, o); o += 1
        short, o = _rdstr(d, o); o += 1
        three, o = _rdstr(d, o)
        _nat, o = _rdstr(d, o); o += 1
        rows[uid] = (name, short, three)
    return rows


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
    bp_raw = z.ZstdDecompressor().stream_reader(
        io.BytesIO(open(os.path.join(db_dir, "basic_people_db.dat"), "rb").read()[12:]),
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
    pp_raw = z.ZstdDecompressor().stream_reader(
        io.BytesIO(open(os.path.join(db_dir, "people_db.dat"), "rb").read()[12:]),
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
            batch.append((kind, dtty, uid, en_full, en_short, code, zh_full, zh_short))
        cur.executemany("INSERT OR REPLACE INTO entities VALUES (?,?,?,?,?,?,?,?)", batch)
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
            None if nat_uid == 0xFFFFFFFF else nat_uid,
            None if club_uid == 0xFFFFFFFF else club_uid,
            ca if ca <= 200 else 0,
            pa if pa <= 200 else 0,
            yr,
        ))
    cur.executemany("INSERT OR REPLACE INTO people VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", pbatch)

    print("  Building indexes...")
    cur.executescript("""
        CREATE INDEX idx_ent_en ON entities(kind, name_en COLLATE NOCASE);
        CREATE INDEX idx_ent_sh ON entities(kind, short_en COLLATE NOCASE);
        CREATE INDEX idx_ent_zh ON entities(kind, name_zh);
        CREATE INDEX idx_ent_shz ON entities(kind, short_zh);
        CREATE INDEX idx_ppl_disp ON people(display_name COLLATE NOCASE);
        CREATE INDEX idx_ppl_full ON people(full_name COLLATE NOCASE);
        CREATE INDEX idx_ppl_sn ON people(second_name COLLATE NOCASE);
        CREATE INDEX idx_ppl_club ON people(club_uid);
        CREATE INDEX idx_ppl_ca ON people(ca DESC);
    """)
    conn.commit()
    conn.close()
    print(f"Done! Built {out_sqlite} ({os.path.getsize(out_sqlite)/(1024*1024):.1f} MB) in {time.time()-t0:.1f}s")


def lookup_entity(kind: str, query: str, sqlite_path: str = DEFAULT_SQLITE_PATH,
                  limit: int = 10, club_uid: int = None) -> list:
    if not os.path.exists(sqlite_path):
        raise FileNotFoundError(f"Index not built yet: {sqlite_path}. Run: python tools/fm27_db_index.py build")
    conn = sqlite3.connect(sqlite_path)
    cur = conn.cursor()
    q = query.strip()

    if kind in ("player", "person", "staff"):
        # Rank exact display_name / full_name first, then LIKE, ordered by CA DESC
        psty_filter = "AND p.psty IN (2, 3)" if kind == "player" else ""
        club_filter = f"AND p.club_uid = {int(club_uid)}" if club_uid is not None else ""
        sql = f"""
            SELECT p.uid, p.display_name, p.full_name, p.ca, p.pa, p.birth_year,
                   c.short_en, c.short_zh, n.name_en, n.name_zh, p.club_uid, p.nation_uid, p.psty,
                   CASE
                     WHEN LOWER(p.display_name) = LOWER(?) THEN 0
                     WHEN LOWER(p.full_name) = LOWER(?) THEN 1
                     WHEN LOWER(p.second_name) = LOWER(?) THEN 2
                     ELSE 3
                   END AS rank
            FROM people p
            LEFT JOIN entities c ON c.kind = 'club' AND c.uid = p.club_uid
            LEFT JOIN entities n ON n.kind = 'nation' AND n.uid = p.nation_uid
            WHERE (p.display_name LIKE ? OR p.full_name LIKE ?) {psty_filter} {club_filter}
            ORDER BY rank ASC, p.ca DESC, p.uid ASC
            LIMIT ?
        """
        like = f"%{q}%"
        rows = cur.execute(sql, (q, q, q, like, like, limit)).fetchall()
        conn.close()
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
        # Rank exact match (EN or ZH) first, and prefer lower UID (men's / canonical club) over 2e9 women's duplicates
        sql = """
            SELECT uid, name_en, short_en, code, name_zh, short_zh,
                   CASE
                     WHEN LOWER(name_en) = LOWER(?) OR LOWER(short_en) = LOWER(?)
                       OR name_zh = ? OR short_zh = ? THEN 0
                     ELSE 1
                   END AS rank
            FROM entities
            WHERE kind = ?
              AND (name_en LIKE ? OR short_en LIKE ? OR name_zh LIKE ? OR short_zh LIKE ?)
            ORDER BY rank ASC, uid ASC
            LIMIT ?
        """
        like = f"%{q}%"
        rows = cur.execute(sql, (q, q, q, q, kind, like, like, like, like, limit)).fetchall()
        conn.close()
        return [
            {
                "uid": r[0], "name_en": r[1], "short_en": r[2], "code": r[3],
                "name_zh": r[4], "short_zh": r[5],
            }
            for r in rows
        ]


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
