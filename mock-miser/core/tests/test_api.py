"""Integration tests for the HTTP API layer and audit trail.

6.4 — POST to API → verify DMSII file bytes on disk.
6.5 — Post transactions → parse MISER_AUDIT_0001 → verify structural invariants.
"""
import struct
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.router import router
from shared.dmsii.constants import (
    AuditRecordType, AUDIT_BLOCK_HEADER_SIZE, AUDIT_BLOCK_BYTES,
    MEMBER_RECORD_SIZE, SHARE_RECORD_SIZE,
)
from shared.dmsii.encoding import decode_burroughs_real
from app.dmsii.record import unpack_member, unpack_share, unpack_transaction
from app.dmsii.store import Store
from app.models.member import MemberCreate, MemberStatus
from app.models.share import ShareCreate, ShareType
from app.models.transaction import TransactionCreate, TransCode, AccountType


# ── Test app fixture ───────────────────────────────────────────────────────────

def _make_app(output_dir: Path) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        store = Store(output_dir)
        store.load()
        app.state.store = store
        yield
        store.close()

    app = FastAPI(lifespan=lifespan)
    app.include_router(router)
    return app


@pytest.fixture
def app_dir(tmp_path):
    return tmp_path


@pytest.fixture
def client(app_dir):
    with TestClient(_make_app(app_dir), raise_server_exceptions=True) as c:
        yield c


# ── Helpers ────────────────────────────────────────────────────────────────────

def _post_member(client, last_name="JONES", first_name="ALICE"):
    return client.post("/members", data={
        "last_name":  last_name,
        "first_name": first_name,
        "dt_opened":  "2020-01-15",
        "cust_type":  "RE",
    }, follow_redirects=False)


def _post_share(client, member_nbr, deposit="500.00"):
    return client.post(f"/members/{member_nbr}/shares", data={
        "share_type":      "S",
        "opening_dt":      "2020-01-15",
        "initial_deposit": deposit,
        "dividend_rate":   "0",
        "minimum_balance": "0",
    }, follow_redirects=False)


def _post_txn(client, member_nbr, account_key, code="DP", amount="100.00"):
    return client.post(f"/members/{member_nbr}/transactions", data={
        "account_key": account_key,
        "trn_code":    code,
        "amount":      amount,
        "trn_dt":      "2024-06-01",
        "tel_nbr":     "T001",
        "desc":        "TEST TXN",
    }, follow_redirects=False)


# ── 6.4  API → DMSII file verification ────────────────────────────────────────

