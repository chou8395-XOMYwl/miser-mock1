"""Build the package of tools for the client's VM: dist/miser-audit-tools-<commit>.zip

    python scripts/build_vm_package.py [--out dist]

Copies an explicit allow-list (no mock, no tests, no data, no scaffolds), writes VERSION.json, checks
that every packaged module imports only the Python standard library and the package itself, then runs
the package's self-test from the staged copy with site-packages disabled (python -S -I), so a
dependency on any installed library or on the mock fails the build. See docs/VM_PACKAGE.md.
"""
from __future__ import annotations

import argparse
import ast
import json
import shutil
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "miser-audit-tools"

CODE = [
    "shared/__init__.py", "shared/dmsii/__init__.py", "shared/dmsii/platform_facts.py", "shared/dmsii/encoding.py",
    "shared/dmsii/layout.py", "shared/dmsii/layout_calc.py", "shared/dmsii/dasdl.py",
    "shared/dmsii/record_decode.py", "shared/dmsii/record_diff.py", "shared/dmsii/record_encode.py",
    "datastream/__init__.py", "datastream/app/__init__.py", "datastream/app/assembler.py",
    "datastream/app/audit_format.py", "datastream/app/cloudevents.py", "datastream/app/config.py",
    "datastream/app/cursor.py", "datastream/app/decoder.py", "datastream/app/envelope_inference.py",
    "datastream/app/idempotency.py", "datastream/app/inspect_audit.py", "datastream/app/reader.py",
    "datastream/app/schema.py", "datastream/app/service.py", "datastream/app/source.py",
    "datastream/app/validation.py",
]
TOP = {"scripts/vm_package/audit_tools.py": "audit_tools.py", "scripts/vm_package/selftest.py": "selftest.py",
       "scripts/vm_package/audit_tools.ps1": "audit_tools.ps1", "scripts/vm_package/audit_tools.bat": "audit_tools.bat",
       "docs/VM_RUN_GUIDE.md": "README.md"}
DOCS = ["docs/VM_RUN_GUIDE.md", "docs/VM_PACKAGE.md", "docs/END_TO_END_GUIDE.md", "docs/SETTINGS_GUIDE.md",
        "docs/LAYOUT_FORMAT.md", "docs/ENVELOPE_INFERENCE.md", "docs/ENVELOPE_INFERENCE_RESPONSE_GUIDE.md",
        "docs/ENVELOPE_INFERENCE_WALKTHROUGH.md", "docs/DMSII_SPEC.md", "CHANGELOG.md"]
# Never in the package, whatever the lists above say.
FORBIDDEN = ("core/", "tests/", "/data/", "kafka_producer", "postgres_sink", "shared/dmsii/audit.py",
             "shared/dmsii/dataset.py", "shared/dmsii/constants.py", "shared/dmsii/hexdump.py", "datastream/main.py")


def _commit() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True,
                              text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _dirty() -> bool:
    try:
        out = subprocess.run(["git", "status", "--porcelain", "--", "shared", "datastream", "scripts", "docs"],
                             cwd=ROOT, capture_output=True, text=True, check=True).stdout
        return bool(out.strip())
    except (OSError, subprocess.CalledProcessError):
        return True


def _guarded_imports(tree: ast.AST) -> set[int]:
    """ids of import nodes inside `try: ... except ImportError` (optional, the code runs without them)."""
    guarded = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Try) and any(
                isinstance(h.type, ast.Name) and h.type.id in ("ImportError", "ModuleNotFoundError")
                for h in node.handlers):
            guarded |= {id(n) for stmt in node.body for n in ast.walk(stmt) if isinstance(n, (ast.Import, ast.ImportFrom))}
    return guarded


OPTIONAL_IMPORTS: list[str] = []


def check_imports(stage: Path) -> list[str]:
    """Every import in the staged .py files must be standard library or the package's own modules.
    A third-party import guarded by `except ImportError` is allowed (listed in OPTIONAL_IMPORTS): the
    self-test, run without site-packages, proves the tools work without it."""
    local = {"shared", "datastream", "selftest", "audit_tools"}
    problems = []
    OPTIONAL_IMPORTS.clear()
    for py in stage.rglob("*.py"):
        tree = ast.parse(py.read_text(encoding="utf-8"))
        guarded = _guarded_imports(tree)
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            for name in names:
                top = name.split(".")[0]
                if top not in sys.stdlib_module_names and top not in local:
                    if id(node) in guarded:
                        OPTIONAL_IMPORTS.append(f"{py.relative_to(stage).as_posix()}: {name} (optional)")
                    else:
                        problems.append(f"{py.relative_to(stage)}: imports {name}")
                elif top == "app":
                    problems.append(f"{py.relative_to(stage)}: imports the mock ({name})")
    return problems


def build(out_dir: Path) -> Path:
    commit = _commit()
    stage = out_dir / f"{NAME}-{commit}"
    if stage.exists():
        shutil.rmtree(stage)
    for rel in CODE + DOCS:
        assert not any(f in rel for f in FORBIDDEN), rel
        dest = stage / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / rel, dest)
    for rel, target in TOP.items():
        if target.endswith((".bat", ".ps1")):          # Windows scripts: always CRLF, whatever git checked out
            text = (ROOT / rel).read_text(encoding="utf-8").replace("\r\n", "\n").replace("\n", "\r\n")
            (stage / target).write_bytes(text.encode("utf-8"))
        else:
            shutil.copy2(ROOT / rel, stage / target)
    (stage / "data").mkdir()
    (stage / "data" / "README.txt").write_text("Datastream writes its cursor, events and logs here.\n", encoding="utf-8")
    version = {"name": NAME, "commit": commit, "uncommitted_changes": _dirty(),
               "built": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
               "python_required": ">=3.10", "built_with": sys.version.split()[0]}
    (stage / "VERSION.json").write_text(json.dumps(version, indent=2) + "\n", encoding="utf-8")

    problems = check_imports(stage)
    if problems:
        raise SystemExit("build refused, non-standard imports:\n  " + "\n  ".join(problems))
    version["optional_imports"] = list(OPTIONAL_IMPORTS)      # e.g. pyodbc for optional ODBC validation
    (stage / "VERSION.json").write_text(json.dumps(version, indent=2) + "\n", encoding="utf-8")
    test = subprocess.run([sys.executable, "-S", "-I", "audit_tools.py", "selftest"], cwd=stage,
                          capture_output=True, text=True)
    print(test.stdout, end="")
    if test.returncode != 0:
        raise SystemExit(f"build refused, the packaged self-test failed:\n{test.stderr}")
    shutil.rmtree(stage / "data")                       # the self-test may have created files; ship it empty
    (stage / "data").mkdir()
    (stage / "data" / "README.txt").write_text("Datastream writes its cursor, events and logs here.\n", encoding="utf-8")
    for cache in stage.rglob("__pycache__"):
        shutil.rmtree(cache)

    archive = out_dir / f"{NAME}-{commit}.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in sorted(stage.rglob("*")):
            if f.is_file():
                zf.write(f, f"{NAME}/{f.relative_to(stage).as_posix()}")
    return archive


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build the VM package of audit tools.")
    ap.add_argument("--out", default=str(ROOT / "dist"), help="output folder (default: dist/)")
    args = ap.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    archive = build(out)
    print(f"built {archive}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
