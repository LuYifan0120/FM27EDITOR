"""Pure Reverse-Engineered Official Editor 27 Verifier (Zero GUI Automation).

Loads a target ``.fmf`` editor-data patch into the installed Football Manager 27
Editor (``editor.exe``, x64 native C++; addresses re-verified against 27.2 /
Build 2531741 and 27.2.1 / Build 2536568 by ``editor_re/REPORT.md`` §11) and
executes the official ``Rules -> Test Rules`` engine completely in-process via
Frida, without any GUI automation (no mouse clicks, no ``SendMessage``/
``PostMessage`` window messages, no screenshots/OCR, no binary/memory patching
of ``editor.exe``, and no modification of the user's
``Documents/.../editor data`` directory).

Reverse-engineered internal architecture (ImageBase ``0x140000000``):
  * ``editor.exe`` separates the OS Win32 window pump thread from the
    ``sitoolkit`` engine/database thread (which owns ``gs:[0x58]`` engine TLS).
  * At startup, single-DB auto-load dispatches ``lddc`` (``0x6c646463``) to
    ``COMP_EDITOR_PANEL::on_lddc`` (``0x140044F40``, historically labelled
    ``MAIN_PANEL`` in this repository) on the ``sitoolkit`` engine thread.
  * When ``0x140044F40`` finishes (``onLeave``), the base database ``2700_fm``
    is ready and execution is guaranteed to be on the ``sitoolkit`` engine thread
    with valid ``CONTROLS_PANEL*`` (vtable ``0x141B4EA28``, handle_event slot 5 =
    ``0x140053F20``) and ``COMP_EDITOR_PANEL*`` (vtable ``0x141B4DBF8``,
    handle_event slot 5 = ``0x1400436B0``).  A runtime vtable/slot preflight
    fails fast with a clear error if another editor build is installed.
  * Note on event dispatch (``editor_re/REPORT.md`` §7): ``tsan``/``tsar``/
    ``tsrl`` are handled by ``record_command_dispatch`` (``0x140057300``), which
    is tail-called from the ``mupi`` case of ``CONTROLS_PANEL::handle_event``;
    this verifier calls the concrete ``on_tsan_tsar`` / ``on_tsrl`` handlers
    directly, which is equivalent and has been validated live.
  * Native ``.fmf`` mounting & loading (bypasses ``ADD_ON_MANAGER_DIALOG``):
      1. ``0x1405F87C0`` + ``0x140853A50`` + ``0x140852890`` resolves the
         parent directory into a disk ``FOLDER_ITEM*``.
      2. ``disk_folder->vtable[0xD0/8]`` resolves the ``.fmf`` ``FILE_ITEM*``.
      3. ``0x140F13C20(&arch_folder, &fmf_item, *[0x1420FCD68])`` natively
         decrypts (``afe.`` AES-128-CTR) and mounts the ``.fmf`` archive as an
         ``ARCHIVE_FOLDER_ITEM*`` (vtable ``0x141D678E8``).
      4. Constructs a ``lodc`` (``0x6c6f6463``) ``EVENT`` with ``sfol``,
         ``sfil`` (inner ``.dbc``/``.xml``/``.slf`` stem), ``styp`` (the matching extension),
         ``arCF`` (full ``.fmf`` path), ``merg=0``, ``impx=0`` and invokes
         ``CONTROLS_PANEL::on_lodc`` (``0x140055E60``).
  * Native ``Rules -> Test Rules``:
      - Basic/Nation/Continental/International rule groups (``0x140114490 != 0``):
        constructs ``tsan`` (``0x7473616e``) with ``unid=-1, levl=-1`` (Test All
        Divisions) and calls ``MAIN_PANEL::on_tsan_tsar`` (``0x140047BC0``),
        which loops ``0x14004D430`` across all levels in the rule group.
      - Advanced-only rules (``0x140114430 != 0``): calls ``MAIN_PANEL::on_tsrl``
        (``0x1400473D0``) followed by ``CTcb`` (``0x43546362``, Create New Test +
        Run To Date) on ``CONTROLS_PANEL::handle_event`` (``0x140053F20``).
      - Modal dialogs (``0x1400CABD0``) and rule-error notifications
        (``0x140020E70``, detail string at ``*([0x1420F7A50]+8)``) are captured
        in memory so execution never blocks on UI popups.
"""
import argparse
import contextlib
import hashlib
import io
import json
from collections import Counter
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dbc_codec
import fm27_db_index
import fm27_db_verify
import fm27_editor_verify
import fm27_rules
import fmf_decrypt
import fmf_shortlist


