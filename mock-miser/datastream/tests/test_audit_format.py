"""Audit format settings (datastream/app/audit_format.py): a different envelope is read through
settings alone, and settings can come from the envelope scanner."""
import struct

import pytest

from datastream.app.audit_format import audit_file_name, settings_from_envelope
from datastream.app.cursor import Cursor
from datastream.app.envelope_inference import infer_envelope
from datastream.app.reader import AuditReader
from datastream.app.schema import AuditSchemaConfig, mock_payload_layout
from shared.dmsii.audit import AuditWriter
from shared.dmsii.constants import AuditRecordType, DatasetID
from shared.dmsii.encoding import encode_aa, encode_burroughs_real

OTHER = dict(file_pattern="DBAUDIT{afn:04d}", block_size=1020, block_header_size=16, block_trailer_size=6,
             record_length_offset=0, record_length_byte_order="little", record_type_offset=2,
             timestamp_offset=None, record_header_size=4)


def _record(rtype: int, payload: bytes) -> bytes:
    return struct.pack("<H", 4 + len(payload)) + bytes([rtype, 0]) + payload


def test_a_different_envelope_is_read_through_settings_alone(tmp_path):
    btr = _record(AuditRecordType.BTR, encode_burroughs_real(7.0) + struct.pack(">I", 42))
    dsm = _record(AuditRecordType.DSM, encode_aa(DatasetID.CFM) + encode_aa(516) + b"IMAGE-BYTES")
    etr = _record(AuditRecordType.ETR, encode_burroughs_real(7.0) + struct.pack(">I", 42))
    data = btr + dsm + etr
    block = bytes(16) + data + bytes(1020 - 16 - 6 - len(data)) + b"\xCC" * 6     # header, records, pad, trailer
    (tmp_path / "DBAUDIT0001").write_bytes(block * 2)

    schema = AuditSchemaConfig(**OTHER)
    recs = [r for _, _, r in AuditReader(tmp_path, Cursor(), schema=schema).read_records()]

    assert [r.rtype for r in recs] == [AuditRecordType.BTR, AuditRecordType.DSM, AuditRecordType.ETR] * 2
    assert recs[0].txn_id == 7.0 and recs[0].process_id == 42 and recs[0].timestamp == 0.0
    assert (recs[1].dataset_id, recs[1].record_addr, recs[1].image_bytes) == (DatasetID.CFM, 516, b"IMAGE-BYTES")
    assert audit_file_name(12, schema) == "DBAUDIT0012"


def _block_with_txn(txn: float) -> bytes:
    data = (_record(AuditRecordType.BTR, encode_burroughs_real(txn) + struct.pack(">I", 1))
            + _record(AuditRecordType.ETR, encode_burroughs_real(txn) + struct.pack(">I", 1)))
    return bytes(16) + data + bytes(1020 - 16 - 6 - len(data)) + b"\xCC" * 6


def _txns(folder, cursor):
    reader = AuditReader(folder, cursor, schema=AuditSchemaConfig(**OTHER))
    return [(afn, r.txn_id) for afn, _, r in reader.read_records() if r.rtype == AuditRecordType.BTR]


@pytest.mark.parametrize("cursor_afn,expected_start", [
    (1, 4721),       # first run: real AFNs do not start at 1
    (4720, 4721),    # the cursor's file was purged: continue with the next one
    (9000, 4721),    # data reset to lower numbers: start over at the lowest
])
def test_reader_finds_the_right_file_when_the_cursor_file_is_missing(tmp_path, cursor_afn, expected_start):
    (tmp_path / "DBAUDIT4721").write_bytes(_block_with_txn(1.0))
    (tmp_path / "DBAUDIT4722").write_bytes(_block_with_txn(2.0))
    (tmp_path / "DBAUDIT472").write_bytes(b"not an audit file name: does not round-trip the pattern")

    got = _txns(tmp_path, Cursor(afn=cursor_afn, byte_offset=123))

    assert got[0] == (expected_start, 1.0) and got[-1] == (4722, 2.0)


