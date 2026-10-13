"""Compute a record-area layout from declared DASDL items, using the alignment rules of the DASDL
manual (8600 0213-423, Appendix C). Input is a list of declared items, not DASDL text (the parser
comes later). Output is a RecordLayout (shared/dmsii/layout.py).

Rules applied: record type first (digit-aligned); the first data item on a byte; ALPHA, REAL and
GROUP on bytes; NUMBER, BOOLEAN, FIELD on digits; data items in declaration order; a variable part
follows the fixed part's data. Links, sets and embedded structures are on disk only, not in the
record area, so they take no space here. COUNT, POPULATION and OCCURS are refused: their sizes are
not confirmed from the manual's examples.
"""
from __future__ import annotations

from typing import Optional

from shared.dmsii.layout import RecordLayout, layout_from_dict

ON_DISK_ONLY = {"LINK", "SET", "SUBSET", "DATASET"}
UNSUPPORTED = {"COUNT", "POPULATION"}


def _size(item: dict) -> tuple[int, bool]:
    """(digits, byte_aligned) for one item."""
    k = item["kind"]
    if k == "ALPHA":
        return 2 * item["length"], True
    if k == "REAL":
        return 12, True
    if k == "NUMBER":
        return item["digits"] + (1 if item.get("signed") else 0), False
    if k == "BOOLEAN":
        return 1, False
    if k == "FIELD":
        return -(-item["bits"] // 4), False
    if k == "RECORD_TYPE":
        return len(str(item["max"])), False
    raise ValueError(f"{item.get('name')}: kind {k!r} not supported")


def _place(items: list[dict], pos: int, first_data: bool, variant: Optional[int], out: list[dict]) -> int:
    # "Regardless of the position of the filler item declaration, the filler in the record is located
    # after all data items and group items" (Appendix C), byte-aligned.
    fillers = [i for i in items if i["kind"] == "FILLER"]
    items = [i for i in items if i["kind"] != "FILLER"] + fillers
    for item in items:
        k = item["kind"]
        if k in ON_DISK_ONLY:
            continue
        if k in UNSUPPORTED or item.get("occurs") or item.get("size_varying") or item.get("stored_optionally"):
            what = k if k in UNSUPPORTED else "OCCURS" if item.get("occurs") else \
                "SIZE VARYING" if item.get("size_varying") else "STORED OPTIONALLY"
            raise ValueError(f"{item['name']}: {what} is not supported yet "
                             "(its storage is not confirmed from the manual)")
        if k == "FILLER":
            pos += pos % 2
            name = "FILLER" if variant is None else f"FILLER-{variant}"
            out.append({"name": name, "type": "BYTES", "offset": pos, "size": 2 * item["size"],
                        **({"variant": variant} if variant is not None else {})})
            pos += 2 * item["size"]
            continue
        if k == "GROUP":
            pos += pos % 2
            first_data = False
            pos = _place(item["items"], pos, False, variant, out)
            continue
        size, byte = _size(item)
        if byte or (first_data and k != "RECORD_TYPE"):
            pos += pos % 2
        if k != "RECORD_TYPE":
            first_data = False
        field = {"name": item["name"], "type": "NUMBER" if k == "RECORD_TYPE" else k, "offset": pos, "size": size}
        if k == "NUMBER":
            field.update(signed=bool(item.get("signed")), scale=item.get("scale", 0))
        if variant is not None:
            field["variant"] = variant
        out.append(field)
        pos += size
    return pos


def compute_layout(dataset: str, items: list[dict], variants: Optional[dict[int, list[dict]]] = None,
                   extended: bool = False, source: str = "") -> RecordLayout:
    """Record-area layout of `items` (the fixed part) and `variants` {record type: items}.

    Item dicts: {"name", "kind"} plus ALPHA "length"; NUMBER "digits", "signed", "scale"; FIELD
    "bits"; RECORD_TYPE "max"; GROUP "items". With `extended`, the Transtamp and RSN words come first.
    """
    out: list[dict] = []
    pos = 0
    if extended:
        out += [{"name": "TRANSTAMP", "type": "BYTES", "offset": 0, "size": 12},
                {"name": "RSN", "type": "BYTES", "offset": 12, "size": 12}]
        pos = 24
    record_types = [i for i in items if i["kind"] == "RECORD_TYPE"]
    rest = [i for i in items if i["kind"] != "RECORD_TYPE"]
    pos = _place(record_types + rest, pos, True, None, out)
    end = pos
    for rt, v_items in (variants or {}).items():
        end = max(end, _place(v_items, pos, False, rt, out))
    record_size = end + (-end % 12)                      # records occupy whole words
    return layout_from_dict({"format": "dmsii-record-layout", "version": 1, "dataset": dataset,
                             "source": source or "computed from declared items (DASDL Appendix C rules)",
                             "record_size": record_size,
                             "record_type_field": record_types[0]["name"] if record_types else None,
                             "fields": out})