class TestApiToDmsii:
    def test_root_redirects_to_members(self, client):
        r = client.get("/", follow_redirects=False)
        assert r.status_code == 302
        assert r.headers["location"] == "/members"

    def test_members_page_loads(self, client):
        r = client.get("/members")
        assert r.status_code == 200

    def test_export_page_loads(self, client):
        r = client.get("/export")
        assert r.status_code == 200

    def test_create_member_redirects(self, client):
        r = _post_member(client)
        assert r.status_code == 303
        assert r.headers["location"] == "/members/1"

    def test_create_member_dmsii_file_created(self, client, app_dir):
        _post_member(client)
        path = app_dir / "MISER_CFM_DATA"
        assert path.exists()
        assert path.stat().st_size == MEMBER_RECORD_SIZE

    def test_create_member_dmsii_bytes_correct(self, client, app_dir):
        _post_member(client, last_name="TAYLOR", first_name="SAM")
        raw = (app_dir / "MISER_CFM_DATA").read_bytes()
        m = unpack_member(raw[:MEMBER_RECORD_SIZE])
        assert m is not None
        assert m.last_name == "TAYLOR"
        assert m.first_name == "SAM"
        assert m.member_nbr == 1

    def test_member_detail_page_shows_member(self, client):
        _post_member(client, last_name="BROWN", first_name="KATE")
        r = client.get("/members/1")
        assert r.status_code == 200
        assert "BROWN" in r.text
        assert "KATE" in r.text

    def test_member_detail_404(self, client):
        r = client.get("/members/999")
        assert r.status_code == 404

    def test_create_share_dmsii_file(self, client, app_dir):
        _post_member(client)
        r = _post_share(client, 1, deposit="250.00")
        assert r.status_code == 303
        path = app_dir / "MISER_SAVINGS_DATA"
        assert path.exists()
        assert path.stat().st_size == SHARE_RECORD_SIZE

    def test_create_share_bytes_correct(self, client, app_dir):
        _post_member(client)
        _post_share(client, 1, deposit="500.00")
        raw = (app_dir / "MISER_SAVINGS_DATA").read_bytes()
        s = unpack_share(raw[:SHARE_RECORD_SIZE])
        assert s is not None
        assert s.member_nbr == 1
        assert s.balance == 50000  # $500.00 in cents

    def test_post_transaction_creates_record(self, client, app_dir):
        _post_member(client)
        _post_share(client, 1, deposit="0")
        r = _post_txn(client, 1, "S:1", code="DP", amount="100.00")
        assert r.status_code == 303
        from shared.dmsii.constants import TRANSACTION_RECORD_SIZE
        path = app_dir / "MISER_SAVINGS_HIST"
        assert path.stat().st_size == TRANSACTION_RECORD_SIZE

    def test_post_transaction_bytes_correct(self, client, app_dir):
        _post_member(client)
        _post_share(client, 1, deposit="0")
        _post_txn(client, 1, "S:1", code="DP", amount="75.50")
        from shared.dmsii.constants import TRANSACTION_RECORD_SIZE
        raw = (app_dir / "MISER_SAVINGS_HIST").read_bytes()
        t = unpack_transaction(raw[:TRANSACTION_RECORD_SIZE])
        assert t is not None
        assert t.amt == 7550           # $75.50 in cents
        assert t.bal_after == 7550
        assert t.trn_code == TransCode.DEPOSIT
        assert t.member_nbr == 1

    def test_withdrawal_nsf_rejected(self, client, app_dir):
        """Withdrawal larger than balance should be silently rejected."""
        _post_member(client)
        _post_share(client, 1, deposit="10.00")   # $10.00 balance
        _post_txn(client, 1, "S:1", code="WD", amount="50.00")  # $50.00 > balance
        from shared.dmsii.constants import TRANSACTION_RECORD_SIZE
        path = app_dir / "MISER_SAVINGS_HIST"
        # No transaction written — NSF rejected
        assert not path.exists() or path.stat().st_size == 0

    def test_member_count_on_dashboard(self, client):
        _post_member(client, last_name="ALPHA", first_name="A")
        _post_member(client, last_name="BETA",  first_name="B")
        r = client.get("/")
        assert r.status_code == 200
        assert "2" in r.text  # member count shown somewhere

    def test_search_members(self, client):
        _post_member(client, last_name="JONES",   first_name="ALICE")
        _post_member(client, last_name="JOHNSON", first_name="BOB")
        _post_member(client, last_name="SMITH",   first_name="CAROL")
        # Unfiltered: all three names present
        r = client.get("/members")
        assert "JONES" in r.text
        assert "JOHNSON" in r.text
        assert "SMITH" in r.text
        # Filtered: only SMITH rows shown
        r2 = client.get("/members?q=SMITH")
        assert "SMITH" in r2.text
        assert "JONES" not in r2.text
        assert "JOHNSON" not in r2.text


# ── 6.5  Audit trail structural verification ───────────────────────────────────

def _parse_audit_file(path: Path) -> list[dict]:
    """Parse a MISER_AUDIT_NNNN file into a list of records with block metadata."""
    data = path.read_bytes()
    records = []
    block_start = 0
    while block_start + AUDIT_BLOCK_HEADER_SIZE <= len(data):
        block = data[block_start: block_start + AUDIT_BLOCK_BYTES]
        if len(block) < AUDIT_BLOCK_HEADER_SIZE:
            break
        # Block header fields
        absn       = decode_burroughs_real(block[0:6])
        data_len   = struct.unpack(">H", block[18:20])[0]

        # Walk the records in the data area
        pos = AUDIT_BLOCK_HEADER_SIZE
        end = AUDIT_BLOCK_HEADER_SIZE + data_len
        while pos + 3 <= end:
            rec_type  = block[pos]
            total_len = struct.unpack(">H", block[pos+1:pos+3])[0]
            if total_len == 0 or pos + total_len > end:
                break
            payload = block[pos+10: pos+total_len]  # skip 10-byte common header
            records.append({
                "absn":      absn,
                "type":      rec_type,
                "total_len": total_len,
                "payload":   payload,
            })
            pos += total_len
        block_start += AUDIT_BLOCK_BYTES
    return records


