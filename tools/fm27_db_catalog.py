"""Verified built-in FM27 database FourCC field catalog.

Provides offline, Editor-27-independent metadata (exact table `dtty`, semantic
value type, min/max bounds, and EN/ZH names) for all core FM27 database fields
used in player, staff, club, stadium, competition, nation, national team, city,
and award patches.

Used by:
  - `fm27_schema.py`: enriches `load_schema()` so `fm27.py schema` works offline
    even without Editor 27 installed.
  - `dbc_codec.py`: powers table-mismatch guards, case-typo suggestions, range
    checks, and automatic date/color/reference coercion in `PatchBuilder`.
  - `fm27_validate.py` & `fm27_db_verify.py`: powers pre-build spec validation
    and post-build 10-point DB patch semantic verification.
"""
from typing import Dict, List, Optional, Tuple

from fm27_db_catalog_data import (
    DEBUG_ONLY_FIELD_PAIRS,
    READ_ONLY_FIELD_PAIRS,
    SCHEMA_FIELD_ROWS,
)

# Table ID (dtty) -> entity slug used by fm27_schema / fm27_db_index
DTTY_TO_ENTITY = {
    0: "award",
    1: "person",
    2: "city",
    3: "club",
    5: "continent",
    6: "injury",
    7: "media_source",
    8: "language",
    9: "national_team",
    10: "nation",
    18: "derby",
    19: "region",
    21: "stadium",
    23: "stage_name",
    24: "team",
    25: "competition",
    27: "weather",
    35: "description",
    41: "currency",
    47: "local_region",
    55: "database",
    56: "agreement",
}

# Ref target kind -> (binary record sub-tag, fm27_db_index lookup kind, target dtty)
# Sub-tags verified against editor.exe (0x140609010 switch table & 0x140895ca2)
REF_TARGET_META = {
    "award": ("awrd", "award", 0),
    "person": ("Pers", "person", 1),
    "city": ("city", "city", 2),
    "club": ("Ttea", "club", 3),
    "cont": ("cont", None, 5),
    "injury": ("injr", None, 6),
    "media_source": ("MedS", None, 7),
    "lang": ("lang", None, 8),
    "national_team": ("Nnat", "nation", 9),
    "nation": ("Nnat", "nation", 10),
    "derby": ("derb", None, 18),
    "region": ("regi", None, 19),
    "stadium": ("stad", "stadium", 21),
    "stage_name": ("stgn", None, 23),
    "team": ("Ttea", None, 24),
    "comp": ("comp", "comp", 25),
    "weather": ("wthr", None, 27),
    "currency": ("curr", None, 41),
    "local_region": ("lcrg", None, 47),
    "agreement": ("agrm", None, 56),
}


def _f(code: str, dtty: int, entity: str, kind: str, name: str,
       mn=None, mx=None, category: str = "", nullable: bool = False,
       allow_neg_pa: bool = False) -> Tuple[str, dict]:
    entry = {
        "code": code,
        "dtty": dtty,
        "entity": entity,
        "type": kind,
        "name": name,
        "top_level": True,
    }
    if category:
        entry["category"] = category
    if mn is not None:
        entry["min"] = mn
    if mx is not None:
        entry["max"] = mx
    if nullable:
        entry["nullable"] = True
    if allow_neg_pa:
        entry["allow_neg_pa"] = True
    return code, entry


