from datetime import date
import hashlib
from pathlib import Path
import sys

from app.dmsii.store import Store
from app.synthetic.generator import SyntheticCoreGenerator, generate_concurrent_activity
from shared.dmsii.constants import AuditRecordType, DatasetID

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from datastream.app.assembler import TransactionAssembler
from datastream.app.cursor import Cursor
from datastream.app.reader import AuditReader
from datastream.app.schema import AuditSchemaConfig


def test_synthetic_generator_creates_members_and_audit_records(tmp_path):
    store = Store(tmp_path)
    store.load()

    generator = SyntheticCoreGenerator(store)
    report = generator.generate_customer(
        first_name="ALICE",
        last_name="JONES",
        email="alice@example.com",
        share_amount=25000,
        loan_amount=100000,
    )

    assert report["member"]["member_nbr"] == 1
    assert report["member"]["first_name"] == "ALICE"
    assert report["member"]["last_name"] == "JONES"
    assert len(report["events"]) >= 1
    assert any(event["dataset"] == "CFM" for event in report["events"])

    audit_files = list(tmp_path.glob("MISER_AUDIT_*"))
    assert len(audit_files) >= 1

    store.close()


def test_synthetic_generator_streams_live_activity(tmp_path):
    store = Store(tmp_path)
    store.load()

    generator = SyntheticCoreGenerator(store)
    reports = generator.generate_stream(iterations=2, interval=0.0)

    assert len(reports) == 2
    assert reports[0]["member"]["member_nbr"] == 1
    assert reports[1]["member"]["member_nbr"] == 2
    assert all(report["events"] for report in reports)

    store.close()


def test_generated_audit_events_match_independent_expected_results(tmp_path):
    store = Store(tmp_path)
    store.load()

    report = SyntheticCoreGenerator(store).generate_customer(
        first_name="ALICE",
        last_name="JONES",
        email="alice@example.com",
        share_amount=25000,
        loan_amount=100000,
    )

    member_nbr = report["member"]["member_nbr"]
    updated_member = store.update_member(member_nbr, city="NAPERVILLE")
    delete_offset = store._member_offsets[member_nbr]
    delete_image = store._member_ds.read_at(delete_offset)
    delete_txn = store._audit.begin_txn()
    store._audit.write_delete(DatasetID.CFM, delete_offset, delete_image)
    store._audit.commit_txn(delete_txn)
    store.close()

    reader = AuditReader(tmp_path, Cursor())
    assembler = TransactionAssembler()
    actual_events = []
    for afn, block_start, record in reader.read_records():
        assembler.process(record, afn, block_start)
        if record.rtype == AuditRecordType.QP:
            actual_events.extend(event.to_dict() for event in assembler.drain_pending())

    expected_events = {}
    identity_fields = {
        "CFM": ("member_nbr",),
        "SAVINGS": ("member_nbr", "acct_nbr"),
        "LOAN": ("member_nbr", "acct_nbr"),
    }
    for expected in report["events"]:
        after = dict(expected["after"])
        if expected["dataset"] == "SAVINGS":
            for field in ("balance", "avail_balance", "minimum_balance", "ytd_int"):
                after[field] = round(after[field] / 100, 2)
        elif expected["dataset"] == "LOAN":
            for field in ("orig_amt", "cur_bal", "pmt_amt", "ytd_int"):
                after[field] = round(after[field] / 100, 2)

        identity = tuple(after[field] for field in identity_fields[expected["dataset"]])
        expected_events[(expected["dataset"], expected["operation"], identity)] = {
            "operation": expected["operation"],
            "before": None,
            "after": after,
        }

    original_member = report["member"]
    updated_member_payload = updated_member.model_dump(mode="json")
    member_identity = (member_nbr,)
    expected_events[("CFM", "MODIFY", member_identity)] = {
        "operation": "MODIFY",
        "before": original_member,
        "after": updated_member_payload,
    }
    expected_events[("CFM", "DELETE", member_identity)] = {
        "operation": "DELETE",
        "before": updated_member_payload,
        "after": None,
    }

    reconstructed_events = {}
    for event in actual_events:
        image = event["after"] if event["after"] is not None else event["before"]
        identity = tuple(image[field] for field in identity_fields[event["dataset"]])
        reconstructed_events[(event["dataset"], event["operation"], identity)] = {
            "operation": event["operation"],
            "before": event["before"],
            "after": event["after"],
        }

    assert len(actual_events) == len(report["events"]) + 2 == 5
    assert reconstructed_events == expected_events

    for event in actual_events:
        assert len(event["source_record_checksum"]) == hashlib.sha256().digest_size * 2


