"""Audit-record classification endpoints — submit raw audit bytes, get their type back.

POST /api/audit/classify              one record   -> audit record type, dataset, change type
POST /api/audit/classify-transaction  BTR..ETR     -> definitive CREATE / MODIFY / DELETE events
POST /api/audit/diff-transaction      BTR..ETR     -> before/after byte diff + KB expected change-set
POST /api/audit/sniff                 one record   -> envelope + record-shape guess + encoding segmentation
GET  /api/audit/sample-records        hex of recent records from this core's audit files, to try the above

Records use the mock layout in docs/DMSII_SPEC.md §4.4–4.6 (a decision, not the verified
real format). Parsing and decoding reuse the datastream reader, assembler and decoder.
"""
import csv
import struct
from functools import lru_cache
from pathlib import Path
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from shared.dmsii.constants import (
    AuditRecordType, DatasetID,
    MEMBER_RECORD_SIZE, SHARE_RECORD_SIZE, LOAN_RECORD_SIZE, TRANSACTION_RECORD_SIZE,
)
from datastream.app.assembler import TransactionAssembler
from datastream.app.decoder import decode_image
from datastream.app.audit_format import ParsedRecord, audit_file_name, parse_record
from datastream.app.schema import AuditSchemaConfig

# docs/fis_reference lives at the repo root: core/app/api/<this> -> parents[3]
_KB_DIR = Path(__file__).resolve().parents[3] / "docs" / "fis_reference"

router = APIRouter()

_DESCRIPTIONS = {
    "BTR": "Begin Transaction",
    "ETR": "End Transaction",
    "BIO": "Before Image (record as it was before the change)",
    "DSM": "Data Set Modification (record after the change)",
    "DSD": "Data Set Descriptor",
    "DSC": "Data Set Change",
    "CCD": "Control Checkpoint",
    "LGRR": "Logical Group Record",
    "STRDC": "Structure Data Change",
    "QP": "Quiet Point (no transaction open)",
}
# What a single image implies on its own; the full answer needs the rest of its transaction.
_CHANGE_FROM_ONE = {
    "DSM": ("CREATE or MODIFY", "An after image. MODIFY if the same transaction also has a BIO for "
            "this dataset and address, otherwise CREATE. Use /api/audit/classify-transaction."),
    "BIO": ("MODIFY or DELETE", "A before image. MODIFY if the same transaction also has a DSM for "
            "this dataset and address, otherwise DELETE. Use /api/audit/classify-transaction."),
}
_LAYOUT = "mock layout, docs/DMSII_SPEC.md §4.6 (not verified against real Miser audit files)"


class RecordIn(BaseModel):
    record_hex: str = Field(description="One audit record, including its 10-byte header, as hex")
    txn_tagged_images: bool = False


class TransactionIn(BaseModel):
    records_hex: list[str] = Field(description="Audit records in stream order, BTR through ETR")
    txn_tagged_images: bool = False


def _bytes(hex_text: str) -> bytes:
    try:
        return bytes.fromhex("".join(hex_text.split()))
    except ValueError:
        raise HTTPException(422, "record is not valid hex")


def _parse(raw: bytes, schema: AuditSchemaConfig) -> ParsedRecord:
    if len(raw) < schema.record_header_size:
        raise HTTPException(422, f"record is {len(raw)} bytes; the header alone is {schema.record_header_size}")
    declared = struct.unpack(">H", raw[1:3])[0]
    if declared != len(raw):
        raise HTTPException(422, f"record header says {declared} bytes but {len(raw)} were sent")
    rec = parse_record(raw, schema=schema)
    if rec is None or rec.rtype is None:
        raise HTTPException(422, f"unknown audit record type code 0x{raw[0]:02X}, or payload too short")
    return rec


def _dataset_name(dataset_id: int, schema: AuditSchemaConfig) -> str:
    name = schema.dataset_name(dataset_id)
    if name:
        return name
    try:
        return DatasetID(dataset_id).name
    except ValueError:
        return f"UNKNOWN({dataset_id})"