_ENTRIES = [
    # --- Person (dtty=1): Bio / Identity / Appearance ---
    _f("Pfna", 1, "player", "string", "First Name / 名", category="Bio"),
    _f("Psna", 1, "player", "string", "Second Name / 姓", category="Bio"),
    _f("Pfln", 1, "player", "string", "Full Name / 全名", category="Bio"),
    _f("Pcna", 1, "player", "string", "Common Name / 常用名", category="Bio"),
    _f("PShN", 1, "player", "string", "Shirt Name / 球衣印字", category="Bio"),
    _f("Pdob", 1, "player", "date", "Date of Birth / 出生日期", category="Bio"),
    _f("Pife", 1, "player", "bool", "Is Female / 女性", category="Bio"),
    _f("Peth", 1, "player", "int", "Ethnicity / 种族", mn=-1, mx=10, category="Appearance"),
    _f("Pskt", 1, "player", "int", "Skin Tone (enum -1..19) / 肤色", mn=-1, mx=19, category="Appearance"),
    _f("Phcl", 1, "player", "int", "Hair Colour / 发色", mn=-1, mx=10, category="Appearance"),
    _f("Phln", 1, "player", "int", "Hair Length / 发型长度", mn=-1, mx=5, category="Appearance"),
    _f("Pbdt", 1, "player", "int", "Body Type / 体型", mn=0, mx=6, category="Appearance"),
    _f("Phes", 1, "player", "int", "Height (cm) / 身高", mn=0, mx=210, category="Bio"),
    _f("Pwei", 1, "player", "int", "Weight (kg) / 体重", mn=35, mx=150, category="Bio"),
    _f("Pcbi", 1, "player", "ref:city", "Birth City / 出生城市", category="Bio", nullable=True),
    _f("Pnti", 1, "player", "ref:nation", "Nationality / 国籍", category="Bio"),
    _f("PnrI", 1, "player", "int", "Nationality Info / 国籍说明", mn=0, mx=100, category="Bio"),
    _f("PNRs", 1, "player", "list", "Second Nationalities / 第二国籍列表", category="Bio"),
    _f("Piap", 1, "player", "int", "International Caps / 国家队出场", mn=0, mx=255, category="International"),
    _f("Pigl", 1, "player", "int", "International Goals / 国家队进球", mn=0, mx=255, category="International"),
    _f("Puia", 1, "player", "int", "U21 International Caps / U21出场", mn=0, mx=255, category="International"),
    _f("Puig", 1, "player", "int", "U21 International Goals / U21进球", mn=0, mx=255, category="International"),

    # --- Person (dtty=1): Club / Contract / Loan / Future Transfer ---
    _f("Pcti", 1, "player", "ref:club", "Club / 所属俱乐部", category="Contract", nullable=True),
    _f("PCJO", 1, "player", "int", "Club Job / 俱乐部职位", mn=0, mx=100, category="Contract"),
    _f("Pces", 1, "player", "int", "Contract Type / 合同类型", mn=0, mx=10, category="Contract"),
    _f("Pcjd", 1, "player", "date", "Date Joined Club / 加盟日期", category="Contract"),
    _f("Pcsd", 1, "player", "date", "Contract Signed Date / 签约日期", category="Contract"),
    _f("Pcex", 1, "player", "date", "Contract Expiry Date / 合同到期日", category="Contract"),
    _f("Pcwg", 1, "player", "int", "Wage / 周薪", mn=0, mx=3500000, category="Contract"),
    _f("Psnu", 1, "player", "int", "Squad Number / 球衣号码", mn=1, mx=99, category="Contract"),
    _f("Ppsq", 1, "player", "int", "Preferred Squad Number / 偏好号码", mn=1, mx=99, category="Contract"),
    _f("PMsq", 1, "player", "int", "Squad Status / 球队梯队归属", mn=0, mx=40, category="Contract"),

    # Loan fields
    _f("Pion", 1, "player", "bool", "Is On Loan / 是否外租", category="Loan"),
    _f("PLcl", 1, "player", "ref:club", "Loaning Club / 租借去向俱乐部", category="Loan", nullable=True),
    _f("PLsd", 1, "player", "date", "Loan Start Date / 租借开始日期", category="Loan"),
    _f("PLed", 1, "player", "date", "Loan End Date / 租借结束日期", category="Loan"),
    _f("PLfb", 1, "player", "int", "Loan Fee To Buy / 租借买断费", mn=-1, mx=1000000000, category="Loan"),
    _f("PLmf", 1, "player", "int", "Loan Monthly Fee / 月租借费", mn=-1, mx=1000000000, category="Loan"),
    _f("PLwc", 1, "player", "int", "Loan Wage Percentage / 承担工资比例", mn=0, mx=100, category="Loan"),
    _f("PLwg", 1, "player", "int", "Loan Wage Paid / 租借承担周薪", mn=0, mx=1000000, category="Loan"),
    _f("PLbr", 1, "player", "bool", "Loan Can Be Recalled / 允许召回", category="Loan"),
    _f("PLic", 1, "player", "bool", "Loan Can Play In Cup / 允许踢杯赛", category="Loan"),
    _f("PLoc", 1, "player", "bool", "Loan Can Play Against Parent / 允许对母队出场", category="Loan"),
    _f("PLsn", 1, "player", "int", "Loan Squad Number / 租借球衣号", mn=1, mx=99, category="Loan"),

    # Future transfer fields
    _f("PFcl", 1, "player", "ref:club", "Future Transfer Club / 未来转会俱乐部", category="Future Transfer", nullable=True),
    _f("PFdt", 1, "player", "date", "Future Transfer Date / 未来转会日期", category="Future Transfer"),
    _f("PFtf", 1, "player", "int", "Future Transfer Fee / 未来转会费", mn=0, mx=1000000000, category="Future Transfer"),
    _f("PFwa", 1, "player", "int", "Future Transfer Wage / 未来转会周薪", mn=0, mx=1000000, category="Future Transfer"),
    _f("PFed", 1, "player", "date", "Future Transfer Contract Expiry / 未来合同到期日", category="Future Transfer"),
    _f("PFcs", 1, "player", "int", "Future Transfer Contract Type / 未来合同类型", mn=0, mx=10, category="Future Transfer"),
    _f("PFns", 1, "player", "int", "Future Transfer Sell-On % / 二次转会分成%", mn=1, mx=100, category="Future Transfer"),
    _f("PFfr", 1, "player", "int", "Future Transfer Release Clause / 未来解约金", mn=1, mx=1000000000, category="Future Transfer"),

    # Person lists
    _f("Phgc", 1, "player", "list", "Home Grown Club / 俱乐部青训归属", category="Home Grown"),
    _f("Phgn", 1, "player", "list", "Home Grown Nation / 国家青训归属", category="Home Grown"),
    _f("Pfvc", 1, "player", "list", "Favourite Clubs / 喜爱俱乐部", category="Relations"),
    _f("Pdsc", 1, "player", "list", "Disliked Clubs / 厌恶俱乐部", category="Relations"),
    _f("Pfvp", 1, "player", "list", "Favourite People / 喜爱人物", category="Relations"),
    _f("Pdsp", 1, "player", "list", "Disliked People / 厌恶人物", category="Relations"),
    _f("Plhs", 1, "player", "list", "Playing History / 生涯出场履历", category="History"),
    _f("PElg", 1, "player", "list", "Extra Spoken Languages / 额外语言", category="Languages"),

    # --- Person (dtty=1): Ability & Reputation ---
    _f("PCAB", 1, "player", "int", "Current Ability (CA) / 当前能力", mn=0, mx=200, category="Ability"),
    _f("PPAB", 1, "player", "int", "Potential Ability (PA) / 潜力能力", mn=-100, mx=200, category="Ability", allow_neg_pa=True),
    _f("PCRP", 1, "player", "int", "Current Reputation / 当前声望", mn=0, mx=200, category="Reputation"),
    _f("PHRP", 1, "player", "int", "Home Reputation / 国内声望", mn=0, mx=200, category="Reputation"),
    _f("PWRP", 1, "player", "int", "World Reputation / 世界声望", mn=0, mx=200, category="Reputation"),

    # --- Person (dtty=1): 14 Positions ---
    _f("Pgoa", 1, "player", "int", "Position: GK / 门将", mn=0, mx=20, category="Positions"),
    _f("Pdls", 1, "player", "int", "Position: DL / 左后卫", mn=0, mx=20, category="Positions"),
    _f("Pdce", 1, "player", "int", "Position: DC / 中后卫", mn=0, mx=20, category="Positions"),
    _f("Pdrs", 1, "player", "int", "Position: DR / 右后卫", mn=0, mx=20, category="Positions"),
    _f("Pwbl", 1, "player", "int", "Position: WBL / 左翼卫", mn=0, mx=20, category="Positions"),
    _f("Pdmc", 1, "player", "int", "Position: DM / 后腰", mn=0, mx=20, category="Positions"),
    _f("Pwbr", 1, "player", "int", "Position: WBR / 右翼卫", mn=0, mx=20, category="Positions"),
    _f("Pmls", 1, "player", "int", "Position: ML / 左前卫", mn=0, mx=20, category="Positions"),
    _f("Pmce", 1, "player", "int", "Position: MC / 中前卫", mn=0, mx=20, category="Positions"),
    _f("Pmrs", 1, "player", "int", "Position: MR / 右前卫", mn=0, mx=20, category="Positions"),
    _f("Paml", 1, "player", "int", "Position: AML / 左边锋", mn=0, mx=20, category="Positions"),
    _f("Pamc", 1, "player", "int", "Position: AMC / 前腰", mn=0, mx=20, category="Positions"),
    _f("Pamr", 1, "player", "int", "Position: AMR / 右边锋", mn=0, mx=20, category="Positions"),
    _f("Pace", 1, "player", "int", "Position: ST / 中锋", mn=0, mx=20, category="Positions"),

    # --- Person (dtty=1): Dual Feet & Technical (14) ---
    _f("PDlf", 1, "player", "int", "Left Foot / 左脚熟练度", mn=1, mx=20, category="Attributes"),
    _f("PDri", 1, "player", "int", "Right Foot / 右脚熟练度", mn=1, mx=20, category="Attributes"),
    _f("PDcs", 1, "player", "int", "Corners / 角球", mn=1, mx=20, category="Technical"),
    _f("PDcr", 1, "player", "int", "Crossing / 传中", mn=1, mx=20, category="Technical"),
    _f("PDdr", 1, "player", "int", "Dribbling / 盘带", mn=1, mx=20, category="Technical"),
    _f("PDfn", 1, "player", "int", "Finishing / 射门", mn=1, mx=20, category="Technical"),
    _f("PDft", 1, "player", "int", "First Touch / 停球", mn=1, mx=20, category="Technical"),
    _f("PDfk", 1, "player", "int", "Free Kick Taking / 任意球", mn=1, mx=20, category="Technical"),
    _f("PDhd", 1, "player", "int", "Heading / 头球", mn=1, mx=20, category="Technical"),
    _f("PDls", 1, "player", "int", "Long Shots / 远射", mn=1, mx=20, category="Technical"),
    _f("PDlt", 1, "player", "int", "Long Throws / 界外球", mn=1, mx=20, category="Technical"),
    _f("PDmr", 1, "player", "int", "Marking / 盯人", mn=1, mx=20, category="Technical"),
    _f("PDps", 1, "player", "int", "Passing / 传球", mn=1, mx=20, category="Technical"),
    _f("PDpn", 1, "player", "int", "Penalty Taking / 点球", mn=1, mx=20, category="Technical"),
    _f("PDtk", 1, "player", "int", "Tackling / 抢断", mn=1, mx=20, category="Technical"),
    _f("PDtc", 1, "player", "int", "Technique / 技术", mn=1, mx=20, category="Technical"),

    # --- Person (dtty=1): Mental (14) ---
    _f("PDag", 1, "player", "int", "Aggression / 侵略性", mn=1, mx=20, category="Mental"),
    _f("PDan", 1, "player", "int", "Anticipation / 预判", mn=1, mx=20, category="Mental"),
    _f("PDbr", 1, "player", "int", "Bravery / 勇敢", mn=1, mx=20, category="Mental"),
    _f("PDcp", 1, "player", "int", "Composure / 镇定", mn=1, mx=20, category="Mental"),
    _f("PDcc", 1, "player", "int", "Concentration / 集中", mn=1, mx=20, category="Mental"),
    _f("PDdc", 1, "player", "int", "Decisions / 决断", mn=1, mx=20, category="Mental"),
    _f("PDde", 1, "player", "int", "Determination / 意志力", mn=1, mx=20, category="Mental"),
    _f("PDfl", 1, "player", "int", "Flair / 想象力", mn=1, mx=20, category="Mental"),
    _f("PDld", 1, "player", "int", "Leadership / 领导力", mn=1, mx=20, category="Mental"),
    _f("PDmv", 1, "player", "int", "Off The Ball / 无球跑动", mn=1, mx=20, category="Mental"),
    _f("PDpt", 1, "player", "int", "Positioning / 防守站位", mn=1, mx=20, category="Mental"),
    _f("PDtm", 1, "player", "int", "Teamwork / 团队合作", mn=1, mx=20, category="Mental"),
    _f("PDvs", 1, "player", "int", "Vision / 视野", mn=1, mx=20, category="Mental"),
    _f("PDwr", 1, "player", "int", "Work Rate / 工作投入", mn=1, mx=20, category="Mental"),

    # --- Person (dtty=1): Physical (8) ---
    _f("PDac", 1, "player", "int", "Acceleration / 爆发力", mn=1, mx=20, category="Physical"),
    _f("PDal", 1, "player", "int", "Agility / 灵活", mn=1, mx=20, category="Physical"),
    _f("PDbl", 1, "player", "int", "Balance / 平衡", mn=1, mx=20, category="Physical"),
    _f("PDjm", 1, "player", "int", "Jumping Reach / 弹跳", mn=1, mx=20, category="Physical"),
    _f("PDnf", 1, "player", "int", "Natural Fitness / 体质", mn=1, mx=20, category="Physical"),
    _f("PDpc", 1, "player", "int", "Pace / 速度", mn=1, mx=20, category="Physical"),
    _f("PDsm", 1, "player", "int", "Stamina / 耐力", mn=1, mx=20, category="Physical"),
    _f("PDst", 1, "player", "int", "Strength / 强壮", mn=1, mx=20, category="Physical"),

    # --- Person (dtty=1): Goalkeeping (11) ---
    _f("PDae", 1, "player", "int", "Aerial Reach / 制空范围", mn=1, mx=20, category="Goalkeeping"),
    _f("PDca", 1, "player", "int", "Command of Area / 禁区控制", mn=1, mx=20, category="Goalkeeping"),
    _f("PDcm", 1, "player", "int", "Communication / 指挥防守", mn=1, mx=20, category="Goalkeeping"),
    _f("PDec", 1, "player", "int", "Eccentricity / 神经指数", mn=1, mx=20, category="Goalkeeping"),
    _f("PDhn", 1, "player", "int", "Handling / 手控球", mn=1, mx=20, category="Goalkeeping"),
    _f("PDkc", 1, "player", "int", "Kicking / 大脚开球", mn=1, mx=20, category="Goalkeeping"),
    _f("PDoo", 1, "player", "int", "One on Ones / 一对一", mn=1, mx=20, category="Goalkeeping"),
    _f("PDrf", 1, "player", "int", "Reflexes / 反应", mn=1, mx=20, category="Goalkeeping"),
    _f("PDro", 1, "player", "int", "Rushing Out / 出击", mn=1, mx=20, category="Goalkeeping"),
    _f("PDtp", 1, "player", "int", "Tendency to Punch / 击球倾向", mn=1, mx=20, category="Goalkeeping"),
    _f("PDth", 1, "player", "int", "Throwing / 手抛球", mn=1, mx=20, category="Goalkeeping"),

    # --- Person (dtty=1): Personality (8) & Hidden (5) ---
    _f("Pada", 1, "player", "int", "Adaptability / 适应能力", mn=0, mx=20, category="Personality"),
    _f("Pamb", 1, "player", "int", "Ambition / 野心", mn=0, mx=20, category="Personality"),
    _f("Pcvy", 1, "player", "int", "Controversy / 争议", mn=0, mx=20, category="Personality"),
    _f("Ploy", 1, "player", "int", "Loyalty / 忠诚", mn=0, mx=20, category="Personality"),
    _f("Ppre", 1, "player", "int", "Pressure / 抗压能力", mn=0, mx=20, category="Personality"),
    _f("Ppro", 1, "player", "int", "Professionalism / 职业素养", mn=0, mx=20, category="Personality"),
    _f("Pspo", 1, "player", "int", "Sportsmanship / 体育精神", mn=0, mx=20, category="Personality"),
    _f("Ptem", 1, "player", "int", "Temperament / 情绪控制", mn=0, mx=20, category="Personality"),
    _f("PDcy", 1, "player", "int", "Consistency / 稳定性", mn=1, mx=20, category="Hidden"),
    _f("PDim", 1, "player", "int", "Important Matches / 大赛发挥", mn=1, mx=20, category="Hidden"),
    _f("PDij", 1, "player", "int", "Injury Proneness / 受伤倾向", mn=1, mx=20, category="Hidden"),
    _f("PDdt", 1, "player", "int", "Dirtiness / 肮脏", mn=1, mx=20, category="Hidden"),
    _f("PDvt", 1, "player", "int", "Versatility / 多面手", mn=1, mx=20, category="Hidden"),

    # --- Person (dtty=1): Player Traits / PPMs (bool) ---
    _f("PMps", 1, "player", "bool", "Trait: Places Shots / 搓射推射死角", category="Traits"),
    _f("PMsp", 1, "player", "bool", "Trait: Shoots With Power / 大力射门", category="Traits"),
    _f("PMot", 1, "player", "bool", "Trait: Likes To Try To Break Offside Trap / 反越位", category="Traits"),
    _f("PMmc", 1, "player", "bool", "Trait: Moves Into Channels / 拉边接应", category="Traits"),
    _f("PMro", 1, "player", "bool", "Trait: Runs With Ball Often / 经常带球突破", category="Traits"),
    _f("PMcr", 1, "player", "bool", "Trait: Cuts Inside From Right Wing / 右路内切", category="Traits"),
    _f("PMcl", 1, "player", "bool", "Trait: Cuts Inside From Left Wing / 左路内切", category="Traits"),
    _f("PMci", 1, "player", "bool", "Trait: Cuts Inside From Both Wings / 双路内切", category="Traits"),
    _f("PMkb", 1, "player", "bool", "Trait: Tries Killer Balls Often / 经常尝试致命直塞", category="Traits"),
    _f("PM12", 1, "player", "bool", "Trait: Plays One-Twos / 撞墙配合", category="Traits"),
    _f("PMdi", 1, "player", "bool", "Trait: Dictates Tempo / 控制节奏", category="Traits"),
    _f("PMcd", 1, "player", "bool", "Trait: Comes Deep To Get Ball / 回撤拿球", category="Traits"),
    _f("PMcb", 1, "player", "bool", "Trait: Curls Ball / 兜弧线球", category="Traits"),
    _f("PMtt", 1, "player", "bool", "Trait: Tries Tricks / 花式过人", category="Traits"),
    _f("PMlk", 1, "player", "bool", "Trait: Likes To Lob Keeper / 喜欢吊射", category="Traits"),
    _f("PMrk", 1, "player", "bool", "Trait: Likes To Round Keeper / 过门将", category="Traits"),
    _f("PMft", 1, "player", "bool", "Trait: Tries First Time Shots / 不停球直接射门", category="Traits"),
    _f("PMpo", 1, "player", "bool", "Trait: Knocks Ball Past Opponent / 人球分过", category="Traits"),
    _f("PMgf", 1, "player", "bool", "Trait: Gets Forward Whenever Possible / 积极前插", category="Traits"),
    _f("PMdt", 1, "player", "bool", "Trait: Dives Into Tackles / 喜欢放铲", category="Traits"),
    _f("PMnd", 1, "player", "bool", "Trait: Does Not Dive Into Tackles / 不轻易倒地铲球", category="Traits"),
    _f("PMmt", 1, "player", "bool", "Trait: Marks Opponent Tightly / 贴身盯防", category="Traits"),
    _f("PMss", 1, "player", "bool", "Trait: Plays Short Simple Passes / 短传渗透", category="Traits"),
    _f("PMrp", 1, "player", "bool", "Trait: Tries Long Range Passes / 经常长传转移", category="Traits"),
    _f("PMaw", 1, "player", "bool", "Trait: Avoids Using Weaker Foot / 避免使用逆足", category="Traits"),

    # --- Person (dtty=1): Staff Roles ---
    _f("PPmn", 1, "staff", "int", "Staff Role: Manager / 主教练", mn=0, mx=20, category="Staff"),
    _f("PPam", 1, "staff", "int", "Staff Role: Assistant Manager / 助理教练", mn=0, mx=20, category="Staff"),
    _f("PPco", 1, "staff", "int", "Staff Role: Coach / 教练", mn=0, mx=20, category="Staff"),
    _f("PPgk", 1, "staff", "int", "Staff Role: Goalkeeping Coach / 门将教练", mn=0, mx=20, category="Staff"),
    _f("PPfc", 1, "staff", "int", "Staff Role: Fitness Coach / 体能教练", mn=0, mx=20, category="Staff"),
    _f("PPsc", 1, "staff", "int", "Staff Role: Scout / 球探", mn=0, mx=20, category="Staff"),
    _f("PPdf", 1, "staff", "int", "Staff Role: Director of Football / 体育总监", mn=0, mx=20, category="Staff"),
    _f("PPhy", 1, "staff", "int", "Staff Role: Head of Youth Development / 青训主管", mn=0, mx=20, category="Staff"),
    _f("PPph", 1, "staff", "int", "Staff Role: Physio / 队医", mn=0, mx=20, category="Staff"),

    # --- Club (dtty=3) ---
    _f("Cnam", 3, "club", "string", "Club Name / 俱乐部全称", category="General"),
    _f("Csna", 3, "club", "string", "Club Short Name / 俱乐部简称", category="General"),
    _f("Cnti", 3, "club", "ref:nation", "Club Nation / 所属国家", category="General"),
    _f("Ccti", 3, "club", "ref:city", "Club City / 所在城市", category="General"),
    _f("Csti", 3, "club", "ref:stadium", "Club Stadium / 主场球场", category="General"),
    _f("Cdvi", 3, "club", "ref:comp", "Club Division / 所属联赛", category="General", nullable=True),
    _f("Crep", 3, "club", "int", "Club Reputation / 俱乐部声望", mn=0, mx=10000, category="General"),
    _f("Ccba", 3, "club", "int", "Club Balance / 俱乐部结余资金", mn=-1000000000, mx=1000000000, category="Finances"),
    _f("Ctbu", 3, "club", "int", "Transfer Budget / 转会预算", mn=-1000000000, mx=1000000000, category="Finances"),
    _f("Cwbu", 3, "club", "int", "Wage Budget / 工资预算", mn=0, mx=500000000, category="Finances"),
    _f("Ctlv", 3, "club", "int", "Training Facilities / 训练设施", mn=0, mx=20, category="Facilities"),
    _f("Cyfb", 3, "club", "int", "Youth Facilities / 青训设施", mn=-1, mx=20, category="Facilities"),
    _f("Cytv", 3, "club", "int", "Youth Coaching / 青训指导", mn=-1, mx=20, category="Facilities"),
    _f("Crcb", 3, "club", "int", "Youth Recruitment / 青训招募", mn=-1, mx=20, category="Facilities"),
    _f("Cyim", 3, "club", "int", "Youth Importance / 青训重视度", mn=-1, mx=20, category="Facilities"),
    _f("CcfE", 3, "club", "int", "Corporate Facilities / 商业设施", mn=-1, mx=20, category="Facilities"),
    _f("Ccol", 3, "club", "color", "Club Foreground Colour / 俱乐部主色", category="Colors"),
    _f("Tko1", 3, "club", "list", "Outfield Home Kit / 主场球衣", category="Kits"),
    _f("Tko2", 3, "club", "list", "Outfield Away Kit / 客场球衣", category="Kits"),
    _f("Tko3", 3, "club", "list", "Outfield Third Kit / 第三球衣", category="Kits"),
    _f("Tkg1", 3, "club", "list", "GK Home Kit / 门将主场球衣", category="Kits"),
    _f("Tkg2", 3, "club", "list", "GK Away Kit / 门将客场球衣", category="Kits"),
    _f("Tkg3", 3, "club", "list", "GK Third Kit / 门将第三球衣", category="Kits"),
    _f("Cafl", 3, "club", "list", "Affiliated Clubs / 附属俱乐部", category="Relations"),
    _f("Crvc", 3, "club", "list", "Rival Clubs / 死敌俱乐部", category="Relations"),

    # --- Stadium (dtty=21) ---
    _f("Snam", 21, "stadium", "string", "Stadium Name / 球场名称", category="General"),
    _f("Scti", 21, "stadium", "ref:city", "Stadium City / 球场城市", category="General"),
    _f("Scpy", 21, "stadium", "int", "Stadium Capacity / 球场容量", mn=0, mx=200000, category="Capacity"),
    _f("Sscy", 21, "stadium", "int", "Seating Capacity / 坐席容量", mn=0, mx=200000, category="Capacity"),
    _f("Secy", 21, "stadium", "int", "Expansion Capacity / 扩建上限容量", mn=0, mx=200000, category="Capacity"),

    # --- Competition (dtty=25) ---
    _f("cnam", 25, "comp", "string", "Competition Name / 赛事名称", category="General"),
    _f("csna", 25, "comp", "string", "Competition Short Name / 赛事简称", category="General"),
    _f("crep", 25, "comp", "int", "Competition Reputation / 赛事声望", mn=0, mx=200, category="General"),
    _f("cnti", 25, "comp", "ref:nation", "Competition Nation / 赛事所属国家", category="General", nullable=True),

    # --- National Team (dtty=9) ---
    _f("NYRt", 9, "national_team", "int", "Nation Youth Rating / 国家青训评分 (table=National Team)", mn=0, mx=200, category="Youth"),
    _f("Nrep", 9, "national_team", "int", "National Team Reputation / 国家队声望 (table=National Team)", mn=0, mx=10000, category="General"),

    # --- Nation (dtty=10) ---
    _f("Nnam", 10, "nation", "string", "Nation Name / 国家名称", category="General"),
    _f("Nsna", 10, "nation", "string", "Nation Short Name / 国家简称", category="General"),

    # --- Database Meta Operations (dtty=55) ---
    _f("ADDR", 55, "database", "record", "Add Record / 新建数据库记录", category="Database"),
    _f("REMR", 55, "database", "record", "Remove Record / 删除数据库记录", category="Database"),
]

