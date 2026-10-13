"""The transaction audit-log generator: both record formats, checked against their answer keys."""
import json
import random
import sys

import pytest
from fastapi.testclient import TestClient

from app.fuzz.cfm_fields import load_cfm_fields
from app.fuzz.simulation import maintenance_model
from app.synthetic import txn_generator
from tests.test_api import _make_app

HEADER = 22  # 10-byte record header + 6-byte dataset id + 6-byte record address


def _run(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["txn_generator", *args])
    txn_generator.main()


def _key(out):
    return [json.loads(line) for line in (out / "answer_key.jsonl").read_text().splitlines()]


def test_record_mode_changes_only_the_transactions_fields(monkeypatch, tmp_path):
    _run(monkeypatch, "--mode", "record", "--transactions", "MAM,CCM,PIN", "--count", "30",
         "--customers", "8", "--seed", "3", "--out", str(tmp_path))
    key = _key(tmp_path)
    layout = json.loads((tmp_path / "layout.json").read_text())
    prefix = next(f for f in layout["fields"] if f["kind"] == "header")
    model = maintenance_model(load_cfm_fields())
    shape = {"CREATE": ["01", "04", "02"], "MODIFY": ["01", "03", "04", "02"], "DELETE": ["01", "03", "02"]}
    modifies = [k for k in key if k["op"] == "MODIFY"]
    assert {k["code"] for k in modifies} == {"MAM", "CCM", "PIN"} and len(modifies) == 30
    for k in key:
        assert [r[:2] for r in k["records_hex"]] == shape[k["op"]]
    for k in modifies:
        before, after = (bytes.fromhex(h)[HEADER:] for h in k["records_hex"][1:3])
        assert len(before) == len(after) == layout["length"]
        allowed = {p for f in k["changed_fields"] for p in range(f["offset"], f["offset"] + f["length"])}
        allowed |= set(range(prefix["offset"], prefix["offset"] + prefix["length"]))
        assert all(before[i] == after[i] for i in range(len(before)) if i not in allowed)
        own = set(model[k["code"]]) & {f["name"] for f in k["changed_fields"]}
        assert own, f"{k['code']} changed none of its own fields"


def test_payload_mode_is_identified_by_the_endpoint(monkeypatch, tmp_path):
    _run(monkeypatch, "--mode", "payload", "--transactions", "NC0,MAM,CM1,CCM", "--count", "20",
         "--seed", "5", "--out", str(tmp_path / "payload"))
    key = _key(tmp_path / "payload")
    with TestClient(_make_app(tmp_path / "core")) as c:
        for k in key:
            assert [r[:2] for r in k["records_hex"]] == ["01", "04", "02"]
            top = c.post("/api/audit/identify-transaction", json={"record_hex": k["records_hex"][1]}).json()
            assert top["candidates"][0]["key"] == k["template_key"]


def test_payload_mode_writes_a_ready_to_post_batch_request(monkeypatch, tmp_path):
    out = tmp_path / "payload"
    _run(monkeypatch, "--mode", "payload", "--transactions", "NC0,MAM,CM1,EMU,UCC", "--count", "25",
         "--seed", "2", "--out", str(out))
    body = json.loads((out / "batch_request.json").read_text())
    assert body["items"] == _key(out)
    with TestClient(_make_app(tmp_path / "core")) as c:
        resp = c.post("/api/audit/identify-transactions", json=body).json()
    assert resp["summary"]["scored"] == 25 and resp["summary"]["right"] == 25


def test_record_mode_writes_no_batch_request(monkeypatch, tmp_path):
    _run(monkeypatch, "--mode", "record", "--count", "5", "--customers", "3", "--out", str(tmp_path))
    assert not (tmp_path / "batch_request.json").exists()


def test_refuses_to_overwrite_without_the_flag(monkeypatch, tmp_path):
    args = ("--mode", "payload", "--count", "2", "--out", str(tmp_path))
    _run(monkeypatch, *args)
    with pytest.raises(SystemExit):
        _run(monkeypatch, *args)
    _run(monkeypatch, *args, "--overwrite")


def test_rejects_unknown_transaction_codes(monkeypatch, tmp_path):
    with pytest.raises(SystemExit):
        _run(monkeypatch, "--mode", "record", "--transactions", "XYZ", "--out", str(tmp_path))