FRIDA_AGENT_JS_TEMPLATE = r"""
const CONFIG = __CONFIG_JSON__;

const mod = Process.getModuleByName("editor.exe");
const base = mod.base;
function va(addr) {
    return base.add(ptr(addr).sub(ptr("0x140000000")));
}

// ---- headless window hooks (installed while editor.exe is suspended) ----
// Reverse-engineered dynamic method (editor_re/scripts/20c_dyn_hidden.py):
// force SW_HIDE on ShowWindow, strip WS_VISIBLE from CreateWindowEx and
// SWP_SHOWWINDOW from SetWindowPos so no window can become visible even briefly.
try {
    const u32 = Process.getModuleByName("user32.dll");
    const show = u32.findExportByName("ShowWindow");
    if (show) Interceptor.attach(show, {
        onEnter(args) { args[1] = ptr(0); }
    });
    const showAsync = u32.findExportByName("ShowWindowAsync");
    if (showAsync) Interceptor.attach(showAsync, {
        onEnter(args) { args[1] = ptr(0); }
    });
    for (const nm of ["CreateWindowExW", "CreateWindowExA"]) {
        const p = u32.findExportByName(nm);
        if (!p) continue;
        Interceptor.attach(p, {
            onEnter(args) {
                const style = args[3].toUInt32();
                args[3] = ptr(style & ~0x10000000);
            }
        });
    }
    const swp = u32.findExportByName("SetWindowPos");
    if (swp) Interceptor.attach(swp, {
        onEnter(args) { args[6] = ptr(args[6].toUInt32() & ~0x40); }
    });
} catch (e) {}
function readSiStr(strObjPtr) {
    try {
        if (strObjPtr.isNull()) return "";
        const p = strObjPtr.readPointer();
        if (p.isNull()) return "";
        const len = p.readU32();
        if (len === 0 || len > 0x100000) return "";
        return p.add(4).readUtf8String(len) || "";
    } catch (e) {
        return "";
    }
}

// Engine string & filesystem constructors
const fn_str_from_cstr  = new NativeFunction(va("0x1405f87c0"), "pointer", ["pointer", "pointer", "int32"]);
const fn_str_copy       = new NativeFunction(va("0x1400106b0"), "pointer", ["pointer", "pointer"]);
const fn_str_dtor       = new NativeFunction(va("0x1400103f0"), "void",    ["pointer"]);

const fn_path_from_str  = new NativeFunction(va("0x140853a50"), "pointer", ["pointer", "pointer", "uint32"]);
const fn_dir_to_folder  = new NativeFunction(va("0x140852890"), "pointer", ["pointer", "pointer"]);
const fn_filename_ctor  = new NativeFunction(va("0x1408592b0"), "pointer", ["pointer", "pointer"]);
const fn_filetype_ctor  = new NativeFunction(va("0x1406ae3a0"), "pointer", ["pointer", "pointer"]);
const fn_mount_fmf      = new NativeFunction(va("0x140f13c20"), "pointer", ["pointer", "pointer", "pointer"]);

// Event / Record / Value constructors
const fn_event_ctor     = new NativeFunction(va("0x1400b9400"), "pointer", ["pointer", "uint32", "uint32"]);
const fn_rec_dtor       = new NativeFunction(va("0x1405fded0"), "void",    ["pointer"]);
const fn_rec_set_prop   = new NativeFunction(va("0x1405ff070"), "void",    ["pointer", "uint32", "pointer"]);
const fn_rec_has_prop   = new NativeFunction(va("0x1405ff3b0"), "uint8",   ["pointer", "uint32"]);
const fn_rec_get_prop   = new NativeFunction(va("0x1405ff420"), "pointer", ["pointer", "uint32"]);

const fn_val_from_bool  = new NativeFunction(va("0x1405e2e80"), "pointer", ["pointer", "uint8"]);
const fn_val_from_i32   = new NativeFunction(va("0x1405e2fd0"), "pointer", ["pointer", "int32"]);
const fn_val_from_str   = new NativeFunction(va("0x1405e3120"), "pointer", ["pointer", "pointer"]);
const fn_val_to_str     = new NativeFunction(va("0x1405e38e0"), "pointer", ["pointer", "pointer"]);
const fn_val_dtor       = new NativeFunction(va("0x1405e2cc0"), "void",    ["pointer"]);

const fn_folder_val_mgr = new NativeFunction(va("0x140858240"), "pointer", []);
const fn_folder_to_val  = new NativeFunction(va("0x140858310"), "void",    ["pointer", "pointer", "pointer"]);

// Handlers & state queries
const fn_on_lodc        = new NativeFunction(va("0x140055e60"), "uint8",   ["pointer", "pointer"]);
const fn_on_tsan        = new NativeFunction(va("0x140047bc0"), "uint8",   ["pointer", "pointer"]);
const fn_on_tsrl        = new NativeFunction(va("0x1400473d0"), "uint8",   ["pointer"]);
const fn_controls_ev    = new NativeFunction(va("0x140053f20"), "uint8",   ["pointer", "uint32", "pointer"]);
// editor_re REPORT.md §11 symbol: virtual EDITOR::log_advanced_rule_errors
const fn_store_err_msg  = new NativeFunction(va("0x14010ea90"), "void",    ["pointer", "pointer"]);
// RE-verified RTTI vtables: CONTROLS_PANEL @ 0x141b4ea28 (slot 5 = 0x140053f20),
// COMP_EDITOR_PANEL @ 0x141b4dbf8 (slot 5 = 0x1400436b0).
const VT_CONTROLS_PANEL = "0x141b4ea28";
const VT_COMP_EDITOR_PANEL = "0x141b4dbf8";
function checkPanelABI(panel, vtableVa, handleEventVa, label) {
    const vt = panel.readPointer();
    if (!vt.equals(va(vtableVa))) {
        throw new Error("Unsupported editor.exe build: " + label + " vtable " +
            vt.sub(base) + " != " + vtableVa);
    }
    const slot5 = vt.add(5 * 8).readPointer();
    if (!slot5.equals(va(handleEventVa))) {
        throw new Error("Unsupported editor.exe build: " + label +
            " handle_event slot " + slot5.sub(base) + " != " + handleEventVa);
    }
}

const fn_db_change_cnt  = new NativeFunction(va("0x14002d170"), "uint64",  ["pointer"]);
const fn_get_rule_group = new NativeFunction(va("0x140114490"), "pointer", ["pointer"]);
const fn_get_adv_rules  = new NativeFunction(va("0x140114430"), "pointer", ["pointer"]);
const fn_has_cont_rules = new NativeFunction(va("0x140127930"), "uint8",   ["pointer"]);
const fn_has_intl_rules = new NativeFunction(va("0x1401279a0"), "uint8",   ["pointer"]);
const fn_get_divisions  = new NativeFunction(va("0x140127310"), "void",    ["pointer", "pointer"]);

let controlsPanel = ptr(0);
let mainPanel = ptr(0);
let triggered = false;
const modalBoxes = [];
const ruleTestErrors = [];

function allocSiStr(jsStr) {
    const cstr = Memory.allocUtf8String(jsStr);
    const s = Memory.alloc(16);
    s.writePointer(ptr(0));
    fn_str_from_cstr(s, cstr, -1);
    return { s, cstr };
}

// Non-blocking modal message box probe (0x1400CABD0)
Interceptor.replace(va("0x1400CABD0"), new NativeCallback(function (panel, targetId, recPtr) {
    let title = "";
    let text = "";
    try {
        if (!recPtr.isNull()) {
            const tmp = Memory.alloc(16);
            if (fn_rec_has_prop(recPtr, 0x7469746c)) {
                tmp.writePointer(ptr(0));
                fn_val_to_str(fn_rec_get_prop(recPtr, 0x7469746c), tmp);
                title = readSiStr(tmp);
                fn_str_dtor(tmp);
            }
            if (fn_rec_has_prop(recPtr, 0x74657874)) {
                tmp.writePointer(ptr(0));
                fn_val_to_str(fn_rec_get_prop(recPtr, 0x74657874), tmp);
                text = readSiStr(tmp);
                fn_str_dtor(tmp);
            }
        }
    } catch (e) {
        text = "<modal_parse_error:" + e + ">";
    }
    modalBoxes.push({ title, text });
    return targetId;
}, "uint64", ["pointer", "uint64", "pointer"]));

// Rule test failure sink probe (0x140020E70: captures title + *([0x1420F7A50]+8) detail string)
Interceptor.replace(va("0x140020E70"), new NativeCallback(function (compEd, titleStrPtr) {
    let title = "";
    let detail = "";
    try {
        title = readSiStr(titleStrPtr);
        const errGlobal = va("0x1420f7a50").readPointer();
        if (!errGlobal.isNull()) {
            const detailStrPtr = errGlobal.add(8).readPointer();
            if (!detailStrPtr.isNull()) {
                detail = readSiStr(detailStrPtr);
            }
            if (!detail) {
                detail = readSiStr(errGlobal.add(8));
            }
        }
    } catch (e) {
        detail = "<rule_err_parse_error:" + e + ">";
    }
    ruleTestErrors.push({ title, detail });
    try {
        fn_store_err_msg(compEd, titleStrPtr);
    } catch (e) {}
}, "void", ["pointer", "pointer"]));

// Passively capture live panel pointers during engine startup events
Interceptor.attach(va("0x140053F20"), {
    onEnter(args) {
        if (controlsPanel.isNull()) {
            controlsPanel = args[0];
        }
    }
});

Interceptor.attach(va("0x1400436B0"), {
    onEnter(args) {
        if (mainPanel.isNull()) {
            mainPanel = args[0];
        }
    }
});

function executeInProcessVerification() {
    try {
        if (controlsPanel.isNull() || mainPanel.isNull()) {
            throw new Error("Engine panels were not initialized before database load finished.");
        }
        checkPanelABI(controlsPanel, VT_CONTROLS_PANEL, "0x140053f20", "CONTROLS_PANEL");
        checkPanelABI(mainPanel, VT_COMP_EDITOR_PANEL, "0x1400436b0", "COMP_EDITOR_PANEL");

        // 1. Resolve parent directory FOLDER_ITEM
        const dirStr = allocSiStr(CONFIG.dir_path);
        const pathObj = Memory.alloc(16);
        fn_path_from_str(pathObj, dirStr.s, 0);
        const pathCopy = Memory.alloc(16);
        pathCopy.writePointer(ptr(0));
        fn_str_copy(pathCopy, pathObj);

        const diskFolderSlot = Memory.alloc(16);
        diskFolderSlot.writePointer(ptr(0));
        fn_dir_to_folder(diskFolderSlot, pathCopy);
        const diskFolderPtr = diskFolderSlot.readPointer();
        if (diskFolderPtr.isNull()) {
            throw new Error("Editor filesystem failed to resolve folder: " + CONFIG.dir_path);
        }

        // 2. Resolve .fmf FILE_ITEM
        const fmfStemStr = allocSiStr(CONFIG.fmf_stem);
        const fmfStemFn = Memory.alloc(16);
        fn_filename_ctor(fmfStemFn, fmfStemStr.s);

        const fmfExtStr = allocSiStr(CONFIG.fmf_ext);
        const fmfExtFt = Memory.alloc(16);
        fn_filetype_ctor(fmfExtFt, fmfExtStr.s);

        const fmfFileItemSlot = Memory.alloc(16);
        fmfFileItemSlot.writePointer(ptr(0));
        const vtGetFile = new NativeFunction(
            diskFolderPtr.readPointer().add(0xd0).readPointer(),
            "pointer",
            ["pointer", "pointer", "pointer", "pointer"]
        );
        vtGetFile(diskFolderPtr, fmfFileItemSlot, fmfStemFn, fmfExtFt);
        if (fmfFileItemSlot.readPointer().isNull()) {
            throw new Error("Editor filesystem failed to open FMF file item: " + CONFIG.fmf_stem + CONFIG.fmf_ext);
        }

        // 3. Mount .fmf archive natively into ARCHIVE_FOLDER_ITEM (vtable 0x141D678E8)
        const cryptoCtx = va("0x1420fcd68").readPointer();
        const archiveFolderSlot = Memory.alloc(16);
        archiveFolderSlot.writePointer(ptr(0));
        fn_mount_fmf(archiveFolderSlot, fmfFileItemSlot, cryptoCtx);
        if (archiveFolderSlot.readPointer().isNull()) {
            throw new Error("Official Editor 27 rejected FMF container header/encryption: " + CONFIG.fmf_path);
        }

        // 4. Construct 'lodc' event and invoke CONTROLS_PANEL::on_lodc (0x140055E60)
        const lodcEv = Memory.alloc(256);
        fn_event_ctor(lodcEv, 0x6c6f6463, 0);
        const val = Memory.alloc(64);

        fn_folder_to_val(fn_folder_val_mgr(), val, archiveFolderSlot);
        fn_rec_set_prop(lodcEv, 0x73666f6c, val);
        fn_val_dtor(val);

        const innerStemStr = allocSiStr(CONFIG.inner_stem);
        fn_val_from_str(val, innerStemStr.s);
        fn_rec_set_prop(lodcEv, 0x7366696c, val);
        fn_val_dtor(val);

        const innerExtStr = allocSiStr(CONFIG.inner_ext);
        fn_val_from_str(val, innerExtStr.s);
        fn_rec_set_prop(lodcEv, 0x73747970, val);
        fn_val_dtor(val);

        const arcfStr = allocSiStr(CONFIG.fmf_path);
        fn_val_from_str(val, arcfStr.s);
        fn_rec_set_prop(lodcEv, 0x61724346, val);
        fn_val_dtor(val);

        fn_val_from_bool(val, 0);
        fn_rec_set_prop(lodcEv, 0x6d657267, val);
        fn_val_dtor(val);

        fn_val_from_bool(val, 0);
        fn_rec_set_prop(lodcEv, 0x696d7078, val);
        fn_val_dtor(val);

        const boxesBeforeLoad = modalBoxes.length;
        const onLodcRet = fn_on_lodc(controlsPanel, lodcEv);
        fn_rec_dtor(lodcEv);

        const compEditor = va("0x14205eb98").readPointer();
        const dbChanges = Number(fn_db_change_cnt(compEditor).toString());
        const ruleGroup = fn_get_rule_group(compEditor);
        const advRules = fn_get_adv_rules(compEditor);
        const hasCont = fn_has_cont_rules(compEditor);
        const hasIntl = fn_has_intl_rules(compEditor);
        const loadModalBoxes = modalBoxes.slice(boxesBeforeLoad);

        let divCount = 0;
        if (!ruleGroup.isNull()) {
            const divVec = Memory.alloc(32);
            divVec.writePointer(ptr(0));
            divVec.add(8).writePointer(ptr(0));
            divVec.add(16).writePointer(ptr(0));
            fn_get_divisions(compEditor, divVec);
            divCount = divVec.add(8).readPointer().sub(divVec.readPointer()).toInt32() / 8;
        }

        const hasRulesInEditor = (!ruleGroup.isNull()) || (!advRules.isNull()) || (hasCont !== 0) || (hasIntl !== 0);
        const loadSucceeded = (onLodcRet === 1) && (loadModalBoxes.length === 0) && (hasRulesInEditor || dbChanges > 0 || CONFIG.allow_empty_patch);

        // 4b. Optional: official Save Editor Data (savd) rewrites the mounted
        // temp copy with the editor-normalized patch.  The Python side parses it
        // and compares every scalar value against the input patch.
        let saveRet = 0;
        let saveErr = "";
        if (loadSucceeded && CONFIG.save_after_load) {
            try {
                const savdEv = Memory.alloc(256);
                fn_event_ctor(savdEv, 0x73617664, 0);
                saveRet = fn_controls_ev(controlsPanel, 0x73617664, savdEv);
                fn_rec_dtor(savdEv);
                Thread.sleep(1.0);
                try {
                    File.writeAllBytes(CONFIG.saved_copy_path, File.readAllBytes(CONFIG.fmf_path));
                } catch (e) {
                    saveErr += " copy_failed:" + e;
                }
            } catch (e) {
                saveErr = String(e);
            }
        }

        // 5. Execute official Rules -> Test Rules in-process
        let testBranch = "skipped";
        let testCallRet = 0;
        let testerErrVecCount = 0;
        const boxesBeforeTest = modalBoxes.length;

        if (loadSucceeded && CONFIG.run_rules_test && hasRulesInEditor) {
            if (!ruleGroup.isNull()) {
                testBranch = "tsan_all";
                const tsanEv = Memory.alloc(256);
                fn_event_ctor(tsanEv, 0x7473616e, 0);

                fn_val_from_i32(val, -1);
                fn_rec_set_prop(tsanEv, 0x756e6964, val);
                fn_val_dtor(val);

                fn_val_from_i32(val, -1);
                fn_rec_set_prop(tsanEv, 0x6c65766c, val);
                fn_val_dtor(val);

                testCallRet = fn_on_tsan(mainPanel, tsanEv);
                fn_rec_dtor(tsanEv);
            } else {
                testBranch = "tsrl_advanced";
                testCallRet = fn_on_tsrl(mainPanel);
                if (modalBoxes.length === boxesBeforeTest && ruleTestErrors.length === 0) {
                    const ctcbEv = Memory.alloc(256);
                    fn_event_ctor(ctcbEv, 0x43546362, 0);
                    fn_controls_ev(controlsPanel, 0x43546362, ctcbEv);
                    fn_rec_dtor(ctcbEv);
                }
            }

            const tester = va("0x14205ee00").readPointer();
            if (!tester.isNull()) {
                const errBegin = tester.add(0x10).readPointer();
                const errEnd = tester.add(0x18).readPointer();
                testerErrVecCount = errEnd.sub(errBegin).toInt32() / 8;
            }
        }

        const testModalBoxes = modalBoxes.slice(boxesBeforeTest);

        send({
            event: "re_verify_done",
            on_lodc_ret: onLodcRet,
            load_succeeded: loadSucceeded,
            db_changes: dbChanges,
            has_rules_in_editor: hasRulesInEditor,
            division_count: divCount,
            test_branch: testBranch,
            test_call_ret: testCallRet,
            tester_err_vec_count: testerErrVecCount,
            load_modal_boxes: loadModalBoxes,
            test_modal_boxes: testModalBoxes,
            rule_test_errors: ruleTestErrors,
            save_ret: saveRet,
            save_error: saveErr
        });
    } catch (err) {
        send({
            event: "re_verify_error",
            error: String(err),
            stack: err.stack || "",
            modal_boxes: modalBoxes,
            rule_test_errors: ruleTestErrors
        });
    }
}

// Run on the sitoolkit engine thread immediately after startup base DB load finishes
Interceptor.attach(va("0x140044F40"), {
    onLeave(retval) {
        if (!triggered) {
            triggered = true;
            executeInProcessVerification();
        }
    }
});
"""