_BY_DTTY_CODE: Dict[Tuple[int, str], dict] = {}
for _code, _dtty, _kind, _name, _mn, _mx, _cat in SCHEMA_FIELD_ROWS:
    _, _info = _f(_code, _dtty, DTTY_TO_ENTITY.get(_dtty, f"table#{_dtty}"), _kind, _name, mn=_mn, mx=_mx, category=_cat)
    if (_dtty, _code) in READ_ONLY_FIELD_PAIRS:
        _info["read_only"] = True
    if (_dtty, _code) in DEBUG_ONLY_FIELD_PAIRS:
        _info["debug_only"] = True
    _BY_DTTY_CODE[(_dtty, _code)] = _info

# Curated bilingual entries take precedence over generated schema rows on the same (dtty, code)
_CURATED_MAP: Dict[str, dict] = {}
for _code, _info in _ENTRIES:
    _BY_DTTY_CODE[(_info["dtty"], _code)] = _info
    _CURATED_MAP.setdefault(_code, _info)

_CODE_TO_DTTYS: Dict[str, List[int]] = {}
for (_dtty, _code) in _BY_DTTY_CODE:
    _CODE_TO_DTTYS.setdefault(_code, []).append(_dtty)

BUILTIN_FIELDS: Dict[str, dict] = {}
for _code, _dttys in _CODE_TO_DTTYS.items():
    if _code in _CURATED_MAP:
        BUILTIN_FIELDS[_code] = _CURATED_MAP[_code]
    else:
        BUILTIN_FIELDS[_code] = _BY_DTTY_CODE[(_dttys[0], _code)]

