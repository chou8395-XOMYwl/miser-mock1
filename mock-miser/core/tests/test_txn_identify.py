"""Identifying the RCIF transaction from a payload laid out as screen inputs in index order."""
import random

import pytest
from fastapi.testclient import TestClient

from app.txn_templates import load_templates, sample_payload
from shared.dmsii.audit import _audit_record_header
from shared.dmsii.constants import AuditRecordType
from shared.dmsii.encoding import encode_aa
from tests.test_api import _make_app, _post_member


@pytest.fixture
def client(tmp_path):
    with TestClient(_make_app(tmp_path)) as c:
        yield c


def _record(payload: bytes, rtype=AuditRecordType.DSM) -> str:
    body = encode_aa(1) + encode_aa(0x40) + payload
    return (_audit_record_header(rtype, 10 + len(body)) + body).hex()


def _template(code):
    return next(t for t in load_templates("zoned") if t.code == code)


@pytest.mark.parametrize("code", ["NC0", "NC1", "CM1", "MAM", "CCM", "PIN", "EMU", "CTM"])
def test_identifies_the_transaction_from_its_screen_shape(client, code):
    rng = random.Random(code)
    for _ in range(5):
        hex_ = _record(sample_payload(_template(code), rng))
        out = client.post("/api/audit/identify-transaction", json={"record_hex": hex_}).json()
        assert out["candidates"][0]["code"] == code
        assert out["candidates"][0]["exact_length"] is True


def test_reports_screens_that_cannot_be_told_apart(client):
    hex_ = _record(sample_payload(_template("MI"), random.Random(1)))
    out = client.post("/api/audit/identify-transaction", json={"record_hex": hex_}).json()
    top = out["candidates"][0]
    assert {top["key"], *top["indistinguishable_from"]} >= {"LSM", "MI"}
    assert out["confidence"] == "tie"


def test_control_records_and_blank_payloads_are_not_identified(client):
    btr = "01001400" + "00" * 16
    assert client.post("/api/audit/identify-transaction", json={"record_hex": btr}).status_code == 422
    blank = client.post("/api/audit/identify-transaction", json={"record_hex": _record(b"\x40" * 74)}).json()
    assert blank["confidence"] != "clear" and blank["blank_payload"] is True


def test_malformed_batch_items_are_rejected_not_crashed(client):
    for items in ([{"records_hex": ["zz00"]}], [{}], [{"record_hex": "0400"}]):
        assert client.post("/api/audit/identify-transactions", json={"items": items}).status_code == 422


def test_only_compares_against_templates_and_decodes_nothing(client):
    out = client.post("/api/audit/identify-transaction",
                      json={"record_hex": _record(sample_payload(_template("NC0"), random.Random(3)))}).json()
    assert set(out) == {"audit_record_type", "payload_source", "payload_length", "number_encoding", "padding",
                        "candidates", "confidence", "margin", "detected_number_encoding", "assumption"}
    assert set(out["candidates"][0]) == {"key", "code", "name", "template_length", "exact_length",
                                         "field_fit", "number_encoding", "indistinguishable_from"}


# The UCC record from a generated payload log; it ends in spaces, so shorter screens could pad to it.
UCC_HEX = ("04006000059AB0EB3359000000000001000000000300F3F3F6F3F8F2F7F6C6F0F7F0F4F3F1F2F5F8F1F3C3F0C8F3F5"
           "F1F8F1F5F3F3F9F8F1C9C8F2F6F2F2F0C9F8F4E6D8D3F8D5E3D4D7E7C6D940404040404040404040404040404040404040")


def test_padding_only_to_a_word_boundary_by_default(client):
    out = client.post("/api/audit/identify-transaction", json={"record_hex": UCC_HEX}).json()
    keys = [c["key"] for c in out["candidates"]]
    assert keys[0] == "UCC" and out["confidence"] == "clear"
    assert "TIM@208547" not in keys  # 67 bytes rounds up to 72, not 74
    loose = client.post("/api/audit/identify-transaction", json={"record_hex": UCC_HEX, "padding": "any"}).json()
    assert "TIM@208547" in [c["key"] for c in loose["candidates"]]
    strict = client.post("/api/audit/identify-transaction", json={"record_hex": UCC_HEX, "padding": "none"}).json()
    assert all(c["exact_length"] for c in strict["candidates"])


def test_digits_in_a_text_field_count_for_less(client):
    # HOU's only input is 3 digits; ANA's is 3 characters. Digits should now favour HOU.
    hou = next(t for t in load_templates("zoned") if t.code == "HOU")
    out = client.post("/api/audit/identify-transaction",
                      json={"record_hex": _record(sample_payload(hou, random.Random(1))), "number_encoding": "zoned"}).json()
    assert out["candidates"][0]["key"] == "HOU"


@pytest.mark.parametrize("enc", ["zoned", "packed_left", "packed_right"])
def test_auto_detects_the_number_encoding(client, enc):
    tpl = next(t for t in load_templates(enc) if t.code == "CM1")
    out = client.post("/api/audit/identify-transaction",
                      json={"record_hex": _record(sample_payload(tpl, random.Random(2), enc))}).json()
    assert out["candidates"][0]["code"] == "CM1"
    assert out["detected_number_encoding"] == enc


def test_short_payloads_are_never_called_clear(client):
    out = client.post("/api/audit/identify-transaction",
                      json={"record_hex": _record(sample_payload(_template("CCU"), random.Random(1)))}).json()
    assert out["payload_length"] < 10 and out["confidence"] != "clear"


def test_batch_scores_answer_key_lines(client):
    rng = random.Random(7)
    items = []
    for code in ("NC0", "MAM", "CM1", "EMU", "UCC", "MI"):
        tpl = _template(code)
        items.append({"code": code, "template_key": tpl.key,
                      "records_hex": ["01001400" + "00" * 16, _record(sample_payload(tpl, rng)), "02001400" + "00" * 16]})
    out = client.post("/api/audit/identify-transactions", json={"items": items}).json()
    s = out["summary"]
    assert out["count"] == 6 and s["scored"] == 6 and s["wrong"] == 0
    assert s["tie"] == 1  # MI is identical to LSM
    assert [r["expected"] for r in out["results"]] == ["NC0", "MAM", "CM1", "EMU", "UCC", "MI"]


def test_number_encoding_must_match_the_data(client):
    tpl = next(t for t in load_templates("packed_left") if t.code == "CM1")
    hex_ = _record(sample_payload(tpl, random.Random(4), "packed_left"))
    right = client.post("/api/audit/identify-transaction",
                        json={"record_hex": hex_, "number_encoding": "packed_left"}).json()
    assert right["candidates"][0]["code"] == "CM1"


def test_a_dmsii_record_image_is_not_mistaken_for_a_transaction(client):
    _post_member(client)
    recs = client.get("/api/audit/sample-records", params={"limit": 20}).json()["records"]
    dsm = next(r["record_hex"] for r in recs if r["audit_record_type"] == "DSM")
    out = client.post("/api/audit/identify-transaction", json={"record_hex": dsm}).json()
    assert not any(c["exact_length"] and c["field_fit"] == 1.0 for c in out["candidates"])


def test_template_endpoints(client):
    listing = client.get("/api/audit/transaction-templates").json()["templates"]
    assert len(listing) == 71 and any(t["key"] == "MAM" for t in listing)
    mam = client.get("/api/audit/transaction-templates/MAM").json()
    assert mam["length"] == sum(f["width"] for f in mam["fields"])
    assert client.get("/api/audit/transaction-templates/NOPE").status_code == 404
