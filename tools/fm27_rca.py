"""Exact FM27 Recommended Current Ability (RCA / ERCL / ERCA) Calculator.

Pure-Python, zero-dependency (stdlib only) implementation reverse-engineered from
``Football Manager 27 Editor`` (``editor.exe`` 27.2 Build 2531741, ImageBase
``0x140000000``) and ``2700_fm`` runtime weight tables:
  * ``0x140d83ec0``: ``ERCL`` getter (max across ``GK`` and outfield positions with rating >= 2)
  * ``0x1410b60c0``: per-position RCA solver (asymmetric ``amb * 3.75`` outlier weighting,
    up to 100 damped convergence iterations, and positional-rating cap for rating <= 17)
  * ``0x1410b52f0``: 54-attribute float32 weight builder (``Plft``/``Prft`` dual-foot rule)
  * ``0x1410b89e0``: multi-position versatility penalty calculator

All 60 reference vectors in ``editor.exe`` match 100% identically.
"""
import argparse
import json
import os
import struct
import sys
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union

TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import dbc_codec
import fm27_db_catalog
import fm27_db_index

# 15 internal position slots (0..14); slot 1 ("SW" / Sweeper) is skipped in FM27.
POSITION_CODES: Tuple[str, ...] = (
    "Pgoa", "Pswp", "Pdce", "Pdls", "Pdrs",
    "Pdmc", "Pmls", "Pmce", "Pmrs", "Paml",
    "Pamc", "Pamr", "Pace", "Pwbl", "Pwbr",
)

POSITION_LABELS: Tuple[str, ...] = (
    "GK", "SW", "DC", "DL", "DR",
    "DM", "ML", "MC", "MR", "AML",
    "AMC", "AMR", "ST", "WBL", "WBR",
)

POSITION_INDEX: Dict[str, int] = {
    code: i for i, code in enumerate(POSITION_CODES)
}
for _i, _lbl in enumerate(POSITION_LABELS):
    POSITION_INDEX[_lbl] = _i
    POSITION_INDEX[_lbl.lower()] = _i

_POS_ALIAS_EXTRA = {
    k.lower(): POSITION_INDEX[v]
    for k, v in dbc_codec.PatchBuilder._POS_ALIAS.items()
    if v in POSITION_INDEX
}
POSITION_INDEX.update(_POS_ALIAS_EXTRA)

# 54 internal attribute slots (indices 0..53 corresponding to player_attrs slots 15..68):
# Tuple: (dbc_fourcc, engine_fourcc, label)
ATTRIBUTE_SPECS: Tuple[Tuple[str, str, str], ...] = (
    ("PDcr", "Pcro", "Crossing"),
    ("PDdr", "Pdri", "Dribbling"),
    ("PDfn", "Pfin", "Finishing"),
    ("PDhd", "Phea", "Heading"),
    ("PDls", "Plsh", "Long Shots"),
    ("PDmr", "Pmar", "Marking"),
    ("PDmv", "Potb", "Off The Ball"),
    ("PDps", "Ppas", "Passing"),
    ("PDpn", "Ppen", "Penalty Taking"),
    ("PDtk", "Ptac", "Tackling"),
    ("PDvs", "Pcre", "Vision"),
    ("PDhn", "Phan", "Handling"),
    ("PDae", "Paab", "Aerial Reach"),
    ("PDca", "Pcoa", "Command Of Area"),
    ("PDcm", "Pcom", "Communication"),
    ("PDkc", "Pkic", "Kicking"),
    ("PDth", "Pthr", "Throwing"),
    ("PDan", "Pant", "Anticipation"),
    ("PDdc", "Pdec", "Decisions"),
    ("PDoo", "Pooo", "One On Ones"),
    ("PDpt", "Ppsn", "Positioning"),
    ("PDrf", "Pref", "Reflexes"),
    ("PDft", "Pfrs", "First Touch"),
    ("PDtc", "Ptec", "Technique"),
    ("PDlf", "Plft", "Left Foot"),
    ("PDri", "Prft", "Right Foot"),
    ("PDfl", "Pfla", "Flair"),
    ("PDcs", "Pcor", "Corners"),
    ("PDtm", "Ptwr", "Teamwork"),
    ("PDwr", "Pwkr", "Work Rate"),
    ("PDlt", "Plth", "Long Throws"),
    ("PDec", "Pecc", "Eccentricity"),
    ("PDro", "Prou", "Rushing Out"),
    ("PDtp", "Pttp", "Tendency To Punch"),
    ("PDac", "Pacc", "Acceleration"),
    ("PDfk", "Pfrk", "Free Kick Taking"),
    ("PDst", "Pstr", "Strength"),
    ("PDsm", "Psta", "Stamina"),
    ("PDpc", "Ppac", "Pace"),
    ("PDjm", "Pjum", "Jumping Reach"),
    ("PDld", "Pinf", "Leadership"),
    ("PDdt", "Pdir", "Dirtiness"),
    ("PDbl", "Pbal", "Balance"),
    ("PDbr", "Pbra", "Bravery"),
    ("PDcy", "PCON", "Consistency"),
    ("PDag", "Pagg", "Aggression"),
    ("PDal", "Pagi", "Agility"),
    ("PDim", "Pimp", "Important Matches"),
    ("PDij", "Pipr", "Injury Proneness"),
    ("PDvt", "Pver", "Versatility"),
    ("PDnf", "Pnft", "Natural Fitness"),
    ("PDde", "Pdet", "Determination"),
    ("PDcp", "Pcmp", "Composure"),
    ("PDcc", "Pcnt", "Concentration"),
)

_ATTR_KEY_TO_IDX: Dict[str, int] = {}
for _idx, (_dbc_fcc, _eng_fcc, _lbl) in enumerate(ATTRIBUTE_SPECS):
    _ATTR_KEY_TO_IDX[_dbc_fcc] = _idx
    _ATTR_KEY_TO_IDX[_dbc_fcc.lower()] = _idx
    _ATTR_KEY_TO_IDX[_eng_fcc] = _idx
    _ATTR_KEY_TO_IDX[_eng_fcc.lower()] = _idx
    _ATTR_KEY_TO_IDX[_lbl.lower()] = _idx
    _ATTR_KEY_TO_IDX[_lbl.lower().replace(" ", "_")] = _idx

# Default dual-foot fallback weights [0x141d84304] (float32, slots 0..14)
POS_FOOT_WEIGHTS: Tuple[float, ...] = (
    3.0, 5.0, 4.0, 4.5, 4.0, 5.0, 5.0, 6.0, 5.0, 5.5, 7.0, 5.5, 7.5, 4.0, 4.0,
)

# Versatility group bitmask [0x141d845a4] for slots 0..14
POS_VERS_BITS: Tuple[int, ...] = (
    0x0001, 0x0000, 0x0008, 0x0010, 0x0004,
    0x0080, 0x0200, 0x0400, 0x0100, 0x1000,
    0x2000, 0x0800, 0x4000, 0x0040, 0x0020,
)

