"""Decode a record image with a layout file (shared/dmsii/layout.py): bytes in, named values out.

Nothing here knows any dataset: every position, size and type comes from the layout. Values that
cannot be decoded (a non-digit in a NUMBER, an impossible date) become None with a problem noted,
so one bad field never hides the others.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Optional

from shared.dmsii.encoding import decode_burroughs_real
from shared.dmsii.layout import LayoutField, RecordLayout


@dataclass
class DecodedRecord:
    values: dict[str, Any]
    problems: list[str] = field(default_factory=list)
    record_type: Optional[int] = None


def _digits(image: bytes, offset: int, size: int) -> list[int]:
    """The `size` 4-bit digits starting at digit `offset` (high half of byte 0 is digit 0)."""
    out = []
    for d in range(offset, offset + size):
        byte = image[d // 2]
        out.append(byte >> 4 if d % 2 == 0 else byte & 0x0F)
    return out


def _bytes(image: bytes, f: LayoutField) -> bytes:
    return image[f.offset // 2:f.end // 2]


def _number(digits: list[int], f: LayoutField) -> Any:
    sign = 1
    if f.signed:
        sign, digits = (-1 if digits[0] == 0xD else 1), digits[1:]
    if any(d > 9 for d in digits):
        raise ValueError("non-decimal digit " + "".join(f"{d:X}" for d in digits))
    value = int("".join(map(str, digits)) or "0") * sign
    return Decimal(value).scaleb(-f.scale) if f.scale else value


_DATE_FORMATS = {"date:YYYYMMDD": ("%Y%m%d", 8), "date:MMDDYYYY": ("%m%d%Y", 8), "date:YYMMDD": ("%y%m%d", 6),
                 "date:YYDDD": ("%y%j", 5), "date:YYYYDDD": ("%Y%j", 7)}


def _interpret(value: Any, f: LayoutField) -> Any:
    if f.interpret == "text:digits":
        width = f.size - (1 if f.signed else 0)
        return str(value).zfill(width) if value else ""
    return _as_date(value, f.interpret)


def _as_date(value: Any, how: str) -> Optional[date]:
    if value in (0, None):
        return None                                    # an empty date is stored as zero
    fmt, width = _DATE_FORMATS[how]
    return datetime.strptime(str(int(value)).zfill(width), fmt).date()


def decode_field(image: bytes, f: LayoutField, text_encoding: str = "cp037") -> Any:
    """One field's value; raises ValueError when its bytes are not a valid value of its type."""
    if f.end > len(image) * 2:
        raise ValueError(f"image ends at digit {len(image) * 2}, field needs {f.end}")
    if f.type == "ALPHA":
        value: Any = _bytes(image, f).decode(text_encoding).rstrip()
    elif f.type == "NUMBER":
        value = _number(_digits(image, f.offset, f.size), f)
    elif f.type == "REAL":
        value = decode_burroughs_real(_bytes(image, f))
    elif f.type == "BOOLEAN":
        value = bool(_digits(image, f.offset, 1)[0] & 1)
    elif f.type == "FIELD":
        value = int("".join(f"{d:X}" for d in _digits(image, f.offset, f.size)), 16)
    elif f.type == "BINARY":
        value = int.from_bytes(_bytes(image, f), "big")
    else:                                              # BYTES
        value = _bytes(image, f).hex(" ").upper()
    return _interpret(value, f) if f.interpret else value


def json_values(values: dict[str, Any]) -> dict[str, Any]:
    """Values as plain JSON: Decimal -> float (events carry amounts as numbers), date -> ISO text."""
    return {k: float(v) if isinstance(v, Decimal) else v.isoformat() if isinstance(v, date) else v
            for k, v in values.items()}


def decode_record(image: bytes, layout: RecordLayout) -> DecodedRecord:
    """Every field of the layout that applies to this record (its variant, if variable-format)."""
    out = DecodedRecord(values={})
    if len(image) * 2 < layout.record_size:
        out.problems.append(f"image is {len(image)} bytes, layout expects {layout.record_size // 2}")
    record_type = None
    if layout.record_type_field:
        try:
            record_type = decode_field(image, layout.field(layout.record_type_field), layout.text_encoding)
        except ValueError as e:
            out.problems.append(f"{layout.record_type_field}: {e}")
    out.record_type = record_type
    for f in layout.fields_for(record_type):
        try:
            out.values[f.name] = decode_field(image, f, layout.text_encoding)
        except ValueError as e:
            out.values[f.name] = None
            out.problems.append(f"{f.name}: {e}")
    return out