def _require_windows() -> Optional[str]:
    if sys.platform != "win32":
        return "Official Editor 27 in-process verification requires Windows."
    return None


def _editor_appdata_dir() -> Optional[str]:
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        return None
    d = os.path.join(local, "Sports Interactive", "Editor 27")
    return d if os.path.isdir(d) else None


def _read_text(path: Optional[str]) -> str:
    if not path or not os.path.isfile(path):
        return ""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def _inspect_fmf_inner_payload(fmf_path: str) -> Tuple[str, str]:
    """Return the primary ``.dbc``/``.xml``/``.slf`` stem and extension inside ``fmf_path``."""
    info = fmf_decrypt.parse_archive(fmf_path)
    candidates = []
    for name_b, ext_b, *_rest in info.get("top_entries", []):
        stem = name_b.decode("utf-8", "replace")
        ext = ext_b.decode("utf-8", "replace").lower()
        if ext in (".dbc", ".xml", ".slf"):
            candidates.append((stem, ext))
    if candidates:
        candidates.sort(key=lambda item: (0 if item[1] == ".dbc" else 1, item[0]))
        return candidates[0]
    raise ValueError(f"No .dbc, .xml or .slf editor-data payload found inside FMF archive: {fmf_path}")


def _backup_preferences(appdata_dir: Optional[str]) -> Optional[Tuple[str, str]]:
    """Snapshot ``Preferences/version 2`` to a temp folder so the verifier leaves zero preference drift."""
    if not appdata_dir:
        return None
    prefs_dir = os.path.join(appdata_dir, "Preferences", "version 2")
    if not os.path.isdir(prefs_dir):
        return None
    tmp_backup = tempfile.mkdtemp(prefix="fm27_prefs_bak_")
    snap = os.path.join(tmp_backup, "version 2")
    shutil.copytree(prefs_dir, snap)
    return prefs_dir, tmp_backup


def _restore_preferences(backup_info: Optional[Tuple[str, str]]) -> None:
    if not backup_info:
        return
    prefs_dir, tmp_backup = backup_info
    snap = os.path.join(tmp_backup, "version 2")
    try:
        if os.path.isdir(snap):
            os.makedirs(prefs_dir, exist_ok=True)
            snap_names = set(os.listdir(snap))
            for cur in list(os.listdir(prefs_dir)):
                cur_p = os.path.join(prefs_dir, cur)
                if cur not in snap_names and os.path.isfile(cur_p):
                    try:
                        os.remove(cur_p)
                    except OSError:
                        pass
            for name in snap_names:
                src = os.path.join(snap, name)
                dst = os.path.join(prefs_dir, name)
                if os.path.isfile(src):
                    shutil.copy2(src, dst)
    except OSError:
        pass
    finally:
        shutil.rmtree(tmp_backup, ignore_errors=True)


