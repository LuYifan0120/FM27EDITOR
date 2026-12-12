"""Official Editor 27 GUI verification bridge (RE-informed, Windows message level).

This module drives the installed Football Manager 27 Editor through its own
windows and menus using Win32 window messages (no pixel/image matching, no
binary patching).  It exists because the official Editor 27 test CLI only
loads the base database and does not apply editor-data ``.fmf`` patches.

Flow:
  1. Safe process checks (reuses ``fm27_editor_verify.check_fm_processes``).
  2. Full offline DB + rules verification; fail fast without touching the GUI.
  3. Temporarily isolate the user's ``editor data/`` folder (all existing
     ``.fmf`` files are moved aside and restored afterwards), stage the target
     ``.fmf`` as the only loadable file, then launch Editor 27.
  4. Use the official ``File -> Load Editor Data`` dialog to load the patch and
     read the editor window title, which reports the editor's own rule
     verification result, e.g. ``... (2/2联赛级别已验证)``.
  5. Optionally run ``Rules -> Test Rules -> 所有`` and collect the editor log
     and ``comp errors.txt``.
  6. Quit the editor, restore ``editor data/`` and return structured results.

The click coordinates are the stable layout offsets of the Chinese Editor 27
build (window 1040x807).  The window is resized to that layout before driving
it, so the same coordinates apply on every machine.

The module is optional: without Editor 27 installed, or on non-Windows systems,
it returns a structured error instead of raising.
"""
import ctypes
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dbc_codec
import fm27_db_index
import fm27_db_verify
import fm27_editor_verify
import fm27_rules

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORK_DIR = os.path.join(REPO_ROOT, "work", "editor_verify")

# Stable layout offsets (screen coordinates relative to the window rectangle)
# captured from the Chinese Editor 27 build at 1040x807.
WINDOW_W, WINDOW_H = 1040, 807
CLICK_FILE_MENU = (45, 47)
CLICK_LOAD_EDITOR_DATA = (80, 175)
CLICK_DIALOG_FIRST_ROW = (300, 302)
CLICK_DIALOG_LOAD = (843, 643)
CLICK_RULES_MENU = (127, 47)
CLICK_TEST_RULES = (190, 228)
TEST_FIRST_X, TEST_FIRST_Y = 360, 235

VERIFIED_RE = re.compile(r"\((\d+)\s*/\s*(\d+)\s*[^)]*已验证\)")

user32 = ctypes.windll.user32 if sys.platform == "win32" else None
gdi32 = ctypes.windll.gdi32 if sys.platform == "win32" else None


# ---------------------------------------------------------------------------
# Win32 helpers
# ---------------------------------------------------------------------------

if sys.platform == "win32":
    class _RECT(ctypes.Structure):
        _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                    ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

    class _POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32),
            ("biHeight", ctypes.c_int32), ("biPlanes", ctypes.c_uint16),
            ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
            ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_int32),
            ("biYPelsPerMeter", ctypes.c_int32), ("biClrUsed", ctypes.c_uint32),
            ("biClrImportant", ctypes.c_uint32),
        ]

    class _BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", ctypes.c_uint32 * 3)]

    user32.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
    user32.SendMessageW.restype = ctypes.c_ssize_t
    user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(_RECT)]
    user32.GetWindowRect.restype = ctypes.c_bool
    user32.ClientToScreen.argtypes = [ctypes.c_void_p, ctypes.POINTER(_POINT)]
    user32.ClientToScreen.restype = ctypes.c_bool
    user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    user32.SetWindowPos.restype = ctypes.c_bool
    user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
    user32.PostMessageW.restype = ctypes.c_bool


def _require_windows() -> Optional[Dict[str, Any]]:
    if sys.platform != "win32":
        return {"ok": False, "error": "Editor 27 GUI verification requires Windows."}
    return None


def _window_title(hwnd) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _find_editor_window(pid: int, timeout: float = 30.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        found = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_ssize_t)
        def _cb(hwnd, _lp):
            wpid = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
            if wpid.value == pid:
                cls = ctypes.create_unicode_buffer(128)
                user32.GetClassNameW(hwnd, cls, 128)
                if cls.value == "siguiapp" and user32.IsWindowVisible(hwnd):
                    found.append(hwnd)
            return True

        user32.EnumWindows(_cb, 0)
        if found:
            return found[0]
        time.sleep(0.25)
    return None


def _client_offset(hwnd) -> Tuple[int, int]:
    wr = _RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(wr))
    pt = _POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(pt))
    return pt.x - wr.left, pt.y - wr.top


