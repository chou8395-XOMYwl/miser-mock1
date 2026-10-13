"""Tests for the audit-record classification endpoints (/api/audit/*)."""
import pytest
from fastapi.testclient import TestClient

from tests.test_api import _make_app, _post_member


@pytest.fixture
def client(tmp_path):
    with TestClient(_make_app(tmp_path), raise_server_exceptions=True) as c:
        yield c


def _records(client, limit=50):
    resp = client.get("/api/audit/sample-records", params={"limit": limit})
    assert resp.status_code == 200
    return resp.json()["records"]


def _last_txn(records):
    """Hex of the last BTR..ETR run in the sample."""
    kinds = [r["audit_record_type"] for r in records]
    end = len(kinds) - 1 - kinds[::-1].index("ETR")
    start = end - kinds[end::-1].index("BTR")
    return [r["record_hex"] for r in records[start:end + 1]]


def test_classify_single_records_of_a_create(client):
    _post_member(client, last_name="MARTINEZ", first_name="CARLA")
    recs = _records(client)
    by_kind = {r["audit_record_type"]: r["record_hex"] for r in recs}

    dsm = client.post("/api/audit/classify", json={"record_hex": by_kind["DSM"]}).json()
    assert dsm["audit_record_type"] == "DSM"
    assert dsm["dataset"] == "CFM"
    assert dsm["change_type"] == "CREATE or MODIFY"
    assert dsm["fields"]["last_name"] == "MARTINEZ"

    btr = client.post("/api/audit/classify", json={"record_hex": by_kind["BTR"]}).json()
    assert btr["audit_record_type"] == "BTR"
    assert btr["change_type"] is None
    assert btr["txn_id"] >= 1


def test_classify_transaction_resolves_create_and_modify(client):
    _post_member(client, last_name="PATEL", first_name="ELENA")
    created = client.post("/api/audit/classify-transaction", json={"records_hex": _last_txn(_records(client))}).json()
    assert [e["operation"] for e in created["events"]] == ["CREATE"]

    client.app.state.store.update_member(1, city="CHICAGO")
    modified = client.post("/api/audit/classify-transaction", json={"records_hex": _last_txn(_records(client))}).json()
    assert [(e["operation"], e["dataset"]) for e in modified["events"]] == [("MODIFY", "CFM")]
    assert modified["events"][0]["after"]["city"] == "CHICAGO"
    assert [r["audit_record_type"] for r in modified["records"]] == ["BTR", "BIO", "DSM", "ETR"]


def test_classify_rejects_bad_input(client):
    assert client.post("/api/audit/classify", json={"record_hex": "zz"}).status_code == 422
    assert client.post("/api/audit/classify", json={"record_hex": "0400"}).status_code == 422
    # header claims 20 bytes but only 12 are sent
    assert client.post("/api/audit/classify", json={"record_hex": "01001400" + "00" * 8}).status_code == 422
    # unknown type code 0x7F with a consistent length
    assert client.post("/api/audit/classify", json={"record_hex": "7F000A00" + "00" * 6}).status_code == 422


def test_diff_transaction_locates_the_changed_field(client):
    _post_member(client, last_name="OKAFOR", first_name="ADA")
    client.app.state.store.update_member(1, city="DALLAS")
    client.app.state.store.update_member(1, city="HOUSTON")
    txn = _last_txn(_records(client))

    resp = client.post("/api/audit/diff-transaction", json={"records_hex": txn}).json()
    assert len(resp["images"]) == 1
    img = resp["images"][0]
    assert (img["dataset"], img["change_type"]) == ("CFM", "MODIFY")

    # The only field that changed is the city; the diff should isolate exactly that byte range.
    ranges = img["changed_ranges"]
    assert len(ranges) == 1
    assert "DALLAS" in ranges[0]["before_text"]
    assert "HOUSTON" in ranges[0]["after_text"]