def _classify(raw: bytes, schema: AuditSchemaConfig) -> dict:
    rec = _parse(raw, schema)
    kind = rec.rtype.name
    out = {
        "audit_record_type": kind,
        "audit_record_type_code": int(rec.rtype),
        "description": _DESCRIPTIONS.get(kind, ""),
        "length": len(raw),
        "timestamp_unix": rec.timestamp,
        "dataset": None,
        "dataset_id": None,
        "record_addr": None,
        "change_type": None,
        "change_type_note": "Transaction or control record; it carries no data change.",
        "layout": _LAYOUT,
    }
    if rec.rtype in (AuditRecordType.BTR, AuditRecordType.ETR):
        out.update(txn_id=int(rec.txn_id), process_id=rec.process_id)
    elif rec.rtype == AuditRecordType.QP:
        out.update(absn=int(rec.absn), pending_txns=rec.pending_txns)
    elif rec.rtype in (AuditRecordType.BIO, AuditRecordType.DSM):
        change, note = _CHANGE_FROM_ONE[kind]
        out.update(
            dataset=_dataset_name(rec.dataset_id, schema), dataset_id=rec.dataset_id,
            record_addr=rec.record_addr, change_type=change, change_type_note=note,
            image_bytes=len(rec.image_bytes or b""),
            fields=decode_image(rec.dataset_id, rec.image_bytes, schema=schema),
        )
        if rec.txn_id is not None:
            out["txn_id"] = int(rec.txn_id)
    return out


@router.post("/api/audit/classify")
async def classify_record(body: RecordIn):
    schema = AuditSchemaConfig(txn_tagged_images=body.txn_tagged_images)
    return _classify(_bytes(body.record_hex), schema)


@router.post("/api/audit/classify-transaction")
async def classify_transaction(body: TransactionIn):
    schema = AuditSchemaConfig(txn_tagged_images=body.txn_tagged_images)
    assembler = TransactionAssembler(schema=schema)
    records = []
    for n, hex_text in enumerate(body.records_hex):
        try:
            records.append(_classify(_bytes(hex_text), schema))
            assembler.process(_parse(_bytes(hex_text), schema), afn=0, block_start=0)
        except HTTPException as exc:
            raise HTTPException(exc.status_code, f"record {n}: {exc.detail}")
    events = [e.to_dict() for e in assembler.drain_pending()]
    kinds = [r["audit_record_type"] for r in records]
    note = None
    if not events:
        note = ("No complete transaction found. Send every record from BTR through ETR."
                if "ETR" not in kinds or "BTR" not in kinds else "The transaction changed no records.")
    return {
        "records": [{k: r[k] for k in ("audit_record_type", "dataset", "record_addr", "change_type")} for r in records],
        "events": [{k: e[k] for k in ("operation", "dataset", "dataset_id", "record_addr", "before", "after")}
                   for e in events],
        "note": note,
        "layout": _LAYOUT,
    }


def _ebcdic(raw: bytes) -> str:
    """Render bytes as EBCDIC (cp037) text, non-printables shown as '.'."""
    return "".join(c if c.isprintable() else "." for c in raw.decode("cp037", errors="replace"))


def _diff_ranges(before: bytes, after: bytes) -> list[dict]:
    """Contiguous byte ranges where before and after differ (each padded to the longer)."""
    n = max(len(before), len(after))
    b = before.ljust(n, b"\x00")
    a = after.ljust(n, b"\x00")
    ranges, i = [], 0
    while i < n:
        if b[i] == a[i]:
            i += 1
            continue
        j = i
        while j < n and b[j] != a[j]:
            j += 1
        ranges.append({
            "offset": i, "length": j - i,
            "before_hex": b[i:j].hex().upper(), "after_hex": a[i:j].hex().upper(),
            "before_text": _ebcdic(b[i:j]), "after_text": _ebcdic(a[i:j]),
        })
        i = j
    return ranges


@lru_cache(maxsize=1)
def _kb_transaction_fields() -> list[dict]:
    path = _KB_DIR / "transaction_fields.csv"
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _kb_expected(txn_code: str) -> list[dict]:
    """Fields the KB says this transaction changes (the answer key for the diff)."""
    out, seen = [], set()
    for row in _kb_transaction_fields():
        if row.get("code") != txn_code or not row.get("db_fields"):
            continue
        for name in (p.strip() for p in row["db_fields"].split(";") if p.strip()):
            if name in seen:
                continue
            seen.add(name)
            out.append({
                "field": name, "size_digits": row.get("size", ""), "type": row.get("type", ""),
                "requirement": row.get("requirement", ""),
                "side_effect": "system" in (row.get("requirement") or "").lower(),
            })
    return out


class DiffIn(BaseModel):
    records_hex: list[str] = Field(description="Audit records in stream order, BTR through ETR")
    txn_code: Optional[str] = Field(default=None, description="RCIF transaction code (e.g. MAM) for the KB answer key")
    txn_tagged_images: bool = False