def _start_window_hider(pid: int) -> Tuple[Optional[threading.Event], Optional[threading.Thread]]:
    """Hide every top-level window owned by ``pid`` as soon as it appears (headless verification)."""
    if os.name != "nt":
        return None, None
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    stop = threading.Event()

    def _poll() -> None:
        while not stop.is_set():
            def _cb(hwnd: int, _lparam: int) -> bool:
                owner = wintypes.DWORD(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
                if owner.value == pid and user32.IsWindowVisible(hwnd):
                    user32.ShowWindow(hwnd, 0)  # SW_HIDE
                return True

            user32.EnumWindows(enum_proc(_cb), 0)
            stop.wait(0.05)

    thread = threading.Thread(target=_poll, name="fm27-window-hider", daemon=True)
    thread.start()
    return stop, thread


def _run_editor_frida_once(
    ed_exe: str,
    agent_js: str,
    timeout: float,
) -> Tuple[Optional[Dict[str, Any]], Optional[int], bool]:
    """Spawn ``editor.exe`` suspended, inject ``agent_js`` (window hooks + RE hooks), resume.

    Spawning suspended guarantees the window-hiding interceptors and the startup
    ``on_lddc`` hook are installed before the entry point runs (the approach
    validated in ``editor_re/scripts/20c_dyn_hidden.py``), so no editor window can
    ever become visible and no early startup event can race the attach.
    """
    import frida

    state: Dict[str, Any] = {"done": False, "payload": None, "detached": False}
    device = frida.get_local_device()
    try:
        pid = device.spawn([ed_exe, "-force_windowed"], cwd=os.path.dirname(ed_exe))
    except TypeError:
        pid = device.spawn([ed_exe, "-force_windowed"])
    hide_stop, hide_thread = _start_window_hider(pid)
    session = None
    timed_out = False
    try:
        session = device.attach(pid)
        script = session.create_script(agent_js)

        def _on_message(msg: Dict[str, Any], _data: Any) -> None:
            if msg.get("type") == "send":
                p = msg.get("payload") or {}
                if p.get("event") in ("re_verify_done", "re_verify_error"):
                    state["payload"] = p
                    state["done"] = True
            elif msg.get("type") == "error":
                state["payload"] = {
                    "event": "re_verify_error",
                    "error": msg.get("description") or str(msg),
                    "stack": msg.get("stack", ""),
                }
                state["done"] = True

        def _on_detached(*_args: Any) -> None:
            state["detached"] = True

        script.on("message", _on_message)
        session.on("detached", _on_detached)
        script.load()
        device.resume(pid)

        deadline = time.time() + timeout
        while (
            time.time() < deadline
            and not state["done"]
            and not state["detached"]
        ):
            time.sleep(0.1)
        if not state["done"] and not state["detached"]:
            timed_out = True
        return state["payload"], None, timed_out
    except Exception as exc:
        return {
            "event": "re_verify_error",
            "error": f"Frida spawn/attach failed for editor.exe: {exc}",
        }, None, False
    finally:
        try:
            if session is not None:
                session.detach()
        except Exception:
            pass
        try:
            device.kill(pid)
        except Exception:
            pass
        if hide_stop is not None:
            hide_stop.set()
        if hide_thread is not None:
            hide_thread.join(timeout=2.0)


def _change_key(ch: List[Dict[str, Any]]) -> Tuple[Any, Any, Any]:
    f = {x.get("tag"): x for x in ch}
    dtty = f.get("dtty", {}).get("value")
    duni = f.get("duni", {}).get("value")
    prty = f.get("prty", {}).get("value")
    if isinstance(duni, list):
        duni = tuple(duni)
    return (dtty, duni, prty)


def _change_value(ch: List[Dict[str, Any]]) -> Optional[Tuple[Any, Any]]:
    f = {x.get("tag"): x for x in ch}
    n = f.get("nwvl")
    if not isinstance(n, dict):
        return None
    return (n.get("type"), n.get("value"))


def _values_equal(a: Optional[Tuple[Any, Any]], b: Optional[Tuple[Any, Any]]) -> bool:
    if a == b:
        return True
    if a is None or b is None:
        return False
    return _raw_values_equal(a[1], b[1])


def _fourcc_u32(v: Any) -> int:
    if isinstance(v, int):
        return v
    if isinstance(v, str) and len(v) == 4:
        return int.from_bytes(v.encode("latin1"), "big")
    raise ValueError(f"prty must be an int or 4-char FourCC, got {v!r}")


def _manifest_map(entries: List[Dict[str, Any]]) -> Dict[Tuple[Any, Any, Any], Tuple[str, Any]]:
    out: Dict[Tuple[Any, Any, Any], Tuple[str, Any]] = {}
    for e in entries:
        duni = e.get("duni")
        if isinstance(duni, list):
            duni = tuple(duni)
        kind = e.get("kind") or "scalar"
        if kind in ("list", "meta_op"):
            continue
        out[(e.get("dtty"), duni, _fourcc_u32(e.get("prty")))] = (
            kind,
            e.get("value"),
        )
    return out


def _ref_uid_from_value(val: Any) -> Optional[int]:
    if isinstance(val, list):
        for f in val:
            if isinstance(f, dict) and f.get("type") == dbc_codec.TYPE_UID_PAIR:
                v = f.get("value")
                if isinstance(v, list) and v:
                    return v[-1]
    return None


def _color_norm(v: Any) -> Any:
    if isinstance(v, str):
        return v.strip().lower().lstrip("#")
    if isinstance(v, int):
        return f"{v & 0xFFFFFFFF:08x}"
    return v


def _fourcc_str(v: Any) -> Any:
    if isinstance(v, str):
        return v
    try:
        return dbc_codec.u32_to_fourcc(v)
    except Exception:
        return v


def _classify_saved_value(vtype: Any, val: Any) -> Tuple[str, Any]:
    scalar = {
        dbc_codec.TYPE_BOOL, dbc_codec.TYPE_I8, dbc_codec.TYPE_U8,
        dbc_codec.TYPE_I16, dbc_codec.TYPE_U16, dbc_codec.TYPE_I32,
        dbc_codec.TYPE_U32, dbc_codec.TYPE_I64, dbc_codec.TYPE_U64,
        dbc_codec.TYPE_F32, dbc_codec.TYPE_F64, dbc_codec.TYPE_STRING,
    }
    if vtype in scalar:
        return ("float" if isinstance(val, float) else "scalar"), val
    if vtype == dbc_codec.TYPE_DATE and isinstance(val, dict):
        return "date", val.get("iso")
    if vtype == dbc_codec.TYPE_COLOR:
        return "color", val
    if vtype == dbc_codec.TYPE_RECORD:
        return "ref", _ref_uid_from_value(val)
    if vtype == dbc_codec.TYPE_NULL:
        return "null", None
    return "other", val


def _value_key(kind: str, value: Any) -> Any:
    if kind == "date":
        return ("date", value)
    if kind == "color":
        return ("color", _color_norm(value))
    if kind == "ref":
        return ("ref", value)
    if kind == "null":
        return ("null", None)
    if kind == "float":
        try:
            return ("float", round(float(value), 4))
        except (TypeError, ValueError):
            return ("float", value)
    if isinstance(value, (dict, list)):
        return (kind, json.dumps(value, sort_keys=True, ensure_ascii=True))
    return (kind, value)


RULE_IGNORE_TAGS = {
    "rdui", "vers", "dchc", "EdDt", "svvs", "beta", "rvc", "odvl", "rts ",
}


def compare_rule_values(original_meta: Dict[str, Any], saved_meta: Dict[str, Any],
                        rule_keys: List[str]) -> Dict[str, Any]:
    """Deep-compare official-saved rule structures with the input patch.

    Value types and volatile bookkeeping tags are ignored; every rule value leaf
    must survive the official editor's load/save cycle.
    """
    stats = {"checked": 0, "matched": 0, "mismatch": 0, "missing": 0, "extra": 0}
    diffs: List[Dict[str, Any]] = []

    def cmp(x: Any, y: Any, path: str):
        if isinstance(x, dict) and isinstance(y, dict):
            if "tag" in x or "tag" in y:
                if x.get("tag") in RULE_IGNORE_TAGS:
                    return
                if x.get("tag") != y.get("tag"):
                    stats["mismatch"] += 1
                    if len(diffs) < 20:
                        diffs.append({"path": path, "expected": x.get("tag"), "actual": y.get("tag")})
                    return
                cmp(x.get("value"), y.get("value"), path + "/value")
                return
            for k in sorted(set(x) | set(y)):
                if k in RULE_IGNORE_TAGS:
                    continue
                if k not in y:
                    stats["missing"] += 1
                    if len(diffs) < 20:
                        diffs.append({"path": path + "/" + str(k), "expected": "present", "actual": "missing"})
                elif k not in x:
                    stats["extra"] += 1
                else:
                    cmp(x[k], y[k], path + "/" + str(k))
        elif isinstance(x, list) and isinstance(y, list):
            # A record is a list of {tag,type,value} fields; field order is not
            # semantic. Compare by tag so editor reordering does not false-fail.
            if (
                x and y
                and all(isinstance(i, dict) and isinstance(i.get("tag"), str) for i in x)
                and all(isinstance(i, dict) and isinstance(i.get("tag"), str) for i in y)
            ):
                xm = {i["tag"]: i for i in x}
                ym = {i["tag"]: i for i in y}
                if len(xm) == len(x) and len(ym) == len(y):
                    for tag in xm:
                        if tag in RULE_IGNORE_TAGS:
                            continue
                        if tag not in ym:
                            stats["missing"] += 1
                            if len(diffs) < 20:
                                diffs.append({"path": path + "/" + tag, "expected": "present", "actual": "missing"})
                        else:
                            cmp(xm[tag], ym[tag], path + "/" + tag)
                    for tag in ym:
                        if tag not in xm and tag not in RULE_IGNORE_TAGS:
                            stats["extra"] += 1
                    return
            if len(y) < len(x):
                stats["mismatch"] += 1
                if len(diffs) < 20:
                    diffs.append({"path": path, "expected": f"len={len(x)}", "actual": f"len={len(y)}"})
            elif len(y) > len(x):
                # The official editor appends defaults/duplicates when loading some
                # rule groups; extra list items are not a loss of intended values.
                stats["extra"] += len(y) - len(x)
            for i in range(min(len(x), len(y))):
                cmp(x[i], y[i], f"{path}[{i}]")
        else:
            stats["checked"] += 1
            if _raw_values_equal(x, y):
                stats["matched"] += 1
            else:
                stats["mismatch"] += 1
                if len(diffs) < 20:
                    diffs.append({"path": path, "expected": x, "actual": y})

    for key in rule_keys:
        if key not in saved_meta:
            stats["missing"] += 1
            diffs.append({"path": key, "expected": "present", "actual": "missing"})
            continue
        cmp(original_meta[key], saved_meta[key], key)
    return {
        "ok": stats["mismatch"] == 0 and stats["missing"] == 0,
        "checked": stats["checked"],
        "matched": stats["matched"],
        "mismatched_count": stats["mismatch"],
        "missing_count": stats["missing"],
        "extra_count": stats["extra"],
        "mismatched": diffs,
    }


def _list_entries_from_bundle(bundle: Dict[str, Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for ch in bundle.get("dbc", {}).get("changes", []):
        f = {x.get("tag"): x for x in ch if isinstance(x, dict)}
        nw = f.get("nwvl")
        if not isinstance(nw, dict) or nw.get("type") != dbc_codec.TYPE_RECORD:
            continue
        nv = nw.get("value")
        if not isinstance(nv, list):
            continue
        nf = {x.get("tag"): x for x in nv if isinstance(x, dict)}
        if nf.get("lsop", {}).get("value") != 1:
            continue
        idf, vf = nf.get("id  "), nf.get("valu")
        if not isinstance(idf, dict) or not isinstance(vf, dict):
            continue
        kind, val = _classify_saved_value(vf.get("type"), vf.get("value"))
        duni = f.get("duni", {}).get("value")
        out.append({
            "dtty": f.get("dtty", {}).get("value"),
            "duni": tuple(duni) if isinstance(duni, list) else duni,
            "list_tag": _fourcc_str(f.get("prty", {}).get("value")),
            "field_prty": _fourcc_str(idf.get("value")),
            "kind": kind,
            "value": val,
        })
    return out


def _manifest_list_entries(entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for e in entries:
        if e.get("kind") != "list":
            continue
        duni = e.get("duni")
        out.append({
            "dtty": e.get("dtty"),
            "duni": tuple(duni) if isinstance(duni, list) else duni,
            "list_tag": e.get("prty"),
            "field_prty": e.get("field_prty"),
            "kind": e.get("field_kind") or "scalar",
            "value": e.get("value"),
        })
    return out


def _compare_list_entries(
    expected: List[Dict[str, Any]], saved: List[Dict[str, Any]]
) -> Dict[str, Any]:
    def key(e: Dict[str, Any]):
        return (
            e.get("dtty"), e.get("duni"), e.get("list_tag"),
            e.get("field_prty"), e.get("kind"), _value_key(e.get("kind"), e.get("value")),
        )
    saved_counter = Counter(key(e) for e in saved)
    matched = 0
    missing: List[Dict[str, Any]] = []
    for e in expected:
        k = key(e)
        if saved_counter[k] > 0:
            saved_counter[k] -= 1
            matched += 1
        else:
            missing.append({
                "dtty": e.get("dtty"), "duni": e.get("duni"),
                "list_tag": e.get("list_tag"), "field_prty": e.get("field_prty"),
                "kind": e.get("kind"), "value": e.get("value"),
            })
    extra = sum(saved_counter.values())
    return {
        "ok": not missing,
        "checked": len(expected),
        "matched": matched,
        "missing_count": len(missing),
        "extra": extra,
        "missing": missing[:20],
    }


def _decode_editor_saved_float(actual: Any) -> Optional[float]:
    """Decode Editor 27's saved `type=0x0d` float representation `[b2, b1, b0, b3]` back to float32."""
    if not isinstance(actual, str) or len(actual) != 8:
        return None
    try:
        raw = bytes.fromhex(actual)
    except ValueError:
        return None
    import struct
    return struct.unpack("<f", bytes((raw[2], raw[1], raw[0], raw[3])))[0]


def _raw_values_equal(expected: Any, actual: Any) -> bool:
    if expected == actual:
        return True
    if isinstance(expected, int) and isinstance(actual, int):
        return expected == actual
    if isinstance(expected, float) and isinstance(actual, str):
        decoded = _decode_editor_saved_float(actual)
        if decoded is not None:
            return abs(float(expected) - decoded) <= max(1e-5, abs(float(expected)) * 1e-5)
    if (
        isinstance(expected, (int, float)) and isinstance(actual, (int, float))
        and not isinstance(expected, bool) and not isinstance(actual, bool)
    ):
        return abs(float(expected) - float(actual)) <= max(1e-6, abs(float(expected)) * 1e-6)
    if isinstance(expected, str) and isinstance(actual, str):
        return expected.replace("\x00", "") == actual.replace("\x00", "")
    return False


def compare_patch_values(
    original_bundle: Dict[str, Any],
    saved_bundle: Dict[str, Any],
    expected_values: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Compare scalar values with the official-saved copy.

    With ``expected_values`` the intended (pre-encoding) values are compared,
    which catches signed-integer truncation (e.g. intended CA=196 stored as U8
    and read back as -60).  Without it, the patch's decoded values are compared.
    """
    def _scalar_map(bundle: Dict[str, Any]) -> Dict[Tuple[Any, Any, Any], Tuple[Any, Any]]:
        out: Dict[Tuple[Any, Any, Any], Tuple[Any, Any]] = {}
        for ch in bundle.get("dbc", {}).get("changes", []):
            tags = {x.get("tag") for x in ch}
            if "lsop" in tags or "nwvl" not in tags or "prty" not in tags:
                continue
            key = _change_key(ch)
            if key[2] is None:
                continue
            if key[0] == 55 and _fourcc_str(key[2]) in ("ADDR", "REMR"):
                continue
            val = _change_value(ch)
            if val is not None:
                out[key] = val
        return out

    def _meta_ops_from_bundle(bundle: Dict[str, Any]) -> List[Tuple[str, Any, Any]]:
        out: List[Tuple[str, Any, Any]] = []
        for ch in bundle.get("dbc", {}).get("changes", []):
            f = {x.get("tag"): x for x in ch if isinstance(x, dict) and "tag" in x}
            if f.get("dtty", {}).get("value") != 55:
                continue
            prty_str = _fourcc_str(f.get("prty", {}).get("value"))
            if prty_str not in ("ADDR", "REMR"):
                continue
            nw = f.get("nwvl", {})
            if nw.get("type") != dbc_codec.TYPE_RECORD or not isinstance(nw.get("value"), list):
                continue
            nf = {x.get("tag"): x for x in nw["value"] if isinstance(x, dict) and "tag" in x}
            tgt_dtty = nf.get("dtty", {}).get("value")
            tgt_duni = nf.get("duni", {}).get("value")
            out.append((prty_str, tgt_dtty, tuple(tgt_duni) if isinstance(tgt_duni, list) else tgt_duni))
        return out

    def _manifest_meta_ops(entries: List[Dict[str, Any]]) -> List[Tuple[str, Any, Any]]:
        out: List[Tuple[str, Any, Any]] = []
        for e in entries:
            if e.get("kind") != "meta_op":
                continue
            td = e.get("target_duni")
            out.append((
                str(e.get("prty")),
                e.get("target_dtty"),
                tuple(td) if isinstance(td, list) else td,
            ))
        return out

    def _compare_meta_ops(expected_ops: List[Tuple[str, Any, Any]], saved_ops: List[Tuple[str, Any, Any]]) -> Dict[str, Any]:
        sc = Counter(saved_ops)
        matched_ops = 0
        missing_ops: List[Dict[str, Any]] = []
        for op in expected_ops:
            if sc[op] > 0:
                sc[op] -= 1
                matched_ops += 1
            else:
                missing_ops.append({"op": op[0], "target_dtty": op[1], "target_duni": list(op[2]) if isinstance(op[2], tuple) else op[2]})
        return {
            "ok": not missing_ops,
            "checked": len(expected_ops),
            "matched": matched_ops,
            "missing_count": len(missing_ops),
            "extra": sum(sc.values()),
            "missing": missing_ops[:20],
        }

    saved_map = _scalar_map(saved_bundle)
    if expected_values is not None:
        original: Dict[Tuple[Any, Any, Any], Any] = _manifest_map(expected_values)
        expected_label = "intended"

        def _eq(expected: Tuple[str, Any], saved: Tuple[Any, Any]) -> bool:
            kind, ev = expected
            sv = saved[1]
            if kind == "date":
                return ev == (sv.get("iso") if isinstance(sv, dict) else None)
            if kind == "color":
                return _color_norm(ev) == _color_norm(sv)
            if kind == "ref":
                return ev == _ref_uid_from_value(sv)
            if kind == "null":
                return saved[0] == 0 or sv is None
            return _raw_values_equal(ev, sv)

        def _actual(saved: Tuple[Any, Any]) -> Any:
            sv = saved[1]
            if isinstance(sv, dict) and "iso" in sv:
                return sv.get("iso")
            if isinstance(sv, list):
                return _ref_uid_from_value(sv) if _ref_uid_from_value(sv) is not None else list(saved)
            return sv

        def _expected_display(expected: Tuple[str, Any]) -> Any:
            return expected[1]
    else:
        original = _scalar_map(original_bundle)
        expected_label = "patch"

        def _eq(expected: Tuple[Any, Any], saved: Tuple[Any, Any]) -> bool:
            return _values_equal(expected, saved)

        def _actual(saved: Tuple[Any, Any]) -> Any:
            return list(saved)

        def _expected_display(expected: Tuple[Any, Any]) -> Any:
            return expected

    matched = 0
    missing: List[Dict[str, Any]] = []
    mismatched: List[Dict[str, Any]] = []
    for key, expected in original.items():
        if key not in saved_map:
            missing.append({"key": list(key), "expected": _expected_display(expected)})
        elif _eq(expected, saved_map[key]):
            matched += 1
        else:
            mismatched.append({
                "key": list(key),
                "expected": _expected_display(expected),
                "actual": _actual(saved_map[key]),
            })
    extra = len(set(saved_map) - set(original))
    list_expected = (
        _manifest_list_entries(expected_values)
        if expected_values is not None
        else _list_entries_from_bundle(original_bundle)
    )
    list_saved = _list_entries_from_bundle(saved_bundle)
    list_rep = _compare_list_entries(list_expected, list_saved)
    meta_expected = (
        _manifest_meta_ops(expected_values)
        if expected_values is not None
        else _meta_ops_from_bundle(original_bundle)
    )
    meta_saved = _meta_ops_from_bundle(saved_bundle)
    meta_rep = _compare_meta_ops(meta_expected, meta_saved)
    return {
        "ok": (not missing and not mismatched) and list_rep["ok"] and meta_rep["ok"],
        "source": expected_label,
        "checked": len(original),
        "matched": matched,
        "missing_count": len(missing),
        "mismatched_count": len(mismatched),
        "saved_extra": extra,
        "list_checked": list_rep["checked"],
        "list_matched": list_rep["matched"],
        "list_missing_count": list_rep["missing_count"],
        "list_extra": list_rep["extra"],
        "meta_checked": meta_rep["checked"],
        "meta_matched": meta_rep["matched"],
        "meta_missing_count": meta_rep["missing_count"],
        "meta_extra": meta_rep["extra"],
        "missing": missing[:20],
        "mismatched": mismatched[:20],
        "list_missing": list_rep["missing"],
        "meta_missing": meta_rep["missing"],
    }


def verify_with_editor_re(
    fmf_path: str,
    timeout: int = 180,
    run_rules_test: bool = True,
    skip_offline: bool = False,
    force: bool = False,
    save_after_load: bool = False,
    expected_values: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Verify an ``.fmf`` patch in official Editor 27 via pure in-process RE calls (zero GUI automation)."""
    started = time.time()

    def _fail(
        reason: str,
        *,
        load_ok: bool = False,
        test_rules_ok: Optional[bool] = False,
        activated_leagues: Optional[List[str]] = None,
        editor_messages: Optional[List[str]] = None,
        extra: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        msgs = list(editor_messages or [])
        if reason and reason not in msgs:
            msgs.insert(0, reason)
        out: Dict[str, Any] = {
            "ok": False,
            "load_ok": bool(load_ok),
            "test_rules_ok": test_rules_ok,
            "activated_leagues": list(activated_leagues or []),
            "editor_messages": msgs,
            "error": reason,
            "elapsed_sec": round(time.time() - started, 2),
        }
        if extra:
            out.update(extra)
        return out

    win_err = _require_windows()
    if win_err:
        return _fail(win_err)

    if not fmf_path or not os.path.isfile(fmf_path):
        return _fail(f"FMF file not found: {fmf_path}")
    abs_fmf = os.path.abspath(fmf_path)

    try:
        import frida  # noqa: F401
    except ImportError as e:
        return _fail(f"Python 'frida' package is required for in-process RE verification: {e}")

    # 1. Inspect FMF archive & run fast offline verification first (unless skip_offline=True).
    try:
        inner_stem, inner_ext = _inspect_fmf_inner_payload(abs_fmf)
    except Exception as e:
        return _fail(f"Failed to parse FMF archive container: {e}")

    has_rules = False
    offline_ok = None
    db_report = None
    rule_report = None
    bundle = None
    try:
        if inner_ext == ".slf":
            # Shortlists have no DBC metadata, rule group, or DB-change count.
            # Their official load success therefore uses the same explicit
            # empty-payload allowance as an otherwise empty DB patch.
            bundle = fmf_shortlist.extract_shortlist_fmf(abs_fmf)
            allow_empty_patch = True
        else:
            bundle = dbc_codec.extract_fmf_docs(abs_fmf)
            meta = {f["tag"]: f for f in bundle["dbc"]["meta"]}
            has_rules = bool(meta.get("fles", {}).get("value")) or any(k in meta for k in ("rlgr", "ctrl", "inrl"))
            allow_empty_patch = len(bundle["dbc"].get("changes", [])) == 0 and not has_rules
    except Exception as e:
        if not skip_offline:
            return _fail(f"Offline DBC extraction failed: {e}")
        allow_empty_patch = False

    if not skip_offline:
        if inner_ext == ".slf":
            try:
                slf_raw = fmf_shortlist.encode_slf(bundle["slf"])
                aom_raw = dbc_codec.encode_aom(bundle["aom"])
                offline_ok = (
                    fmf_shortlist.parse_slf(slf_raw) == bundle["slf"]
                    and bool(aom_raw)
                )
            except Exception as e:
                return _fail(
                    f"Offline shortlist verification failed: {e}",
                    load_ok=False,
                    test_rules_ok=None,
                    editor_messages=[f"[offline-shortlist] {e}"],
                    extra={"mode": "db_only", "offline_ok": False},
                )
        else:
            db_report = fm27_db_verify.verify_db_patch(abs_fmf, check_db_uids=True, run_simulator=True)
            rule_report = fm27_rules.test_rules(abs_fmf, run_simulator=True) if has_rules else None
            offline_ok = bool(db_report["ok"] and (rule_report["ok"] if rule_report is not None else True))
            if not offline_ok:
                off_msgs: List[str] = []
                for err in db_report.get("errors", []):
                    msg = err.get("message") if isinstance(err, dict) else str(err)
                    off_msgs.append(f"[offline-db] {msg}")
                if rule_report:
                    for err in rule_report.get("errors", []):
                        msg = err.get("message") if isinstance(err, dict) else str(err)
                        off_msgs.append(f"[offline-rules] {msg}")
                return _fail(
                    "Offline verification failed; Editor 27 was not launched.",
                    load_ok=False,
                    test_rules_ok=False if has_rules else None,
                    editor_messages=off_msgs,
                    extra={
                        "mode": "rules" if has_rules else "db_only",
                        "offline_ok": False,
                        "db_report": db_report,
                        "rule_report": rule_report,
                    },
                )

    # 2. Locate Editor 27 & guard running processes.
    paths = fm27_db_index.detect_fm27_paths()
    ed_exe = paths.get("editor_exe") or (
        os.path.join(paths["editor_root"], "editor.exe") if paths.get("editor_root") else None
    )
    if not ed_exe or not os.path.isfile(ed_exe):
        return _fail("Official Football Manager 27 Editor executable (editor.exe) not found.")

    procs = fm27_editor_verify.check_fm_processes()
    if not force and procs["fm27_running"]:
        return _fail("FM27 game is currently running; pass --force to allow launching Editor 27.", extra={"processes": procs})
    if not force and procs["editor_running"]:
        return _fail("Editor 27 is already running; refusing to launch a second instance.", extra={"processes": procs})

    appdata_dir = _editor_appdata_dir()
    logs_dir = os.path.join(appdata_dir, "Logs") if appdata_dir else None
    log_path = os.path.join(logs_dir, "editor.txt") if logs_dir else None
    comp_err_path = os.path.join(logs_dir, "comp errors.txt") if logs_dir else None
    skc_path = os.path.join(appdata_dir, "Caches", "editor.skc") if appdata_dir else None

    # The official editor rewrites the mounted editor-data archive when it
    # creates/runs a test.  Always verify a throw-away copy so the input (and any
    # user patch inside editor data/) is never modified.
    verify_tmp = tempfile.mkdtemp(prefix="fm27_re_verify_")
    run_fmf = os.path.join(verify_tmp, os.path.basename(abs_fmf))
    shutil.copy2(abs_fmf, run_fmf)
    run_stem, run_ext = os.path.splitext(os.path.basename(run_fmf))
    cfg = {
        "fmf_path": run_fmf,
        "dir_path": verify_tmp,
        "fmf_stem": run_stem,
        "fmf_ext": run_ext.lower() or ".fmf",
        "inner_stem": inner_stem,
        "inner_ext": inner_ext,
        "run_rules_test": bool(run_rules_test),
        "allow_empty_patch": bool(allow_empty_patch),
        "save_after_load": bool(save_after_load),
        "saved_copy_path": os.path.join(verify_tmp, "__editor_saved_copy.fmf"),
    }
    agent_js = FRIDA_AGENT_JS_TEMPLATE.replace("__CONFIG_JSON__", json.dumps(cfg, ensure_ascii=False))

    prefs_backup = _backup_preferences(appdata_dir)
    try:
        # Clear stale comp errors.txt before run so previous failures never bleed across runs
        if comp_err_path and os.path.isfile(comp_err_path):
            try:
                with open(comp_err_path, "w", encoding="utf-8") as wf:
                    wf.write("")
            except OSError:
                pass

        payload, exit_code, timed_out = _run_editor_frida_once(ed_exe, agent_js, float(timeout))

        # Auto-heal corrupted Caches/editor.skc (known symptom: silent exit ~5s after launch)
        if payload is None and not timed_out and skc_path and os.path.isfile(skc_path):
            try:
                os.replace(skc_path, skc_path + ".corrupt_bak")
            except OSError:
                pass
            payload, exit_code, timed_out = _run_editor_frida_once(ed_exe, agent_js, float(timeout))

        ed_log = _read_text(log_path)
        comp_errors_raw = _read_text(comp_err_path)
        comp_errors = comp_errors_raw.strip()
        activated = [m.strip().replace("\u200b", "") for m in re.findall(r"Leagues activated:\s*([^\r\n]+)", ed_log)]
        log_errors = [m.strip().replace("\u200b", "") for m in re.findall(r"\bERROR:\s*([^\r\n]+)", ed_log)]

        messages: List[str] = []
        if timed_out:
            return _fail(
                f"Timed out after {timeout}s waiting for Editor 27 in-process verification.",
                activated_leagues=activated,
                editor_messages=[ln for ln in ed_log.splitlines() if ln.strip()][-10:],
            )

        if payload is None:
            return _fail(
                f"Editor 27 exited prematurely (code={exit_code}) before verification completed.",
                activated_leagues=activated,
                editor_messages=[ln for ln in ed_log.splitlines() if ln.strip()][-10:],
            )

        if payload.get("event") == "re_verify_error":
            for b in payload.get("modal_boxes", []):
                t, x = b.get("title", ""), b.get("text", "")
                if t or x:
                    messages.append(f"[editor-dialog] {t}: {x}".strip(": "))
            return _fail(
                f"In-process RE execution error: {payload.get('error')}",
                activated_leagues=activated,
                editor_messages=messages,
            )

        # Collect any load/test dialogs and rule errors captured in memory
        for b in payload.get("load_modal_boxes", []):
            t, x = b.get("title", ""), b.get("text", "")
            if t or x:
                messages.append(f"[load-dialog] {t}: {x}".strip(": "))
        for rerr in payload.get("rule_test_errors", []):
            t, d = rerr.get("title", ""), rerr.get("detail", "")
            if t or d:
                messages.append(f"[rule-error] {t}: {d}".strip(": "))
        for b in payload.get("test_modal_boxes", []):
            t, x = b.get("title", ""), b.get("text", "")
            if t or x:
                messages.append(f"[test-dialog] {t}: {x}".strip(": "))
        if comp_errors:
            for ln in comp_errors.splitlines()[:25]:
                if ln.strip():
                    messages.append(f"[comp-errors] {ln.strip()}")
        for ln in ed_log.splitlines():
            if ln.strip():
                messages.append(ln.strip().replace("\u200b", ""))

        has_rules_actual = bool(payload.get("has_rules_in_editor") or has_rules)
        load_succeeded = bool(payload.get("load_succeeded"))

        value_report: Optional[Dict[str, Any]] = None
        if save_after_load and load_succeeded:
            try:
                orig_bundle = bundle if bundle is not None else dbc_codec.extract_fmf_docs(abs_fmf)
                saved_path = cfg["saved_copy_path"] if os.path.isfile(cfg["saved_copy_path"]) else run_fmf
                saved_bundle = dbc_codec.extract_fmf_docs(saved_path)
                value_report = compare_patch_values(orig_bundle, saved_bundle, expected_values=expected_values)
                with open(abs_fmf, "rb") as rf:
                    input_sha = hashlib.sha256(rf.read()).hexdigest()
                with open(saved_path, "rb") as rf:
                    saved_sha = hashlib.sha256(rf.read()).hexdigest()
                orig_aom = orig_bundle.get("aom") or {}
                saved_aom = saved_bundle.get("aom") or {}
                aom_ok = (
                    orig_aom.get("title") == saved_aom.get("title")
                    and orig_aom.get("author") == saved_aom.get("author")
                )
                value_report["aom"] = {
                    "ok": aom_ok,
                    "input_title": orig_aom.get("title"),
                    "saved_title": saved_aom.get("title"),
                    "input_author": orig_aom.get("author"),
                    "saved_author": saved_aom.get("author"),
                }
                value_report.update({
                    "save_ret": payload.get("save_ret"),
                    "save_error": payload.get("save_error"),
                    "saved_size": os.path.getsize(saved_path),
                    "saved_from_copy": saved_path == cfg["saved_copy_path"],
                    "input_sha256": input_sha,
                    "saved_sha256": saved_sha,
                })
                if not aom_ok:
                    value_report["ok"] = False
                    value_report.setdefault(
                        "error", "Official-saved AOM title/author differs from the input patch."
                    )
                try:
                    orig_meta = {
                        f.get("tag"): f for f in orig_bundle.get("dbc", {}).get("meta", [])
                        if isinstance(f, dict)
                    }
                    saved_meta = {
                        f.get("tag"): f for f in saved_bundle.get("dbc", {}).get("meta", [])
                        if isinstance(f, dict)
                    }
                    rule_keys = [k for k in ("fles", "rlgr", "ctrl", "inrl") if k in orig_meta]
                    if rule_keys:
                        rule_rep = compare_rule_values(orig_meta, saved_meta, rule_keys)
                        value_report["rules"] = rule_rep
                        if not rule_rep["ok"]:
                            value_report["ok"] = False
                            value_report.setdefault(
                                "error",
                                "Official-saved rule values differ from the input patch.",
                            )
                except Exception as e:
                    value_report["rules"] = {"ok": False, "error": f"Rule value comparison failed: {e}"}
                    value_report["ok"] = False
                if saved_sha == input_sha and value_report["checked"] > 0:
                    value_report["ok"] = False
                    value_report["error"] = "Editor did not rewrite the archive on Save Editor Data (savd)."
            except Exception as e:
                value_report = {"ok": False, "error": f"Official save/repack comparison failed: {e}"}

        if not load_succeeded:
            reason = (
                messages[0]
                if messages and messages[0].startswith("[load-dialog]")
                else "Editor 27 failed to load the .fmf editor-data patch."
            )
            return _fail(
                reason,
                load_ok=False,
                test_rules_ok=False if has_rules_actual else None,
                activated_leagues=activated,
                editor_messages=messages,
                extra={
                    "mode": "rules" if has_rules_actual else "db_only",
                    "offline_ok": offline_ok,
                    "db_changes": payload.get("db_changes", 0),
                    "division_count": payload.get("division_count", 0),
                },
            )

        if has_rules_actual and run_rules_test:
            # Official load + test confirmation: nation/comp-specific Leagues activated (not base DB 'ALL')
            non_base_activated = bool(activated) and any(
                a.split("Test random seed")[0].strip().upper() != "ALL" for a in activated
            )
            rule_errs = payload.get("rule_test_errors") or []
            tester_err_cnt = int(payload.get("tester_err_vec_count") or 0)
            has_patch_test_evidence = bool(
                non_base_activated or len(rule_errs) > 0 or len(log_errors) > 0 or bool(comp_errors)
            )
            load_ok = bool(load_succeeded and has_patch_test_evidence)
            test_rules_ok = bool(
                load_ok
                and non_base_activated
                and not comp_errors
                and len(log_errors) == 0
                and len(rule_errs) == 0
                and tester_err_cnt == 0
            )
            values_ok = value_report.get("ok") if value_report is not None else True
            ok = bool(load_ok and test_rules_ok and values_ok)
            result: Dict[str, Any] = {
                "ok": ok,
                "mode": "rules",
                "offline_ok": offline_ok,
                "load_ok": load_ok,
                "test_rules_ok": test_rules_ok,
                "activated_leagues": activated,
                "division_count": payload.get("division_count", 0),
                "db_changes": payload.get("db_changes", 0),
                "test_branch": payload.get("test_branch"),
                "value_report": value_report,
                # Structured diagnostics for baseline-diff verification: full,
                # untruncated comp errors text plus the error counters strict mode
                # already uses internally.  Never used by the strict verdict itself.
                "comp_errors_raw": comp_errors_raw,
                "rule_error_count": len(rule_errs),
                "log_error_count": len(log_errors),
                "tester_err_count": tester_err_cnt,
                "editor_messages": messages,
                "elapsed_sec": round(time.time() - started, 2),
            }
            if not ok:
                if rule_errs:
                    e0 = rule_errs[0]
                    err_txt = f"{e0.get('title', '')}: {e0.get('detail', '')}".strip(": ").replace("\u200b", "")
                    if not err_txt and log_errors:
                        err_txt = f"ERROR: {log_errors[0]}"
                    result["error"] = err_txt or "Official Editor 27 Test Rules reported rule errors."
                elif log_errors:
                    result["error"] = f"ERROR: {log_errors[0]}"
                elif comp_errors:
                    result["error"] = comp_errors.splitlines()[0].replace("\u200b", "")
                elif not non_base_activated:
                    result["error"] = "Editor 27 Test Rules did not activate patch-specific leagues."
                elif not values_ok:
                    result["error"] = "Official Editor 27 saved values differ from the input patch."
                else:
                    result["error"] = f"Official Editor 27 Test Rules failed (internal error count={tester_err_cnt})."
            return result

        # DB-only patch or --no-rules-test
        test_rules_ok_val: Optional[bool] = None
        values_ok = value_report.get("ok") if value_report is not None else True
        return {
            "ok": bool(load_succeeded and values_ok),
            "mode": "rules" if has_rules_actual else "db_only",
            "offline_ok": offline_ok,
            "load_ok": bool(load_succeeded),
            "test_rules_ok": test_rules_ok_val,
            "activated_leagues": activated,
            "division_count": payload.get("division_count", 0),
            "db_changes": payload.get("db_changes", 0),
            "value_report": value_report,
            "editor_messages": messages,
            "elapsed_sec": round(time.time() - started, 2),
        }
    finally:
        _restore_preferences(prefs_backup)
        shutil.rmtree(verify_tmp, ignore_errors=True)


def _normalize_comp_error_lines(text: Optional[str]) -> List[str]:
    """Normalize comp-errors text into comparable lines.

    Removes zero-width characters (U+200B), strips surrounding whitespace and
    discards blank lines.  Order is preserved; duplicates are kept (callers that
    need multiset semantics use :func:`_diff_comp_error_lines`).
    """
    out: List[str] = []
    for ln in (text or "").splitlines():
        norm = ln.replace("\u200b", "").strip()
        if norm:
            out.append(norm)
    return out


_COMP_ON_HOLIDAY_RE = re.compile(r"^Comp ID (\d+),.*\bon holiday\b")
_FRIENDLY_DATE_RANGE_1900_RE = re.compile(
    r"^Comp ID (\d+), .*\bFriendly date range for \d{4} .*\(checking [^)]+\)\.\s*Last preseason fixture date is 1/1/1900$"
)


def _extract_fmf_comp_uids(fmf_path: str) -> set:
    """Return all competition UIDs referenced in an .fmf patch's rules or DB changes."""
    uids = set()
    if not fmf_path or not os.path.isfile(fmf_path):
        return uids
    try:
        bundle = dbc_codec.extract_fmf_docs(fmf_path)
    except Exception:
        return uids
    dbc = bundle.get("dbc") or {}
    meta = dbc.get("meta") or []
    fles = next((f.get("value") for f in meta if isinstance(f, dict) and f.get("tag") == "fles"), None) or []
    for item in fles:
        rec = item.get("value") if isinstance(item, dict) and "tag" not in item else item
        if not isinstance(rec, list):
            continue
        for f in rec:
            if not isinstance(f, dict):
                continue
            if f.get("tag") == "comp" and isinstance(f.get("value"), list):
                for sub in f["value"]:
                    if isinstance(sub, dict) and sub.get("type") == dbc_codec.TYPE_UID_PAIR:
                        v = sub.get("value")
                        if isinstance(v, list) and v:
                            uids.add(int(v[-1]))
            elif f.get("tag") == "chdc" and isinstance(f.get("value"), list):
                for ch in f["value"]:
                    crec = ch.get("value") if isinstance(ch, dict) else None
                    if isinstance(crec, list):
                        for sub in crec:
                            if isinstance(sub, dict) and sub.get("type") == dbc_codec.TYPE_UID_PAIR:
                                v = sub.get("value")
                                if isinstance(v, list) and v:
                                    uids.add(int(v[-1]))
    for ch in dbc.get("changes") or []:
        if isinstance(ch, dict) and ch.get("dtty") == 25 and ch.get("uid") is not None:
            uids.add(int(ch["uid"]))
    return uids


def _filter_baseline_thirdparty_holiday_noise(
    new_lines: List[str],
    baseline_text: str,
    patch_comp_uids: set,
) -> Tuple[List[str], List[str]]:
    """Filter stochastic baseline comp-error noise whose club/date varies across random seeds.

    Tolerates:
    1. ``on holiday`` lines on untouched base-DB competitions (not in ``patch_comp_uids``)
       whose Comp ID already emitted ``on holiday`` in the baseline run.
    2. ``Friendly date range ... Last preseason fixture date is 1/1/1900`` lines whose
       Comp ID already emitted the identical ``1/1/1900`` preseason diagnostic in baseline
       (the engine samples a random club per run via ``(checking <club>)``).
    """
    baseline_holiday_cids = set()
    baseline_friendly_1900_cids = set()
    for ln in _normalize_comp_error_lines(baseline_text):
        m = _COMP_ON_HOLIDAY_RE.match(ln)
        if m:
            cid = int(m.group(1))
            if cid not in patch_comp_uids:
                baseline_holiday_cids.add(cid)
            continue
        fm = _FRIENDLY_DATE_RANGE_1900_RE.match(ln)
        if fm:
            baseline_friendly_1900_cids.add(int(fm.group(1)))
    if not baseline_holiday_cids and not baseline_friendly_1900_cids:
        return ([], list(new_lines))
    extra_noise: List[str] = []
    remaining: List[str] = []
    for ln in new_lines:
        m = _COMP_ON_HOLIDAY_RE.match(ln)
        if m and int(m.group(1)) in baseline_holiday_cids:
            extra_noise.append(ln)
            continue
        fm = _FRIENDLY_DATE_RANGE_1900_RE.match(ln)
        if fm and int(fm.group(1)) in baseline_friendly_1900_cids:
            extra_noise.append(ln)
            continue
        remaining.append(ln)
    return (extra_noise, remaining)


def _diff_comp_error_lines(baseline_text: str, actual_text: str) -> Tuple[List[str], List[str]]:
    """Multiset-diff comp error lines between a baseline run and an actual run.

    Normalize: remove zero-width characters, strip whitespace, discard empty lines.
    Return ``(noise_lines, new_lines)`` where noise=lines present in both texts
    (counted against the baseline multiset) and new=lines the actual run produced
    beyond what the baseline contained.  Order-independent; duplicate lines are
    counted as a multiset.  Baseline-only lines (noise that disappeared) are
    tolerated and intentionally not reported.
    """
    baseline_counter = Counter(_normalize_comp_error_lines(baseline_text))
    noise_lines: List[str] = []
    new_lines: List[str] = []
    for line in _normalize_comp_error_lines(actual_text):
        if baseline_counter[line] > 0:
            baseline_counter[line] -= 1
            noise_lines.append(line)
        else:
            new_lines.append(line)
    return (noise_lines, new_lines)


def _activated_patch_specific_leagues(activated: Optional[List[str]]) -> bool:
    """True when the editor log shows activation of patch-specific leagues (not base DB 'ALL')."""
    return bool(activated) and any(
        a.split("Test random seed")[0].strip().upper() != "ALL" for a in activated
    )


def verify_with_baseline_diff(
    fmf_path: str,
    baseline_fmf_path: str,
    timeout: int = 180,
    force: bool = False,
    save_after_load: bool = False,
    expected_values: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Verify an ``.fmf`` patch by diffing its comp errors against an activation baseline.

    Step 1 runs ``baseline_fmf_path`` (a league-activation-only patch produced by
    :func:`fm27_editor_verify.activation_baseline_spec`) in official Editor 27.
    The baseline may fail strict rules testing *only* when the sole cause is
    base-database comp noise (``on holiday`` logs emitted by European qualifying
    competitions).  Step 2 runs the real patch and reuses its strict verdict, but
    only comp error lines that are *new* relative to the baseline multiset count as
    failures.  Every other strict criterion (load, rule errors, log errors, tester
    errors, saved-value comparison) fails regardless of the diff.  Verdicts are made
    exclusively from structured fields, never from ``editor_messages`` prefixes.
    """
    started = time.time()

    def _diff_block(noise_norm: List[str], new_lines: List[str], ok: bool) -> Dict[str, Any]:
        return {
            "baseline_fmf": baseline_fmf_path,
            "baseline_noise_count": len(noise_norm),
            "baseline_noise_lines": noise_norm[:25],
            "new_error_lines": new_lines,
            "ok": bool(ok),
        }

    def _invalid_baseline(reason: str, baseline_result: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "ok": False,
            "load_ok": False,
            "test_rules_ok": False,
            "activated_leagues": [],
            "editor_messages": [],
            "error": f"Baseline verification invalid: {reason}",
            "baseline_error": reason,
            "baseline_result": baseline_result,
            "baseline_diff": _diff_block([], [], False),
            "elapsed_sec": round(time.time() - started, 2),
        }

    # --- Step 1: baseline run (only comp-noise-induced strict failure is tolerated) ---
    baseline_result = verify_with_editor_re(
        baseline_fmf_path,
        timeout=timeout,
        run_rules_test=True,
        skip_offline=False,
        force=force,
        save_after_load=False,
        expected_values=None,
    )
    if not baseline_result.get("load_ok"):
        return _invalid_baseline(
            f"baseline failed to load or complete ({baseline_result.get('error') or 'unknown reason'}).",
            baseline_result,
        )
    missing = [
        k
        for k in ("comp_errors_raw", "rule_error_count", "log_error_count", "tester_err_count")
        if k not in baseline_result
    ]
    if missing:
        return _invalid_baseline(
            f"baseline did not reach the rules-test result path (missing {', '.join(missing)}).",
            baseline_result,
        )
    if not _activated_patch_specific_leagues(baseline_result.get("activated_leagues")):
        return _invalid_baseline("baseline did not activate patch-specific leagues.", baseline_result)
    bad_counts = {
        "rule_error_count": baseline_result["rule_error_count"],
        "log_error_count": baseline_result["log_error_count"],
        "tester_err_count": baseline_result["tester_err_count"],
    }
    if any(v != 0 for v in bad_counts.values()):
        return _invalid_baseline(
            "baseline reported errors other than comp noise "
            f"(rule={bad_counts['rule_error_count']}, log={bad_counts['log_error_count']}, "
            f"tester={bad_counts['tester_err_count']}).",
            baseline_result,
        )
    baseline_norm = _normalize_comp_error_lines(baseline_result["comp_errors_raw"])

    # --- Step 2: real patch run ---
    actual_result = verify_with_editor_re(
        fmf_path,
        timeout=timeout,
        run_rules_test=True,
        skip_offline=False,
        force=force,
        save_after_load=save_after_load,
        expected_values=expected_values,
    )

    # --- Step 3: structured verdict ---
    actual_raw = actual_result.get("comp_errors_raw")
    if actual_raw is None:
        # Real run never reached the rules-test result path (load failure, timeout,
        # premature exit, offline fast-fail, ...): propagate that failure unchanged.
        result = dict(actual_result)
        result["ok"] = False
        result.setdefault("error", "Actual patch verification did not reach the rules-test result path.")
        result["baseline_diff"] = _diff_block(baseline_norm, [], False)
        return result

    noise_lines, new_lines = _diff_comp_error_lines(baseline_result["comp_errors_raw"], actual_raw)
    patch_cids = _extract_fmf_comp_uids(fmf_path)
    extra_noise, new_lines = _filter_baseline_thirdparty_holiday_noise(
        new_lines, baseline_result["comp_errors_raw"], patch_cids
    )
    if extra_noise:
        noise_lines = list(noise_lines) + extra_noise
    value_report = actual_result.get("value_report")
    values_ok = value_report.get("ok") if isinstance(value_report, dict) else True
    clean_apart_from_noise = bool(
        actual_result.get("load_ok")
        and _activated_patch_specific_leagues(actual_result.get("activated_leagues"))
        and actual_result.get("rule_error_count") == 0
        and actual_result.get("log_error_count") == 0
        and actual_result.get("tester_err_count") == 0
        and values_ok
    )

    result = dict(actual_result)
    if clean_apart_from_noise and not new_lines:
        result["ok"] = True
        result["test_rules_ok"] = True
        result.pop("error", None)
    else:
        result["ok"] = False
        if clean_apart_from_noise and new_lines:
            result["error"] = "New comp errors beyond the activation baseline (first): " + new_lines[0]
        else:
            result.setdefault(
                "error", "Official Editor 27 verification failed (see baseline_diff and editor_messages)."
            )
    result["baseline_diff"] = _diff_block(noise_lines if extra_noise else baseline_norm, new_lines, result.get("ok"))
    return result


def main(argv: Optional[List[str]] = None) -> None:
    ap = argparse.ArgumentParser(
        description="Verify an .fmf patch in official Football Manager 27 Editor via pure in-process RE (no GUI automation)."
    )
    ap.add_argument("fmf", help="Path to the .fmf editor-data patch to verify")
    ap.add_argument("--timeout", type=int, default=180, help="Maximum runtime in seconds (default: 180)")
    ap.add_argument("--no-rules-test", action="store_true", help="Only load the .fmf in-process; skip Rules -> Test Rules")
    ap.add_argument("--skip-offline", action="store_true", help="Skip offline fast-fail checks and test directly in Editor 27")
    ap.add_argument("--force", action="store_true", help="Launch even if FM27/Editor process check reports running")
    ap.add_argument(
        "--baseline-fmf",
        help="Minimal activation-baseline .fmf (see fm27_editor_verify.activation_baseline_spec); "
             "only comp error lines new vs. this baseline count as failures",
    )
    ap.add_argument(
        "--verify-values",
        action="store_true",
        help="Also run official Save Editor Data and compare every saved value against the input patch "
             "(expected values loaded from <fmf>.values.json when present)",
    )
    args = ap.parse_args(argv)

    expected_values = None
    if args.verify_values:
        manifest_path = os.path.abspath(args.fmf) + ".values.json"
        if os.path.isfile(manifest_path):
            with open(manifest_path, "r", encoding="utf-8") as mf:
                expected_values = json.load(mf).get("values")

    if args.baseline_fmf:
        res = verify_with_baseline_diff(
            args.fmf,
            args.baseline_fmf,
            timeout=args.timeout,
            force=args.force,
            save_after_load=args.verify_values,
            expected_values=expected_values,
        )
    else:
        res = verify_with_editor_re(
            args.fmf,
            timeout=args.timeout,
            run_rules_test=not args.no_rules_test,
            skip_offline=args.skip_offline,
            force=args.force,
            save_after_load=args.verify_values,
            expected_values=expected_values,
        )
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    try:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    except UnicodeEncodeError:
        print(json.dumps(res, ensure_ascii=True, indent=2))
    sys.exit(0 if res.get("ok") else 1)


if __name__ == "__main__":
    main()
