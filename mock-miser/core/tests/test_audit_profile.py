"""Learned decode schemas: inference is scored against the mock's real layouts in record.py."""
import pytest
from fastapi.testclient import TestClient

from app.dmsii.record import unpack_share
from tests.test_api import _make_app

# True field starts from core/app/dmsii/record.py (data fields only, after the 14-byte prefix).
SAVINGS_TRUTH = {14, 18, 21, 23, 27, 28, 35, 42, 46, 50, 54, 61, 68, 72, 78, 84, 90}
CFM_TRUTH = {14, 18, 43, 58, 73, 78, 79, 83, 113, 143, 163, 165, 175, 181, 187, 237, 241, 242, 244, 250, 256}


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    with TestClient(_make_app(tmp_path_factory.mktemp("profile"))) as c:
        c.post("/api/synthetic/run", json={"mode": "batch", "count": 40})
        c.post("/api/synthetic/run", json={"mode": "realistic", "iterations": 150, "seed": 7})
        yield c


def _group(schema, dataset):
    return next(g for g in schema["groups"] if g["dataset"] == dataset)


def _recall(group, truth):
    return len(truth & {f["offset"] for f in group["fields"]}) / len(truth)


def test_profile_learns_layouts_close_to_the_real_ones(client):
    schema = client.post("/api/audit/profile", json={}).json()
    savings, cfm = _group(schema, "SAVINGS"), _group(schema, "CFM")
    # Only boundaries between fields that never change in the generated data are missed.
    assert _recall(savings, SAVINGS_TRUTH) >= 0.94
    assert _recall(cfm, CFM_TRUTH) >= 0.75
    kinds = {f["offset"]: f["kind"] for f in savings["fields"]}
    assert kinds[28] == kinds[35] == "packed"
    assert kinds[23] == kinds[68] == "date_u32_yyyymmdd"
    assert [o for o, k in kinds.items() if k == "pointer_6"] == [72, 78, 84, 90]


def test_saved_schema_decodes_a_record_like_the_real_decoder(client):
    saved = client.post("/api/audit/profile", json={"save_as": "mock-learned"}).json()
    assert saved["saved_as"] == "mock-learned"
    assert "mock-learned" in client.get("/api/audit/schemas").json()["schemas"]

    recs = client.get("/api/audit/sample-records", params={"limit": 200}).json()["records"]
    dsm = next(r["record_hex"] for r in recs if r["audit_record_type"] == "DSM" and len(r["record_hex"]) == 2 * 118)
    out = client.post("/api/audit/decode", json={"record_hex": dsm, "schema_name": "mock-learned"}).json()
    assert out["dataset"] == "SAVINGS"

    truth = unpack_share(bytes.fromhex(dsm)[22:])
    assert out["fields"]["f028"] == truth.balance
    assert out["fields"]["f014"] == truth.member_nbr
    assert out["fields"]["f023"] == truth.opening_dt.isoformat()


def test_decode_rejects_bad_requests(client):
    assert client.post("/api/audit/decode", json={"record_hex": "00"}).status_code == 422
    assert client.get("/api/audit/schemas/..%2Fetc").status_code in (404, 422)
    assert client.get("/api/audit/schemas/missing").status_code == 404
