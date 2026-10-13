"""Build one plausible CFM record layout and encode records with it.

The FIS docs give each field's type and digit count. They don't give field order, number
storage, date format, fillers, record prefix or pointers, so those are drawn at random.
Each layout records the true offset and kind of every byte range (the answer key).
"""
import random
from dataclasses import dataclass, field as dc_field
from datetime import date

from app.fuzz.cfm_fields import ADDRESS_BLOCK, FieldSpec
from app.fuzz.encodings import (
    DATE5_FORMATS, DATE8_FORMATS, NUMBER_ENCODINGS, Encoding,
    date_to_number, encode_number, encode_text, number_width,
)

WORD = 6
DATE_SEMANTICS = {"date5": "date5", "date8": "date8"}


@dataclass
class LayoutField:
    name: str
    offset: int
    length: int
    kind: str                  # text | number | date5 | date8 | header | filler | pointer | padding
    spec: FieldSpec | None = None
    fill: int = 0x00           # constant byte for filler / padding


@dataclass
class Layout:
    encoding: Encoding
    order: str                 # field_number | shuffled
    prefix: int                # bytes of record prefix before the data fields
    pointers: int              # trailing 6-byte pointer words
    fields: list[LayoutField] = dc_field(default_factory=list)
    length: int = 0

    def describe(self) -> dict:
        return {"number": self.encoding.number, "date5": self.encoding.date5, "date8": self.encoding.date8,
                "order": self.order, "prefix": self.prefix, "pointers": self.pointers,
                "fillers": sum(f.kind == "filler" for f in self.fields), "length": self.length}


def _kind(spec: FieldSpec) -> str:
    if spec.type == "AN":
        return "text"
    return DATE_SEMANTICS.get(spec.semantic, "number")


def _width(spec: FieldSpec, enc: Encoding) -> int:
    return spec.digits if spec.type == "AN" else number_width(spec.digits, enc.number)


def _ordered(specs: list[FieldSpec], order: str, rng: random.Random) -> list[FieldSpec]:
    """Field order, keeping the documented address block contiguous and in sequence."""
    block = [s for name in ADDRESS_BLOCK for s in specs if s.name == name]
    rest = [s for s in specs if s.name not in ADDRESS_BLOCK]
    units = [[s] for s in rest]
    anchor = min(i for i, s in enumerate(specs) if s.name in ADDRESS_BLOCK)
    units.insert(sum(1 for s in specs[:anchor] if s.name not in ADDRESS_BLOCK), block)
    if order == "shuffled":
        rng.shuffle(units)
    return [s for u in units for s in u]


def random_layout(specs: list[FieldSpec], rng: random.Random, **force) -> Layout:
    """A random layout. Keyword args (number, date5, date8, order, prefix, pointers,
    filler_rate) pin a dimension instead of drawing it."""
    enc = Encoding(number=force.get("number", rng.choice(NUMBER_ENCODINGS)),
                   date5=force.get("date5", rng.choice(DATE5_FORMATS)),
                   date8=force.get("date8", rng.choice(DATE8_FORMATS)))
    lay = Layout(encoding=enc,
                 order=force.get("order", rng.choice(("field_number", "shuffled"))),
                 prefix=force.get("prefix", rng.choice((0, 14))),
                 pointers=force.get("pointers", rng.choice((0, 2, 4))))
    filler_rate = force.get("filler_rate", rng.choice((0.0, 0.05)))
    pos = 0
    if lay.prefix:
        lay.fields.append(LayoutField("PREFIX", 0, lay.prefix, "header"))
        pos = lay.prefix
    for spec in _ordered(specs, lay.order, rng):
        if rng.random() < filler_rate:
            n = rng.randint(1, 5)
            lay.fields.append(LayoutField(f"FILLER@{pos}", pos, n, "filler", fill=rng.choice((0x00, 0x40))))
            pos += n
        w = _width(spec, enc)
        lay.fields.append(LayoutField(spec.name, pos, w, _kind(spec), spec))
        pos += w
    for i in range(lay.pointers):
        lay.fields.append(LayoutField(f"POINTER{i + 1}", pos, WORD, "pointer"))
        pos += WORD
    if pos % WORD:
        lay.fields.append(LayoutField("PADDING", pos, WORD - pos % WORD, "padding"))
        pos += WORD - pos % WORD
    lay.length = pos
    return lay


def encode_record(lay: Layout, values: dict, header: tuple[int, int] = (0, 0), pointers: tuple = ()) -> bytes:
    """values: field name -> str (AN), int (N), or date/None (dates). header: (update count, RSN)."""
    out = bytearray()
    for f in lay.fields:
        if f.kind == "header":
            body = bytes([0x04, 0x00]) + header[0].to_bytes(6, "big") + header[1].to_bytes(6, "big")
            out += body[:f.length].ljust(f.length, b"\x00")
        elif f.kind in ("filler", "padding"):
            out += bytes([f.fill]) * f.length
        elif f.kind == "pointer":
            idx = int(f.name.removeprefix("POINTER")) - 1
            out += (pointers[idx] if idx < len(pointers) else 0).to_bytes(WORD, "big")
        elif f.kind == "text":
            out += encode_text(values.get(f.name, ""), f.length)
        else:
            v = values.get(f.name, 0)
            if f.kind == "date5":
                v = date_to_number(v, lay.encoding.date5) if isinstance(v, date) or v is None else v
            elif f.kind == "date8":
                v = date_to_number(v, lay.encoding.date8) if isinstance(v, date) or v is None else v
            out += encode_number(v or 0, f.spec.digits, lay.encoding.number)
    assert len(out) == lay.length, (len(out), lay.length)
    return bytes(out)
