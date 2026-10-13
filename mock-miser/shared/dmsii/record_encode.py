"""Write values into a record image according to a layout: the inverse of record_decode.

Generic like the decoder (no dataset knowledge). Used to build records whose bytes follow the DASDL
rules exactly, for testing the decoder and diff against known values. Fields without a value are left
as zero digits (ALPHA as EBCDIC spaces).
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Optional

from shared.dmsii.encoding import encode_burroughs_real
from shared.dmsii.layout import LayoutField, RecordLayout

_DATE_FORMATS = {"date:YYYYMMDD": "%Y%m%d", "date:MMDDYYYY": "%m%d%Y", "date:YYMMDD": "%y%m%d",
                 "date:YYDDD": "%y%j", "date:YYYYDDD": "%Y%j"}


def _field_digits(f: LayoutField, value: Any, text_encoding: str = "cp037") -> list[int]:
    if f.interpret == "text:digits":
        value = int(value) if value else 0
    elif f.interpret:
        value = 0 if value is None else int(value.strftime(_DATE_FORMATS[f.interpret])) if isinstance(value, date) else value
    if f.type in ("ALPHA", "REAL", "BINARY", "BYTES"):
        n = f.size // 2
        if f.type == "ALPHA":
            raw = str(value or "").encode(text_encoding)[:n].ljust(n, " ".encode(text_encoding))
        elif f.type == "REAL":
            raw = encode_burroughs_real(float(value or 0))
        elif f.type == "BINARY":
            raw = int(value or 0).to_bytes(n, "big")
        else:
            raw = bytes.fromhex(value or "00" * n)
        return [d for b in raw for d in (b >> 4, b & 0x0F)]
    if f.type == "BOOLEAN":
        return [1 if value else 0]
    if f.type == "FIELD":
        return [int(c, 16) for c in f"{int(value or 0):0{f.size}X}"]
    scaled = int((Decimal(value or 0) * (10 ** f.scale)).to_integral_value())     # NUMBER
    width = f.size - (1 if f.signed else 0)
    text = f"{abs(scaled):0{width}d}"
    if len(text) > width:
        raise ValueError(f"{f.name}: {value} does not fit in {width} digits")
    digits = [int(c) for c in text]
    return ([0xD if scaled < 0 else 0xC] + digits) if f.signed else digits


def encode_record(values: dict[str, Any], layout: RecordLayout, record_type: Optional[int] = None) -> bytes:
    """Record image with `values` (by field name) placed where the layout says. With a record-type
    field, `record_type` (or its value in `values`) selects the variant."""
    if layout.record_type_field:
        record_type = values.get(layout.record_type_field, record_type)
        values = {**values, layout.record_type_field: record_type}
    unknown = set(values) - {f.name for f in layout.fields}
    if unknown:
        raise ValueError(f"not fields of {layout.dataset}: {sorted(unknown)}")
    digits = [0] * layout.record_size
    for f in layout.fields_for(record_type):
        digits[f.offset:f.end] = _field_digits(f, values.get(f.name), layout.text_encoding)
    if len(digits) % 2:
        digits.append(0)
    return bytes((digits[i] << 4) | digits[i + 1] for i in range(0, len(digits), 2))