_LOWER_TO_CODE: Dict[str, str] = {code.lower(): code for code in BUILTIN_FIELDS}

# National Team fields that AI often mistakenly targets at Nation (dtty=10)
NATIONAL_TEAM_FIELDS = {
    code for (d, code) in _BY_DTTY_CODE
    if d == 9 and (10, code) not in _BY_DTTY_CODE and (3, code) not in _BY_DTTY_CODE
}


# Common AI field-name / typo mistakes -> exact official FM27 FourCC suggestions
COMMON_FIELD_SUGGESTIONS = {
    "ca": "PCAB",
    "pa": "PPAB",
    "current_ability": "PCAB",
    "potential_ability": "PPAB",
    "crpt": "crep",
    "comp_rep": "crep",
    "club_rep": "Crep",
    "reputation": "Crep (Club) / crep (Competition) / Nrep (National Team)",
    "balance": "Ccba",
    "transfer_budget": "Ctbu",
    "wage_budget": "Cwbu",
    "wage": "Pcwg",
    "finishing": "PDfn",
    "pace": "PDpc",
    "acceleration": "PDac",
    "dribbling": "PDdr",
    "passing": "PDps",
    "capacity": "Scpy",
    "seating": "Sscy",
    "expansion": "Secy",
    "youth_rating": "NYRt",
    "training_facilities": "Ctlv",
    "youth_facilities": "Cyfb",
    "youth_coaching": "Cytv",
    "youth_recruitment": "Crcb",
    "youth_importance": "Cyim",
    "corporate_facilities": "CcfE",
    "dob": "Pdob",
    "height": "Phes",
    "contract_expiry": "Pcex",
    "join_date": "Pcjd",
}