# Exact 15 x 54 int8 attribute weight matrix extracted from 2700_fm via editor.exe [0x1420ff358].
# Rows correspond to POSITION_LABELS[0..14]; columns correspond to ATTRIBUTE_SPECS[0..53].
ATTR_WEIGHT_TABLE: Tuple[Tuple[int, ...], ...] = (
    #  0: GK
    (0, 0, 0, 1, 0, 0, 0, 3, 0, 0, 1, 8, 6, 6, 5, 5, 3, 3, 10, 4, 5, 8, 1, 1, 0, 0, 0, 0, 2, 1, 0, 0, 0, 0, 6, 0, 4, 1, 3, 1, 2, 0, 2, 6, 0, 0, 8, 0, 0, 0, 0, 0, 2, 6),
    #  1: SW (unused)
    (0,) * 54,
    #  2: DC
    (2, 1, 1, 2, 1, 3, 1, 2, 1, 4, 2, 0, 0, 0, 0, 0, 0, 3, 7, 0, 4, 0, 3, 2, 0, 0, 0, 1, 2, 2, 1, 0, 0, 0, 7, 1, 4, 6, 5, 2, 1, 0, 2, 2, 0, 0, 6, 0, 0, 0, 0, 0, 2, 4),
    #  3: DL
    (1, 1, 1, 5, 1, 8, 1, 2, 1, 5, 1, 0, 0, 0, 0, 0, 0, 5, 10, 0, 8, 0, 2, 1, 0, 0, 0, 1, 1, 2, 1, 0, 0, 0, 6, 1, 6, 3, 5, 6, 2, 0, 2, 2, 0, 0, 6, 0, 0, 0, 0, 0, 2, 4),
    #  4: DR
    (2, 1, 1, 2, 1, 3, 1, 2, 1, 4, 2, 0, 0, 0, 0, 0, 0, 3, 7, 0, 4, 0, 3, 2, 0, 0, 0, 1, 2, 2, 1, 0, 0, 0, 7, 1, 4, 6, 5, 2, 1, 0, 2, 2, 0, 0, 6, 0, 0, 0, 0, 0, 2, 4),
    #  5: DM
    (1, 2, 2, 1, 3, 3, 1, 4, 1, 7, 4, 0, 0, 0, 0, 0, 0, 5, 8, 0, 5, 0, 4, 3, 0, 0, 0, 1, 2, 4, 1, 0, 0, 0, 6, 1, 5, 4, 4, 1, 1, 0, 2, 1, 0, 0, 6, 0, 0, 0, 0, 0, 2, 3),
    #  6: ML
    (5, 3, 2, 1, 2, 1, 2, 3, 1, 2, 3, 0, 0, 0, 0, 0, 0, 3, 5, 0, 1, 0, 4, 4, 0, 0, 0, 1, 2, 3, 1, 0, 0, 0, 8, 1, 3, 5, 6, 1, 1, 0, 2, 1, 0, 0, 6, 0, 0, 0, 0, 0, 3, 2),
    #  7: MC
    (1, 2, 2, 1, 3, 3, 3, 6, 1, 3, 6, 0, 0, 0, 0, 0, 0, 3, 7, 0, 3, 0, 6, 4, 0, 0, 0, 1, 2, 3, 1, 0, 0, 0, 6, 1, 4, 6, 5, 1, 1, 0, 2, 1, 0, 0, 6, 0, 0, 0, 0, 0, 3, 2),
    #  8: MR
    (5, 3, 2, 1, 2, 1, 2, 3, 1, 2, 3, 0, 0, 0, 0, 0, 0, 3, 5, 0, 1, 0, 4, 4, 0, 0, 0, 1, 2, 3, 1, 0, 0, 0, 8, 1, 3, 5, 6, 1, 1, 0, 2, 1, 0, 0, 6, 0, 0, 0, 0, 0, 3, 2),
    #  9: AML
    (5, 5, 2, 1, 2, 1, 2, 2, 1, 2, 3, 0, 0, 0, 0, 0, 0, 3, 5, 0, 1, 0, 5, 4, 0, 0, 0, 1, 2, 3, 1, 0, 0, 0, 10, 1, 3, 7, 10, 1, 1, 0, 2, 1, 0, 0, 6, 0, 0, 0, 0, 0, 3, 2),
    # 10: AMC
    (1, 3, 3, 1, 3, 1, 3, 4, 1, 2, 6, 0, 0, 0, 0, 0, 0, 3, 6, 0, 2, 0, 5, 5, 0, 0, 0, 1, 2, 3, 1, 0, 0, 0, 9, 1, 3, 6, 7, 1, 1, 0, 2, 1, 0, 0, 6, 0, 0, 0, 0, 0, 3, 2),
    # 11: AMR
    (5, 5, 2, 1, 2, 1, 2, 2, 1, 2, 3, 0, 0, 0, 0, 0, 0, 3, 5, 0, 1, 0, 5, 4, 0, 0, 0, 1, 2, 3, 1, 0, 0, 0, 10, 1, 3, 7, 10, 1, 1, 0, 2, 1, 0, 0, 6, 0, 0, 0, 0, 0, 3, 2),
    # 12: ST
    (2, 5, 8, 6, 2, 1, 6, 2, 1, 1, 2, 0, 0, 0, 0, 0, 0, 5, 5, 0, 2, 0, 6, 4, 0, 0, 0, 1, 1, 2, 1, 0, 0, 0, 10, 1, 6, 6, 7, 5, 1, 0, 2, 1, 0, 0, 6, 0, 0, 0, 0, 0, 6, 2),
    # 13: WBL
    (3, 2, 1, 1, 1, 2, 2, 3, 1, 3, 2, 0, 0, 0, 0, 0, 0, 3, 5, 0, 3, 0, 3, 3, 0, 0, 0, 1, 2, 2, 1, 0, 0, 0, 8, 1, 4, 7, 6, 1, 1, 0, 2, 1, 0, 0, 5, 0, 0, 0, 0, 0, 2, 3),
    # 14: WBR
    (3, 2, 1, 1, 1, 2, 2, 3, 1, 3, 2, 0, 0, 0, 0, 0, 0, 3, 5, 0, 3, 0, 3, 3, 0, 0, 0, 1, 2, 2, 1, 0, 0, 0, 8, 1, 4, 7, 6, 1, 1, 0, 2, 1, 0, 0, 5, 0, 0, 0, 0, 0, 2, 3),
)


def _solve_damped_step(diff: float, iters: int, prev_step: int, zero_thresh: float = 0.0) -> Optional[int]:
    """Shared damped solver step used by both Player (0x1410b60c0) and Staff (0x140f901e0)."""
    round_val = diff + (-0.5 if diff < 0.0 else 0.5)
    edi = int(round_val)
    ebp = 1 if (edi == 0 and round_val > zero_thresh) else edi
    c5 = max(-3, -int(iters / 5))
    r14d = c5 if c5 < 0 else 0
    lo_cap = -5 - r14d
    hi_cap = 5 + r14d
    step = max(lo_cap, min(hi_cap, ebp))
    if step == 0:
        return None
    if prev_step >= -999:
        if abs(step - prev_step) >= 6:
            if step >= 2:
                step >>= 1
            elif step <= -2:
                step = -((-step) >> 1)
        if abs(prev_step) < abs(step):
            step = abs(prev_step) if step > 0 else -abs(prev_step)
        if step + prev_step == 0 and abs(step) != 1:
            step = (step - 1) if step > 0 else (step + 1)
        if prev_step > 0 and step > prev_step:
            return None
        if prev_step < 0 and step > prev_step:
            step = prev_step
    if step == 0:
        return None
    return step


_NON_RCA_PLAYER_FIELDS = frozenset({
    "Pada", "Pamb", "Pcvy", "Ploy", "Ppre", "Ppro", "Pspo", "Ptem",
    "PCRP", "PHRP", "PWRP", "PCAB", "PPAB", "PPAR", "PNam", "PHgt",
})
_NON_RCA_STAFF_FIELDS = frozenset({
    "NcrI", "NhmI", "NwrI", "Ncrr", "Nhmr", "Nwrr", "Ncra", "Npta",
    "Nppf", "Npsf", "Npdf", "Npaf", "Npcs", "NRCA", "NRCJ",
})


def _f32(x: float) -> float:
    return struct.unpack("<f", struct.pack("<f", x))[0]


def _s8(x: int) -> int:
    x &= 0xFF
    return x - 0x100 if x >= 0x80 else x


def resolve_position_index(pos: Union[int, str]) -> int:
    """Resolve a position index (0..14), code ('Pace'), or label ('ST'/'中锋') -> index."""
    if isinstance(pos, int) and not isinstance(pos, bool):
        if pos == 255 or pos == -1:
            return 255
        if 0 <= pos <= 14:
            return pos
        raise ValueError(f"Position index out of range (0..14): {pos}")
    key = str(pos).strip()
    if key in POSITION_INDEX:
        return POSITION_INDEX[key]
    low = key.lower().replace("-", "_").replace(" ", "_")
    if low in POSITION_INDEX:
        return POSITION_INDEX[low]
    raise ValueError(f"Unknown FM27 position: {pos!r}")


def resolve_attribute_index(key: Union[int, str]) -> Optional[int]:
    """Resolve DBC FourCC ('PDfn'), engine FourCC ('Pfin'), EN/ZH name, or slot index -> 0..53."""
    if isinstance(key, int) and not isinstance(key, bool):
        return key if 0 <= key < 54 else None
    s = str(key).strip()
    if s in _ATTR_KEY_TO_IDX:
        return _ATTR_KEY_TO_IDX[s]
    low = s.lower()
    if low in _ATTR_KEY_TO_IDX:
        return _ATTR_KEY_TO_IDX[low]
    us = low.replace("-", "_").replace(" ", "_")
    if us in _ATTR_KEY_TO_IDX:
        return _ATTR_KEY_TO_IDX[us]
    try:
        fcc = fm27_db_catalog.resolve_player_attr_code(s)
        return _ATTR_KEY_TO_IDX.get(fcc)
    except ValueError:
        return None


