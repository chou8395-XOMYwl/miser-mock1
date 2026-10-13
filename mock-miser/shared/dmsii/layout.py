"""Record layout files: where each field of a dataset's record sits and how it is stored.

A layout is data, not code: the DASDL (or its compiler listing), the mock, or a hand-written file
produce one, and the decoder reads it. Positions and sizes are in 4-bit digits, the unit of the DASDL
compiler's STORE listing, so items that start mid-byte (packed numbers) are expressible.
See docs/LAYOUT_FORMAT.md.
"""
from __future__ import annotations

import codecs
import json
from dataclasses import asdict, dataclass, field
from dataclasses import fields as dataclass_fields
from pathlib import Path
from typing import Optional, Union

FORMAT = "dmsii-record-layout"
VERSION = 1
TYPES = {"ALPHA", "NUMBER", "REAL", "BOOLEAN", "FIELD", "BINARY", "BYTES"}
INTERPRETATIONS = {"date:YYYYMMDD", "date:MMDDYYYY", "date:YYMMDD", "date:YYDDD", "date:YYYYDDD",
                   "text:digits"}   # a number kept as text (IDs, phones): zero-padded, "" when zero
BYTE_ALIGNED = {"ALPHA", "REAL", "BINARY", "BYTES"}


class LayoutError(ValueError):
    """A layout file that cannot be used; `problems` lists every reason found."""

    def __init__(self, problems: list[str]):
        super().__init__("invalid layout: " + "; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class LayoutField:
    name: str
    type: str
    offset: int                      # digits from the start of the record
    size: int                        # digits
    signed: bool = False             # NUMBER: leftmost digit is the sign (D = negative)
    scale: int = 0                   # NUMBER: implied decimal places
    interpret: Optional[str] = None  # e.g. "date:YYYYMMDD" on a NUMBER or BINARY
    variant: Optional[int] = None    # variable-format records: applies only to this record type
    note: str = ""

    @property
    def end(self) -> int:
        return self.offset + self.size


@dataclass(frozen=True)
class RecordLayout:
    dataset: str
    record_size: int                         # digits
    fields: tuple[LayoutField, ...]
    source: str = ""
    record_type_field: Optional[str] = None  # field whose value selects a variant
    structure_number: Optional[int] = None
    extra: dict = field(default_factory=dict)
    text_encoding: str = "cp037"             # EBCDIC code page of ALPHA items (037 = US English)

    def field(self, name: str) -> LayoutField:
        return next(f for f in self.fields if f.name == name)

    def fields_for(self, record_type: Optional[int]) -> list[LayoutField]:
        """Fields present in a record of this type: the fixed part plus that variant's part."""
        return [f for f in self.fields if f.variant is None or f.variant == record_type]

    def to_dict(self) -> dict:
        defaults = {f.name: f.default for f in dataclass_fields(LayoutField)}
        return {"format": FORMAT, "version": VERSION, "dataset": self.dataset, "source": self.source,
                "record_size": self.record_size, "record_type_field": self.record_type_field,
                "structure_number": self.structure_number, "text_encoding": self.text_encoding, **self.extra,
                "fields": [{k: v for k, v in asdict(f).items() if k not in defaults or v != defaults[k]}
                           for f in self.fields]}


def _problems(d: dict) -> list[str]:
    out = []
    if d.get("format") != FORMAT:
        out.append(f"format must be {FORMAT!r}")
    if d.get("version") != VERSION:
        out.append(f"version must be {VERSION}")
    if not isinstance(d.get("dataset"), str) or not d.get("dataset"):
        out.append("dataset name is required")
    size = d.get("record_size")
    if not isinstance(size, int) or size <= 0:
        out.append("record_size (digits) must be a positive integer")
    try:
        codecs.lookup(d.get("text_encoding", "cp037"))
    except (LookupError, TypeError):
        out.append(f"text_encoding {d.get('text_encoding')!r} is not a known code page (e.g. cp037)")
    fields = d.get("fields")
    if not isinstance(fields, list) or not fields:
        return out + ["fields must be a non-empty list"]
    names = set()
    for i, f in enumerate(fields):
        where = f"field {i} ({f.get('name', '?')})"
        if f.get("name") in names:
            out.append(f"{where}: duplicate name")
        names.add(f.get("name"))
        t, off, n = f.get("type"), f.get("offset"), f.get("size")
        if t not in TYPES:
            out.append(f"{where}: type must be one of {sorted(TYPES)}")
        if not isinstance(off, int) or off < 0 or not isinstance(n, int) or n <= 0:
            out.append(f"{where}: offset and size must be integers (offset >= 0, size > 0), in digits")
            continue
        if isinstance(size, int) and off + n > size:
            out.append(f"{where}: ends at digit {off + n}, past record_size {size}")
        if t in BYTE_ALIGNED and (off % 2 or n % 2):
            out.append(f"{where}: {t} items start and end on byte boundaries (even digit offset and size)")
        if t == "REAL" and n != 12:
            out.append(f"{where}: REAL is one 48-bit word, 12 digits")
        if t == "BOOLEAN" and n != 1:
            out.append(f"{where}: BOOLEAN is one digit")
        if t == "NUMBER" and f.get("signed") and n < 2:
            out.append(f"{where}: a signed NUMBER needs a sign digit and at least one digit")
        if f.get("interpret") is not None and f["interpret"] not in INTERPRETATIONS:
            out.append(f"{where}: interpret must be one of {sorted(INTERPRETATIONS)}")
    rtf = d.get("record_type_field")
    if rtf is not None and rtf not in names:
        out.append(f"record_type_field {rtf!r} is not a field")
    ok = [f for f in fields if isinstance(f.get("offset"), int) and isinstance(f.get("size"), int)]
    ok.sort(key=lambda f: f["offset"])
    for a_i, a in enumerate(ok):                         # fields of different variants may overlap
        for b in ok[a_i + 1:]:
            if b["offset"] >= a["offset"] + a["size"]:
                break
            va, vb = a.get("variant"), b.get("variant")
            if va is None or vb is None or va == vb:
                out.append(f"fields {a.get('name')} and {b.get('name')} overlap")
    return out


def layout_from_dict(d: dict) -> RecordLayout:
    problems = _problems(d)
    if problems:
        raise LayoutError(problems)
    known = {"format", "version", "dataset", "source", "record_size", "record_type_field", "structure_number", "fields",
             "text_encoding"}
    fields = tuple(LayoutField(**{k: v for k, v in f.items() if k in LayoutField.__dataclass_fields__})
                   for f in d["fields"])
    return RecordLayout(dataset=d["dataset"], record_size=d["record_size"], fields=fields,
                        source=d.get("source", ""), record_type_field=d.get("record_type_field"),
                        structure_number=d.get("structure_number"), text_encoding=d.get("text_encoding", "cp037"),
                        extra={k: v for k, v in d.items() if k not in known})


def load_layout(path: Union[str, Path]) -> RecordLayout:
    return layout_from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


def save_layout(layout: RecordLayout, path: Union[str, Path]) -> None:
    Path(path).write_text(json.dumps(layout.to_dict(), indent=2) + "\n", encoding="utf-8")
