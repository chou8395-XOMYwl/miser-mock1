"""Identify the RCIF transaction behind an audit record from its payload's screen-field shape.

POST /api/audit/identify-transaction        one record -> ranked candidate transactions
POST /api/audit/identify-transactions       many records (e.g. answer_key.jsonl lines) -> results + accuracy
GET  /api/audit/transaction-templates       every template: key, name, payload length
GET  /api/audit/transaction-templates/{key} one template with each field's offset and width

The envelope (record type, length, dataset id, address) is read with the fixed mock layout.
The payload is matched against each transaction's screen inputs in index order — see the
assumption in app/txn_templates.py. Nothing is decoded.
"""
from collections import Counter
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.api.audit_classify_routes import _bytes, _parse
from app.txn_templates import identify, load_templates
from datastream.app.schema import AuditSchemaConfig
from shared.dmsii.constants import AuditRecordType

router = APIRouter()
Encoding = Literal["zoned", "packed_left", "packed_right"]
_NON_PAYLOAD = {int(AuditRecordType.BTR), int(AuditRecordType.ETR), int(AuditRecordType.QP)}


class Options(BaseModel):
    number_encoding: Literal["auto", "zoned", "packed_left", "packed_right"] = Field(
        default="auto", description="How numeric screen inputs are stored; auto tries all three")
    include_system_filled: bool = Field(default=True, description="Count system-filled screen fields in the payload")
    padding: Literal["word", "any", "none"] = Field(
        default="word", description="word: shorter screen allowed if padded with 00/40 to the next 6-byte word; "
                                    "any: any trailing 00/40 padding; none: exact length only")
    top: int = Field(default=5, ge=1, le=71)
    txn_tagged_images: bool = False


class IdentifyIn(Options):
    record_hex: str = Field(description="One audit record, including its 10-byte header, as hex")


class BatchItem(BaseModel):
    record_hex: Optional[str] = Field(default=None, description="The record carrying the payload")
    records_hex: Optional[list[str]] = Field(default=None, description="A whole BTR..ETR group; the payload record is picked")
    expected: Optional[str] = Field(default=None, description="True template key or code, to score accuracy")
    template_key: Optional[str] = None
    code: Optional[str] = None


class BatchIn(Options):
    items: list[BatchItem] = Field(description="Records to identify; answer_key.jsonl lines can be sent as-is",
                                   max_length=5000)


def _identify_hex(record_hex: str, opts: Options) -> dict:
    env = AuditSchemaConfig(txn_tagged_images=opts.txn_tagged_images)
    raw = _bytes(record_hex)
    rec = _parse(raw, env)
    if int(rec.rtype) in _NON_PAYLOAD:
        raise HTTPException(422, f"{rec.rtype.name} is a control record with no transaction payload; "
                                 "send the record that carries the payload (e.g. the DSM)")
    if rec.rtype in (AuditRecordType.BIO, AuditRecordType.DSM):
        payload, where = rec.image_bytes or b"", "record image after dataset id and address"
    else:
        payload, where = raw[env.record_header_size:], "bytes after the 10-byte header"
    result = identify(payload, opts.number_encoding, opts.include_system_filled, opts.padding, opts.top)
    if not result["candidates"]:
        result["note"] = "no transaction template fits this payload length"
    return {"audit_record_type": rec.rtype.name, "payload_source": where, **result}


@router.post("/api/audit/identify-transaction")
async def identify_transaction(body: IdentifyIn):
    return _identify_hex(body.record_hex, body)


def _pick_record(item: BatchItem) -> str:
    if item.record_hex:
        return item.record_hex
    for h in item.records_hex or []:
        h = "".join(h.split())
        try:
            rtype = int(h[:2], 16)
        except ValueError:
            raise HTTPException(422, "records_hex contains a value that is not hex")
        if rtype not in _NON_PAYLOAD:
            return h
    raise HTTPException(422, "item has no record_hex and no payload record (BIO/DSM) in records_hex")


@router.post("/api/audit/identify-transactions")
async def identify_transactions(body: BatchIn):
    results, outcomes, confusions, by_conf = [], Counter(), Counter(), Counter()
    for i, item in enumerate(body.items):
        try:
            r = _identify_hex(_pick_record(item), body)
        except HTTPException as exc:
            raise HTTPException(exc.status_code, f"item {i}: {exc.detail}")
        top = r["candidates"][0] if r["candidates"] else None
        expected = item.expected or item.template_key or item.code
        row = {"item": i, "top": top and top["key"], "code": top and top["code"], "confidence": r["confidence"],
               "detected_number_encoding": r["detected_number_encoding"],
               "indistinguishable_from": top["indistinguishable_from"] if top else []}
        if expected:
            if top is None:
                outcome = "none"
            elif expected in (top["key"], top["code"]) and not top["indistinguishable_from"]:
                outcome = "right"
            elif expected in (top["key"], top["code"]) or expected in top["indistinguishable_from"] or any(
                    expected == k.split("@")[0] for k in top["indistinguishable_from"]):
                outcome = "tie"
            else:
                outcome = "wrong"
                confusions[f"{expected} -> {top['key']}"] += 1
            row.update(expected=expected, outcome=outcome)
            outcomes[outcome] += 1
            by_conf[f"{r['confidence']}:{outcome}"] += 1
        results.append(row)
    scored = sum(outcomes.values())
    summary = None if not scored else {
        "scored": scored, **{k: outcomes[k] for k in ("right", "tie", "wrong", "none")},
        "right_or_tie": round((outcomes["right"] + outcomes["tie"]) / scored, 3),
        "by_confidence": dict(by_conf), "confusions": dict(confusions.most_common(10)),
    }
    return {"count": len(results), "summary": summary, "results": results}


@router.get("/api/audit/transaction-templates")
async def list_templates(number_encoding: Encoding = "zoned"):
    return {"number_encoding": number_encoding, "templates": [
        {"key": t.key, "code": t.code, "name": t.name, "txn_type": t.txn_type, "length": t.length,
         "fields": len(t.fields)} for t in load_templates(number_encoding)]}


@router.get("/api/audit/transaction-templates/{key}")
async def get_template(key: str, number_encoding: Encoding = "zoned"):
    for t in load_templates(number_encoding):
        if t.key == key:
            return t.public()
    raise HTTPException(404, f"no transaction template {key}")
