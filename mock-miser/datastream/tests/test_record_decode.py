"""Layout-driven record decoding (shared/dmsii/record_decode.py). The decoder knows no dataset; each
test supplies a layout and bytes whose values are known."""
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

from shared.dmsii.layout import layout_from_dict
from shared.dmsii.record_decode import decode_record

from datastream.tests.test_layout_format import MANUAL_EXAMPLE_3, _layout

_REPO = Path(__file__).resolve().parents[2]
if str(_REPO / "core") not in sys.path:
    sys.path.insert(0, str(_REPO / "core"))
from app.dmsii.record import pack_member, unpack_member  # noqa: E402
from app.models.member import Member  # noqa: E402


def _image(digits: str) -> bytes:
    return bytes.fromhex(digits)


def test_manual_example_3_fixed_and_variant_parts():
    lay = layout_from_dict(MANUAL_EXAMPLE_3)
    # RT=01 | N=123 | F=1 | N1=12345678 | B1=1 | zero to 24 digits
    rec = decode_record(_image("01" "123" "1" "12345678" "1" + "0" * 9), lay)
    assert rec.problems == []
    assert rec.record_type == 1
    assert rec.values == {"RT": 1, "N": 123, "F": 1, "N1": 12345678, "B1": True}

    other = decode_record(_image("02" "123" "1" + "0" * 18), lay)     # record type 2: no variant-1 fields
    assert other.values == {"RT": 2, "N": 123, "F": 1}


def test_signed_scaled_number_starting_mid_byte():
    lay = layout_from_dict(_layout([{"name": "AMT", "type": "NUMBER", "offset": 1, "size": 6,
                                     "signed": True, "scale": 2}], record_size=8))
    assert decode_record(_image("0D123450"), lay).values["AMT"] == Decimal("-123.45")
    assert decode_record(_image("0C123450"), lay).values["AMT"] == Decimal("123.45")


def test_bad_values_are_contained_to_their_field():
    lay = layout_from_dict(_layout([
        {"name": "N", "type": "NUMBER", "offset": 0, "size": 4},
        {"name": "D", "type": "NUMBER", "offset": 4, "size": 8, "interpret": "date:YYYYMMDD"},
        {"name": "E", "type": "NUMBER", "offset": 12, "size": 8, "interpret": "date:YYYYMMDD"},
        {"name": "Z", "type": "NUMBER", "offset": 20, "size": 8, "interpret": "date:YYYYMMDD"},
    ], record_size=28))
    rec = decode_record(_image("12A4" "20240115" "20241345" "00000000"), lay)
    assert rec.values == {"N": None, "D": date(2024, 1, 15), "E": None, "Z": None}
    assert len(rec.problems) == 2 and rec.problems[0].startswith("N: non-decimal digit")
    assert rec.problems[1].startswith("E:")


def test_text_code_page_comes_from_the_layout():
    """'!' is 0x5A in cp037 (US) but 0x4F in cp500 (international): the layout decides."""
    import pytest
    from shared.dmsii.layout import LayoutError
    from shared.dmsii.record_encode import encode_record

    lay = layout_from_dict(_layout([{"name": "A", "type": "ALPHA", "offset": 0, "size": 6}], record_size=6,
                                   text_encoding="cp500"))
    image = encode_record({"A": "HI!"}, lay)
    assert image == "HI!".encode("cp500") and image != "HI!".encode("cp037")
    assert decode_record(image, lay).values == {"A": "HI!"}
    with pytest.raises(LayoutError, match="not a known code page"):
        layout_from_dict(_layout([{"name": "A", "type": "ALPHA", "offset": 0, "size": 6}], record_size=6,
                                 text_encoding="ebcdic-nope"))


