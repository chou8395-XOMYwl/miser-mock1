import struct

import pytest

from datastream.app.source import AuditSourceConfig, NfsAuditSource
from datastream.app.validation import EventIntegrityValidator, OdbcValidator
from datastream.app.schema import AuditSchemaConfig, schema_from_env
from datastream.app.cursor import Cursor
from datastream.app.reader import AuditReader
from datastream.app.cloudevents import to_cloudevent, is_valid_cloudevent
from datastream.app.idempotency import DedupeStore
from shared.dmsii.constants import AuditRecordType
from shared.dmsii.encoding import encode_burroughs_real


def test_nfs_source_uses_mount_path_and_tracks_offsets(tmp_path):
    cfg = AuditSourceConfig(root_dir=tmp_path, source_type="nfs")
    source = NfsAuditSource(cfg)

    assert source.root_dir == tmp_path
    assert source.position == (1, 0)
    assert source.cursor_key == "nfs:1:0"


def test_service_reads_audit_files_from_configured_source_root(monkeypatch, tmp_path):
    from datastream.app import service as service_module

    configured_root = tmp_path / "mounted-audit"
    observed_roots = []

    class ReaderProbe:
        def __init__(self, root_dir, cursor, schema=None):
            observed_roots.append(root_dir)

        def read_records(self):
            return iter(())

        position = (1, 0)

    class StopPolling(Exception):
        pass

    monkeypatch.setattr(service_module, "AUDIT_SOURCE_ROOT", configured_root)
    monkeypatch.setattr(service_module, "CURSOR_PATH", tmp_path / "cursor.json")
    monkeypatch.setattr(service_module, "EVENTS_FILE", tmp_path / "events.jsonl")
    monkeypatch.setattr(service_module, "load_cursor", lambda _: Cursor())
    monkeypatch.setattr(service_module, "AuditReader", ReaderProbe)
    monkeypatch.setattr(service_module.time, "sleep", lambda _: (_ for _ in ()).throw(StopPolling()))

    with pytest.raises(StopPolling):
        service_module.DatastreamService().run()

    assert observed_roots == [configured_root]


def test_odbc_validator_reports_not_configured_when_no_dsn():
    validator = OdbcValidator(dsn=None)
    result = validator.validate_event({"event_id": "evt-1", "dataset": "CFM", "operation": "CREATE"})

    assert result["status"] == "not_configured"
    assert "dsn" in result["message"].lower()


def test_schema_retains_configured_link_field():
    schema = AuditSchemaConfig(link_field="record_addr")

    assert schema.link_field == "record_addr"
    assert schema.name == "dmsii"


def test_reader_uses_configured_block_and_record_layout(tmp_path):
    schema = AuditSchemaConfig(
        block_header_size=4,
        record_header_size=12,
        block_size=64,
        word_size=1,
        record_type_codes={0x21: "BTR"},
    )
    payload = encode_burroughs_real(17.0) + struct.pack(">I", 42)
    record = (
        bytes([0x21])
        + struct.pack(">H", schema.record_header_size + len(payload))
        + b"\x00"
        + encode_burroughs_real(123.0)
        + b"\x00\x00"
        + payload
    )
    block = b"\x00" * schema.block_header_size + record
    block += b"\x00" * (schema.block_size - len(block))
    (tmp_path / "MISER_AUDIT_0001").write_bytes(block)

    reader = AuditReader(tmp_path, Cursor(), schema=schema)
    records = list(reader.read_records())

    assert len(records) == 1
    parsed = records[0][2]
    assert parsed.rtype == AuditRecordType.BTR
    assert parsed.txn_id == 17.0
    assert parsed.process_id == 42
    assert reader.position == (1, schema.block_size)


def test_schema_from_env_loads_custom_code_and_dataset_maps(monkeypatch):
    monkeypatch.setenv("AUDIT_RECORD_TYPE_CODES", '{"33":"BTR"}')
    monkeypatch.setenv("AUDIT_DATASET_IDS", '{"99":"CFM"}')

    schema = schema_from_env()

    assert schema.parse_record_type(33) == "BTR"
    assert schema.dataset_name(99) == "CFM"


def test_assembler_rejects_link_fields_it_cannot_correlate():
    from datastream.app.assembler import TransactionAssembler

    schema = AuditSchemaConfig(link_field="record_addr")

    try:
        TransactionAssembler(schema=schema)
    except ValueError as exc:
        assert "txn_id" in str(exc)
    else:
        raise AssertionError("unsupported transaction link field should be rejected")