@router.post("/api/audit/diff-transaction")
async def diff_transaction(body: DiffIn):
    """Diff the before/after images in a transaction and show what fields the KB expected to change.

    This tests the differential reverse-engineering idea: the changed byte ranges should line up
    with the fields the KB says the transaction touches. The envelope (parsing bytes into
    before/after images via `_parse`) is the only mock-specific layer — swap it for a real parser
    when a real audit sample arrives and everything below stays the same.
    """
    schema = AuditSchemaConfig(txn_tagged_images=body.txn_tagged_images)
    before: dict[tuple, bytes] = {}
    after: dict[tuple, bytes] = {}
    for n, hex_text in enumerate(body.records_hex):
        try:
            rec = _parse(_bytes(hex_text), schema)
        except HTTPException as exc:
            raise HTTPException(exc.status_code, f"record {n}: {exc.detail}")
        if rec.rtype == AuditRecordType.BIO:
            before[(rec.dataset_id, rec.record_addr)] = rec.image_bytes or b""
        elif rec.rtype == AuditRecordType.DSM:
            after[(rec.dataset_id, rec.record_addr)] = rec.image_bytes or b""

    images = []
    for key in sorted(set(before) | set(after)):
        dataset_id, record_addr = key
        b, a = before.get(key), after.get(key)
        change = "MODIFY" if b is not None and a is not None else ("CREATE" if a is not None else "DELETE")
        entry = {
            "dataset": _dataset_name(dataset_id, schema), "dataset_id": dataset_id,
            "record_addr": record_addr, "change_type": change,
        }
        if change == "MODIFY":
            entry["changed_ranges"] = _diff_ranges(b, a)
        else:  # single image: nothing to diff against, show the whole record image
            img = a if a is not None else b
            entry["image_hex"] = img.hex().upper()
            entry["image_text"] = _ebcdic(img)
            entry["note"] = "Single image (no before/after pair); showing the full record, not a diff."
        images.append(entry)

    expected = _kb_expected(body.txn_code) if body.txn_code else None
    return {
        "images": images,
        "kb_expected": expected,
        "kb_note": (None if expected is not None else
                    "Pass txn_code (e.g. \"MAM\") to see the KB's expected change-set beside the diff."),
        "layout": _LAYOUT,
        "theory_note": "Changed ranges should correspond to the KB's expected fields. Matching them "
                       "by size/known value is how you'd locate real field offsets from a real sample.",
    }


# ── Pattern sniffer ───────────────────────────────────────────────────────────
# Classifies payload bytes by how they're *encoded*, without any field layout.
# This is a reverse-engineering aid: it finds where encodings change, not where
# fields begin and end. Same behaviour on a real sample as on the mock.

# Known mock record shapes (image length only — a strong discriminator because
# the mock's records are fixed-length). Mock-derived; label as such in output.
_REFERENCE_SHAPES = [
    ("CFM (member)", MEMBER_RECORD_SIZE, DatasetID.CFM),
    ("SAVINGS", SHARE_RECORD_SIZE, DatasetID.SAVINGS),
    ("LOAN", LOAN_RECORD_SIZE, DatasetID.LOAN),
    ("SAVINGS_HIST", TRANSACTION_RECORD_SIZE, DatasetID.SAVINGS_HIST),
    ("LOAN_HIST", TRANSACTION_RECORD_SIZE, DatasetID.LOAN_HIST),
]


def _byte_class(byte: int) -> str:
    """Coarse encoding class of one byte: text / space / zero / bcd / sign / other."""
    if byte == 0x40:
        return "space"
    if byte == 0x00:
        return "zero"
    if byte.to_bytes(1, "big").decode("cp037").isalnum():
        return "text"
    hi, lo = byte >> 4, byte & 0xF
    if hi <= 9 and lo <= 9:
        return "bcd"
    if (hi in (0xC, 0xD, 0xF) and lo <= 9) or (lo in (0xC, 0xD, 0xF) and hi <= 9):
        return "sign"  # packed-decimal sign nibble (mock uses sign-leftmost)
    return "other"


def _coarse(cls: str) -> str:
    if cls in ("text", "space"):
        return "text"
    if cls in ("bcd", "sign", "zero"):
        return "num"
    return "other"


def _packed_digits(raw: bytes) -> str:
    """All nibbles as digits, dropping a leading sign nibble (C/D/F)."""
    nibbles = []
    for b in raw:
        nibbles += [b >> 4, b & 0xF]
    if nibbles and nibbles[0] in (0xC, 0xD, 0xF):
        nibbles = nibbles[1:]
    return "".join(str(n) for n in nibbles if n <= 9)


_SIGNS = (0xC, 0xD, 0xF)


def _is_digit_byte(b: int) -> bool:
    return (b >> 4) <= 9 and (b & 0xF) <= 9


def _is_text_byte(b: int) -> bool:
    return b == 0x40 or bytes([b]).decode("cp037").isalnum()