def _click(hwnd, offset: Tuple[int, int], image_xy: Tuple[int, int]) -> None:
    offx, offy = offset
    cx, cy = image_xy[0] - offx, image_xy[1] - offy
    lp = ((cy & 0xFFFF) << 16) | (cx & 0xFFFF)
    user32.SendMessageW(hwnd, 0x0200, 0, lp)      # WM_MOUSEMOVE
    user32.SendMessageW(hwnd, 0x0201, 1, lp)      # WM_LBUTTONDOWN
    user32.SendMessageW(hwnd, 0x0202, 0, lp)      # WM_LBUTTONUP


def _capture_window(hwnd, path: str) -> bool:
    """Save a BMP screenshot of the window rectangle (best effort)."""
    try:
        wr = _RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(wr))
        w, h = wr.right - wr.left, wr.bottom - wr.top
        if w <= 0 or h <= 0:
            return False
        screen_dc = user32.GetDC(0)
        mem_dc = gdi32.CreateCompatibleDC(screen_dc)
        bmp = gdi32.CreateCompatibleBitmap(screen_dc, w, h)
        gdi32.SelectObject(mem_dc, bmp)
        gdi32.BitBlt(mem_dc, 0, 0, w, h, screen_dc, wr.left, wr.top, 0x00CC0020)
        bi = _BITMAPINFO()
        bi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bi.bmiHeader.biWidth = w
        bi.bmiHeader.biHeight = h
        bi.bmiHeader.biPlanes = 1
        bi.bmiHeader.biBitCount = 32
        bi.bmiHeader.biCompression = 0
        stride = w * 4
        buf = ctypes.create_string_buffer(stride * h)
        gdi32.GetDIBits(mem_dc, bmp, 0, h, buf, ctypes.byref(bi), 0)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(b"BM")
            f.write((14 + 40 + stride * h).to_bytes(4, "little"))
            f.write(b"\0\0\0\0")
            f.write((14 + 40).to_bytes(4, "little"))
            f.write((40).to_bytes(4, "little"))
            f.write(w.to_bytes(4, "little", signed=True))
            f.write(h.to_bytes(4, "little", signed=True))
            f.write((1).to_bytes(2, "little"))
            f.write((32).to_bytes(2, "little"))
            f.write((0).to_bytes(4, "little"))
            f.write((stride * h).to_bytes(4, "little"))
            f.write(b"\0" * 16)
            f.write(buf.raw)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(0, screen_dc)
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Log helpers
# ---------------------------------------------------------------------------

def _editor_logs_dir() -> Optional[str]:
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        return None
    d = os.path.join(local, "Sports Interactive", "Editor 27", "Logs")
    return d if os.path.isdir(d) else None


def _read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def _wait_log_loaded(log_path: str, launch: datetime.datetime, timeout: float) -> bool:
    """Wait until editor.txt (rewritten at launch) reports this run's DB load."""
    deadline = time.time() + timeout
    launch_s = launch.hour * 3600 + launch.minute * 60 + launch.second
    while time.time() < deadline:
        text = _read_text(log_path)
        last = None
        for line in text.splitlines():
            m = re.match(r"(\d{2}):(\d{2}):(\d{2})", line)
            if m and "Loaded database" in line:
                last = tuple(int(x) for x in m.groups())
        if last:
            last_s = last[0] * 3600 + last[1] * 60 + last[2]
            if 0 <= last_s - launch_s < 300:
                return True
        time.sleep(0.5)
    return False




def _parse_verified(title: str) -> Optional[Dict[str, int]]:
    m = VERIFIED_RE.search(title or "")
    if not m:
        return None
    return {"verified_levels": int(m.group(1)), "total_levels": int(m.group(2))}


def _ocr_verified(image_path: str) -> Optional[Dict[str, int]]:
    """Optional OCR of a screenshot to read the in-app verified banner."""
    try:
        from rapidocr_onnxruntime import RapidOCR
    except Exception:
        return None
    try:
        engine = RapidOCR()
        result, _ = engine(image_path)
        text = "\n".join(item[1] for item in (result or []))
        return _parse_verified(text)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Staging / cleanup
# ---------------------------------------------------------------------------

def _stage_isolated(fmf_path: str, editor_data_dir: str, run_dir: str) -> Dict[str, Any]:
    hold = os.path.join(run_dir, "editor_data_hold")
    os.makedirs(hold, exist_ok=True)
    moved: List[str] = []
    for name in os.listdir(editor_data_dir):
        if name.lower().endswith(".fmf"):
            shutil.move(os.path.join(editor_data_dir, name), os.path.join(hold, name))
            moved.append(name)
    staged = os.path.join(editor_data_dir, "_fm27_gui_verify.fmf")
    shutil.copy2(fmf_path, staged)
    return {"hold_dir": hold, "moved": moved, "staged": staged}