def test_scanner_text_bytes_for_cp037_are_the_classic_ebcdic_set():
    from datastream.app.envelope_inference import text_bytes
    classic = ({0x40, 0x4B, 0x4C, 0x4D, 0x4E, 0x50, 0x5B, 0x5C, 0x5D, 0x5E, 0x60, 0x61, 0x6B, 0x6C, 0x6D, 0x6E,
                0x6F, 0x7A, 0x7B, 0x7C, 0x7D, 0x7E, 0x7F} | set(range(0xC1, 0xCA)) | set(range(0xD1, 0xDA))
               | set(range(0xE2, 0xEA)) | set(range(0x81, 0x8A)) | set(range(0x91, 0x9A)) | set(range(0xA2, 0xAA))
               | set(range(0xF0, 0xFA)))
    assert text_bytes("cp037") == classic


def test_short_image_is_reported():
    lay = layout_from_dict(_layout([{"name": "A", "type": "ALPHA", "offset": 0, "size": 8}], record_size=8))
    rec = decode_record(b"\xC1\xC2", lay)
    assert rec.values == {"A": None}
    assert rec.problems[0].startswith("image is 2 bytes")


# The mock's CFM record (core/app/dmsii/record.py), described as a layout: byte offsets x 2. The mock
# pads each NUMERIC to whole bytes (a digit after the number), which the layout simply skips.
def _num(name, byte, digits):
    return {"name": name, "type": "NUMBER", "offset": byte * 2, "size": digits + 1, "signed": True}


def _alpha(name, byte, n):
    return {"name": name, "type": "ALPHA", "offset": byte * 2, "size": n * 2}


def _mock_date(name, byte):
    return {"name": name, "type": "BINARY", "offset": byte * 2, "size": 8, "interpret": "date:YYYYMMDD"}


MOCK_CFM = _layout([
    _num("MEMBER-NBR", 14, 6), _alpha("LAST-NAME", 18, 25), _alpha("FIRST-NAME", 43, 15),
    _alpha("MIDDLE-NAME", 58, 15), _num("TAX-ID-NBR", 73, 9), _alpha("TAX-ID-TYPE", 78, 1),
    _mock_date("BIRTH-DATE", 79), _alpha("ADDR-LINE-1", 83, 30), _alpha("ADDR-LINE-2", 113, 30),
    _alpha("CITY", 143, 20), _alpha("STATE", 163, 2), _alpha("ZIP", 165, 10), _num("PHONE-HOME", 175, 10),
    _num("BUS-PHONE", 181, 10), _alpha("EMAIL", 187, 50), _mock_date("DT-OPENED", 237),
    _alpha("STATUS", 241, 1), _alpha("CUST-TYPE", 242, 2),
], record_size=258 * 2)


def test_mock_cfm_record_decodes_like_the_hard_coded_unpacker():
    m = Member(member_nbr=4021, last_name="OKAFOR", first_name="ADA", middle_name="N", tax_id_nbr="012345678",
               birth_date=date(1979, 3, 4), addr_line_1="12 ELM ST", city="LISLE", state="IL", zip="60532",
               phone_home="6305550142", bus_phone="6305550199", email="ada@example.com",
               dt_opened=date(2024, 5, 6))
    image = pack_member(m, rsn=7)
    expected = unpack_member(image)

    rec = decode_record(image, layout_from_dict(MOCK_CFM))

    assert rec.problems == []
    v = rec.values
    assert (v["MEMBER-NBR"], v["LAST-NAME"], v["FIRST-NAME"], v["MIDDLE-NAME"]) == (
        expected.member_nbr, expected.last_name, expected.first_name, expected.middle_name)
    assert str(v["TAX-ID-NBR"]).zfill(9) == expected.tax_id_nbr
    assert (v["BIRTH-DATE"], v["DT-OPENED"]) == (expected.birth_date, expected.dt_opened)
    assert (v["ADDR-LINE-1"], v["CITY"], v["STATE"], v["ZIP"], v["EMAIL"]) == (
        expected.addr_line_1, expected.city, expected.state, expected.zip, expected.email)
    assert (str(v["PHONE-HOME"]), str(v["BUS-PHONE"])) == (expected.phone_home, expected.bus_phone)
    assert (v["STATUS"], v["CUST-TYPE"]) == (expected.status.value, expected.cust_type)
