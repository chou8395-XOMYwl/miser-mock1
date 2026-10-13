"""The VM package (scripts/build_vm_package.py): what is in it, and that it runs on its own with the
standard library only (python -S -I: no site-packages, no environment)."""
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT / "scripts"))
import build_vm_package  # noqa: E402


@pytest.fixture(scope="module")
def package(tmp_path_factory):
    out = tmp_path_factory.mktemp("dist")
    archive = build_vm_package.build(out)
    unzipped = tmp_path_factory.mktemp("vm")
    with zipfile.ZipFile(archive) as zf:
        names = zf.namelist()
        zf.extractall(unzipped)
    return archive, names, unzipped / "miser-audit-tools"


def _run(home: Path, *args, cwd=None):
    return subprocess.run([sys.executable, "-S", "-I", str(home / "audit_tools.py"), *args], cwd=cwd or home,
                          capture_output=True, text=True, timeout=600)


def test_package_contains_only_the_allow_list(package):
    _, names, home = package
    files = {n.split("/", 1)[1] for n in names if not n.endswith("/")}
    expected = set(build_vm_package.CODE) | set(build_vm_package.DOCS) | set(build_vm_package.TOP.values()) | {
        "VERSION.json", "data/README.txt"}
    assert files == expected
    for f in files:
        assert not f.startswith(("core/", "tests/")) and "kafka" not in f and "postgres" not in f, f
        assert f not in ("shared/dmsii/audit.py", "shared/dmsii/dataset.py", "shared/dmsii/constants.py",
                         "datastream/main.py"), f
    assert not any(n.endswith(".pyc") for n in names)
    version = json.loads((home / "VERSION.json").read_text())
    assert version["name"] == "miser-audit-tools" and version["python_required"] == ">=3.10"


def test_packaged_code_imports_only_the_standard_library_and_itself(package):
    _, _, home = package
    assert build_vm_package.check_imports(home) == []
    for py in home.rglob("*.py"):
        text = py.read_text(encoding="utf-8")
        assert "from app." not in text and "import app" not in text, py


def test_selftest_passes_from_the_unzipped_copy_without_site_packages(package, tmp_path):
    _, _, home = package
    result = _run(home, "selftest", cwd=tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "selftest PASSED" in result.stdout and "FAIL" not in result.stdout


@pytest.mark.parametrize("command", ["scan", "dasdl", "inspect", "run"])
def test_every_command_has_help(package, command):
    _, _, home = package
    result = _run(home, command, "--help")
    assert result.returncode == 0 and "usage" in result.stdout.lower(), result.stderr


def test_run_refuses_incomplete_settings(package, tmp_path):
    _, _, home = package
    (tmp_path / "audit").mkdir()
    settings = tmp_path / "s.json"
    settings.write_text(json.dumps({"settings": {"block_size": 5400}}))
    result = _run(home, "run", "--settings", str(settings), "--source", str(tmp_path / "audit"))
    assert result.returncode == 2 and "settings missing" in result.stderr
    assert "record_type_codes" in result.stderr and "payload" in result.stderr


def test_windows_shortcuts_have_crlf_line_endings(package):
    _, _, home = package
    for name in ("audit_tools.bat", "audit_tools.ps1"):
        raw = (home / name).read_bytes()
        assert b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b""), name


def test_version_command(package):
    _, _, home = package
    result = _run(home, "version")
    assert result.returncode == 0 and json.loads(result.stdout)["name"] == "miser-audit-tools"
