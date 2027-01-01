"""Official FM27 Editor 27 command-line option catalog & hidden launcher.

The 79 option names / 4CCs / BSS slots below were recovered from
``editor.exe`` function ``0x1401f3840`` (``editor_re/REPORT.md`` §8,
``editor_re/out/cli_options.json``).  The editor accepts both ``-name`` and
``--name`` for long options and ``-name=value`` for value options (verified
live: ``-run_fm_test -random_seed=12345`` -> log ``Test random seed: 12345``).

This module exposes every official switch from Python and runs ``editor.exe``
with visible windows suppressed, so CI/validation/extraction options such as
``run_fm_test``, ``validate_leagues``, ``export_fmm_database``,
``test_savegames``, ``extract_fm`` ... can be driven headlessly.
"""
import argparse
import ctypes
import difflib
import json
import os
import subprocess
import sys
import threading
from typing import Any, Dict, List, Optional, Tuple

TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
CLI_OPTIONS_PATH = os.path.join(TOOLS_DIR, "fm27_editor_cli_options.json")

_OPTIONS_CACHE: Optional[List[dict]] = None


def load_cli_options() -> List[dict]:
    """Return the 79 official Editor 27 CLI option descriptors."""
    global _OPTIONS_CACHE
    if _OPTIONS_CACHE is None:
        with open(CLI_OPTIONS_PATH, encoding="utf-8") as f:
            _OPTIONS_CACHE = json.load(f)
    return _OPTIONS_CACHE


def option_catalog() -> Dict[str, dict]:
    """Map lowercase option name -> descriptor."""
    return {str(o["name"]).lower(): o for o in load_cli_options()}


def parse_cli_tokens(tokens: List[str]) -> Tuple[List[Tuple[str, Optional[str]]], List[str]]:
    """Parse ``name`` / ``name=value`` / ``-name=value`` tokens into catalog entries.

    Anything after a literal ``--`` is returned unchanged as raw editor args.
    Raises ``ValueError`` on an unknown option (with closest-name suggestion).
    """
    catalog = option_catalog()
    entries: List[Tuple[str, Optional[str]]] = []
    extra: List[str] = []
    i = 0
    while i < len(tokens):
        tok = str(tokens[i])
        if tok == "--":
            extra.extend(str(x) for x in tokens[i + 1:])
            break
        raw = tok
        if raw.startswith("--"):
            raw = raw[2:]
        elif raw.startswith("-"):
            raw = raw[1:]
        if "=" in raw:
            name, value = raw.split("=", 1)
        else:
            name, value = raw, None
        key = name.strip().lower()
        if not key:
            raise ValueError(f"Empty editor CLI option token: {tok!r}")
        if key not in catalog:
            near = difflib.get_close_matches(key, list(catalog), n=3, cutoff=0.5)
            hint = f"; closest: {', '.join(near)}" if near else ""
            raise ValueError(f"Unknown official Editor 27 CLI option {name!r}{hint}")
        entries.append((catalog[key]["name"], value))
        i += 1
    return entries, extra


def build_editor_argv(entries: List[Tuple[str, Optional[str]]],
                      extra: Optional[List[str]] = None) -> List[str]:
    """Convert parsed entries to the editor's accepted ``-name`` / ``-name=value`` tokens."""
    argv: List[str] = []
    for name, value in entries:
        argv.append(f"-{name}" if value is None else f"-{name}={value}")
    argv.extend(str(x) for x in (extra or []))
    return argv