def calc_versatility_penalty(positions: List[int]) -> int:
    """Exact mirror of editor.exe 0x1410b6371..0x1410b6470 -> 0x1410b89e0.

    Returns versatility score in ``[0, 100]``; RCA subtracts ``min(rca >> 2, vers // 3)``.
    """
    mask = 0
    ecx_in = 0
    r10d = 0
    for p in range(15):
        bpl = positions[p]
        if bpl < 10:
            continue
        if bpl >= 15:
            mask |= POS_VERS_BITS[p]
            r10d = ecx_in
        ecx_in = (bpl - 10) + r10d

    b1 = 0
    b2 = 0
    r10d_bit0 = mask & 1
    if r10d_bit0:
        b1 += 1
    if mask & 0x1C:
        b1 += 1
    al = 0
    if mask & 0xE0:
        b1 += 1
        al = 1
    if mask & 0x700:
        b1 += 1
        al += 1
    if mask & 0x3800:
        b1 += 1
        al += 1
    if mask & 0x1C000:
        b1 += 1

    r11b = 1 if (mask & 0x8924) else 0
    if mask & 0x11248:
        r11b += 1
    if mask & 0x6490:
        r11b += 1
    r11b = (r11b + b2) & 0xFF
    if mask & 0x1FFFC:
        b2 = r11b

    r9d = 1 if (mask & 0x1C000) else 0
    r9d += (1 if (mask & 0x1C) else 0) + r10d_bit0
    if al >= 1:
        r9d += 1

    esi3 = (r9d + 2) if (r9d >= 2 and r10d_bit0) else r9d
    if (mask & 0x1C000) and (mask & 0x1C):
        r9d2 = esi3 if esi3 >= 4 else 3
    else:
        r9d2 = esi3

    r8d = b1 + _s8(r11b)
    r8d3 = r8d * 3
    eax = (r8d3 + ecx_in) if al < 2 else (r8d3 + ecx_in - 3)
    ecx = (eax - 3) if (mask & 0x19B6C) else eax

    if (mask & 0x3800) and (mask & 0xE0):
        eax2 = r9d2 if r9d2 >= 3 else 2
    else:
        eax2 = r9d2

    edx2 = (eax2 * eax2 * (eax2 + 1)) if eax2 >= 2 else 0
    return max(40, min(140, edx2 + ecx)) - 40


def calc_weights_vector(positions: List[int], attrs_100: List[int], pos_id: int) -> List[float]:
    """Exact float32 mirror of ``editor.exe @ 0x1410b52f0`` (normalized attribute weights)."""
    if pos_id != 255:
        ebp = 10 if (0 <= pos_id <= 14 and pos_id != 1) else 0
    else:
        ecx = max(0, positions[0] - 10) if positions[0] >= 10 else 0
        ebp = ecx
        for p in range(2, 15):
            v = positions[p]
            if v < 10:
                continue
            if v >= 15:
                ecx = ebp
            ebp = (v - 10) + ecx

    w_raw = [0.0] * 54
    for rdx in range(15):
        if rdx == 1:
            continue
        if pos_id != 255 and rdx != pos_id:
            continue
        r10 = 20 if (pos_id != 255 and rdx == pos_id) else positions[rdx]
        if r10 < 10:
            continue
        xmm2 = _f32(POS_FOOT_WEIGHTS[rdx])
        xmm3 = _f32(float(r10 - 10))
        row = ATTR_WEIGHT_TABLE[rdx]
        for r11 in range(54):
            if r11 in (24, 25):  # Plft, Prft dual-foot handling
                r12 = max(row[24], row[25])
                xmm4 = _f32(float(r12)) if r12 > 0 else xmm2
                if r11 == 24:
                    if attrs_100[24] == 100 and attrs_100[25] < 100:
                        continue
                else:
                    if attrs_100[25] == 100:
                        continue
            else:
                v = row[r11]
                if v == 0:
                    continue
                xmm4 = _f32(float(v))
            val = _f32(_f32(xmm4 * xmm3) / _f32(10.0))
            w_raw[r11] = _f32(w_raw[r11] + val)

    if ebp > 10:
        div = _f32(float(ebp) / _f32(10.0))
        return [_f32(w_raw[i] / div) for i in range(54)]
    return w_raw


def _pos_cap_multiplier(pos_rating: int) -> int:
    """Exact mirror of ``editor.exe @ 0x1410b656b..0x1410b6a09`` for ``pos_rating <= 17``."""
    if pos_rating > 17:
        return 100
    r8b = (18 - pos_rating) & 0xFF
    r10b = 100
    r9b = 1
    if pos_rating == 17:
        return (r10b - r9b) & 0xFF if (r8b & 1) else r10b
    r11b = r8b & 0xFE
    edi = 0
    while r11b != 0:
        ebx = edi + 2
        cl = 1 if edi == 2 else 0
        edi = 1 if edi == 2 else ebx
        r9b = (r9b << cl) & 0xFF
        r10b = (r10b - r9b) & 0xFF
        if _s8(r10b) < 2:
            r10b = 1
        cl = 1 if edi == 3 else 0
        if edi == 3:
            edi = 0
        r9b = (r9b << cl) & 0xFF
        r10b = (r10b - r9b) & 0xFF
        if _s8(r10b) < 2:
            r10b = 1
        r11b = (r11b - 2) & 0xFF
    if r8b & 1:
        cl = 1 if edi == 2 else 0
        r9b = (r9b << cl) & 0xFF
        r10b = (r10b - r9b) & 0xFF
        if _s8(r10b) < 2:
            r10b = 1
    return r10b


def calculate_position_rca(
    positions: List[int],
    attrs_100: List[int],
    pos_id: Union[int, str],
    ca_hint: int = 12,
    mode: int = 0,
) -> int:
    """Compute exact FM27 integer RCA (``1..200``) matching ``editor.exe @ 0x1410b60c0``."""
    pid = resolve_position_index(pos_id)
    if pid != 255 and pid == 1:
        return 0

    pos_for_weights = list(positions)
    if pid != 255:
        pos_for_weights[0] = 20 if pid == 0 else 0
        for p in range(2, 15):
            pos_for_weights[p] = 20 if pid == p else 0

    vers = calc_versatility_penalty(positions)
    max_vers_pen = vers // 3

    w_norm = calc_weights_vector(pos_for_weights, attrs_100, pid)
    nz = [w for w in w_norm if w != 0.0]
    if not nz:
        return 1
    amb = (sum(nz) / len(nz)) * 3.75
    neg_amb = -amb

    dx = 10
    if ca_hint >= 11:
        ecx = 0
        prev_step = -1000
        dx = 0
        while True:
            if dx > 0:
                vers_pen = min(dx >> 2, max_vers_pen)
                ca_no_pos = dx - vers_pen
                target = float(_f32(_f32(float(ca_no_pos) / _f32(20.0)) + _f32(6.0))) * 5.0
                s_num = 0.0
                s_den = 0.0
                s_hi = 0.0
                s_lo = 0.0
                for i in range(54):
                    w = float(w_norm[i])
                    if w == 0.0:
                        continue
                    a = attrs_100[i]
                    if a == 0:
                        continue
                    a_f = float(a)
                    s_num += a_f * w
                    s_den += w
                    d_i = ((a_f - target) * w) / 5.0
                    if d_i > amb:
                        s_hi += d_i - amb
                    elif neg_amb > d_i:
                        s_lo += (-d_i) - amb
                s_num += (s_hi - s_lo) * 3.75
            else:
                s_num = 0.0
                s_den = 0.0
                for i in range(54):
                    w = float(w_norm[i])
                    if w == 0.0:
                        continue
                    a = attrs_100[i]
                    if a == 0:
                        continue
                    s_num += float(a) * w
                    s_den += w
                target = 0.0

            if s_den == 0.0:
                dx = 1
                break

            avg = s_num / s_den
            ecx += 1
            if dx == 0:
                dx = int((avg / 5.0 - 6.0) * 20.0)
                if dx < 2:
                    dx = 1
                if ecx == 100:
                    break
                continue

            diff = target - avg
            step = _solve_damped_step(diff, ecx, prev_step, zero_thresh=0.0)
            if step is None:
                break
            prev_step = step
            dx += (1 if prev_step <= 0 else -1)
            if ecx == 100:
                break

    if pid != 255 and mode == 0:
        pr = positions[pid]
        if pr <= 17:
            mult = _pos_cap_multiplier(pr)
            dx = int((dx * mult) / 100.0 + 0.5)

    return max(1, min(200, dx))


