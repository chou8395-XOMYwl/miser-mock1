"""Field-by-field difference between a record's before and after images, through a layout.

A field changed when its stored digits changed (not only its decoded value). Changed digits that no
field of the layout covers are reported as `unmapped` digit ranges: on real data that is the sign of a
missing or misplaced field in the layout.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from shared.dmsii.layout import LayoutField, RecordLayout
from shared.dmsii.record_decode import _digits, decode_record


@dataclass(frozen=True)
class FieldChange:
    field: str
    before: Any
    after: Any


@dataclass
class RecordDiff:
    op: str                                              # "create" | "modify" | "delete"
    changes: list[FieldChange]
    unmapped: list[tuple[int, int]] = field(default_factory=list)   # [start, end) in digits
    problems: list[str] = field(default_factory=list)


def _raw(image: Optional[bytes], f: LayoutField) -> Optional[list[int]]:
    if image is None or f.end > len(image) * 2:
        return None
    return _digits(image, f.offset, f.size)


def _ranges(positions: list[int]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for p in positions:
        if out and out[-1][1] == p:
            out[-1] = (out[-1][0], p + 1)
        else:
            out.append((p, p + 1))
    return out


def diff_records(before: Optional[bytes], after: Optional[bytes], layout: RecordLayout) -> RecordDiff:
    if before is None and after is None:
        raise ValueError("need a before image, an after image, or both")
    op = "create" if before is None else "delete" if after is None else "modify"
    b = decode_record(before, layout) if before is not None else None
    a = decode_record(after, layout) if after is not None else None
    problems = [f"before: {p}" for p in (b.problems if b else [])] + [f"after: {p}" for p in (a.problems if a else [])]

    present = {f.name for rec in (b, a) if rec for f in layout.fields_for(rec.record_type)}
    fields = [f for f in layout.fields if f.name in present]
    changes = []
    for f in fields:
        bv = b.values.get(f.name) if b else None
        av = a.values.get(f.name) if a else None
        if op == "modify" and _raw(before, f) == _raw(after, f):
            continue
        changes.append(FieldChange(f.name, bv, av))

    unmapped: list[tuple[int, int]] = []
    if op == "modify":
        covered = {d for f in fields for d in range(f.offset, f.end)}
        n = min(len(before), len(after)) * 2
        changed = [d for d in range(n) if d not in covered and _digits(before, d, 1) != _digits(after, d, 1)]
        if len(before) != len(after):
            problems.append(f"before is {len(before)} bytes, after is {len(after)}")
        unmapped = _ranges(changed)
    return RecordDiff(op=op, changes=changes, unmapped=unmapped, problems=problems)
