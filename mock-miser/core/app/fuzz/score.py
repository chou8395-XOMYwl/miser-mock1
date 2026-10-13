"""Score an inferred layout against the true one."""
import struct
from datetime import date

from app.audit_inference import decode_with_schema
from app.fuzz.layout import Layout

_UNDECODABLE = object()
FAMILY = {
    "text": {"text"},
    "number": {"packed", "unsigned_bcd"},
    "date5": {"date_u32_yyyymmdd"},
    "date8": {"date_u32_yyyymmdd"},
    "pointer": {"pointer_6"},
    "padding": {"padding"},
}


def _truth_value(f, values: dict, lay: Layout):
    v = values.get(f.name)
    if f.kind == "text":
        return (v or "")[:f.length].rstrip()
    if f.kind in ("date5", "date8"):
        return v.isoformat() if isinstance(v, date) else None
    return v or 0


def score(lay: Layout, inferred: list[dict], samples: list[tuple[bytes, dict]]) -> dict:
    """samples: (image bytes, true values) pairs from the simulation."""
    images = [b for b, _ in samples]
    varies = {i: len({img[i] for img in images}) > 1 for i in range(lay.length)}
    prefix_end = next((f.offset + f.length for f in lay.fields if f.kind == "header"), 0)
    truth_starts = {f.offset for f in lay.fields if f.offset >= prefix_end and f.offset > 0}
    found = {f["offset"] for f in inferred if f["offset"] >= prefix_end and f["offset"] > 0}

    def learnable(off: int) -> bool:
        left = next(f for f in lay.fields if f.offset + f.length == off)
        right = next(f for f in lay.fields if f.offset == off)
        return any(varies[i] for i in range(left.offset, right.offset + right.length))

    learn = {o for o in truth_starts if learnable(o)}
    by_span = {(f["offset"], f["length"]): f for f in inferred}
    exact = [(t, by_span[(t.offset, t.length)]) for t in lay.fields
             if t.kind in FAMILY and (t.offset, t.length) in by_span]
    kind_ok = sum(i["kind"] in FAMILY[t.kind] for t, i in exact)

    value = {"text": [0, 0], "number": [0, 0], "date": [0, 0]}
    for t, i in exact:
        if t.kind in ("pointer", "padding") or not any(varies[p] for p in range(t.offset, t.offset + t.length)):
            continue
        bucket = value["date" if t.kind.startswith("date") else t.kind]
        bucket[1] += 1
        bucket[0] += sum(_decodes(img, i) == _truth_value(t, vals, lay) for img, vals in samples) >= 0.99 * len(samples)
    value_ok, value_total = sum(v[0] for v in value.values()), sum(v[1] for v in value.values())
    # End to end: of every data field that changes in the samples, how many decode correctly.
    changing = {"text": 0, "number": 0, "date": 0}
    for t in lay.fields:
        if t.kind in ("text", "number", "date5", "date8") and any(varies[p] for p in range(t.offset, t.offset + t.length)):
            changing["date" if t.kind.startswith("date") else t.kind] += 1
    data_fields = [t for t in lay.fields if t.kind in FAMILY]
    return {
        **lay.describe(),
        "samples": len(samples),
        "boundary_recall": round(len(truth_starts & found) / max(1, len(truth_starts)), 3),
        "learnable_recall": round(len(learn & found) / max(1, len(learn)), 3),
        "boundary_precision": round(len(truth_starts & found) / max(1, len(found)), 3),
        "exact_fields": round(len(exact) / max(1, len(data_fields)), 3),
        "kind_accuracy": round(kind_ok / max(1, len(exact)), 3),
        "value_accuracy": round(value_ok / max(1, value_total), 3),
        **{f"value_{k}": (round(v[0] / v[1], 3) if v[1] else None) for k, v in value.items()},
        "decoded_fields": round(value_ok / max(1, sum(changing.values())), 3),
        **{f"decoded_{k}": (round(value[k][0] / changing[k], 3) if changing[k] else None) for k in changing},
    }


def _decodes(img: bytes, field: dict):
    """Decoded value, or a sentinel when the inferred kind cannot decode these bytes."""
    try:
        return decode_with_schema(img, [field])[field["name"]]
    except (ValueError, struct.error):
        return _UNDECODABLE
