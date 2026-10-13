"""Infer a decode schema for record images from many samples, with no known layout.

Images are grouped by (dataset_id, length). For each group, every byte position is profiled
across all samples, and field boundaries come from patterns that hold across the whole group:
packed-decimal sign nibbles, dates, trailing set pointers, and where right-padded text fields
start. The result is a JSON schema that `decode_with_schema` applies to new records.
"""
from collections import defaultdict
from datetime import date
import struct

SIGNS = (0xC, 0xD, 0xF)
_TEXT = (
    {0x40, 0x4B, 0x4C, 0x4D, 0x4E, 0x50, 0x5B, 0x5C, 0x5D, 0x5E, 0x60, 0x61, 0x6B, 0x6C,
     0x6D, 0x6E, 0x6F, 0x7A, 0x7B, 0x7C, 0x7D, 0x7E, 0x7F}  # space and common punctuation (. , - / @ # ...)
    | set(range(0xC1, 0xCA)) | set(range(0xD1, 0xDA)) | set(range(0xE2, 0xEA))
    | set(range(0x81, 0x8A)) | set(range(0x91, 0x9A)) | set(range(0xA2, 0xAA))
    | set(range(0xF0, 0xFA))
)
STRONG = 0.98


def is_digit_byte(b: int) -> bool:
    return (b >> 4) <= 9 and (b & 0xF) <= 9


def is_sign_byte(b: int) -> bool:
    return (b >> 4) in SIGNS and (b & 0xF) <= 9


def _valid_date(v: int) -> bool:
    y, m, d = v // 10000, v // 100 % 100, v % 100
    try:
        date(y, m, d)
    except ValueError:
        return False
    return 1900 <= y <= 2100


def _stats(images: list[bytes]) -> list[dict]:
    n, length = len(images), len(images[0])
    out = []
    for p in range(length):
        col = [img[p] for img in images]
        out.append({
            "constant": len(set(col)) == 1,
            "text": sum(b in _TEXT for b in col) / n,
            "nonspace_text": sum(b in _TEXT and b != 0x40 for b in col) / n,
            "sign": sum(is_sign_byte(b) for b in col) / n,
            "digit": sum(is_digit_byte(b) for b in col) / n,
        })
    return out