def _fixed_pid(monkeypatch):
    """BTR/ETR carry the process id; fixed so the scanned bytes (and the scan) are repeatable."""
    import shared.dmsii.audit as audit_module
    monkeypatch.setattr(audit_module.os, "getpid", lambda: 1)


def test_settings_from_the_scanner_read_the_same_records(tmp_path, monkeypatch):
    _fixed_pid(monkeypatch)
    w = AuditWriter(tmp_path)
    for i in range(30):
        t = w.begin_txn()
        w.write_create(DatasetID.CFM, 258 * i, bytes([0x04]) + bytes(257))
        w.commit_txn(t)
    w.close()
    data = b"".join(p.read_bytes() for p in sorted(tmp_path.glob("MISER_AUDIT_*")))

    settings = settings_from_envelope(infer_envelope(data))

    assert settings == {"block_size": 5400, "block_header_size": 20, "block_trailer_size": 0,
                        "record_length_offset": 1, "record_length_width": 2, "record_length_byte_order": "big",
                        "record_type_offset": 0}
    default = [r.rtype for _, _, r in AuditReader(tmp_path, Cursor()).read_records()]
    measured = [r.rtype for _, _, r in AuditReader(tmp_path, Cursor(), AuditSchemaConfig(**settings)).read_records()]
    assert measured == default and len(default) == 30 * 3 + 30


def test_settings_file_round_trip(tmp_path, monkeypatch, capsys):
    """Scanner writes the file -> datastream refuses it until each placeholder is filled -> the filled
    file configures datastream; environment variables still override it."""
    import json
    from datastream.app.envelope_inference import main
    from datastream.app.schema import load_settings_file, schema_from_env

    audit = tmp_path / "audit"
    _fixed_pid(monkeypatch)
    w = AuditWriter(audit)
    for i in range(30):
        t = w.begin_txn()
        w.write_create(DatasetID.CFM, 258 * i, bytes([0x04]) + bytes(257))
        w.commit_txn(t)
    w.close()
    path = tmp_path / "audit_settings.json"
    assert main([str(audit), "--write-settings", str(path)]) == 0

    doc = json.loads(path.read_text())
    s = doc["settings"]
    assert s["block_size"] == 5400 and s["file_pattern"] == "MISER_AUDIT_{afn:04d}"
    assert set(s["record_type_codes"]) == {"0x01", "0x02", "0x04", "0x0A"}       # BTR, ETR, DSM, QP seen
    with pytest.raises(ValueError) as err:
        load_settings_file(path)
    for todo in ("record_type_codes.0x01", "timestamp_offset", "record_header_size", "dataset_ids", "layout_dir",
                 "payload"):
        assert todo in str(err.value), todo

    s.update(record_type_codes={"0x01": "BTR", "0x02": "ETR", "0x04": "DSM", "0x0A": "QP"}, timestamp_offset=4,
             record_header_size=10, dataset_ids={"1": "CFM"}, payload=mock_payload_layout())
    del s["layout_dir"]                                                            # keep the default
    path.write_text(json.dumps(doc))
    monkeypatch.setenv("AUDIT_SETTINGS_FILE", str(path))
    schema = schema_from_env()
    assert schema.record_type_codes == {1: "BTR", 2: "ETR", 4: "DSM", 10: "QP"} and schema.dataset_ids == {1: "CFM"}
    default = [r.rtype for _, _, r in AuditReader(audit, Cursor()).read_records()]
    assert [r.rtype for _, _, r in AuditReader(audit, Cursor(), schema).read_records()] == default

    monkeypatch.setenv("AUDIT_BLOCK_SIZE", "10800")
    assert schema_from_env().block_size == 10800                                  # environment wins

    with pytest.raises(ValueError, match=r"settings missing .*'layout_dir'"):      # real data: no defaults
        schema_from_env(require_complete=True)
    monkeypatch.setenv("AUDIT_LAYOUT_DIR", str(tmp_path))
    assert schema_from_env(require_complete=True).layout_dir == str(tmp_path)