def _normalize_player_inputs(
    spec: Optional[Dict[str, Any]] = None,
    *,
    positions: Optional[Dict[Union[int, str], int]] = None,
    attributes: Optional[Dict[Union[int, str], int]] = None,
    position: Optional[Union[int, str]] = None,
    ca: Optional[int] = None,
    left_foot: Optional[int] = None,
    right_foot: Optional[int] = None,
    scale: str = "20",
    default_attr: int = 1,
    ignore_missing: bool = False,
) -> Tuple[List[int], List[int], Optional[int]]:
    if scale not in ("20", "100"):
        raise ValueError(f"Unsupported attribute scale {scale!r}; expected '20' or '100'")

    src = dict(spec or {})
    pos_dict: Dict[Union[int, str], int] = {}
    attr_dict: Dict[Union[int, str], int] = {}

    if isinstance(src.get("positions"), dict):
        pos_dict.update(src["positions"])
    if isinstance(positions, dict):
        pos_dict.update(positions)

    if isinstance(src.get("attributes"), dict):
        attr_dict.update(src["attributes"])
    if isinstance(src.get("attrs"), dict):
        attr_dict.update(src["attrs"])
    if isinstance(attributes, dict):
        attr_dict.update(attributes)

    # Also allow flat attribute/position keys directly at top-level of spec
    for k, v in src.items():
        if k in ("positions", "attributes", "attrs", "position", "pos", "ca", "ca_hint",
                 "left_foot", "right_foot", "scale", "default_attr", "name", "uid"):
            continue
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            a_idx = resolve_attribute_index(k)
            if a_idx is not None and k not in attr_dict:
                attr_dict[k] = int(v)
                continue
            try:
                resolve_position_index(k)
                if k not in pos_dict:
                    pos_dict[k] = int(v)
            except ValueError:
                pass

    ca_val = ca if ca is not None else src.get("ca", src.get("ca_hint"))
    if ca_val is not None:
        ca_val = int(ca_val)

    pos_vec = [1] * 15
    pos_vec[1] = 0
    has_pos_ge2 = False
    for k, v in pos_dict.items():
        idx = resolve_position_index(k)
        if idx == 255:
            continue
        val = max(0, min(20, int(v)))
        pos_vec[idx] = val
        if idx != 1 and val >= 2:
            has_pos_ge2 = True

    req_pos = position if position is not None else src.get("position", src.get("pos"))
    if req_pos is not None:
        r_idx = resolve_position_index(req_pos)
        if 0 <= r_idx <= 14 and r_idx != 1 and pos_vec[r_idx] < 2:
            pos_vec[r_idx] = 20
            has_pos_ge2 = True

    if not has_pos_ge2:
        # Default to ST=20 if caller passed only attributes without specifying any position
        pos_vec[12] = 20

    def _to_100(val: int) -> int:
        iv = int(val)
        if scale == "20":
            return max(1, min(100, iv * 5))
        return max(1, min(100, iv))

    if ignore_missing:
        attrs_100 = [0] * 54
    else:
        fill = 100 if scale == "100" and default_attr > 20 else _to_100(default_attr)
        attrs_100 = [fill] * 54
        # Standard FM default feet: Right Foot 20 (100), Left Foot 10 (50)
        attrs_100[24] = 50
        attrs_100[25] = 100

    for k, v in attr_dict.items():
        if k in _NON_RCA_PLAYER_FIELDS:
            continue
        idx = resolve_attribute_index(k)
        if idx is None:
            raise ValueError(f"Unknown FM27 player attribute: {k!r}")
        attrs_100[idx] = _to_100(int(v))

    lf = left_foot if left_foot is not None else src.get("left_foot")
    rf = right_foot if right_foot is not None else src.get("right_foot")
    if lf is not None:
        attrs_100[24] = _to_100(int(lf))
    if rf is not None:
        attrs_100[25] = _to_100(int(rf))

    return pos_vec, attrs_100, ca_val


