"""Record inspection tool (datastream/app/inspect_audit.py): complete settings, and discovery with a
half-filled settings file (nothing unknown is ever defaulted)."""
import json
import sys
from datetime import date
from pathlib import Path

from datastream.app.audit_format import settings_file
from datastream.app.schema import mock_payload_layout
from shared.dmsii.audit import AuditWriter
from shared.dmsii.constants import DatasetID

_CORE = Path(__file__).resolve().parents[2] / "core"
if str(_CORE) not in sys.path:
    sys.path.insert(0, str(_CORE))
from app.dmsii.mock_layouts import LAYOUT_DIR  # noqa: E402
from app.dmsii.record import pack_member  # noqa: E402
from app.models.member import Member  # noqa: E402


def _audit(folder: Path, monkeypatch) -> Path:
    import shared.dmsii.audit as audit_module
    monkeypatch.setattr(audit_module.os, "getpid", lambda: 1)     # repeatable bytes (BTR/ETR carry the PID)
    w = AuditWriter(folder)
    for nbr in range(1, 31):
        t = w.begin_txn()
        w.write_create(DatasetID.CFM, 258 * nbr, pack_member(
            Member(member_nbr=nbr, last_name="ZEBRAFISH" if nbr == 2 else f"DOE{nbr}", first_name="PAT",
                   city="LISLE", dt_opened=date(2024, 1, 2)), rsn=nbr))
        w.commit_txn(t)
    w.close()
    return folder


def _settings(tmp_path, audit: Path, fill: bool) -> Path:
    """A settings file in the scanner's format: placeholders as the scanner writes them, with the
    mock's envelope set as if measured (these tests are about inspection, not the scanner)."""
    doc = settings_file({}, [p.name for p in sorted(audit.glob("MISER_AUDIT_*"))])
    doc["settings"].update(block_size=5400, block_header_size=20, block_trailer_size=0, record_length_offset=1,
                           record_length_width=2, record_length_byte_order="big", record_type_offset=0)
    if fill:                                        # what a person fills in (the mock's own answers)
        doc["settings"].update(record_type_codes={"0x01": "BTR", "0x02": "ETR", "0x04": "DSM", "0x0A": "QP"},
                               timestamp_offset=4, record_header_size=10, dataset_ids={"1": "CFM"},
                               layout_dir=str(LAYOUT_DIR), payload=mock_payload_layout())
    path = tmp_path / "audit_settings.json"
    path.write_text(json.dumps(doc))
    return path


def test_find_a_known_customer_and_see_its_fields(tmp_path, capsys, monkeypatch):
    from datastream.app.inspect_audit import main
    audit = _audit(tmp_path / "audit", monkeypatch)
    assert main([str(audit), "--settings", str(_settings(tmp_path, audit, fill=True)), "--find", "ZEBRAFISH",
                 "--json"]) == 0
    recs = [json.loads(l) for l in capsys.readouterr().out.splitlines()]
    assert len(recs) == 1 and recs[0]["type"] == "DSM" and recs[0]["dataset_id"] == DatasetID.CFM
    assert recs[0]["fields"]["last_name"] == "ZEBRAFISH" and recs[0]["fields"]["member_nbr"] == 2
    assert "hex" in recs[0]


def test_every_record_type_is_listed_and_redact_hides_values(tmp_path, capsys, monkeypatch):
    from datastream.app.inspect_audit import main
    audit = _audit(tmp_path / "audit", monkeypatch)
    assert main([str(audit), "--settings", str(_settings(tmp_path, audit, fill=True)), "--redact", "--json"]) == 0
    out = capsys.readouterr().out
    recs = [json.loads(l) for l in out.splitlines()]
    assert [r["type"] for r in recs[:4]] == ["BTR", "DSM", "ETR", "QP"]
    assert "DOE1" not in out and "LISLE" not in out and all("hex" not in r for r in recs)
    assert recs[1]["fields"]["last_name"] == "[redacted]"


def test_discovery_with_unfilled_settings_defaults_nothing(tmp_path, capsys, monkeypatch):
    """Straight after the scan: type codes unnamed (shown "?"), payload unknown (not read), no layouts
    (not decoded). The mock's own codes and layouts must not be used to fill the gaps."""
    from datastream.app.inspect_audit import main
    audit = _audit(tmp_path / "audit", monkeypatch)
    assert main([str(audit), "--settings", str(_settings(tmp_path, audit, fill=False)), "--json",
                 "--limit", "8"]) == 0
    captured = capsys.readouterr()
    recs = [json.loads(l) for l in captured.out.splitlines()]
    assert len(recs) == 8 and {r["type"] for r in recs} == {"?"}
    assert all("fields" not in r and "dataset_id" not in r and r["hex"] for r in recs)
    assert {r["type_code"] for r in recs} >= {"0x01", "0x04"}
    for todo in ("record_type_codes", "payload", "layout_dir", "dataset_ids"):
        assert todo in captured.err, todo
