"""Tests for app/dmsii/encoding.py — DMSII field encoding/decoding."""
from datetime import date

import pytest

from shared.dmsii.encoding import (
    decode_alpha,
    decode_burroughs_real,
    decode_date,
    decode_numeric,
    encode_alpha,
    encode_burroughs_real,
    encode_date,
    encode_numeric,
    numeric_byte_count,
    pad_to_word,
)


# ── ALPHA ─────────────────────────────────────────────────────────────────────

def test_encode_alpha_basic():
    b = encode_alpha("SMITH", 25)
    assert len(b) == 25
    # EBCDIC 'S' = 0xE2, 'M' = 0xD4, 'I' = 0xC9, 'T' = 0xE3, 'H' = 0xC8
    assert b[:5] == bytes([0xE2, 0xD4, 0xC9, 0xE3, 0xC8])
    # Remainder is EBCDIC spaces (0x40)
    assert b[5:] == bytes([0x40] * 20)


def test_encode_alpha_truncates():
    b = encode_alpha("ABCDEFGHIJ", 5)
    assert len(b) == 5
    assert decode_alpha(b) == "ABCDE"


def test_encode_alpha_empty():
    b = encode_alpha("", 8)
    assert b == bytes([0x40] * 8)


def test_encode_alpha_none():
    b = encode_alpha(None, 6)
    assert b == bytes([0x40] * 6)


def test_alpha_round_trip():
    original = "JOHN Q"
    b = encode_alpha(original, 20)
    assert decode_alpha(b) == original


def test_decode_alpha_strips_spaces():
    b = encode_alpha("HI", 10)
    assert decode_alpha(b) == "HI"


# ── NUMERIC ───────────────────────────────────────────────────────────────────

def test_numeric_byte_count():
    assert numeric_byte_count(1)  == 1   # ceil((1+1)/2)=1
    assert numeric_byte_count(2)  == 2   # ceil((2+1)/2)=2
    assert numeric_byte_count(6)  == 4   # ceil((6+1)/2)=4
    assert numeric_byte_count(7)  == 4
    assert numeric_byte_count(8)  == 5
    assert numeric_byte_count(12) == 7


def test_encode_numeric_zero():
    b = encode_numeric(0, 6)
    assert len(b) == 4
    # sign=0xC (positive), digits all 0, pad nibble
    assert b[0] == 0xC0


def test_encode_numeric_positive():
    b = encode_numeric(123456, 6)
    assert len(b) == 4
    # nibbles: [0xC,1,2,3,4,5,6] → pad → [C1][23][45][60]
    assert b == bytes([0xC1, 0x23, 0x45, 0x60])


def test_encode_numeric_negative():
    b = encode_numeric(-42, 4)
    # NUMERIC(4): ceil((4+1)/2)=3 bytes
    # nibbles: [0xD,0,0,4,2] → pad? 5 nibbles already odd → +1 = [D0][04][20]
    assert len(b) == 3
    assert b[0] >> 4 == 0xD  # negative sign nibble


def test_numeric_round_trip_positive():
    for val in [0, 1, 99, 123456, 999999]:
        b = encode_numeric(val, 6)
        assert decode_numeric(b, 6) == val


def test_numeric_round_trip_negative():
    for val in [-1, -42, -123456]:
        b = encode_numeric(val, 6)
        assert decode_numeric(b, 6) == val


def test_numeric_large():
    val = 999999999999
    b = encode_numeric(val, 12)
    assert decode_numeric(b, 12) == val


# ── BURROUGHS REAL ────────────────────────────────────────────────────────────

def test_encode_real_zero():
    assert encode_burroughs_real(0.0) == b"\x00" * 6


def test_decode_real_zero():
    assert decode_burroughs_real(b"\x00" * 6) == 0.0


def test_real_round_trip_integers():
    for val in [1.0, 2.0, 100.0, 1000.0, 99999.0]:
        b = encode_burroughs_real(val)
        assert len(b) == 6
        recovered = decode_burroughs_real(b)
        assert abs(recovered - val) / max(abs(val), 1e-10) < 1e-9, \
            f"round-trip failed for {val}: got {recovered}"


def test_real_round_trip_timestamp():
    # Unix timestamp is a typical use case
    ts = 1_700_000_000.0
    b = encode_burroughs_real(ts)
    assert abs(decode_burroughs_real(b) - ts) / ts < 1e-9


def test_real_positive_negative():
    pos = encode_burroughs_real(42.0)
    neg = encode_burroughs_real(-42.0)
    # sign bit is bit 46 of the 48-bit word
    pos_word = int.from_bytes(pos, "big")
    neg_word = int.from_bytes(neg, "big")
    assert (pos_word >> 46) & 1 == 0
    assert (neg_word >> 46) & 1 == 1


# ── DATE ──────────────────────────────────────────────────────────────────────

def test_encode_date_none():
    assert encode_date(None) == b"\x00\x00\x00\x00"


def test_decode_date_none():
    assert decode_date(b"\x00\x00\x00\x00") is None


def test_encode_date_known():
    # 2024-01-15 → YYYYMMDD = 20240115 = 0x01_34_EA_E3
    b = encode_date(date(2024, 1, 15))
    import struct
    val = struct.unpack(">I", b)[0]
    assert val == 20240115


def test_date_round_trip():
    for d in [date(2000, 1, 1), date(1990, 6, 15), date(2024, 12, 31)]:
        assert decode_date(encode_date(d)) == d


# ── PAD TO WORD ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("length,expected_multiple", [
    (0, 0),
    (1, 6),
    (5, 6),
    (6, 6),
    (7, 12),
    (11, 12),
    (12, 12),
    (13, 18),
    (100, 102),
])
def test_pad_to_word(length, expected_multiple):
    b = bytes(length)
    result = pad_to_word(b)
    assert len(result) == expected_multiple
    assert len(result) % 6 == 0
    # Original bytes are preserved
    assert result[:length] == b


def test_pad_to_word_already_aligned():
    b = bytes(12)
    assert pad_to_word(b) is b or pad_to_word(b) == b