def get_field_info(code: str, dtty: Optional[int] = None) -> Optional[dict]:
    """Return verified catalog metadata for an exact 4-char FourCC (optionally scoped to `dtty`)."""
    if dtty is not None:
        return _BY_DTTY_CODE.get((dtty, code))
    return BUILTIN_FIELDS.get(code)


def get_field_dttys(code: str) -> Tuple[int, ...]:
    """Return all official FM27 table IDs (`dtty`) on which `code` is defined."""
    return tuple(_CODE_TO_DTTYS.get(code, ()))


def suggest_fourcc(code: str) -> Optional[str]:
    """Return exact-cased FourCC if `code` is a casing typo or common alias of a known field."""
    if not isinstance(code, str):
        return None
    if code in BUILTIN_FIELDS:
        return code
    low = code.strip().lower()
    if low in _LOWER_TO_CODE:
        return _LOWER_TO_CODE[low]
    return COMMON_FIELD_SUGGESTIONS.get(low)


def build_by_entity() -> Dict[str, list]:
    """Group all built-in fields by entity slug (matching `fm27_schema.py` structure)."""
    out: Dict[str, list] = {}
    for info in _BY_DTTY_CODE.values():
        ent = info["entity"]
        out.setdefault(ent, []).append(dict(info))
        if ent in ("player", "staff"):
            out.setdefault("person", []).append(dict(info))
        elif ent == "comp":
            out.setdefault("competition", []).append(dict(info))
        elif ent == "national_team":
            out.setdefault("nation", []).append(dict(info))
    return out