def _trailing_pointer_start(p: bytes) -> int:
    """Start of a trailing block of 6-byte words that look like set pointers (first 3 bytes zero)."""
    start = len(p)
    if len(p) % 6:
        return start
    while start >= 6 and p[start - 6:start - 3] == b"\x00\x00\x00":
        start -= 6
    return start


def _sniff_segments(payload: bytes, sign: str = "left") -> list[dict]:
    """Segment the payload by encoding pattern, packed-decimal aware.

    sign="left": a packed number starts with a sign nibble (C/D/F) then digit nibbles (mock / DMSII).
    sign="right": digit bytes end with a byte whose low nibble is the sign (IBM-style).
    A new sign nibble always starts a new number, which separates adjacent numeric fields.
    """
    segs: list[dict] = []
    ptr = _trailing_pointer_start(payload)

    def add(a: int, b: int, guess: str, conf: str, **kw) -> None:
        segs.append({"offset": a, "length": b - a, "hex": payload[a:b].hex().upper(),
                     "guess": guess, "confidence": conf, **kw})

    def packed(a: int, b: int) -> None:
        digits = _packed_digits(payload[a:b]) if sign == "left" else \
            "".join(str(n) for x in payload[a:b] for n in (x >> 4, x & 0xF) if n <= 9)
        sign_nib = payload[a] >> 4 if sign == "left" else payload[b - 1] & 0xF
        value = ("-" if sign_nib == 0xD else "") + (digits.lstrip("0") or "0")
        kw = {"note": "over 12 bytes; likely several adjacent unsigned fields"} if b - a > 12 else {}
        if sign == "left" and digits.endswith("0") and len(digits) > 1:
            # An even-digit NUMERIC(n) leaves one spare nibble; it may be trailing padding.
            kw["preview_if_last_nibble_is_pad"] = ("-" if sign_nib == 0xD else "") + (digits[:-1].lstrip("0") or "0")
        add(a, b, "packed_number", "high" if b - a >= 3 else "medium", preview=value, **kw)

    def text_end(a: int) -> int:
        j = a
        while j < ptr and _is_text_byte(payload[j]) and not (
                sign == "left" and j > a and (payload[j] >> 4) in _SIGNS and j + 1 < ptr
                and _is_digit_byte(payload[j + 1]) and payload[j + 1] != 0x40):
            j += 1
        return j

    i = 0
    while i < ptr:
        b = payload[i]
        if sign == "left" and (b >> 4) in _SIGNS and (b & 0xF) <= 9:
            j = i + 1
            while j < ptr and _is_digit_byte(payload[j]):
                j += 1
            t = text_end(i)
            if sum(1 for x in payload[i:t] if x != 0x40) >= 2 and t - i >= j - i:
                j = t  # letters like N (D5) and G (C7) also look like sign bytes; prefer the text reading
                add(i, j, "ebcdic_text", "high", preview=payload[i:j].decode("cp037").rstrip())
                i = j
                continue
            if j - i == 1 and _is_text_byte(b):
                ch = bytes([b]).decode("cp037")
                add(i, j, "ambiguous", "low", preview=ch,
                    note=f"EBCDIC '{ch}' or 1-byte packed {'-' if b >> 4 == 0xD else '+'}{b & 0xF}")
            else:
                packed(i, j)
            i = j
            continue
        if _is_digit_byte(b):
            j = i
            while j < ptr and _is_digit_byte(payload[j]):
                j += 1
            if sign == "right" and j < ptr and (payload[j] & 0xF) in _SIGNS and (payload[j] >> 4) <= 9:
                packed(i, j + 1)
                i = j + 1
                continue
            if set(payload[i:j]) == {0}:
                add(i, j, "zero_run", "medium", note="empty field(s), zero value, or null data")
            else:
                add(i, j, "unsigned_digits", "medium", preview=payload[i:j].hex().upper(),
                    note="unsigned BCD, or a binary value (e.g. a date) whose bytes happen to look like digits")
            i = j
            continue
        if _is_text_byte(b):
            j = max(text_end(i), i + 1)
            run = payload[i:j]
            if set(run) == {0x40}:
                add(i, j, "filler_space", "high")
            else:
                alnum = sum(1 for x in run if x != 0x40)
                add(i, j, "ebcdic_text", "high" if alnum >= 2 else "low", preview=run.decode("cp037").rstrip())
            i = j
            continue
        add(i, i + 1, "unknown", "low")
        i += 1

    for k in range(ptr, len(payload), 6):
        word = payload[k:k + 6]
        value = int.from_bytes(word, "big")
        add(k, k + 6, "pointer_candidate", "medium", preview=f"0x{value:X}",
            note="null pointer" if value == 0 else "6-byte word, small value: likely a record address")
    return segs


