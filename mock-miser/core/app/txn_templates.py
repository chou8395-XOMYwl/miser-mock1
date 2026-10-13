"""Identify an RCIF transaction from an audit payload, assuming the payload is the
transaction's screen inputs in index order (docs/fis_reference/transaction_fields.csv).

ASSUMPTION: this holds for a transaction/message journal (inputs as entered). A DMSII audit
trail instead carries whole database-record images, which this layout does not describe.

Each transaction page becomes a template: its sized rows in page order (page order equals
index order on every page), with index ranges such as "3-6" expanded to one input per index.
A payload is scored against every template on length and on whether each field's bytes are
valid for its type.
"""
import csv
import re
from dataclasses import dataclass, field as dc_field
from functools import lru_cache
from pathlib import Path

import random

from app.fuzz.encodings import encode_number, encode_text, number_width

KB = Path(__file__).resolve().parents[2] / "docs" / "fis_reference"
_EBCDIC_TEXT = (
    {0x40, 0x4B, 0x4C, 0x4D, 0x4E, 0x50, 0x5B, 0x5C, 0x5D, 0x5E, 0x60, 0x61, 0x6B, 0x6C,
     0x6D, 0x6E, 0x6F, 0x7A, 0x7B, 0x7C, 0x7D, 0x7E, 0x7F}
    | set(range(0xC1, 0xCA)) | set(range(0xD1, 0xDA)) | set(range(0xE2, 0xEA))
    | set(range(0x81, 0x8A)) | set(range(0x91, 0x9A)) | set(range(0xA2, 0xAA))
    | set(range(0xF0, 0xFA))
)
NUMBER_ENCODINGS = ("zoned", "packed_left", "packed_right")


@dataclass
class TField:
    index: str
    label: str
    db_field: str
    input_field: str
    requirement: str
    type: str        # AN | N
    digits: int
    offset: int
    width: int


@dataclass
class Template:
    key: str          # code, or code@page when two pages share a code (TIM)
    code: str
    name: str
    txn_type: str
    page: str
    fields: list = dc_field(default_factory=list)
    length: int = 0
    skipped: list = dc_field(default_factory=list)   # rows with no size: cannot be placed

    def public(self) -> dict:
        return {"key": self.key, "code": self.code, "name": self.name, "txn_type": self.txn_type,
                "length": self.length, "fields": [f.__dict__ for f in self.fields],
                "skipped_rows_without_size": self.skipped}


def _digits(size: str) -> int:
    whole, _, dec = size.partition(",")
    return int(whole) + int(dec or 0)


def _index_count(index: str) -> list[str]:
    m = re.fullmatch(r"(\d+)\s*[–-]\s*(\d+)", index)
    return [str(i) for i in range(int(m.group(1)), int(m.group(2)) + 1)] if m else [index]


