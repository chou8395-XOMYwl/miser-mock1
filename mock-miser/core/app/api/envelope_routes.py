"""Blind envelope inference over raw audit bytes (datastream/app/envelope_inference.py).

POST /api/audit/envelope/analyze      multipart upload of a binary audit file
POST /api/audit/envelope/analyze-hex  JSON body with the same bytes written as hex text

Both return the inference result, its text report, and what was received. Nothing is stored.
See docs/ENVELOPE_INFERENCE.md for what the result means.
"""
import re
from typing import Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field

from datastream.app.envelope_inference import format_report, infer_envelope

router = APIRouter()

MAX_BYTES = 64 * 1024 * 1024
_HEX_NOISE = re.compile(r"0[xX]|[\s:,_-]")
_BLOCK_SIZE_HELP = "Block size in bytes. Leave empty to infer it from the bytes (analysis.block_size_source says how)."


class HexAnalysisRequest(BaseModel):
    hex_data: str = Field(..., description="Audit bytes as hex. Whitespace, 0x prefixes and : , _ - separators are ignored.")
    block_size: Optional[int] = Field(None, ge=64, le=MAX_BYTES, description=_BLOCK_SIZE_HELP)
    known_text: list[str] = Field(default_factory=list, description="Text expected inside some records, e.g. a test member's name.")


def _analyze(data: bytes, block_size: Optional[int], known_text: list[str], source: dict) -> dict:
    if not data:
        raise HTTPException(400, "no bytes received")
    known = [t.strip() for t in known_text if t.strip()] or None
    result = infer_envelope(data, block_size=block_size, known_text=known)
    return {
        "input": {**source, "bytes": len(data), "block_size": block_size, "known_text": known or []},
        "found_boundaries": "boundary_rule" in result,
        "report": format_report(result),
        "analysis": result,
    }


@router.post("/api/audit/envelope/analyze")
def analyze_upload(file: UploadFile = File(..., description="Binary audit file, e.g. MISER_AUDIT_0001"),
                   block_size: Optional[int] = Form(None, description=_BLOCK_SIZE_HELP),
                   known_text: str = Form("", description="Comma-separated text expected inside some records, "
                                                          "e.g. SMITH, 1 MAIN ST. Leave empty for none.")):
    if block_size is not None and not 64 <= block_size <= MAX_BYTES:
        raise HTTPException(422, f"block_size must be between 64 and {MAX_BYTES}")
    data = file.file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(413, f"file larger than {MAX_BYTES // (1024 * 1024)} MB")
    return _analyze(data, block_size, known_text.split(","), {"file_name": file.filename})


@router.post("/api/audit/envelope/analyze-hex")
def analyze_hex(req: HexAnalysisRequest):
    cleaned = _HEX_NOISE.sub("", req.hex_data)
    if len(cleaned) > 2 * MAX_BYTES:
        raise HTTPException(413, f"more than {MAX_BYTES // (1024 * 1024)} MB of hex")
    if len(cleaned) % 2:
        raise HTTPException(400, "hex data has an odd number of digits")
    try:
        data = bytes.fromhex(cleaned)
    except ValueError:
        bad = next((c for c in cleaned if c not in "0123456789abcdefABCDEF"), "?")
        raise HTTPException(400, f"not hex: found {bad!r}")
    return _analyze(data, req.block_size, req.known_text, {"hex_digits": len(cleaned)})
