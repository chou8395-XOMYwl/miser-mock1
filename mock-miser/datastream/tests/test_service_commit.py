"""When events are published and where the cursor is saved (datastream/app/service.py): at every ETR,
with no quiet points needed; the cursor never moves past the start of an open transaction."""
import json
import struct
import sys
from datetime import date
from pathlib import Path

import pytest

from shared.dmsii.constants import AuditRecordType, DatasetID
from shared.dmsii.encoding import encode_aa, encode_burroughs_real

_CORE = Path(__file__).resolve().parents[2] / "core"
if str(_CORE) not in sys.path:
    sys.path.insert(0, str(_CORE))
from app.dmsii.record import pack_member  # noqa: E402
from app.models.member import Member  # noqa: E402

BLOCK = 1020
ENV = {"AUDIT_FILE_PATTERN": "DBAUDIT{afn:04d}", "AUDIT_BLOCK_SIZE": str(BLOCK), "AUDIT_BLOCK_HEADER_SIZE": "16",
       "AUDIT_BLOCK_TRAILER_SIZE": "6", "AUDIT_RECORD_LENGTH_OFFSET": "0", "AUDIT_RECORD_LENGTH_BYTE_ORDER": "little",
       "AUDIT_RECORD_TYPE_OFFSET": "2", "AUDIT_TIMESTAMP_OFFSET": "none", "AUDIT_RECORD_HEADER_SIZE": "4"}


def _rec(rtype, payload: bytes) -> bytes:
    return struct.pack("<H", 4 + len(payload)) + bytes([rtype, 0]) + payload


def _btr(txn):
    return _rec(AuditRecordType.BTR, encode_burroughs_real(float(txn)) + struct.pack(">I", 7))


def _etr(txn):
    return _rec(AuditRecordType.ETR, encode_burroughs_real(float(txn)) + struct.pack(">I", 7))


def _dsm(nbr):
    image = pack_member(Member(member_nbr=nbr, last_name=f"NAME{nbr}", first_name="A", dt_opened=date(2024, 1, 2)), rsn=nbr)
    return _rec(AuditRecordType.DSM, encode_aa(DatasetID.CFM) + encode_aa(258 * nbr) + image)


def _block(*records) -> bytes:
    data = b"".join(records)
    return bytes(16) + data + bytes(BLOCK - 22 - len(data)) + b"\xCC" * 6


class _Stop(Exception):
    pass


def _run(tmp_path, monkeypatch):
    from datastream.app import service
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(service, "AUDIT_SOURCE_ROOT", tmp_path / "audit")
    monkeypatch.setattr(service, "CURSOR_PATH", tmp_path / "cursor.json")
    monkeypatch.setattr(service, "EVENTS_FILE", tmp_path / "events.jsonl")
    monkeypatch.setattr(service, "DEDUPE_PATH", tmp_path / "published.log")
    monkeypatch.setattr(service, "QUARANTINE_FILE", tmp_path / "quarantine.jsonl")
    monkeypatch.setattr(service, "STALE_TXN_FILE", tmp_path / "stale.jsonl")
    monkeypatch.setattr(service.time, "sleep", lambda _: (_ for _ in ()).throw(_Stop()))
    with pytest.raises(_Stop):
        service.DatastreamService().run()
    events = [json.loads(l) for l in (tmp_path / "events.jsonl").read_text().splitlines()]
    return events, json.loads((tmp_path / "cursor.json").read_text())


def test_events_are_published_at_etr_without_any_quiet_point(tmp_path, monkeypatch):
    (tmp_path / "audit").mkdir()
    (tmp_path / "audit" / "DBAUDIT4721").write_bytes(
        _block(_btr(1), _dsm(11), _etr(1), _btr(2), _dsm(12)) + _block(_etr(2)))

    events, cursor = _run(tmp_path, monkeypatch)

    assert [e["after"]["last_name"] for e in events] == ["NAME11", "NAME12"]
    assert cursor == {"afn": 4721, "byte_offset": 2 * BLOCK}          # nothing open: past both blocks


def test_a_transaction_that_never_ends_is_dropped_logged_and_the_cursor_moves_on(tmp_path, monkeypatch):
    from datastream.app import service
    monkeypatch.setattr(service, "STALE_TXN_BLOCKS", 3)
    audit = tmp_path / "audit"
    audit.mkdir()
    blocks = [_block(_btr(9), _dsm(99))]                               # txn 9: no ETR, ever
    blocks += [_block(_btr(n), _dsm(n), _etr(n)) for n in range(10, 16)]
    (audit / "DBAUDIT4721").write_bytes(b"".join(blocks))

    events, cursor = _run(tmp_path, monkeypatch)

    assert [e["after"]["last_name"] for e in events] == [f"NAME{n}" for n in range(10, 16)]   # others publish
    stale = [json.loads(l) for l in (tmp_path / "stale.jsonl").read_text().splitlines()]
    assert len(stale) == 1 and stale[0]["txn_id"] == 9.0 and stale[0]["began"] == {"afn": 4721, "block_start": 0}
    assert stale[0]["records"] == [{"dataset_id": DatasetID.CFM, "record_addr": 258 * 99}]
    assert cursor == {"afn": 4721, "byte_offset": 7 * BLOCK}                        # no longer held at block 0


def test_cursor_stays_at_the_start_of_an_open_transaction_and_a_restart_completes_it(tmp_path, monkeypatch):
    audit = tmp_path / "audit"
    audit.mkdir()
    first = _block(_btr(1), _dsm(11), _etr(1), _btr(2), _dsm(12))    # txn 2 begins in block 0 ...
    (audit / "DBAUDIT4721").write_bytes(first + _block(_dsm(13)))     # ... and is still open after block 1

    events, cursor = _run(tmp_path, monkeypatch)
    assert [e["after"]["last_name"] for e in events] == ["NAME11"]
    assert cursor == {"afn": 4721, "byte_offset": 0}                    # where open txn 2 began

    (audit / "DBAUDIT4721").write_bytes(first + _block(_dsm(13)) + _block(_etr(2)))
    events, cursor = _run(tmp_path, monkeypatch)                        # restart from the saved cursor
    names = [e["after"]["last_name"] for e in events]
    assert names == ["NAME11", "NAME12", "NAME13"]                      # txn 1 not published twice
    assert cursor == {"afn": 4721, "byte_offset": 3 * BLOCK}