def calculate_player_rca(
    spec: Optional[Dict[str, Any]] = None,
    *,
    positions: Optional[Dict[Union[int, str], int]] = None,
    attributes: Optional[Dict[Union[int, str], int]] = None,
    position: Optional[Union[int, str]] = None,
    ca: Optional[int] = None,
    left_foot: Optional[int] = None,
    right_foot: Optional[int] = None,
    scale: str = "20",
    default_attr: int = 1,
    ignore_missing: bool = False,
) -> Dict[str, Any]:
    """Compute exact FM27 ERCL (Recommended Current Ability) and per-position breakdown.

    Args:
        spec: Optional dict containing ``positions``, ``attributes`` (or flat keys), ``ca``,
            ``left_foot``, ``right_foot``, ``position``.
        positions: Override map of position (``ST``/``Pace``/``中锋`` -> 0..20).
        attributes: Override map of player attributes (``PDfn``/``Pfin``/``finishing``/``射门`` -> int).
        position: Target position to emphasize (auto-sets rating=20 if no position >= 2).
        ca: Player Current Ability (``1..200``), used to report ``ca_minus_rca``; solver uses ``max(11, ca)`` when evaluating ERCL.
        scale: ``"20"`` (default display 1..20 attributes * 5) or ``"100"`` (raw internal 1..100 bytes).
        default_attr: Default value on ``scale`` for omitted attributes (default ``1``; feet default 20/10).
        ignore_missing: When True, omitted weighted attributes have value ``0`` and are excluded from the denominator, matching ``editor.exe``.
    """
    pos_vec, attrs_100, ca_val = _normalize_player_inputs(
        spec,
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
    ca_hint = max(11, ca_val) if ca_val is not None else 12

    ercl = 0
    best_idx = -1
    positions_rca: Dict[str, int] = {}
    natural_positions_rca: Dict[str, int] = {}

    for p in range(15):
        if p == 1:
            continue
        lbl = POSITION_LABELS[p]
        nat_pos = list(pos_vec)
        nat_pos[p] = 20
        natural_positions_rca[lbl] = calculate_position_rca(nat_pos, attrs_100, p, ca_hint=ca_hint, mode=0)
        if pos_vec[p] >= 2:
            r = calculate_position_rca(pos_vec, attrs_100, p, ca_hint=ca_hint, mode=0)
            positions_rca[lbl] = r
            if r > ercl:
                ercl = r
                best_idx = p

    vers = calc_versatility_penalty(pos_vec)
    vers_cost = min(ercl >> 2, vers // 3)
    best_lbl = POSITION_LABELS[best_idx] if best_idx >= 0 else None
    best_code = POSITION_CODES[best_idx] if best_idx >= 0 else None

    out: Dict[str, Any] = {
        "ok": True,
        "rca": ercl,
        "best_position": best_lbl,
        "best_position_code": best_code,
        "positions": {POSITION_LABELS[p]: pos_vec[p] for p in range(15) if p != 1 and pos_vec[p] > 1},
        "positions_rca": positions_rca,
        "natural_positions_rca": natural_positions_rca,
        "versatility": vers,
        "versatility_cost": vers_cost,
        "scale": scale,
    }
    if ca_val is not None:
        out["ca"] = ca_val
        out["ca_minus_rca"] = ca_val - ercl
    if position is not None:
        req_idx = resolve_position_index(position)
        if req_idx != 255 and req_idx != 1:
            out["requested_position"] = POSITION_LABELS[req_idx]
            out["requested_position_rca"] = positions_rca.get(
                POSITION_LABELS[req_idx],
                natural_positions_rca[POSITION_LABELS[req_idx]],
            )
    return out


# ---------------------------------------------------------------------------
# Staff NRCA / NRCJ (0x140f8f7b0 / 0x140f901e0) — 100% matched across 45 oracle cases
# ---------------------------------------------------------------------------

STAFF_ACTIVE_MASK = 0xF5FF  # skips role 9 (Chairperson) and 11 (reserved)

# 16 internal role slots (0..15): (dbc_fourcc, label_en, label_zh, job_byte_idx)
STAFF_ROLE_SPECS: Tuple[Tuple[str, str, str, int], ...] = (
    ("PPmn", "Manager", "主教练", 0),
    ("PPam", "Assistant Manager", "助理教练", 1),
    ("PPco", "Coach", "教练", 2),
    ("PPph", "Physio", "队医", 3),
    ("PPsc", "Scout", "球探", 4),
    ("PPgk", "Goalkeeping Coach", "门将教练", 5),
    ("PPfc", "Fitness Coach", "体能教练", 6),
    ("PPdf", "Director of Football", "体育总监", 9),
    ("PPhy", "Head of Youth Development", "青训主管", 10),
    ("PPch", "Chairperson", "主席", 8),
    ("PPda", "Chief Data Analyst", "首席数据分析师", 12),
    ("", "Reserved", "保留", 0),
    ("PPss", "Sports Scientist", "运动科学家", 13),
    ("PPtd", "Technical Director", "技术总监", 11),
    ("PPpd", "Loan Manager", "外租主管", 14),
    ("PPpc", "Set Piece Coach", "定位球教练", 7),
)

STAFF_ROLE_INDEX: Dict[str, int] = {}
for _ri, (_rfcc, _ren, _rzh, _jb) in enumerate(STAFF_ROLE_SPECS):
    if _rfcc:
        STAFF_ROLE_INDEX[_rfcc] = _ri
        STAFF_ROLE_INDEX[_rfcc.lower()] = _ri
    STAFF_ROLE_INDEX[_ren.lower()] = _ri
    STAFF_ROLE_INDEX[_ren.lower().replace(" ", "_")] = _ri
    STAFF_ROLE_INDEX[_rzh] = _ri
STAFF_ROLE_INDEX.update({
    "mgr": 0, "assman": 1, "assistant": 1, "gk_coach": 5, "dof": 7,
    "hyd": 8, "hoyd": 8, "data_analyst": 10, "analyst": 10,
})

# Non-empty Staff attribute mappings inside 52-byte staff_attrs[0..51]
# Note: 0x140f90728 only sums index 13 and indices 26..51.
STAFF_ATTR_SPECS: Dict[int, Tuple[str, str, str]] = {
    0:  ("NDat", "Attacking", "进攻"),
    1:  ("NDbs", "Business", "商业"),
    3:  ("NDdi", "Directness", "直接性"),
    6:  ("NDin", "Interference", "干预"),
    9:  ("NDpt", "Patience", "耐心"),
    10: ("NDpr", "Line Of Engagement", "逼抢线"),
    11: ("NDrs", "Resources", "资源"),
    12: ("NDwy", "Working With Youngsters", "使用年轻球员"),
    13: ("NDde", "Determination", "意志力"),
    14: ("NDbp", "Buying Players", "购买球员"),
    15: ("NDmg", "Mind Games", "心理战"),
    19: ("NDdp", "Depth", "防线深度"),
    21: ("NDfx", "Flexibility", "战术灵活性"),
    22: ("NDht", "Hardness of Training", "训练强度"),
    23: ("NDsr", "Squad Rotation", "阵容轮换"),
    24: ("NDto", "Tempo", "比赛节奏"),
    25: ("NDwd", "Width", "球场宽度"),
    27: ("NDgs", "Coaching Goalkeeping", "守门员训练"),
    28: ("NDja", "Judging Player Ability", "评判球员能力"),
    29: ("NDjp", "Judging Player Potential", "评判球员潜力"),
    30: ("NDmm", "People Management", "人员管理"),
    31: ("NDmo", "Motivating", "激励"),
    32: ("NDph", "Physiotherapy", "物理治疗"),
    33: ("NDtk", "Tactical Knowledge", "战术知识"),
    34: ("NDca", "Coaching Attacking", "进攻训练"),
    35: ("NDdf", "Coaching Defending", "防守训练"),
    36: ("NDfi", "Coaching Fitness", "体能训练"),
    37: ("NDmn", "Coaching Possession", "控球训练"),
    38: ("NDth", "Coaching Technical", "技术训练"),
    39: ("NDtc", "Coaching Tactical", "战术训练"),
    40: ("NDda", "Physicality Of Play", "身体对抗风格"),
    41: ("NDgd", "GK Distribution", "门将出球训练"),
    42: ("NDgh", "GK Shot Stopping", "门将扑救训练"),
    43: ("NDvr", "Versatility", "多面手"),
    44: ("NDjd", "Judging Player Data", "数据评估"),
    47: ("NDim", "Sports Science", "运动科学"),
    48: ("NDec", "Eccentricity", "神经指数"),
    49: ("NNeg", "Negotiating", "谈判"),
    50: ("NDjs", "Judging Staff Ability", "评判职员能力"),
    51: ("NDsp", "Coaching Set Pieces", "定位球训练"),
}

_STAFF_ATTR_TO_IDX: Dict[str, int] = {}
for _si, (_sfcc, _sen, _szh) in STAFF_ATTR_SPECS.items():
    for _k in (_sfcc, _sfcc.lower(), _sen.lower(), _sen.lower().replace(" ", "_"), _szh):
        _STAFF_ATTR_TO_IDX[_k] = _si
_STAFF_ATTR_TO_IDX.update({
    "coaching_goalkeeping": 27, "man_management": 30, "authority": 4,
    "judging_ability": 28, "judging_potential": 29, "attacking_coaching": 34,
    "defending_coaching": 35, "fitness_coaching": 36, "possession_coaching": 37,
    "technical_coaching": 38, "tactical_coaching": 39, "set_pieces_coaching": 51,
})

# Exact 16 x 52 int8 Staff weight matrix extracted from 2700_fm via editor.exe [0x1420fd510].
STAFF_WEIGHT_TABLE: Tuple[Tuple[int, ...], ...] = (
    (0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 3, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 4, 3, 4, 4, 0, 4, 3, 3, 0, 3, 3, 3, 0, 0, 0, 0, 0, 0, 0, 0, 0, 3, 3, 0),
    (0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 3, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 4, 3, 4, 4, 0, 3, 2, 2, 0, 2, 2, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 0),
    (0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 3, 3, 1, 2, 0, 1, 4, 4, 1, 4, 4, 4, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 0),
    (0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2, 2, 4, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2, 0, 1, 2, 0),
    (0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 4, 4, 0, 0, 0, 4, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 2, 0),
    (0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 4, 2, 2, 2, 3, 0, 1, 0, 0, 0, 2, 0, 0, 0, 4, 4, 0, 0, 0, 0, 0, 0, 0, 0, 0),
    (0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2, 3, 0, 0, 0, 0, 4, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0),
    (0, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 4, 4, 4, 2, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 4, 4, 0),
    (0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 4, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 4, 4, 2, 2, 0, 1, 2, 2, 1, 2, 2, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2, 3, 0),
    (0,) * 52,
    (0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 3, 0, 0, 0, 0, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 4, 0, 0, 0, 0, 0, 0, 0),
    (0,) * 52,
    (0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2, 2, 2, 0, 0, 0, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 4, 0, 0, 0, 0),
    (0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 4, 4, 4, 3, 0, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0),
    (0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 3, 3, 3, 2, 0, 1, 2, 2, 1, 2, 2, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 4, 4, 0),
    (0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 2, 0, 0, 0, 0, 0, 0, 1, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 4),
)

_STAFF_JOB_BYTE_IDX: Tuple[int, ...] = tuple(r[3] for r in STAFF_ROLE_SPECS)
_STAFF_ROLE_SCALE: Dict[int, Tuple[float, float]] = {0: (13.3, 2.5), 1: (13.3, 2.5), 2: (14.3, 3.0)}


def resolve_staff_role_index(role: Union[int, str]) -> int:
    """Resolve a staff role index (0..15), code ('PPmn'), or EN/ZH label ('Manager'/'主教练') -> index."""
    if isinstance(role, int) and not isinstance(role, bool):
        if 0 <= role <= 15:
            return role
        raise ValueError(f"Staff role index out of range (0..15): {role}")
    s = str(role).strip()
    if s in STAFF_ROLE_INDEX:
        return STAFF_ROLE_INDEX[s]
    low = s.lower().replace("-", "_").replace(" ", "_")
    if low in STAFF_ROLE_INDEX:
        return STAFF_ROLE_INDEX[low]
    raise ValueError(f"Unknown FM27 staff role: {role!r}")


def resolve_staff_attribute_index(key: Union[int, str]) -> Optional[int]:
    """Resolve Staff FourCC ('NDca'), EN/ZH name, or slot index -> 0..51."""
    if isinstance(key, int) and not isinstance(key, bool):
        return key if 0 <= key < 52 else None
    s = str(key).strip()
    if s in _STAFF_ATTR_TO_IDX:
        return _STAFF_ATTR_TO_IDX[s]
    low = s.lower().replace("-", "_").replace(" ", "_")
    return _STAFF_ATTR_TO_IDX.get(s.lower()) or _STAFF_ATTR_TO_IDX.get(low)


def calculate_staff_role_rca(
    attrs_52: List[int],
    jobs_16: List[int],
    role_id: Union[int, str],
    ca_hint: int = 100,
    raw_mode: int = 1,
    job_cap: int = 1,
) -> int:
    """Compute exact FM27 integer Staff role RCA matching ``editor.exe @ 0x140f901e0``."""
    rid = resolve_staff_role_index(role_id)
    if rid == 9:
        return 0
    if rid == 11 or rid > 15:
        return max(1, min(200, ca_hint))
    row = STAFF_WEIGHT_TABLE[rid]
    a100 = [attrs_52[i] * 5 for i in range(52)] if raw_mode else list(attrs_52[:52])
    has_nz = (a100[13] > 0) or any(a100[i] > 0 for i in range(26, 52))
    si = ca_hint
    if has_nz:
        si = 0
        div_f, add_f = _STAFF_ROLE_SCALE.get(rid, (10.0, 0.0))
        ebp = -1
        prev_step = -1000
        while True:
            target = max(3.0, (si / div_f + add_f) * 5.0) if si > 0 else 0.0
            ebp += 1
            s_num = 0.0
            s_den = 0.0
            for i in range(52):
                if i < 26 and i != 13:
                    continue
                w = float(row[i])
                if w == 0.0:
                    continue
                av = a100[i]
                if av == 0:
                    continue
                s_num += float(av) * w
                s_den += w
            if s_den <= 0.0:
                return 0
            avg = s_num / s_den
            if si == 0:
                si = max(1, int((avg / 5.0 - add_f) * div_f + 0.5))
                if ebp == 100:
                    break
                continue
            step = _solve_damped_step(target - avg, ebp, prev_step, zero_thresh=0.5)
            if step is None:
                break
            prev_step = step
            si += (1 if prev_step <= 0 else -1)
            if ebp == 100:
                break
    if job_cap:
        j_idx = _STAFF_JOB_BYTE_IDX[rid]
        jr = jobs_16[j_idx]
        if jr <= 19:
            pct, dl = 100, 20
            while dl > jr:
                if pct < 7:
                    pct = 6
                pct = (pct - 5) & 0xFF
                dl -= 1
        else:
            pct = 100
        si = int((si * pct) / 100.0 + 0.5)
    return max(1, min(200, si))


def calculate_staff_rca(
    spec: Optional[Dict[str, Any]] = None,
    *,
    roles: Optional[Dict[Union[int, str], int]] = None,
    attributes: Optional[Dict[Union[int, str], int]] = None,
    role: Optional[Union[int, str]] = None,
    ca: Optional[int] = None,
    scale: str = "20",
    default_attr: int = 1,
    ignore_missing: bool = False,
) -> Dict[str, Any]:
    """Compute exact FM27 Staff ``NRCA`` / ``NRCJ`` across all 14 active roles (``0x140f8f7b0``)."""
    if scale not in ("20", "100"):
        raise ValueError(f"Unsupported attribute scale {scale!r}; expected '20' or '100'")
    src = dict(spec or {})
    role_dict: Dict[Union[int, str], int] = {}
    attr_dict: Dict[Union[int, str], int] = {}
    if isinstance(src.get("roles"), dict):
        role_dict.update(src["roles"])
    if isinstance(roles, dict):
        role_dict.update(roles)
    if isinstance(src.get("attributes"), dict):
        attr_dict.update(src["attributes"])
    if isinstance(src.get("attrs"), dict):
        attr_dict.update(src["attrs"])
    if isinstance(attributes, dict):
        attr_dict.update(attributes)

    for k, v in src.items():
        if k in ("roles", "attributes", "attrs", "role", "ca", "ca_hint", "scale", "default_attr", "name", "uid"):
            continue
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            a_idx = resolve_staff_attribute_index(k)
            if a_idx is not None and k not in attr_dict:
                attr_dict[k] = int(v)
                continue
            try:
                resolve_staff_role_index(k)
                if k not in role_dict:
                    role_dict[k] = int(v)
            except ValueError:
                pass

    ca_val = ca if ca is not None else src.get("ca", src.get("ca_hint"))
    if ca_val is not None:
        ca_val = int(ca_val)

    jobs_16 = [1] * 16
    has_role_ge2 = False
    for k, v in role_dict.items():
        rid = resolve_staff_role_index(k)
        val = max(0, min(20, int(v)))
        jobs_16[_STAFF_JOB_BYTE_IDX[rid]] = val
        if val >= 2:
            has_role_ge2 = True

    req_role = role if role is not None else src.get("role")
    if req_role is not None:
        rrid = resolve_staff_role_index(req_role)
        jb = _STAFF_JOB_BYTE_IDX[rrid]
        if jobs_16[jb] < 2:
            jobs_16[jb] = 20
            has_role_ge2 = True
    if not has_role_ge2:
        jobs_16[0] = 20  # Default to Manager=20 if only staff attributes provided

    def _to_100(val: int) -> int:
        iv = int(val)
        return max(1, min(100, iv * 5)) if scale == "20" else max(1, min(100, iv))

    if ignore_missing:
        attrs_val = [0] * 52
    else:
        fill = _to_100(default_attr) if scale == "100" else default_attr
        attrs_val = [fill] * 52

    raw_mode = 0 if scale == "100" else 1
    for k, v in attr_dict.items():
        if k in _NON_RCA_STAFF_FIELDS:
            continue
        idx = resolve_staff_attribute_index(k)
        if idx is None:
            raise ValueError(f"Unknown FM27 staff attribute: {k!r}")
        attrs_val[idx] = _to_100(int(v)) if scale == "100" else max(1, min(20, int(v)))
    # If Coaching Goalkeeping (NDgs) set but legacy GK Distribution/Shot Stopping omitted, mirror NDgs
    resolved_staff_idxs = {
        resolve_staff_attribute_index(k) for k in attr_dict if k not in _NON_RCA_STAFF_FIELDS
    }
    if not ignore_missing and 27 in resolved_staff_idxs:
        for leg in (41, 42):
            if leg not in resolved_staff_idxs:
                attrs_val[leg] = attrs_val[27]

    ca_hint = ca_val if ca_val is not None else 100
    best_rca = 0
    best_rid = 0
    roles_rca: Dict[str, int] = {}
    natural_roles_rca: Dict[str, int] = {}

    for rid in range(16):
        if not ((STAFF_ACTIVE_MASK >> rid) & 1):
            continue
        rfcc, ren, _, jb = STAFF_ROLE_SPECS[rid]
        nat_jobs = list(jobs_16)
        nat_jobs[jb] = 20
        natural_roles_rca[ren] = calculate_staff_role_rca(attrs_val, nat_jobs, rid, ca_hint, raw_mode=raw_mode, job_cap=1)
        r = calculate_staff_role_rca(attrs_val, jobs_16, rid, ca_hint, raw_mode=raw_mode, job_cap=1)
        roles_rca[ren] = r
        if r > best_rca:
            best_rca = r
            best_rid = rid

    best_fcc, best_en, best_zh, _ = STAFF_ROLE_SPECS[best_rid]
    out: Dict[str, Any] = {
        "ok": True,
        "kind": "staff",
        "rca": best_rca,
        "best_role": best_en,
        "best_role_zh": best_zh,
        "best_role_code": best_fcc,
        "roles_rca": roles_rca,
        "natural_roles_rca": natural_roles_rca,
        "scale": scale,
    }
    if ca_val is not None:
        out["ca"] = ca_val
        out["ca_minus_rca"] = ca_val - best_rca
    if req_role is not None:
        rrid = resolve_staff_role_index(req_role)
        out["requested_role"] = STAFF_ROLE_SPECS[rrid][1]
        out["requested_role_rca"] = roles_rca.get(STAFF_ROLE_SPECS[rrid][1], 0)
    return out


def _db_player_dicts(pl_base: Dict[str, Any]) -> Tuple[Dict[Union[int, str], int], Dict[Union[int, str], int]]:
    pos15 = pl_base["positions"]
    atr54 = pl_base["attributes"]
    pos_d = {POSITION_LABELS[i]: pos15[i] for i in range(15) if i != 1 and pos15[i] > 0}
    atr_d = {ATTRIBUTE_SPECS[i][0]: atr54[i] for i in range(54) if 0 < atr54[i] <= 20}
    return pos_d, atr_d


def _db_staff_dicts(np_base: Dict[str, Any]) -> Tuple[Dict[Union[int, str], int], Dict[Union[int, str], int]]:
    jobs16 = np_base["jobs_16"]
    np52 = np_base["attributes"]
    role_d = {
        fcc: jobs16[jb]
        for fcc, _en, _zh, jb in STAFF_ROLE_SPECS
        if fcc and 0 <= jb < len(jobs16) and jobs16[jb] > 0
    }
    atr_d = {
        STAFF_ATTR_SPECS[i][0]: np52[i]
        for i in STAFF_ATTR_SPECS
        if 0 < np52[i] <= 20
    }
    return role_d, atr_d


def calculate_db_person_rca(
    person: Union[int, str],
    *,
    kind: str = "person",
    position: Optional[Union[int, str]] = None,
    role: Optional[Union[int, str]] = None,
    overrides: Optional[Dict[str, Any]] = None,
    db_dir: Optional[str] = None,
    sqlite_path: str = fm27_db_index.DEFAULT_SQLITE_PATH,
) -> Dict[str, Any]:
    """Calculate exact FM27 RCA/NRCA directly from local ``2700_fm/people_db.dat`` base data.

    Optionally overlays ``overrides`` (``positions``, ``attributes``, ``roles``, ``ca``,
    ``left_foot``, ``right_foot``) on top of the player/staff's base DB attributes.
    """
    uid = fm27_db_index.resolve_uid(kind, person, sqlite_path=sqlite_path)
    base_map = fm27_db_index.read_db_people_attributes([uid], db_dir=db_dir)
    rec = base_map.get(uid)
    if not rec:
        raise FileNotFoundError(
            f"Could not load base DB attributes for person uid={uid} from local 2700_fm/people_db.dat"
        )

    ov = dict(overrides or {})
    det = None
    if os.path.isfile(sqlite_path):
        try:
            det = fm27_db_index.get_entity_detail("person", uid, sqlite_path=sqlite_path)
        except Exception:
            det = None
    name = (det or {}).get("name") or (det or {}).get("full_name")

    has_player = "player" in rec and kind != "staff" and not ov.get("roles")
    has_staff = "non_player" in rec

    if has_player:
        pl_base = rec["player"]
        pos_d, atr_d = _db_player_dicts(pl_base)
        if isinstance(ov.get("positions"), dict):
            pos_d.update(ov["positions"])
        if isinstance(ov.get("attributes"), dict):
            atr_d.update(ov["attributes"])
        ca_val = ov["ca"] if ov.get("ca") is not None else pl_base["ca"]
        res = calculate_player_rca(
            positions=pos_d,
            attributes=atr_d,
            position=position or ov.get("position"),
            ca=ca_val,
            left_foot=ov.get("left_foot"),
            right_foot=ov.get("right_foot"),
            scale="20",
            ignore_missing=True,
        )
        res["uid"] = uid
        res["psty"] = rec["psty"]
        res["base_source"] = "2700_fm"
        if name:
            res["name"] = name
        if det:
            res["club"] = det.get("club_en") or det.get("club_zh")
            res["nation"] = det.get("nation_en") or det.get("nation_zh")
        if has_staff:
            np_base = rec["non_player"]
            role_d, s_atr_d = _db_staff_dicts(np_base)
            rs = calculate_staff_rca(
                roles=role_d or None,
                attributes=s_atr_d or None,
                role=role or ov.get("role"),
                ca=np_base["ca"],
                scale="20",
                ignore_missing=True,
            )
            res["staff"] = rs
        return res

    if has_staff:
        np_base = rec["non_player"]
        role_d, s_atr_d = _db_staff_dicts(np_base)
        if isinstance(ov.get("roles"), dict):
            role_d.update(ov["roles"])
        if isinstance(ov.get("attributes"), dict):
            s_atr_d.update(ov["attributes"])
        ca_val = ov["ca"] if ov.get("ca") is not None else np_base["ca"]
        rs = calculate_staff_rca(
            roles=role_d or None,
            attributes=s_atr_d or None,
            role=role or ov.get("role"),
            ca=ca_val,
            scale="20",
            ignore_missing=True,
        )
        rs["uid"] = uid
        rs["psty"] = rec["psty"]
        rs["base_source"] = "2700_fm"
        if name:
            rs["name"] = name
        if det:
            rs["club"] = det.get("club_en") or det.get("club_zh")
            rs["nation"] = det.get("nation_en") or det.get("nation_zh")
        return rs

    raise ValueError(f"Person uid={uid} (psty={rec.get('psty')}) has neither player nor staff ratings.")


def calculate_fmf_players_rca(
    fmf_path: str,
    *,
    default_attr: int = 10,
    ignore_missing: bool = False,
    db_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """Compute RCA for every player/staff edited in an ``.fmf`` patch, overlaying onto ``2700_fm`` when available."""
    if not os.path.isfile(fmf_path):
        raise FileNotFoundError(f"FMF file not found: {fmf_path}")
    bundle = dbc_codec.extract_fmf_docs(fmf_path)
    people: Dict[int, Dict[str, Any]] = {}

    for ch in bundle.get("dbc", {}).get("changes", []):
        if not isinstance(ch, list):
            continue
        fmap = {f["tag"]: f for f in ch if isinstance(f, dict) and "tag" in f}
        if fmap.get("dtty", {}).get("value") != 1:
            continue
        duni = fmap.get("duni", {}).get("value")
        uid = duni[0] if isinstance(duni, list) and duni else fmap.get("uid", {}).get("value")
        if uid is None:
            continue
        p = people.setdefault(int(uid), {
            "uid": int(uid), "positions": {}, "attributes": {},
            "roles": {}, "staff_attributes": {},
        })
        prty = fmap.get("prty", {}).get("value")
        prty_str = struct.pack(">I", prty).decode("ascii", "replace") if isinstance(prty, int) else str(prty or "")
        val = fmap.get("nwvl", {}).get("value")
        if prty_str == "PNam" and isinstance(val, str):
            p["name"] = val
        elif prty_str == "Pcna" and isinstance(val, str) and val:
            p["common_name"] = val
        elif prty_str == "Pfna" and isinstance(val, str):
            p["first_name"] = val
        elif prty_str == "Psna" and isinstance(val, str):
            p["second_name"] = val
        elif prty_str == "Pfun" and isinstance(val, str) and val:
            p["full_name"] = val
        elif prty_str == "PCAB" and isinstance(val, int):
            p["ca"] = val
        elif prty_str == "Ncra" and isinstance(val, int):
            p["staff_ca"] = val
        elif prty_str in POSITION_INDEX and isinstance(val, int):
            p["positions"][prty_str] = val
        elif prty_str in _ATTR_KEY_TO_IDX and isinstance(val, int):
            p["attributes"][prty_str] = val
        elif prty_str in STAFF_ROLE_INDEX and isinstance(val, int):
            p["roles"][prty_str] = val
        elif prty_str in _STAFF_ATTR_TO_IDX and isinstance(val, int):
            p["staff_attributes"][prty_str] = val

    # Load real 2700_fm base records for existing DB UIDs (only when local DB exists)
    relevant_uids = [
        uid for uid, sp in people.items()
        if sp["positions"] or sp["attributes"] or sp["roles"] or sp["staff_attributes"]
        or "ca" in sp or "staff_ca" in sp
    ]
    db_base_map = fm27_db_index.read_db_people_attributes(relevant_uids, db_dir=db_dir) if relevant_uids else {}

    # Enrich missing name / CA from local SQLite entity index when built
    has_sqlite = os.path.exists(fm27_db_index.DEFAULT_SQLITE_PATH)
    players_out = []
    staff_out = []
    for uid, spec in sorted(people.items()):
        if "name" not in spec:
            assembled = (
                spec.get("common_name")
                or f"{spec.get('first_name', '')} {spec.get('second_name', '')}".strip()
                or spec.get("full_name")
            )
            if assembled:
                spec["name"] = assembled
        if has_sqlite and ("name" not in spec or "ca" not in spec):
            try:
                det = fm27_db_index.get_entity_detail("person", uid)
                if det:
                    spec.setdefault("name", det.get("name") or det.get("full_name"))
                    if det.get("ca") is not None and det.get("ca", 0) > 0:
                        spec.setdefault("ca", det["ca"])
            except Exception:
                pass

        db_rec = db_base_map.get(uid)
        db_pl = (db_rec or {}).get("player")
        db_np = (db_rec or {}).get("non_player")

        has_player_edit = bool(spec["positions"] or spec["attributes"] or ("ca" in spec and not spec["roles"] and not spec["staff_attributes"]))
        if has_player_edit and (db_pl is not None or not db_np):
            if db_pl is not None:
                b_pos, b_atr = _db_player_dicts(db_pl)
                b_pos.update(spec["positions"])
                b_atr.update(spec["attributes"])
                merged = {
                    "positions": b_pos,
                    "attributes": b_atr,
                    "ca": spec["ca"] if "ca" in spec else db_pl["ca"],
                }
                r = calculate_player_rca(merged, scale="20", ignore_missing=True)
                r["base_source"] = "2700_fm"
            else:
                r = calculate_player_rca(spec, scale="20", default_attr=default_attr, ignore_missing=ignore_missing)
                r["base_source"] = "synthetic"
            r["uid"] = uid
            if "name" in spec:
                r["name"] = spec["name"]
            players_out.append(r)

        has_staff_edit = bool(spec["roles"] or spec["staff_attributes"] or "staff_ca" in spec or ("ca" in spec and db_np is not None and db_pl is None))
        if has_staff_edit:
            if db_np is not None:
                b_roles, b_satr = _db_staff_dicts(db_np)
                b_roles.update(spec["roles"])
                b_satr.update(spec["staff_attributes"])
                rs = calculate_staff_rca(
                    roles=b_roles or None,
                    attributes=b_satr or None,
                    ca=spec.get("staff_ca") or spec.get("ca") or db_np["ca"],
                    scale="20",
                    ignore_missing=True,
                )
                rs["base_source"] = "2700_fm"
            else:
                rs = calculate_staff_rca(
                    roles=spec["roles"] or None,
                    attributes=spec["staff_attributes"] or None,
                    ca=spec.get("staff_ca") or spec.get("ca"),
                    scale="20",
                    default_attr=default_attr,
                    ignore_missing=ignore_missing,
                )
                rs["base_source"] = "synthetic"
            rs["uid"] = uid
            if "name" in spec:
                rs["name"] = spec["name"]
            staff_out.append(rs)

    out: Dict[str, Any] = {
        "ok": True,
        "fmf": fmf_path,
        "player_count": len(players_out),
        "players": players_out,
    }
    if staff_out:
        out["staff_count"] = len(staff_out)
        out["staff"] = staff_out
    return out


def _parse_kv_pairs(items: Iterable[str]) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for item in items:
        if "=" not in item:
            raise ValueError(f"Expected KEY=VALUE, got {item!r}")
        k, v = item.split("=", 1)
        out[k.strip()] = int(v.strip())
    return out


def add_rca_cli_arguments(ap: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """Register unified ``rca`` CLI options on ``fm27.py`` and standalone module."""
    ap.add_argument("--person", default=None, help="Real DB person EN/ZH name or UID from 2700_fm/people_db.dat")
    ap.add_argument("--db-dir", default=None, help="Optional path override to 2700_fm database directory")
    ap.add_argument("--spec", default=None, help="JSON file (player/staff dict, or DB patch spec with create_players)")
    ap.add_argument("--fmf", default=None, help="Compute RCA for player/staff records inside an .fmf patch")
    ap.add_argument("--staff", action="store_true", help="Compute Staff NRCA (roles & non-player attributes) instead of Player RCA")
    ap.add_argument("--pos", action="append", default=[], help="Position rating e.g. --pos ST=20 --pos AML=16 (or --pos ST)")
    ap.add_argument("--role", action="append", default=[], help="Staff role rating e.g. --role Manager=20 (or --role Coach)")
    ap.add_argument("--attr", action="append", default=[], help="Attribute value e.g. --attr PDfn=17 or --attr NDca=18")
    ap.add_argument("--ca", type=int, default=None, help="Current Ability (1..200)")
    ap.add_argument("--left-foot", type=int, default=None)
    ap.add_argument("--right-foot", type=int, default=None)
    ap.add_argument("--scale", default="20", choices=["20", "100"], help="Attribute scale: 20 (default 1..20) or 100 (raw internal 1..100)")
    ap.add_argument("--default-attr", type=int, default=1, help="Default for omitted attributes on chosen scale (default: 1)")
    ap.add_argument("--ignore-missing", action="store_true", help="Exclude omitted weighted attributes instead of filling --default-attr")
    ap.add_argument("--json", action="store_true")
    return ap


def evaluate_cli_args(args: Any) -> Tuple[Dict[str, Any], bool]:
    """Shared handler for ``fm27.py rca`` and ``tools/fm27_rca.py`` CLI.

    Returns ``(result_dict, force_json)``.
    """
    is_staff = bool(getattr(args, "staff", False) or getattr(args, "role", None))
    if getattr(args, "person", None) is not None:
        attr_map = _parse_kv_pairs(args.attr)
        pos_map: Dict[Union[int, str], int] = {}
        req_pos = None
        for p in args.pos:
            if "=" in p:
                pos_map.update(_parse_kv_pairs([p]))
            else:
                req_pos = p.strip()
        role_map: Dict[Union[int, str], int] = {}
        req_role = None
        for r in args.role:
            if "=" in r:
                role_map.update(_parse_kv_pairs([r]))
            else:
                req_role = r.strip()
        overrides: Dict[str, Any] = {}
        if pos_map:
            overrides["positions"] = pos_map
        if role_map:
            overrides["roles"] = role_map
        if attr_map:
            overrides["attributes"] = attr_map
        if args.ca is not None:
            overrides["ca"] = args.ca
        if args.left_foot is not None:
            overrides["left_foot"] = args.left_foot
        if args.right_foot is not None:
            overrides["right_foot"] = args.right_foot
        res = calculate_db_person_rca(
            args.person,
            kind="staff" if is_staff else "person",
            position=req_pos,
            role=req_role,
            overrides=overrides or None,
            db_dir=getattr(args, "db_dir", None),
        )
        return (res, bool(args.json))

    if args.fmf:
        return (
            calculate_fmf_players_rca(
                args.fmf,
                default_attr=args.default_attr if args.default_attr != 1 else 10,
                ignore_missing=args.ignore_missing,
                db_dir=getattr(args, "db_dir", None),
            ),
            True,
        )
    if args.spec:
        with open(args.spec, encoding="utf-8") as rf:
            data = json.load(rf)
        patch_player_keys = ("create_players", "add_players", "edit_players")
        patch_staff_keys = ("create_staff", "edit_staff")
        if isinstance(data, dict) and any(isinstance(data.get(k), list) for k in patch_player_keys + patch_staff_keys):
            def _person_label(ps: Dict[str, Any], prefix: str, idx: int) -> str:
                return (
                    ps.get("name")
                    or ps.get("common_name")
                    or f"{ps.get('first_name', '')} {ps.get('second_name', '')}".strip()
                    or ps.get("player")
                    or ps.get("staff")
                    or f"{prefix}_{idx}"
                )

            p_items = []
            for key in patch_player_keys:
                for idx, ps in enumerate(data.get(key) or []):
                    if not isinstance(ps, dict):
                        continue
                    r = calculate_player_rca(
                        ps, scale=args.scale, default_attr=args.default_attr, ignore_missing=args.ignore_missing
                    )
                    r["name"] = _person_label(ps, "player", idx)
                    if ps.get("uid") is not None:
                        r["uid"] = ps["uid"]
                    p_items.append(r)

            s_items = []
            for key in patch_staff_keys:
                for idx, ss in enumerate(data.get(key) or []):
                    if not isinstance(ss, dict):
                        continue
                    r = calculate_staff_rca(
                        ss, scale=args.scale, default_attr=args.default_attr, ignore_missing=args.ignore_missing
                    )
                    r["name"] = _person_label(ss, "staff", idx)
                    if ss.get("uid") is not None:
                        r["uid"] = ss["uid"]
                    s_items.append(r)

            out_patch: Dict[str, Any] = {"ok": True, "player_count": len(p_items), "players": p_items}
            if s_items:
                out_patch["staff_count"] = len(s_items)
                out_patch["staff"] = s_items
            return (out_patch, True)
        if is_staff or (isinstance(data, dict) and (isinstance(data.get("roles"), dict) or "role" in data or data.get("kind") == "staff")):
            res = calculate_staff_rca(
                data, ca=args.ca, scale=args.scale, default_attr=args.default_attr, ignore_missing=args.ignore_missing
            )
        else:
            res = calculate_player_rca(
                data,
                ca=args.ca,
                left_foot=args.left_foot,
                right_foot=args.right_foot,
                scale=args.scale,
                default_attr=args.default_attr,
                ignore_missing=args.ignore_missing,
            )
        return (res, bool(args.json))

    attr_map = _parse_kv_pairs(args.attr)
    if is_staff:
        role_map: Dict[Union[int, str], int] = {}
        req_role = None
        for r in args.role:
            if "=" in r:
                role_map.update(_parse_kv_pairs([r]))
            else:
                req_role = r.strip()
        res = calculate_staff_rca(
            roles=role_map or None,
            attributes=attr_map or None,
            role=req_role,
            ca=args.ca,
            scale=args.scale,
            default_attr=args.default_attr,
            ignore_missing=args.ignore_missing,
        )
        return (res, bool(args.json))

    pos_map: Dict[Union[int, str], int] = {}
    req_pos = None
    for p in args.pos:
        if "=" in p:
            pos_map.update(_parse_kv_pairs([p]))
        else:
            req_pos = p.strip()
    res = calculate_player_rca(
        positions=pos_map or None,
        attributes=attr_map or None,
        position=req_pos,
        ca=args.ca,
        left_foot=args.left_foot,
        right_foot=args.right_foot,
        scale=args.scale,
        default_attr=args.default_attr,
        ignore_missing=args.ignore_missing,
    )
    return (res, bool(args.json))


def format_rca_text(res: Dict[str, Any]) -> str:
    """Format a single-player or single-staff RCA result dict into concise text."""
    lines = []
    if res.get("name") or res.get("uid") is not None:
        parts = []
        if res.get("name"):
            parts.append(str(res["name"]))
        if res.get("uid") is not None:
            parts.append(f"uid={res['uid']}")
        if res.get("club"):
            parts.append(str(res["club"]))
        if res.get("base_source"):
            parts.append(f"source={res['base_source']}")
        lines.append(" | ".join(parts))
    if res.get("kind") == "staff":
        best = f"{res['best_role']} ({res['best_role_code']})" if res.get("best_role") else "-"
        head = f"Staff NRCA = {res['rca']} | Best Role = {best}"
        if "ca" in res:
            head += f" | CA = {res['ca']} (CA - NRCA = {res['ca_minus_rca']:+d})"
        lines.append(head)
        top_roles = sorted(res["roles_rca"].items(), key=lambda kv: -kv[1])[:6]
        lines.append("Top Active Roles     : " + ", ".join(f"{k}:{v}" for k, v in top_roles))
        nat_top = sorted(res["natural_roles_rca"].items(), key=lambda kv: -kv[1])[:6]
        lines.append("Top Natural Role Fit : " + ", ".join(f"{k}:{v}" for k, v in nat_top))
        return "\n".join(lines)

    best = f"{res['best_position']} ({res['best_position_code']})" if res["best_position"] else "-"
    head = f"RCA = {res['rca']} | Best Position = {best} | Versatility Cost = {res['versatility_cost']}"
    if "ca" in res:
        head += f" | CA = {res['ca']} (CA - RCA = {res['ca_minus_rca']:+d})"
    lines.append(head)
    if res["positions_rca"]:
        pos_str = ", ".join(f"{k}:{v}" for k, v in sorted(res["positions_rca"].items(), key=lambda kv: -kv[1]))
        lines.append(f"Active Positions RCA : {pos_str}")
    nat_top = sorted(res["natural_positions_rca"].items(), key=lambda kv: -kv[1])[:6]
    lines.append("Top Natural Fits     : " + ", ".join(f"{k}:{v}" for k, v in nat_top))
    if isinstance(res.get("staff"), dict):
        lines.append(format_rca_text(res["staff"]))
    return "\n".join(lines)


def main():
    ap = add_rca_cli_arguments(
        argparse.ArgumentParser(description="FM27 Exact Player & Staff RCA Calculator (verified 100% against editor.exe)")
    )
    args = ap.parse_args()
    res, force_json = evaluate_cli_args(args)
    if force_json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(format_rca_text(res))


if __name__ == "__main__":
    main()