def test_event_integrity_validator_seals_and_validates_payload():
    validator = EventIntegrityValidator()
    event = {
        "event_id": "evt-1",
        "schema_version": "1.0",
        "operation": "CREATE",
        "dataset": "MEMBER",
        "dataset_id": 1,
        "record_addr": 42,
        "txn_id": 7,
        "process_id": 3,
        "txn_timestamp_unix": 1000.0,
        "source_afn": 1,
        "source_block_offset": 0,
        "source_record_checksum": "raw-record-hash",
        "before": None,
        "after": {"member_id": "M-42"},
    }

    sealed = validator.seal(event)

    assert validator.validate(sealed)["status"] == "ok"
    sealed["after"]["member_id"] = "M-43"
    assert validator.validate(sealed)["status"] == "invalid"


def test_event_integrity_validator_rejects_inconsistent_operation():
    validator = EventIntegrityValidator()
    event = {
        "event_id": "evt-1",
        "schema_version": "1.0",
        "operation": "CREATE",
        "dataset": "MEMBER",
        "dataset_id": 1,
        "record_addr": 42,
        "txn_id": 7,
        "process_id": 3,
        "txn_timestamp_unix": 1000.0,
        "source_afn": 1,
        "source_block_offset": 0,
        "source_record_checksum": "raw-record-hash",
        "before": {"member_id": "M-42"},
        "after": {"member_id": "M-43"},
    }

    try:
        validator.seal(event)
    except ValueError as exc:
        assert "CREATE requires" in str(exc)
    else:
        raise AssertionError("inconsistent CREATE event should be rejected")


def test_event_integrity_validator_reports_non_json_payload():
    validator = EventIntegrityValidator()
    event = {
        "event_id": "evt-1",
        "schema_version": "1.0",
        "operation": "CREATE",
        "dataset": "MEMBER",
        "dataset_id": 1,
        "record_addr": 42,
        "txn_id": 7,
        "process_id": 3,
        "txn_timestamp_unix": 1000.0,
        "source_afn": 1,
        "source_block_offset": 0,
        "source_record_checksum": "raw-record-hash",
        "before": None,
        "after": {"unsupported": object()},
        "event_checksum": "invalid",
    }

    result = validator.validate(event)

    assert result["status"] == "invalid"
    assert any("not valid JSON" in error for error in result["errors"])


def _native_event(**overrides):
    event = {
        "event_id": "1-0-7-1-96",
        "schema_version": "1.0",
        "operation": "CREATE",
        "dataset": "CFM",
        "dataset_id": 1,
        "record_addr": 96,
        "txn_id": 7.0,
        "process_id": 3,
        "txn_timestamp_unix": 1790000000.5,
        "source_afn": 1,
        "source_block_offset": 0,
        "source_record_checksum": "abc",
        "before": None,
        "after": {"member_nbr": 3},
    }
    event.update(overrides)
    return event


def test_to_cloudevent_produces_compliant_envelope():
    ce = to_cloudevent(_native_event(), source_base="/miser-core/dmsii", type_prefix="com.miser.core")

    assert is_valid_cloudevent(ce)
    assert ce["specversion"] == "1.0"
    assert ce["id"] == "1-0-7-1-96"
    assert ce["source"] == "/miser-core/dmsii/CFM"
    assert ce["type"] == "com.miser.core.cfm.created"
    assert ce["subject"] == "CFM/96"
    assert ce["time"].endswith("Z")
    assert ce["datacontenttype"] == "application/json"
    # Native payload (including checksum field) is preserved under data.
    assert ce["data"]["operation"] == "CREATE"
    assert ce["data"]["after"] == {"member_nbr": 3}


def test_to_cloudevent_maps_operation_to_type_verb():
    assert to_cloudevent(_native_event(operation="MODIFY"))["type"].endswith(".modified")
    assert to_cloudevent(_native_event(operation="DELETE"))["type"].endswith(".deleted")


def test_dedupe_store_skips_seen_ids_across_reload(tmp_path):
    path = tmp_path / "published.log"
    store = DedupeStore(path)

    assert not store.seen("evt-1")
    store.add("evt-1")
    store.add("evt-1")  # idempotent
    assert store.seen("evt-1")
    assert len(store) == 1

    # A fresh store loaded from the same file remembers published ids (restart-safe).
    reloaded = DedupeStore(path)
    assert reloaded.seen("evt-1")
    assert not reloaded.seen("evt-2")