def test_realistic_activity_produces_modify_events_through_audit_path(tmp_path):
    store = Store(tmp_path)
    store.load()

    generator = SyntheticCoreGenerator(store)
    summary = generator.generate_realistic_activity(iterations=40, interval=0.0, seed=7)
    store.close()

    # Deterministic seed yields a mix of operations, not just new customers.
    op_kinds = {entry["op"] for entry in summary}
    assert len(summary) == 40
    assert op_kinds - {"new_customer"}, "expected more than just new_customer operations"

    reader = AuditReader(tmp_path, Cursor())
    assembler = TransactionAssembler()
    events = []
    for afn, block_start, record in reader.read_records():
        assembler.process(record, afn, block_start)
        if record.rtype == AuditRecordType.QP:
            events.extend(event.to_dict() for event in assembler.drain_pending())

    operations = {event["operation"] for event in events}
    # Realistic activity must produce MODIFY events (deposits/updates/closures),
    # and those carry a populated before-image.
    assert "CREATE" in operations
    assert "MODIFY" in operations
    assert any(event["operation"] == "MODIFY" and event["before"] is not None for event in events)


def test_concurrent_activity_reconstructs_correctly_with_tagging(tmp_path):
    counts = generate_concurrent_activity(tmp_path, iterations=40, seed=5, max_open=3)
    assert counts["transactions"] >= 2
    assert counts["create"] >= 1

    schema = AuditSchemaConfig(txn_tagged_images=True)
    reader = AuditReader(tmp_path, Cursor(), schema=schema)
    assembler = TransactionAssembler(schema=schema)
    events = []
    for afn, block_start, record in reader.read_records():
        assembler.process(record, afn, block_start)
        if record.rtype == AuditRecordType.QP:
            events.extend(event.to_dict() for event in assembler.drain_pending())

    assert len(events) >= 1
    # Every event decodes to a real member record (not a raw-hex fallback),
    # which proves the interleaved images were grouped and decoded correctly.
    for event in events:
        image = event["after"] if event["after"] is not None else event["before"]
        assert "member_nbr" in image


# ── Generating through a running core (/api/synthetic/*) ─────────────────────

def _core_client(output_dir):
    from contextlib import asynccontextmanager
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api.router import router

    @asynccontextmanager
    async def lifespan(app):
        store = Store(output_dir)
        store.load()
        app.state.store = store
        yield
        store.close()

    app = FastAPI(lifespan=lifespan)
    app.include_router(router)
    return TestClient(app)


def _audit_absns(output_dir):
    from shared.dmsii.constants import AUDIT_BLOCK_BYTES
    from shared.dmsii.encoding import decode_burroughs_real
    absns = []
    for path in sorted(output_dir.glob("MISER_AUDIT_*")):
        data = path.read_bytes()
        absns += [int(decode_burroughs_real(data[i:i + 6])) for i in range(0, len(data), AUDIT_BLOCK_BYTES)]
    return absns


def test_generating_through_core_shares_its_store_with_the_ui(tmp_path):
    with _core_client(tmp_path) as client:
        assert client.get("/api/synthetic/info").json()["output_dir"] == str(tmp_path.resolve())

        out = client.post("/api/synthetic/run", json={"mode": "stream", "iterations": 3}).json()
        assert out["generated"] == 3
        # A UI create afterwards gets the next member number, not a duplicate.
        client.post("/members", data={"last_name": "UI", "first_name": "X", "dt_opened": "2020-01-15"})
        assert sorted(client.app.state.store.members) == [1, 2, 3, 4]

    reloaded = Store(tmp_path)
    reloaded.load()
    assert sorted(m.member_nbr for m in reloaded.all_members()) == [1, 2, 3, 4]
    reloaded.close()

    absns = _audit_absns(tmp_path)
    assert absns == sorted(set(absns)), "audit block serials must be unique and increasing"


def test_realistic_run_through_core_matches_a_local_run(tmp_path):
    local_dir, core_dir = tmp_path / "local", tmp_path / "core"
    store = Store(local_dir)
    store.load()
    local = SyntheticCoreGenerator(store).generate_realistic_activity(iterations=25, seed=7)
    store.close()

    with _core_client(core_dir) as client:
        out = client.post("/api/synthetic/run", json={"mode": "realistic", "iterations": 25, "seed": 7}).json()

    expected = {}
    for entry in local:
        expected[entry["op"]] = expected.get(entry["op"], 0) + 1
    assert out == {"mode": "realistic", "operations": 25, "by_op": expected}


def test_concurrent_run_through_core_uses_its_writer_and_restores_tagging(tmp_path):
    with _core_client(tmp_path) as client:
        out = client.post("/api/synthetic/run", json={"mode": "concurrent", "iterations": 20, "seed": 5}).json()
        assert out["mode"] == "concurrent" and out["transactions"] >= 2
        assert client.app.state.store.audit_writer.tag_transactions is False

    absns = _audit_absns(tmp_path)
    assert absns == sorted(set(absns))