def test_diff_transaction_shows_kb_expected_change_set(client):
    _post_member(client)
    client.app.state.store.update_member(1, city="AUSTIN")
    txn = _last_txn(_records(client))

    resp = client.post("/api/audit/diff-transaction", json={"records_hex": txn, "txn_code": "MAM"}).json()
    expected_fields = {f["field"] for f in resp["kb_expected"]}
    # MAM is the mailing-address transaction; the KB knows it touches the ZIP field.
    assert any(name.startswith("CFM-ZIP") for name in expected_fields)


def test_sniff_identifies_shape_and_encoding_patterns(client):
    _post_member(client, last_name="NGUYEN", first_name="MINH")
    recs = _records(client)
    dsm = next(r["record_hex"] for r in recs if r["audit_record_type"] == "DSM")

    resp = client.post("/api/audit/sniff", json={"record_hex": dsm}).json()

    # Envelope read from the known header, not the field layout.
    assert resp["envelope"]["audit_record_type"] == "DSM"
    assert resp["envelope"]["dataset"] == "CFM"

    # Shape guess matches the CFM record length (258 bytes), mock-derived.
    assert resp["shape"]["best_match"]["shape"] == "CFM (member)"
    assert resp["shape"]["best_match"]["mock_derived"] is True

    # The name we entered should surface as an EBCDIC text run.
    text_previews = " ".join(s.get("preview", "") for s in resp["segments"]
                             if s["guess"] == "ebcdic_text")
    assert "NGUYEN" in text_previews
    # And at least one packed-number run should be detected.
    assert any(s["guess"] == "packed_number" for s in resp["segments"])


def test_sniff_flags_equal_length_shape_ambiguity(client):
    _post_member(client)
    client.app.state.store.update_member(1, city="RENO")
    recs = _records(client)
    # Grab a BIO/DSM for the savings dataset if present; otherwise just assert the
    # ambiguity machinery works on a 96-byte-style record via the CFM one is skipped.
    bio = next((r["record_hex"] for r in recs if r["audit_record_type"] == "BIO"), None)
    if bio is None:
        pytest.skip("no before-image available in sample")
    resp = client.post("/api/audit/sniff", json={"record_hex": bio}).json()
    assert "candidates" in resp["shape"]
    assert resp["shape"]["best_match"]["score"] >= 0.0


SAVINGS_DSM = (
    "04007600059AAFAC1BFA000000000002000000001A40"
    "40100000000000000191C0000000C0001080C00010E24001352889C1"
    "C0000000728000C0000000728000C0000000C000000000000000"
    "C0000000000000C000000000000001352889000000006BD6"
    "00000000000000000000000000000000017A"
)


def test_sniff_recovers_packed_fields_and_pointers(client):
    resp = client.post("/api/audit/sniff", json={"record_hex": SAVINGS_DSM}).json()
    by_offset = {s["offset"]: s for s in resp["segments"]}

    # Adjacent balances are split at their sign nibbles into two whole 7-byte fields.
    for off in (28, 35):
        seg = by_offset[off]
        assert (seg["guess"], seg["length"]) == ("packed_number", 7)
        assert seg["preview_if_last_nibble_is_pad"] == "72800"

    # Trailing 6-byte words are recognised as set pointers.
    ptrs = [s for s in resp["segments"] if s["guess"] == "pointer_candidate"]
    assert [(p["offset"], p["preview"]) for p in ptrs] == [
        (72, "0x6BD6"), (78, "0x0"), (84, "0x0"), (90, "0x17A")]

    assert by_offset[27]["guess"] == "ambiguous"  # C1: 'A' or packed +1


def test_incomplete_transaction_explains_itself(client):
    _post_member(client)
    txn = _last_txn(_records(client))
    resp = client.post("/api/audit/classify-transaction", json={"records_hex": txn[:-1]}).json()
    assert resp["events"] == []
    assert "BTR through ETR" in resp["note"]
