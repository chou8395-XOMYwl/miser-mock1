"""Learned decode schemas — infer a record layout from many samples, save it, decode with it.

POST /api/audit/profile         many records (or this core's audit files) -> inferred schema, optionally saved
GET  /api/audit/schemas         names of saved schemas
GET  /api/audit/schemas/{name}  one saved schema
POST /api/audit/decode          one record + a schema (by name or inline) -> decoded fields

Only the envelope (record type, length, dataset id, record address) uses the mock layout.
Payload layouts are learned from the data, so each audit source can have its own schema.
"""
import json
import re
import struct
from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.audit_classify_routes import _bytes, _dataset_name, _parse, _LAYOUT
from app.audit_inference import decode_with_schema, find_group, infer_schema
from datastream.app.audit_format import parse_record
from datastream.app.schema import AuditSchemaConfig
from shared.dmsii.constants import AuditRecordType

router = APIRouter()
_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_IMAGES = (AuditRecordType.BIO, AuditRecordType.DSM)


def _schema_dir(request: Request):
    path = request.app.state.store.output_dir.parent / "schemas"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _schema_path(request: Request, name: str):
    if not _NAME.match(name):
        raise HTTPException(422, "schema name may only use letters, digits, '-' and '_' (max 64)")
    return _schema_dir(request) / f"{name}.json"


def _images_from_files(request: Request, schema: AuditSchemaConfig) -> list[tuple[int, bytes]]:
    out = []
    for f in sorted(request.app.state.store.output_dir.glob("MISER_AUDIT_*")):
        data = f.read_bytes()
        for start in range(0, len(data) - schema.block_size + 1, schema.block_size):
            area = data[start + schema.block_header_size:start + schema.block_size]
            pos = 0
            while pos + 3 <= len(area) and area[pos]:
                n = struct.unpack(">H", area[pos + 1:pos + 3])[0]
                if n < schema.record_header_size or pos + n > len(area):
                    break
                rec = parse_record(area[pos:pos + n], schema=schema)
                if rec and rec.rtype in _IMAGES:
                    out.append((rec.dataset_id, rec.image_bytes))
                pos += n
    return out


class ProfileIn(BaseModel):
    records_hex: Optional[list[str]] = Field(
        default=None, description="Audit records as hex. Omit to learn from this core's audit files.")
    save_as: Optional[str] = Field(default=None, description="Save the schema under this name")
    txn_tagged_images: bool = False


class DecodeIn(BaseModel):
    record_hex: str
    schema_name: Optional[str] = None
    decode_schema: Optional[dict] = Field(default=None, description="Inline schema (as returned by /profile)")
    txn_tagged_images: bool = False


@router.post("/api/audit/profile")
async def profile(request: Request, body: ProfileIn):
    env = AuditSchemaConfig(txn_tagged_images=body.txn_tagged_images)
    if body.records_hex is None:
        images = _images_from_files(request, env)
    else:
        images = []
        for n, hex_text in enumerate(body.records_hex):
            try:
                rec = _parse(_bytes(hex_text), env)
            except HTTPException as exc:
                raise HTTPException(exc.status_code, f"record {n}: {exc.detail}")
            if rec.rtype in _IMAGES:
                images.append((rec.dataset_id, rec.image_bytes))
    if not images:
        raise HTTPException(404, "no before/after images found to learn from")
    schema = infer_schema(images)
    for g in schema["groups"]:
        g["dataset"] = _dataset_name(g["dataset_id"], env)
    schema["envelope_layout"] = _LAYOUT
    if body.save_as:
        _schema_path(request, body.save_as).write_text(json.dumps(schema, indent=2), encoding="utf-8")
        schema["saved_as"] = body.save_as
    return schema


@router.get("/api/audit/schemas")
async def list_schemas(request: Request):
    return {"schemas": sorted(p.stem for p in _schema_dir(request).glob("*.json"))}


@router.get("/api/audit/schemas/{name}")
async def get_schema(request: Request, name: str):
    path = _schema_path(request, name)
    if not path.exists():
        raise HTTPException(404, f"no schema named {name}")
    return json.loads(path.read_text(encoding="utf-8"))


@router.post("/api/audit/decode")
async def decode(request: Request, body: DecodeIn):
    if (body.schema_name is None) == (body.decode_schema is None):
        raise HTTPException(422, "pass exactly one of schema_name or decode_schema")
    schema = body.decode_schema or await get_schema(request, body.schema_name)
    env = AuditSchemaConfig(txn_tagged_images=body.txn_tagged_images)
    rec = _parse(_bytes(body.record_hex), env)
    if rec.rtype not in _IMAGES:
        raise HTTPException(422, f"{rec.rtype.name} records carry no record image to decode")
    img = rec.image_bytes or b""
    group = find_group(schema, rec.dataset_id, len(img))
    if group is None:
        raise HTTPException(404, f"schema has no layout for dataset {rec.dataset_id} with {len(img)}-byte images")
    return {
        "audit_record_type": rec.rtype.name,
        "dataset": _dataset_name(rec.dataset_id, env),
        "record_addr": rec.record_addr,
        "fields": decode_with_schema(img, group["fields"]),
        "layout": group["fields"],
    }