def _pointer_tail(images: list[bytes]) -> tuple[int, int]:
    """(start, end) of trailing 6-byte words whose first 3 bytes are zero in every sample.

    Up to 5 trailing bytes that are zero in every sample may be padding after the pointers;
    the padding length that yields the most pointer words wins.
    """
    length = len(images[0])
    best, best_score = (length, length), (0, 0)
    for pad in range(6):
        end = length - pad
        if pad and any(img[end] != 0 for img in images):
            break
        start = end
        while start >= 6 and all(img[start - 6:start - 3] == b"\x00\x00\x00" for img in images):
            start -= 6
        # Tie-break: a real pointer's low-order (last) byte varies; padding bytes never do.
        ends_vary = sum(len({img[w + 5] for img in images}) > 1 for w in range(start, end, 6))
        score = ((end - start) // 6, ends_vary)
        if score > best_score:
            best, best_score = (start, end), score
    return best


def _dates(images: list[bytes], limit: int) -> list[int]:
    """Offsets of 4-byte big-endian YYYYMMDD dates: every sample is 0 or a valid date."""
    found, p = [], 0
    while p + 4 <= limit:
        vals = [struct.unpack(">I", img[p:p + 4])[0] for img in images]
        real = [v for v in vals if v]
        if len(real) >= 2 and all(_valid_date(v) for v in real):
            found.append(p)
            p += 4
        else:
            p += 1
    return found

MIN_SAMPLES = 5


def infer_layout(images: list[bytes]) -> list[dict]:
    """Propose fields for one group of same-length images."""
    length = len(images[0])
    st = _stats(images)
    ptr, ptr_end = _pointer_tail(images)
    fixed = {p: (p + 4, "date_u32_yyyymmdd") for p in _dates(images, ptr)}
    fixed.update({p: (p + 6, "pointer_6") for p in range(ptr, ptr_end, 6)})
    if ptr_end < length:
        fixed[ptr_end] = (length, "padding")
    claimed = {q for p, (end, _) in fixed.items() for q in range(p, end)}
    region = ["text" if s["text"] >= STRONG else "num" for s in st]

    starts = {0} | set(fixed) | {end for end, _ in fixed.values() if end < length}
    for p in range(1, length):
        if p in claimed:
            continue
        if p - 1 in claimed or region[p] != region[p - 1]:
            starts.add(p)
        elif region[p] == "num" and st[p]["sign"] >= STRONG:
            starts.add(p)  # a sign nibble opens a new packed number
        elif region[p] == "text" and st[p]["nonspace_text"] - st[p - 1]["nonspace_text"] >= 0.3:
            starts.add(p)  # padding ends and characters resume: a new right-padded text field

    fields = []
    order = sorted(starts)
    for i, a in enumerate(order):
        b = fixed[a][0] if a in fixed else (order[i + 1] if i + 1 < len(order) else length)
        varies = any(not st[q]["constant"] for q in range(a, b))
        if a in fixed:
            kind = fixed[a][1]
        elif region[a] == "text":
            kind = "ambiguous_char_or_packed" if b - a == 1 and st[a]["sign"] >= STRONG else "text"
        elif st[a]["sign"] >= STRONG and all(st[q]["digit"] >= STRONG for q in range(a + 1, b)):
            kind = "packed"
        elif all(st[q]["digit"] >= STRONG for q in range(a, b)):
            kind = "unsigned_bcd"
        else:
            kind = "binary"
        f = {"name": f"f{a:03d}", "offset": a, "length": b - a, "kind": kind, "varies": varies}
        if kind == "packed":
            f["pad_last_nibble"] = varies and all(img[b - 1] & 0xF == 0 for img in images)
        clean = kind in ("packed", "text", "date_u32_yyyymmdd", "pointer_6")
        f["confidence"] = "high" if varies and clean else ("medium" if clean else "low")
        if not varies:
            f["note"] = "never changes in these samples; its type and boundaries are unconfirmed"
        fields.append(f)
    return fields


def _packed_value(chunk: bytes, pad: bool) -> int:
    nibbles = [n for b in chunk for n in (b >> 4, b & 0xF)]
    sign, digits = nibbles[0], nibbles[1:]
    if pad:
        digits = digits[:-1]
    value = int("".join(str(d) for d in digits if d <= 9) or "0")
    return -value if sign == 0xD else value


def decode_with_schema(image: bytes, fields: list[dict]) -> dict:
    out = {}
    for f in fields:
        chunk = image[f["offset"]:f["offset"] + f["length"]]
        kind = f["kind"]
        if kind == "text":
            out[f["name"]] = chunk.decode("cp037").rstrip()
        elif kind == "ambiguous_char_or_packed":
            out[f["name"]] = {"text": chunk.decode("cp037"), "packed": _packed_value(chunk, False)}
        elif kind == "packed":
            out[f["name"]] = _packed_value(chunk, f.get("pad_last_nibble", False))
        elif kind == "unsigned_bcd":
            out[f["name"]] = int(chunk.hex())
        elif kind == "date_u32_yyyymmdd":
            v = struct.unpack(">I", chunk)[0]
            out[f["name"]] = date(v // 10000, v // 100 % 100, v % 100).isoformat() if v and _valid_date(v) else None
        elif kind == "pointer_6":
            out[f["name"]] = int.from_bytes(chunk, "big")
        else:
            out[f["name"]] = chunk.hex().upper()
    return out


def infer_schema(images: list[tuple[int, bytes]]) -> dict:
    """images: (dataset_id, image bytes). Returns a schema with one layout per (dataset, length)."""
    groups = defaultdict(list)
    for dataset_id, img in images:
        if img:
            groups[(dataset_id, len(img))].append(img)
    out = []
    for (dataset_id, length), imgs in sorted(groups.items()):
        g = {"dataset_id": dataset_id, "image_length": length, "samples": len(imgs)}
        if len(imgs) < MIN_SAMPLES:
            g.update(fields=[], note=f"fewer than {MIN_SAMPLES} samples; not enough to infer a layout")
        else:
            g["fields"] = infer_layout(imgs)
        out.append(g)
    return {"version": 1, "groups": out}


def find_group(schema: dict, dataset_id: int, length: int) -> dict | None:
    return next((g for g in schema.get("groups", [])
                 if g["dataset_id"] == dataset_id and g["image_length"] == length and g["fields"]), None)