@lru_cache(maxsize=8)
def load_templates(number_encoding: str = "zoned", include_system_filled: bool = True) -> tuple[Template, ...]:
    if number_encoding not in NUMBER_ENCODINGS:
        raise ValueError(f"number_encoding must be one of {NUMBER_ENCODINGS}")
    with open(KB / "transactions.csv", encoding="utf-8") as fh:
        txns = {r["page"]: r for r in csv.DictReader(fh)}
    pages: dict[str, list[dict]] = {}
    with open(KB / "transaction_fields.csv", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            pages.setdefault(r["page"], []).append(r)
    code_pages: dict[str, list[str]] = {}
    for page, rows in pages.items():
        code_pages.setdefault(rows[0]["code"], []).append(page)

    out = []
    for page, rows in pages.items():
        code = rows[0]["code"]
        t = txns.get(page, {})
        tpl = Template(key=code if len(code_pages[code]) == 1 else f"{code}@{page.removesuffix('.htm')}",
                       code=code, name=t.get("name", ""), txn_type=t.get("txn_type", ""), page=page)
        pos = 0
        for r in rows:
            if not include_system_filled and r["requirement"].lower().startswith("system"):
                continue
            if not r["size"] or r["type"] not in ("AN", "N"):
                tpl.skipped.append(r["screen_label"] or r["db_fields"] or r["input_field"])
                continue
            digits = _digits(r["size"])
            width = digits if r["type"] == "AN" else number_width(digits, number_encoding)
            for idx in _index_count(r["index"]):
                tpl.fields.append(TField(idx, r["screen_label"], r["db_fields"], r["input_field"],
                                         r["requirement"], r["type"], digits, pos, width))
                pos += width
        tpl.length = pos
        if tpl.fields:
            out.append(tpl)
    return tuple(out)


# A digit is legal in an AN (alphanumeric) field but is weaker evidence for it than a letter,
# because a run of digits is exactly what an N field looks like.
DIGIT_IN_TEXT = 0.5
WORD = 6  # Unisys MCP words are 6 bytes; data is often padded to a word boundary
PADDING_MODES = ("word", "any", "none")


def _credit(raw: bytes, typ: str, enc: str) -> float:
    """How well the field's raw bytes fit its CSV type: 1 per fitting byte, DIGIT_IN_TEXT per
    digit in a text field. Byte categories only; nothing is decoded."""
    if typ == "AN":
        return sum(DIGIT_IN_TEXT if 0xF0 <= b <= 0xF9 else 1.0 if b in _EBCDIC_TEXT else 0.0 for b in raw)
    if enc == "zoned":
        body = sum(0xF0 <= b <= 0xF9 for b in raw[:-1])
        last = raw[-1] >> 4 in (0xC, 0xD, 0xF) and raw[-1] & 0xF <= 9
        return float(body + last)
    nibbles = [n for b in raw for n in (b >> 4, b & 0xF)]
    sign_at = 0 if enc == "packed_left" else len(nibbles) - 1
    ok = sum(n <= 9 for i, n in enumerate(nibbles) if i != sign_at) + (nibbles[sign_at] in (0xC, 0xD, 0xF))
    return ok / 2


def _length_ok(n: int, payload: bytes, padding: str) -> bool | None:
    """True for an exact length, False for an allowed padded fit, None if the template can't apply."""
    if n == len(payload):
        return True
    if n > len(payload) or padding == "none" or not set(payload[n:]) <= {0x00, 0x40}:
        return None
    if padding == "word" and -(-n // WORD) * WORD != len(payload):
        return None
    return False


@lru_cache(maxsize=16)
def _shape_index(number_encoding: str, include_system_filled: bool) -> dict:
    groups: dict[tuple, list[str]] = {}
    for t in load_templates(number_encoding, include_system_filled):
        groups.setdefault((t.length, tuple((f.type, f.width) for f in t.fields)), []).append(t.key)
    return {k: g for g in groups.values() for k in g}


def sample_payload(tpl: Template, rng: random.Random, number_encoding: str = "zoned") -> bytes:
    """A payload shaped like tpl, filled with random values valid for each field's type."""
    out = bytearray()
    for f in tpl.fields:
        if f.type == "AN":
            text = "".join(rng.choice("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 ") for _ in range(rng.randint(0, f.digits)))
            out += encode_text(text, f.width)
        else:
            out += encode_number(rng.randint(0, 10 ** f.digits - 1), f.digits, number_encoding)
    return bytes(out)


CLEAR_GAP = 0.05  # fit lead over the nearest distinguishable alternative that counts as clear
MIN_CLEAR_BYTES = 10  # a payload this short carries too little evidence to call any answer clear


def identify(payload: bytes, number_encoding: str = "auto", include_system_filled: bool = True,
             padding: str = "word", top: int = 5) -> dict:
    """Rank templates for one payload by field fit (exact length breaks ties).

    number_encoding: zoned | packed_left | packed_right, or auto to try all three.
    padding: word = a shorter template may match if the payload is its length rounded up to a
    6-byte word with only 0x00/0x40 after it; any = any such trailing padding; none = exact only.
    """
    if padding not in PADDING_MODES:
        raise ValueError(f"padding must be one of {PADDING_MODES}")
    encodings = NUMBER_ENCODINGS if number_encoding == "auto" else (number_encoding,)
    best: dict[str, dict] = {}
    for enc in encodings:
        for tpl in load_templates(enc, include_system_filled):
            exact = _length_ok(tpl.length, payload, padding)
            if exact is None:
                continue
            fit = sum(_credit(payload[f.offset:f.offset + f.width], f.type, enc) for f in tpl.fields) / max(1, tpl.length)
            cur = best.get(tpl.key)
            if cur is None or (fit, exact) > (cur["fit"], cur["exact"]):
                best[tpl.key] = {"tpl": tpl, "fit": fit, "exact": exact, "encodings": [enc]}
            elif (fit, exact) == (cur["fit"], cur["exact"]):
                cur["encodings"].append(enc)
    ranked = sorted(best.values(), key=lambda c: (-c["fit"], not c["exact"], c["tpl"].key))

    def twins(c: dict) -> list[str]:
        idx = _shape_index(c["encodings"][0], include_system_filled)
        return [k for k in idx.get(c["tpl"].key, []) if k != c["tpl"].key and k in best]

    candidates = [{"key": c["tpl"].key, "code": c["tpl"].code, "name": c["tpl"].name,
                   "template_length": c["tpl"].length, "exact_length": c["exact"], "field_fit": round(c["fit"], 3),
                   "number_encoding": c["encodings"][0] if len(c["encodings"]) == 1 else c["encodings"],
                   "indistinguishable_from": twins(c)} for c in ranked[:top]]

    result = {"payload_length": len(payload), "number_encoding": number_encoding, "padding": padding,
              "candidates": candidates}
    if ranked:
        lead = ranked[0]
        group = {lead["tpl"].key, *twins(lead)}
        runner = next((c for c in ranked if c["tpl"].key not in group), None)
        gap = lead["fit"] - runner["fit"] if runner else None
        separated = runner is None or gap >= CLEAR_GAP
        # tie: the answer has identical twins, so no payload can say which of them it was
        blank = set(payload) <= {0x00, 0x40}  # all zeros/spaces: no evidence for any screen
        result["confidence"] = ("tie" if len(group) > 1 else
                                "clear" if separated and len(payload) >= MIN_CLEAR_BYTES and not blank else "close")
        if blank:
            result["blank_payload"] = True
        result["margin"] = None if runner is None else {
            "next_distinguishable": runner["tpl"].key, "fit_gap": round(gap, 3),
            "next_exact_length": runner["exact"]}
        encs = lead["encodings"]
        result["detected_number_encoding"] = encs[0] if len(encs) == 1 else None
        if number_encoding == "auto" and len(encs) > 1:
            result["encoding_note"] = f"{lead['tpl'].key} fits equally under {', '.join(encs)}; encoding not determined"
    else:
        result.update(confidence="none", margin=None, detected_number_encoding=None)
    result["assumption"] = ("payload = the transaction's screen inputs in index order (transaction/message "
                            "journal). Not valid for DMSII before/after record images.")
    return result
