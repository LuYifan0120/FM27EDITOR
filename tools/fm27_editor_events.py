"""Catalog of Editor 27 4CC event dispatchers recovered from editor.exe.

Two giant dispatch functions exist (``editor_re/REPORT.md`` §7):
  * ``CONTROLS_PANEL::handle_event`` @ ``0x140053f20`` — 67 keys, 40 effective
    (lddc/lodc/savd/CTcb/...); outer UI events.
  * ``record_command_dispatch`` @ ``0x140057300`` — 206 keys (tsan/tsrl/AF*/
    mlp*/rbn*/... command records), reached via the ``mupi`` case of handle_event.
"""
import argparse
import json
import os
import sys

TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
EVENTS_PATH = os.path.join(TOOLS_DIR, "fm27_editor_events.json")

_CACHE = None


def load_events() -> dict:
    global _CACHE
    if _CACHE is None:
        with open(EVENTS_PATH, encoding="utf-8") as f:
            _CACHE = json.load(f)
    return _CACHE


def list_events(dispatcher: str = None) -> dict:
    """Return event entries for one dispatcher or a summary of both."""
    data = load_events()
    he = data["handle_event"]["CONTROLS_PANEL::handle_event"]
    rc = data["record_command_dispatch"]
    if dispatcher in ("handle_event", "CONTROLS_PANEL"):
        return {"dispatcher": "CONTROLS_PANEL::handle_event", "events": he["events"]}
    if dispatcher in ("record_command_dispatch", "commands"):
        return {"dispatcher": "record_command_dispatch", "events": rc}
    return {
        "handle_event": {
            "count": he.get("count"),
            "effective_count": he.get("effective_count"),
            "default_handler": he.get("default_handler"),
            "events": he["events"],
        },
        "record_command_dispatch": {"count": len(rc), "events": rc},
    }


def find_event(name: str) -> dict:
    key = name.strip()
    if len(key) != 4:
        raise ValueError(f"Editor event name must be 4 characters, got {name!r}")
    data = load_events()
    he = data["handle_event"]["CONTROLS_PANEL::handle_event"]["events"]
    rc = data["record_command_dispatch"]
    found = {}
    if key in he:
        found["handle_event"] = he[key]
    if key in rc:
        found["record_command_dispatch"] = rc[key]
    if not found:
        # allow case-insensitive lookup
        for ev, info in he.items():
            if ev.lower() == key.lower():
                found["handle_event"] = info
        for ev, info in rc.items():
            if ev.lower() == key.lower():
                found["record_command_dispatch"] = info
    return found


def main(argv=None):
    ap = argparse.ArgumentParser(description="List / search recovered Editor 27 4CC events")
    ap.add_argument("--dispatcher", choices=["handle_event", "record_command_dispatch"], default=None)
    ap.add_argument("--search", default=None, help="4-char event name")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.search:
        res = find_event(args.search)
        print(json.dumps(res, ensure_ascii=False, indent=2) if args.json else res)
        return
    res = list_events(args.dispatcher)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return
    if "handle_event" in res:
        he = res["handle_event"]
        print(f"CONTROLS_PANEL::handle_event: {he['count']} keys ({he['effective_count']} effective), default={he['default_handler']}")
        print("  " + " ".join(sorted(he["events"])))
        rc = res["record_command_dispatch"]
        print(f"record_command_dispatch: {rc['count']} keys")
        print("  " + " ".join(sorted(rc["events"])))
    else:
        events = res["events"]
        print(f"{res['dispatcher']}: {len(events)} keys")
        print("  " + " ".join(sorted(events)))


if __name__ == "__main__":
    main()