def _shape(payload: bytes) -> dict:
    """Classify the whole payload by its byte-signature against the mock shapes."""
    n = len(payload)
    classes = [_coarse(_byte_class(b)) for b in payload]
    profile = {
        "length": n,
        "text_bytes": classes.count("text"),
        "number_bytes": classes.count("num"),
        "other_bytes": classes.count("other"),
    }
    scored = []
    for name, size, ds in _REFERENCE_SHAPES:
        score = round(1 - min(1.0, abs(n - size) / max(size, n, 1)), 3)
        scored.append({"shape": name, "dataset_id": int(ds), "expected_length": size, "score": score})
    scored.sort(key=lambda s: s["score"], reverse=True)
    top = scored[0]["score"]
    ties = [s["shape"] for s in scored if s["score"] == top]
    best = {"shape": scored[0]["shape"], "score": top, "mock_derived": True}
    if len(ties) > 1:
        best["ambiguous_with"] = ties[1:]
        best["note"] = "equal-length mock records; byte-signature alone cannot separate them"
    return {"profile": profile, "best_match": best, "candidates": scored}


class SniffIn(BaseModel):
    record_hex: str = Field(description="One audit record, including its 10-byte header, as hex")
    txn_tagged_images: bool = False
    packed_sign: Literal["left", "right"] = Field(
        default="left", description="Where packed numbers keep their sign nibble: left (mock/DMSII) or right (IBM)")


@router.post("/api/audit/sniff")
async def sniff_record(body: SniffIn):
    """Use the known envelope to isolate the payload, then classify it by pattern.

    Returns the envelope (type + length), a mock-shape guess for the whole payload, and a
    per-run encoding segmentation. It uses NO field layout — only the envelope and byte
    patterns — so it behaves identically on a real sample. It finds where encodings change,
    not where fields begin/end; adjacency and boundary ambiguities are flagged, not hidden.
    """
    schema = AuditSchemaConfig(txn_tagged_images=body.txn_tagged_images)
    raw = _bytes(body.record_hex)
    rec = _parse(raw, schema)  # envelope only; raises 422 on unknown type / bad length

    envelope = {
        "audit_record_type": rec.rtype.name,
        "audit_record_type_code": int(rec.rtype),
        "length": len(raw),
        "layout": _LAYOUT,
    }
    if rec.rtype in (AuditRecordType.BIO, AuditRecordType.DSM):
        envelope.update(dataset_id=rec.dataset_id,
                        dataset=_dataset_name(rec.dataset_id, schema),
                        record_addr=rec.record_addr)
        payload = rec.image_bytes or b""
        payload_desc = "record image (dataset-id and record-addr stripped)"
    else:
        payload = raw[schema.record_header_size:]
        payload_desc = "record payload after the 10-byte header"

    return {
        "envelope": envelope,
        "payload_source": payload_desc,
        "payload_length": len(payload),
        "shape": _shape(payload),
        "segments": _sniff_segments(payload, sign=body.packed_sign),
        "note": "Encoding-pattern guesses only; no field layout is used. Boundaries between "
                "same-type fields and text/number ambiguities cannot be resolved without the DASDL.",
    }


@router.get("/api/audit/sample-records")
async def sample_records(request: Request, limit: int = 12, afn: Optional[int] = None):
    """Hex of the most recent records in this core's audit files, oldest first."""
    schema = AuditSchemaConfig()
    files = sorted(request.app.state.store.output_dir.glob("MISER_AUDIT_*"))
    if afn is not None:
        files = [f for f in files if f.name == audit_file_name(afn)]
    if not files:
        raise HTTPException(404, "no audit files yet; create or change a member first")
    data = files[-1].read_bytes()
    out: list[dict] = []
    for start in range(len(data) - len(data) % schema.block_size - schema.block_size, -1, -schema.block_size):
        area = data[start + schema.block_header_size: start + schema.block_size]
        block_records, pos = [], 0
        while pos + 3 <= len(area) and area[pos] != 0:
            length = struct.unpack(">H", area[pos + 1: pos + 3])[0]
            if length < schema.record_header_size or pos + length > len(area):
                break
            raw = area[pos: pos + length]
            kind = schema.parse_record_type(raw[0])
            block_records.append({"audit_record_type": kind, "block_offset": start,
                                  "record_hex": raw.hex().upper()})
            pos += length
        out[:0] = block_records
        if len(out) >= limit:
            break
    return {"file": files[-1].name, "records": out[-limit:]}