# Friendly EN/ZH attribute names -> exact FM27 Person FourCC
_ATTR_CATEGORIES = {"Technical", "Mental", "Physical", "Goalkeeping", "Personality", "Hidden", "Attributes", "Reputation"}
PLAYER_ATTR_ALIASES: Dict[str, str] = {}
for _code, _info in BUILTIN_FIELDS.items():
    if _info["dtty"] == 1 and _info.get("category") in _ATTR_CATEGORIES:
        PLAYER_ATTR_ALIASES[_code.lower()] = _code
        _parts = [p.strip() for p in _info["name"].split("/")]
        for _p in _parts:
            _clean = _p.lower().replace("-", "_").replace(" ", "_")
            PLAYER_ATTR_ALIASES[_clean] = _code
            PLAYER_ATTR_ALIASES[_p.lower()] = _code
PLAYER_ATTR_ALIASES.update({
    "free_kicks": "PDfk", "free_kick": "PDfk",
    "penalties": "PDpn", "penalty": "PDpn",
    "off_ball": "PDmv", "movement": "PDmv",
    "jumping": "PDjm",
    "fitness": "PDnf",
    "one_on_one": "PDoo", "1v1": "PDoo",
    "rushing": "PDro",
    "punching": "PDtp",
    "command": "PDca",
    "aerial": "PDae",
    "injury": "PDij", "injury_prone": "PDij",
    "important_match": "PDim", "big_matches": "PDim",
    "current_rep": "PCRP", "home_rep": "PHRP", "world_rep": "PWRP",
    "左脚": "PDlf", "右脚": "PDri", "速度": "PDpc", "爆发": "PDac",
})