def test_interleaved_transactions_reconstruct_by_txn_id(tmp_path):
    """With txn-tagged images, two concurrently-open transactions whose records
    interleave in the audit stream are still grouped to the correct transaction."""
    from shared.dmsii.audit import AuditWriter
    from shared.dmsii.constants import DatasetID
    from datastream.app.assembler import TransactionAssembler

    writer = AuditWriter(tmp_path, tag_transactions=True)
    txn_a = writer.begin_txn()
    txn_b = writer.begin_txn()
    # Interleaved: A's modify, then B's create, then commits.
    writer.write_modify(DatasetID.CFM, 0, b"\x01" * 258, b"\x02" * 258, txn_id=txn_a)
    writer.write_create(DatasetID.SAVINGS, 96, b"\x03" * 96, txn_id=txn_b)
    writer.commit_txn(txn_a)
    writer.commit_txn(txn_b)
    writer.close()

    schema = AuditSchemaConfig(txn_tagged_images=True)
    reader = AuditReader(tmp_path, Cursor(), schema=schema)
    assembler = TransactionAssembler(schema=schema)

    events = []
    for afn, block_start, record in reader.read_records():
        assembler.process(record, afn, block_start)
        if record.rtype == AuditRecordType.QP:
            events.extend(event.to_dict() for event in assembler.drain_pending())

    by_addr = {(event["dataset"], event["record_addr"]): event for event in events}
    # A's record → MODIFY on CFM/0; B's record → CREATE on SAVINGS/96.
    assert by_addr[("CFM", 0)]["operation"] == "MODIFY"
    assert by_addr[("CFM", 0)]["txn_id"] == txn_a
    assert by_addr[("SAVINGS", 96)]["operation"] == "CREATE"
    assert by_addr[("SAVINGS", 96)]["txn_id"] == txn_b


def test_decode_failures_flags_raw_hex_images():
    validator = EventIntegrityValidator()
    assert validator.decode_failures({"before": None, "after": {"member_nbr": 1}}) == []
    assert validator.decode_failures({"before": {"_raw_hex": "00"}, "after": {"_raw_hex": "01"}}) == ["before", "after"]


def test_service_quarantines_undecodable_events_and_publishes_the_rest(monkeypatch, tmp_path):
    """A record the decoder can't parse goes to the quarantine file, not the event stream."""
    import json
    import sys
    from datetime import date
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "core"))
    from app.dmsii.record import pack_member
    from app.models.member import Member
    from shared.dmsii.audit import AuditWriter
    from shared.dmsii.constants import DatasetID
    from datastream.app import service as service_module

    audit_dir = tmp_path / "output"
    writer = AuditWriter(audit_dir)
    good = writer.begin_txn()
    member = Member(member_nbr=1, last_name="DOE", first_name="JANE", dt_opened=date(2020, 1, 15))
    writer.write_create(DatasetID.CFM, 0, pack_member(member, rsn=1))
    writer.commit_txn(good)
    bad = writer.begin_txn()
    writer.write_create(DatasetID.CFM, 258, b"\x01\x02\x03")  # too short to be a CFM record
    writer.commit_txn(bad)
    writer.close()

    class StopPolling(Exception):
        pass

    events_file = tmp_path / "events.jsonl"
    quarantine_file = tmp_path / "quarantine.jsonl"
    monkeypatch.setattr(service_module, "AUDIT_SOURCE_ROOT", audit_dir)
    monkeypatch.setattr(service_module, "CURSOR_PATH", tmp_path / "cursor.json")
    monkeypatch.setattr(service_module, "EVENTS_FILE", events_file)
    monkeypatch.setattr(service_module, "DEDUPE_PATH", tmp_path / "published.log")
    monkeypatch.setattr(service_module, "QUARANTINE_FILE", quarantine_file)
    monkeypatch.setattr(service_module.time, "sleep", lambda _: (_ for _ in ()).throw(StopPolling()))

    with pytest.raises(StopPolling):
        service_module.DatastreamService().run()

    published = [json.loads(line) for line in events_file.read_text().splitlines()]
    quarantined = [json.loads(line) for line in quarantine_file.read_text().splitlines()]
    assert [e["record_addr"] for e in published] == [0]
    assert published[0]["after"]["last_name"] == "DOE"
    assert len(quarantined) == 1
    assert quarantined[0]["sides"] == ["after"]
    assert quarantined[0]["event"]["record_addr"] == 258