def _start_window_hider(pid: int):
    if os.name != "nt":
        return None, None
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    stop = threading.Event()

    def _poll():
        while not stop.is_set():
            def _cb(hwnd, _lparam):
                owner = wintypes.DWORD(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
                if owner.value == pid and user32.IsWindowVisible(hwnd):
                    user32.ShowWindow(hwnd, 0)
                return True
            user32.EnumWindows(enum_proc(_cb), 0)
            stop.wait(0.05)

    thread = threading.Thread(target=_poll, name="fm27-editor-cli-hider", daemon=True)
    thread.start()
    return stop, thread


def detect_editor_exe(explicit: Optional[str] = None) -> Optional[str]:
    if explicit:
        return explicit if os.path.isfile(explicit) else None
    try:
        import fm27_db_index
        info = fm27_db_index.detect_fm27_paths()
        exe = info.get("editor_exe")
        if exe and os.path.isfile(exe):
            return exe
        root = info.get("editor_root")
        if root:
            cand = os.path.join(root, "editor.exe")
            if os.path.isfile(cand):
                return cand
    except Exception:
        pass
    default = r"C:\Program Files (x86)\Steam\steamapps\common\Football Manager 27 Editor\editor.exe"
    return default if os.path.isfile(default) else None


def _editor_log_snapshot() -> Dict[str, str]:
    """Read Editor 27's ``editor.txt`` / ``comp errors.txt`` (best effort)."""
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        return {}
    logs_dir = os.path.join(local, "Sports Interactive", "Editor 27", "Logs")
    out: Dict[str, str] = {}
    for key, fname in (("editor_log_tail", "editor.txt"), ("comp_errors", "comp errors.txt")):
        path = os.path.join(logs_dir, fname)
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    lines = f.read().splitlines()
                out[key] = "\n".join(lines[-200:])
            except OSError:
                pass
    return out


def run_editor_cli(tokens: List[str], exe: Optional[str] = None,
                   timeout: Optional[float] = None, dry_run: bool = False,
                   extra_editor_args: Optional[List[str]] = None,
                   capture_logs: bool = False) -> Dict[str, Any]:
    """Run official ``editor.exe`` with parsed official CLI options (hidden windows)."""
    entries, extra = parse_cli_tokens(tokens)
    if extra_editor_args:
        extra = list(extra_editor_args) + extra
    argv = build_editor_argv(entries, extra)
    ed_exe = detect_editor_exe(exe)
    result: Dict[str, Any] = {
        "exe": ed_exe,
        "argv": argv,
        "options": [{"name": n, "value": v} for n, v in entries],
        "dry_run": bool(dry_run),
    }
    if dry_run:
        result["ok"] = ed_exe is not None
        return result
    if not ed_exe:
        result.update(ok=False, error="Official Editor 27 editor.exe not found")
        return result

    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0  # SW_HIDE
    proc = subprocess.Popen(
        [ed_exe] + argv,
        cwd=os.path.dirname(ed_exe),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        startupinfo=si,
    )
    hide_stop, hide_thread = _start_window_hider(proc.pid)
    timed_out = False
    try:
        try:
            out, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                proc.terminate()
                out, _ = proc.communicate(timeout=5)
            except Exception:
                proc.kill()
                out, _ = proc.communicate()
    finally:
        if hide_stop is not None:
            hide_stop.set()
        if hide_thread is not None:
            hide_thread.join(timeout=2.0)
    text = (out or b"").decode("utf-8", "replace")
    result.update(
        ok=(not timed_out and proc.returncode == 0),
        exit_code=proc.returncode,
        timed_out=timed_out,
        stdout=text,
    )
    if timed_out:
        result["error"] = f"Timed out after {timeout}s"
    if capture_logs:
        result.update(_editor_log_snapshot())
    return result


def cli_main(argv=None):
    ap = argparse.ArgumentParser(
        description="Run official FM27 Editor 27 with any of its 79 built-in CLI options"
    )
    ap.add_argument("tokens", nargs="*", help="name | name=value (e.g. run_fm_test random_seed=12345)")
    ap.add_argument("--list", action="store_true", help="List all 79 official CLI options")
    ap.add_argument("--exe", default=None, help="Path to editor.exe (auto-detected by default)")
    ap.add_argument("--dry-run", action="store_true", help="Print argv without launching")
    ap.add_argument("--timeout", type=float, default=None, help="Seconds to wait before terminating")
    ap.add_argument("--logs", action="store_true", help="Capture Editor 27 log tail and comp errors.txt")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.list:
        for o in load_cli_options():
            extra = f" 4CC={o.get('code')!r}" if o.get("code") else ""
            extra += f" slot={o.get('slot')}" if o.get("slot") else ""
            print(f"{o['name']:36s} {o['kind']:5s}{extra}")
        return
    res = run_editor_cli(args.tokens, exe=args.exe, timeout=args.timeout,
                         dry_run=args.dry_run, capture_logs=args.logs)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(("DRY-RUN " if res.get("dry_run") else "") +
              (f"{res['exe']} " if res.get("exe") else "(editor.exe not found) ") +
              " ".join(res.get("argv", [])))
        if res.get("error"):
            print("error:", res["error"], file=sys.stderr)
        elif not res.get("dry_run"):
            print(f"exit_code={res.get('exit_code')} timed_out={res.get('timed_out')}")
            if res.get("stdout"):
                print(res["stdout"])
            if res.get("editor_log_tail"):
                print("--- editor.txt (tail) ---")
                print(res["editor_log_tail"])
            if res.get("comp_errors"):
                print("--- comp errors.txt ---")
                print(res["comp_errors"])
    if not res.get("ok") and not res.get("dry_run"):
        sys.exit(1)


if __name__ == "__main__":
    cli_main()
