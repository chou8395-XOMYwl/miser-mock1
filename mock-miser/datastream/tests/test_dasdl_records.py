"""The DASDL tool chain end to end on records packed by DASDL rules: declared items -> layout
(layout_calc) -> bytes (record_encode) -> values (record_decode) and changes (record_diff).
The CFM-style declaration is invented; the real one comes from the client's DASDL."""
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from shared.dmsii.layout_calc import compute_layout
from shared.dmsii.record_decode import decode_record
from shared.dmsii.record_diff import FieldChange, diff_records
from shared.dmsii.record_encode import encode_record

CFM_ITEMS = [
    {"name": "CFM-NBR", "kind": "NUMBER", "digits": 9},
    {"name": "CFM-LAST-NM", "kind": "ALPHA", "length": 25},
    {"name": "CFM-FIRST-NM", "kind": "ALPHA", "length": 15},
    {"name": "CFM-TAX-ID", "kind": "NUMBER", "digits": 9},
    {"name": "CFM-BIRTH-DT", "kind": "NUMBER", "digits": 8},
    {"name": "CFM-HOME-PHONE", "kind": "NUMBER", "digits": 10},
    {"name": "CFM-BUS-PHONE", "kind": "NUMBER", "digits": 10},
    {"name": "CFM-CITY", "kind": "ALPHA", "length": 20},
    {"name": "CFM-BAL", "kind": "NUMBER", "digits": 11, "signed": True, "scale": 2},
    {"name": "CFM-RATE", "kind": "NUMBER", "digits": 5, "signed": True, "scale": 3},
    {"name": "CFM-VIP", "kind": "BOOLEAN"},
    {"name": "CFM-SINCE", "kind": "REAL"},
    {"name": "CFM-SHARES", "kind": "SET"},
]
LAYOUT = compute_layout("CFM", CFM_ITEMS, extended=True)
# The layout calculator gives no date interpretation; a DASDL NUMBER(8) date is marked by hand.
LAYOUT = replace(LAYOUT, fields=tuple(replace(f, interpret="date:YYYYMMDD") if f.name == "CFM-BIRTH-DT" else f
                                      for f in LAYOUT.fields))

VALUES = {"CFM-NBR": 4021, "CFM-LAST-NM": "OKAFOR", "CFM-FIRST-NM": "ADA", "CFM-TAX-ID": 12345678,
          "CFM-BIRTH-DT": date(1979, 3, 4), "CFM-HOME-PHONE": 6305550142, "CFM-BUS-PHONE": 6305550199,
          "CFM-CITY": "LISLE", "CFM-BAL": Decimal("-1234.56"), "CFM-RATE": Decimal("4.125"),
          "CFM-VIP": True, "CFM-SINCE": 2024.5}


def test_numbers_really_start_mid_byte():
    starts = {f.name: f.offset for f in LAYOUT.fields}
    assert (starts["CFM-HOME-PHONE"], starts["CFM-BUS-PHONE"]) == (131, 141)   # odd digits: mid-byte
    assert starts["CFM-RATE"] == 204                  # the balance before it ended on a byte


def test_round_trip_through_dasdl_packed_bytes():
    image = encode_record(VALUES, LAYOUT)
    assert len(image) * 2 == LAYOUT.record_size
    rec = decode_record(image, LAYOUT)
    assert rec.problems == []
    for name, value in VALUES.items():
        assert rec.values[name] == value, name
    assert rec.values["CFM-NBR"] == 4021 and rec.values["TRANSTAMP"] == "00 " * 5 + "00"


def test_diff_on_dasdl_packed_bytes():
    before = encode_record(VALUES, LAYOUT)
    after = encode_record({**VALUES, "CFM-CITY": "AURORA", "CFM-BUS-PHONE": 6305550100}, LAYOUT)
    d = diff_records(before, after, LAYOUT)
    assert d.changes == [FieldChange("CFM-BUS-PHONE", 6305550199, 6305550100),
                         FieldChange("CFM-CITY", "LISLE", "AURORA")]
    assert d.unmapped == []


def test_encoder_refuses_unknown_fields_and_values_that_do_not_fit():
    with pytest.raises(ValueError, match="not fields of CFM"):
        encode_record({"CFM-NBRR": 1}, LAYOUT)
    with pytest.raises(ValueError, match="does not fit"):
        encode_record({"CFM-NBR": 10 ** 9}, LAYOUT)