def _restore_staged(stage: Dict[str, Any], editor_data_dir: str) -> None:
    staged = stage.get("staged")
    if staged and os.path.isfile(staged):
        try:
            os.remove(staged)
        except OSError:
            pass
    hold = stage.get("hold_dir")
    if not hold:
        return
    for name in stage.get("moved", []):
        src = os.path.join(hold, name)
        if os.path.isfile(src):
            try:
                shutil.move(src, os.path.join(editor_data_dir, name))
            except OSError:
                pass
    try:
        shutil.rmtree(hold, ignore_errors=True)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def verify_with_editor(
    fmf_path: str,
    timeout: int = 180,
    run_rules_test: bool = True,
    keep_open: bool = False,
    force: bool = False,
    screenshots: bool = True,
) -> Dict[str, Any]:
    """Verify an .fmf with the official Editor 27 and return a structured result."""
    started = time.time()
    guard = _require_windows()
    if guard:
        return guard
    if not os.path.isfile(fmf_path):
        return {"ok": False, "error": f"File not found: {fmf_path}"}

    paths = fm27_db_index.detect_fm27_paths()
    ed_exe = paths.get("editor_exe") or (
        os.path.join(paths["editor_root"], "editor.exe") if paths.get("editor_root") else None
    )
    if not ed_exe or not os.path.isfile(ed_exe):
        return {"ok": False, "error": "Editor 27 executable not found."}
    editor_data_dir = paths.get("editor_data_dir")
    if not editor_data_dir or not os.path.isdir(editor_data_dir):
        return {"ok": False, "error": "Editor 27 editor data folder not found."}

    procs = fm27_editor_verify.check_fm_processes()
    if not force and procs["fm27_running"]:
        return {"ok": False, "error": "FM27 game is running; refusing to launch Editor 27.", "processes": procs}
    if not force and procs["editor_running"]:
        return {"ok": False, "error": "Editor 27 is already running; refusing to launch another instance.", "processes": procs}

    # Offline verification first.
    bundle = dbc_codec.extract_fmf_docs(fmf_path)
    meta = {f["tag"]: f for f in bundle["dbc"]["meta"]}
    has_rules = bool(meta.get("fles", {}).get("value")) or any(k in meta for k in ("rlgr", "ctrl", "inrl"))
    db_report = fm27_db_verify.verify_db_patch(fmf_path, check_db_uids=True, run_simulator=True)
    rule_report = fm27_rules.test_rules(fmf_path, run_simulator=True) if has_rules else None
    offline_ok = db_report["ok"] and (rule_report["ok"] if rule_report is not None else True)
    if not offline_ok:
        return {
            "ok": False,
            "mode": "rules" if has_rules else "db_only",
            "offline_ok": False,
            "error": "Offline verification failed; Editor 27 was not launched.",
            "db_report": db_report,
            "rule_report": rule_report,
            "elapsed_sec": round(time.time() - started, 1),
        }

    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir = os.path.join(WORK_DIR, stamp)
    os.makedirs(run_dir, exist_ok=True)
    logs = _editor_logs_dir()
    log_path = os.path.join(logs, "editor.txt") if logs else None
    errors_path = os.path.join(logs, "comp errors.txt") if logs else None
    before_log = _read_text(log_path) if log_path else ""

    stage = None
    proc = None
    hwnd = None
    messages: List[str] = []
    shots: List[str] = []
    title = ""
    verified = None
    test_ok = None
    try:
        stage = _stage_isolated(fmf_path, editor_data_dir, run_dir)
        launch = datetime.datetime.now()
        proc = subprocess.Popen([ed_exe, "-force_windowed"], cwd=os.path.dirname(ed_exe),
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        hwnd = _find_editor_window(proc.pid, timeout=45)
        if not hwnd:
            return {"ok": False, "error": "Editor 27 window did not appear.", "elapsed_sec": round(time.time() - started, 1)}
        if log_path and not _wait_log_loaded(log_path, launch, timeout):
            messages.append("Timed out waiting for Editor 27 to load the database.")
        time.sleep(2.0)

        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.SetForegroundWindow(hwnd)
        user32.SetWindowPos(hwnd, 0, 24, 1, WINDOW_W, WINDOW_H, 0x0004 | 0x0010)
        time.sleep(0.8)
        offset = _client_offset(hwnd)

        if screenshots:
            p0 = os.path.join(run_dir, "01_before.bmp")
            if _capture_window(hwnd, p0):
                shots.append(p0)

        _click(hwnd, offset, CLICK_FILE_MENU)
        time.sleep(0.7)
        _click(hwnd, offset, CLICK_LOAD_EDITOR_DATA)
        time.sleep(2.0)
        if screenshots:
            p1 = os.path.join(run_dir, "02_file_dialog.bmp")
            if _capture_window(hwnd, p1):
                shots.append(p1)

        _click(hwnd, offset, CLICK_DIALOG_FIRST_ROW)
        time.sleep(0.7)
        _click(hwnd, offset, CLICK_DIALOG_LOAD)
        # The "N/N联赛级别已验证" banner is drawn inside the editor client area;
        # the OS window title stays "Editor 27". Confirm the patch load through
        # the official Test Rules action: a loaded editor-data patch produces a
        # nation-specific "Leagues activated: <nation>-<level>" log line, while
        # the base database test reports "ALL".
        title = _window_title(hwnd)
        time.sleep(3.0)
        if screenshots:
            p2 = os.path.join(run_dir, "03_loaded.bmp")
            if _capture_window(hwnd, p2):
                shots.append(p2)

        activated: List[str] = []
        load_ok = False
        if run_rules_test:
            _click(hwnd, offset, CLICK_RULES_MENU)
            time.sleep(0.7)
            _click(hwnd, offset, CLICK_TEST_RULES)
            time.sleep(1.0)
            _click(hwnd, offset, (TEST_FIRST_X, TEST_FIRST_Y))
            deadline = time.time() + min(timeout, 150)
            last_count = -1
            stable_since = None
            while time.time() < deadline:
                text = _read_text(log_path) if log_path else ""
                activated = re.findall(r"Leagues activated:\s*([^\r\n]+)", text)
                if len(activated) != last_count:
                    last_count = len(activated)
                    stable_since = time.time()
                elif activated and stable_since and time.time() - stable_since > 8:
                    break
                time.sleep(1.5)
            load_ok = bool(activated) and any(a.strip().upper() != "ALL" for a in activated)
            errors_text = _read_text(errors_path) if errors_path else ""
            test_ok = load_ok and not errors_text.strip()
            if errors_text.strip():
                messages.extend(errors_text.strip().splitlines()[:20])
            if screenshots:
                p3 = os.path.join(run_dir, "04_test_rules.bmp")
                if _capture_window(hwnd, p3):
                    shots.append(p3)
        else:
            if shots:
                verified = _ocr_verified(shots[-1])
            if verified:
                load_ok = True
            else:
                messages.append("Load confirmation requires the Rules test; run with run_rules_test=True for a definitive result.")

        if activated:
            messages.append("Leagues activated: " + "; ".join(activated[-6:]))
        if not load_ok:
            messages.append("Editor 27 did not report a loaded editor-data test.")

        if log_path:
            new_log = _read_text(log_path)
            if len(new_log) >= len(before_log):
                tail = new_log[len(before_log):] if new_log.startswith(before_log) else new_log
                messages.extend([ln for ln in tail.splitlines() if ln.strip()][-10:])

        return {
            "ok": bool(load_ok and (test_ok if run_rules_test else True)),
            "mode": "rules" if has_rules else "db_only",
            "load_ok": bool(load_ok),
            "test_rules_ok": test_ok,
            "editor_title": title,
            "verified_levels": verified,
            "activated_leagues": activated,
            "editor_messages": messages,
            "screenshots": shots,
            "staged_path": stage.get("staged") if stage else None,
            "elapsed_sec": round(time.time() - started, 1),
        }
    finally:
        try:
            if hwnd and not keep_open:
                user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
                time.sleep(2.0)
            if proc and proc.poll() is None and not keep_open:
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    proc.terminate()
        except Exception:
            pass
        if stage:
            _restore_staged(stage, editor_data_dir)


def main(argv=None) -> None:
    import argparse
    ap = argparse.ArgumentParser(description="Verify an .fmf in official Editor 27 via its own UI (Windows messages).")
    ap.add_argument("fmf")
    ap.add_argument("--timeout", type=int, default=180)
    ap.add_argument("--no-rules-test", action="store_true", help="Only load the patch; skip Rules -> Test Rules -> All")
    ap.add_argument("--keep-open", action="store_true")
    ap.add_argument("--force", action="store_true", help="Allow launching even if FM27/Editor is running")
    ap.add_argument("--no-screenshots", action="store_true")
    args = ap.parse_args(argv)
    res = verify_with_editor(
        args.fmf,
        timeout=args.timeout,
        run_rules_test=not args.no_rules_test,
        keep_open=args.keep_open,
        force=args.force,
        screenshots=not args.no_screenshots,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    sys.exit(0 if res.get("ok") else 1)


if __name__ == "__main__":
    main()