def test_payload_layout_from_settings_reads_a_different_bookkeeping(tmp_path):
    """Transaction id as a 4-byte little-endian number after 2 filler bytes, data set id as packed
    decimal, record address little-endian, image after 12 bytes: read through settings alone."""
    payload = {"transaction_marker": {"txn_id": {"offset": 2, "width": 4, "encoding": "uint_le"}},
               "image": {"dataset_id": {"offset": 0, "width": 2, "encoding": "packed"},
                         "record_addr": {"offset": 2, "width": 4, "encoding": "uint_le"},
                         "txn_id": {"offset": 6, "width": 4, "encoding": "uint_le"}, "image_offset": 12},
               "quiet_point": {}}
    btr = _record(AuditRecordType.BTR, b"\x00\x00" + (77).to_bytes(4, "little"))
    dsm = _record(AuditRecordType.DSM, bytes.fromhex("0042") + (516).to_bytes(4, "little")
                  + (77).to_bytes(4, "little") + b"\x00\x00" + b"IMAGE")
    etr = _record(AuditRecordType.ETR, b"\x00\x00" + (77).to_bytes(4, "little"))
    data = btr + dsm + etr
    (tmp_path / "DBAUDIT0001").write_bytes(bytes(16) + data + bytes(1020 - 22 - len(data)) + b"\xCC" * 6)

    recs = [r for _, _, r in AuditReader(tmp_path, Cursor(), AuditSchemaConfig(**OTHER, payload=payload)).read_records()]

    assert [r.txn_id for r in recs] == [77, 77, 77]
    assert (recs[1].dataset_id, recs[1].record_addr, recs[1].image_bytes) == (42, 516, b"IMAGE")


def test_payload_layout_is_checked():
    with pytest.raises(ValueError, match="payload.image.dataset_id is required"):
        AuditSchemaConfig(payload={"transaction_marker": {"txn_id": {"offset": 0, "width": 6, "encoding": "real"}},
                                   "image": {"record_addr": {"offset": 0, "width": 6, "encoding": "uint"},
                                             "image_offset": 6}, "quiet_point": {}})
    with pytest.raises(ValueError, match="a REAL is 6 bytes"):
        AuditSchemaConfig(payload={"transaction_marker": {"txn_id": {"offset": 0, "width": 4, "encoding": "real"}},
                                   "image": {"dataset_id": {"offset": 0, "width": 2, "encoding": "uint"},
                                             "record_addr": {"offset": 2, "width": 4, "encoding": "uint"},
                                             "image_offset": 6}, "quiet_point": {}})


def test_scanner_folder_loading_follows_any_naming_in_number_order(tmp_path):
    from datastream.app.envelope_inference import _audit_files_in
    for name in ("DBAUDIT10", "DBAUDIT9", "DBAUDIT11", "notes.txt", "OTHER1"):
        (tmp_path / name).write_bytes(b"x")
    assert [f.name for f in _audit_files_in(tmp_path)] == ["DBAUDIT9", "DBAUDIT10", "DBAUDIT11"]


def test_settings_from_a_scan_without_a_length_rule_are_refused():
    with pytest.raises(ValueError, match="no length-field rule"):
        settings_from_envelope({"boundary_rule": {"strategy": "size_table"}, "framing": {"block_size": 5400}})


def test_settings_are_checked():
    with pytest.raises(ValueError, match="record_header_size must cover"):
        AuditSchemaConfig(record_header_size=3)
    with pytest.raises(ValueError, match="file_pattern"):
        AuditSchemaConfig(file_pattern="AUDIT")
    with pytest.raises(ValueError, match="block_trailer_size"):
        AuditSchemaConfig(block_size=24, block_header_size=20, block_trailer_size=6)
