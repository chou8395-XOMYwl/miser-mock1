"""Miser audit tools: one entry point for everything used in the client's environment.

    python audit_tools.py selftest                              check this machine can run the tools
    python audit_tools.py scan    AUDIT_FOLDER [--write-settings audit_settings.json] [--redact --json]
    python audit_tools.py dasdl   DASDL_FILE [--dataset CFM --layout-dir layouts]
    python audit_tools.py inspect AUDIT_FOLDER --settings audit_settings.json [--find VALUE] [--redact]
    python audit_tools.py run     --settings audit_settings.json --source AUDIT_FOLDER [--data DIR]
    python audit_tools.py version

Needs Python 3.10+ only. Everything written goes under data/ next to this file (or --data / the
AUDIT_TOOLS_DATA variable). Guide: docs/VM_RUN_GUIDE.md.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

HOME = Path(__file__).resolve().parent
if str(HOME) not in sys.path:
    sys.path.insert(0, str(HOME))
os.environ.setdefault("AUDIT_TOOLS_DATA", str(HOME / "data"))

USAGE = __doc__


def _version() -> dict:
    path = HOME / "VERSION.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"version": "development"}


def _run(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="audit_tools.py run", description="Run datastream: audit files -> events.")
    ap.add_argument("--settings", required=True, help="the reviewed audit_settings.json")
    ap.add_argument("--source", required=True, help="folder the audit files are in (local or mounted)")
    ap.add_argument("--data", help="folder for the cursor, events and logs (default: data/ beside this file)")
    ap.add_argument("--format", choices=("native", "cloudevents"), default=None, help="event format")
    args = ap.parse_args(argv)
    if not Path(args.settings).is_file():
        print(f"no settings file at {args.settings}", file=sys.stderr)
        return 2
    if not Path(args.source).is_dir():
        print(f"no audit folder at {args.source}", file=sys.stderr)
        return 2
    # Set before datastream's modules are imported: its configuration is read at import time.
    os.environ["AUDIT_SETTINGS_FILE"] = str(Path(args.settings).resolve())
    os.environ["AUDIT_SOURCE_ROOT"] = str(Path(args.source).resolve())
    os.environ["AUDIT_REQUIRE_COMPLETE_SETTINGS"] = "true"
    if args.data:
        os.environ["AUDIT_TOOLS_DATA"] = str(Path(args.data).resolve())
    if args.format:
        os.environ["EVENT_FORMAT"] = args.format
    from datastream.app.schema import schema_from_env
    try:
        schema = schema_from_env(require_complete=True)
    except ValueError as exc:
        print(f"settings not usable: {exc}", file=sys.stderr)
        return 2
    if not Path(schema.layout_dir).is_dir():
        print(f"layout_dir {schema.layout_dir} is not a folder", file=sys.stderr)
        return 2
    from datastream.app.service import DatastreamService
    data = os.environ["AUDIT_TOOLS_DATA"]
    print(f"datastream: reading {args.source}, writing events and logs to {data} (Ctrl+C to stop)", file=sys.stderr)
    try:
        DatastreamService().run()
    except KeyboardInterrupt:
        print("stopped", file=sys.stderr)
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(USAGE)
        return 0
    command, rest = argv[0], argv[1:]
    if sys.version_info < (3, 10):
        print(f"Python 3.10 or newer is needed; this is {sys.version.split()[0]}", file=sys.stderr)
        return 2
    if command == "version":
        print(json.dumps(_version(), indent=2))
        return 0
    if command == "selftest":
        from selftest import run_selftest
        return run_selftest()
    if command == "scan":
        from datastream.app.envelope_inference import main as scan
        return scan(rest)
    if command == "dasdl":
        from shared.dmsii.dasdl import main as dasdl
        return dasdl(rest)
    if command == "inspect":                            # discovery: works with a half-filled settings file
        from datastream.app.inspect_audit import main as inspect
        return inspect(rest)
    if command == "run":
        return _run(rest)
    print(f"unknown command {command!r}\n\n{USAGE}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