CLUB_FACILITY_ALIASES: Dict[str, str] = {
    "ctlv": "Ctlv", "training": "Ctlv", "training_facilities": "Ctlv", "训练设施": "Ctlv", "训练": "Ctlv",
    "cyfb": "Cyfb", "youth": "Cyfb", "youth_facilities": "Cyfb", "青训设施": "Cyfb",
    "cytv": "Cytv", "youth_coaching": "Cytv", "junior_coaching": "Cytv", "青训指导": "Cytv", "青训教练": "Cytv",
    "crcb": "Crcb", "youth_recruitment": "Crcb", "青训招募": "Crcb", "青训网": "Crcb",
    "cyim": "Cyim", "youth_importance": "Cyim", "青训重视": "Cyim", "青训重视度": "Cyim",
    "ccfe": "CcfE", "corporate": "CcfE", "corporate_facilities": "CcfE", "商业设施": "CcfE",
}
ALL_CLUB_FACILITY_CODES = ("Ctlv", "Cyfb", "Cytv", "Crcb", "Cyim", "CcfE")


def resolve_player_attr_code(name_or_code: str) -> str:
    """Resolve an exact FourCC or EN/ZH player attribute name (e.g. 'finishing'/'射门' -> 'PDfn')."""
    if not isinstance(name_or_code, str):
        raise ValueError(f"Attribute key must be a string, got {name_or_code!r}")
    s = name_or_code.strip()
    if (1, s) in _BY_DTTY_CODE:
        return s
    key = s.lower().replace("-", "_").replace(" ", "_")
    if key in PLAYER_ATTR_ALIASES:
        return PLAYER_ATTR_ALIASES[key]
    if s.lower() in PLAYER_ATTR_ALIASES:
        return PLAYER_ATTR_ALIASES[s.lower()]
    # Allow explicit 4-char Person FourCCs not yet in built-in catalog (e.g. from full Editor 27 XML)
    if len(s) == 4 and s.startswith("P") and s.isascii():
        return s
    raise ValueError(
        f"Unknown player attribute {name_or_code!r}; use a 4-char PDxx/Pxxx FourCC "
        f"or EN/ZH name (e.g. 'finishing', 'pace', '射门', '速度')"
    )


def resolve_club_facility_code(name_or_code: str) -> str:
    """Resolve a FourCC or EN/ZH club facility key (e.g. 'training'/'训练设施' -> 'Ctlv')."""
    if not isinstance(name_or_code, str):
        raise ValueError(f"Facility key must be a string, got {name_or_code!r}")
    s = name_or_code.strip()
    key = s.lower().replace("-", "_").replace(" ", "_")
    if key in CLUB_FACILITY_ALIASES:
        return CLUB_FACILITY_ALIASES[key]
    if s in ALL_CLUB_FACILITY_CODES:
        return s
    raise ValueError(
        f"Unknown club facility {name_or_code!r}; expected one of "
        f"{list(ALL_CLUB_FACILITY_CODES)} or training/youth/youth_coaching/youth_recruitment/youth_importance/corporate/all"
    )