class TestAuditTrail:
    def _setup(self, tmp_path) -> list[dict]:
        """Create a Store, perform operations, close, then parse the audit file."""
        store = Store(tmp_path)
        store.load()

        m = store.add_member(MemberCreate(
            last_name="AUDIT", first_name="TEST", dt_opened=date(2020, 1, 1)
        ))
        store.add_share(ShareCreate(
            member_nbr=m.member_nbr, share_type=ShareType.SAVINGS,
            opening_dt=date(2020, 1, 1), initial_deposit=0,
        ))

        # Post 5 transactions
        for i in range(1, 6):
            store.post_transaction(
                TransactionCreate(
                    member_nbr=m.member_nbr,
                    acct_nbr=1,
                    account_type=AccountType.SHARE,
                    trn_code=TransCode.DEPOSIT,
                    trn_dt=date(2024, 6, i),
                    amt=i * 1000,
                ),
                balance_after=i * 1000,
            )
        store.close()

        audit_path = tmp_path / "MISER_AUDIT_0001"
        assert audit_path.exists(), "Audit file not created"
        return _parse_audit_file(audit_path)

    def test_audit_file_exists(self, tmp_path):
        self._setup(tmp_path)
        assert (tmp_path / "MISER_AUDIT_0001").exists()

    def test_audit_has_records(self, tmp_path):
        records = self._setup(tmp_path)
        assert len(records) > 0

    def test_every_btr_has_matching_etr(self, tmp_path):
        """Every begin-transaction record must have a matching end-transaction."""
        records = self._setup(tmp_path)

        def _txn_id_from_payload(payload: bytes) -> int:
            if len(payload) >= 6:
                return int(decode_burroughs_real(payload[0:6]))
            return -1

        btrs = {_txn_id_from_payload(r["payload"])
                for r in records if r["type"] == AuditRecordType.BTR}
        etrs = {_txn_id_from_payload(r["payload"])
                for r in records if r["type"] == AuditRecordType.ETR}

        assert len(btrs) > 0, "No BTR records found"
        assert btrs == etrs, f"BTR/ETR mismatch: unmatched={btrs.symmetric_difference(etrs)}"

    def test_absn_monotonically_increasing(self, tmp_path):
        """ABSN values across all records must be non-decreasing."""
        records = self._setup(tmp_path)
        absns = [r["absn"] for r in records]
        for a, b in zip(absns, absns[1:]):
            assert b >= a, f"ABSN went backwards: {a} → {b}"

    def test_bio_record_lengths(self, tmp_path):
        """BIO total_len = 10 (header) + 6 (dataset_id AA) + 6 (record_addr AA) + record_bytes."""
        records = self._setup(tmp_path)
        bio_records = [r for r in records if r["type"] == AuditRecordType.BIO]
        assert len(bio_records) > 0, "No BIO records found"
        valid_image_sizes = {MEMBER_RECORD_SIZE, SHARE_RECORD_SIZE}
        for rec in bio_records:
            image_len = rec["total_len"] - 10 - 12  # strip header + two AA words
            assert image_len in valid_image_sizes, (
                f"BIO image size {image_len} not a known record size"
            )

    def test_dsm_records_present(self, tmp_path):
        """DSM (after-image) records must be present for creates."""
        records = self._setup(tmp_path)
        dsm_types = {r["type"] for r in records}
        assert AuditRecordType.DSM in dsm_types

    def test_quiet_point_present(self, tmp_path):
        """At least one QP record must be written after transactions commit."""
        records = self._setup(tmp_path)
        qp_types = [r["type"] for r in records]
        assert AuditRecordType.QP in qp_types

    def test_record_type_sequence_for_create(self, tmp_path):
        """For a create, we expect BTR → DSM → ETR (with optional BIO in modify path)."""
        records = self._setup(tmp_path)
        types = [r["type"] for r in records]
        # BTR must appear before the corresponding ETR
        btr_positions = [i for i, t in enumerate(types) if t == AuditRecordType.BTR]
        etr_positions = [i for i, t in enumerate(types) if t == AuditRecordType.ETR]
        assert len(btr_positions) == len(etr_positions)
        for b, e in zip(btr_positions, etr_positions):
            assert b < e, "ETR appeared before its BTR"
