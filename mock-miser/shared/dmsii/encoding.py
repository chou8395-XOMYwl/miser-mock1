"""DMSII field encoding and decoding primitives.

All functions operate on bytes objects. The caller builds record bytes by
concatenating the outputs of these functions in DASDL field-declaration order.

Sources and status markers: see DMSII_SPEC.md.
"""
import math
import struct
from datetime import date
from typing import Optional

from shared.dmsii.platform_facts import WORD_SIZE


# ── ALPHA(n) ─────────────────────────────────────────────────────────────────

def encode_alpha(s: str, size: int) -> bytes:
    """Encode as EBCDIC ALPHA(n), right-padded with EBCDIC spaces (0x40).

    Truncates to `size` if the encoded string is longer.
    [VERIFIED — DMSII_SPEC section 2.1]
    """
    encoded = (s or "").encode("cp037")
    return encoded[:size].ljust(size, b"\x40")


def decode_alpha(b: bytes) -> str:
    """Decode EBCDIC bytes, stripping trailing EBCDIC spaces."""
    return b.decode("cp037").rstrip()


# ── NUMERIC(n) — signed packed BCD ───────────────────────────────────────────

def encode_numeric(value: int, digits: int) -> bytes:
    """Encode as signed DMSII packed BCD.

    Sign nibble is LEFTMOST (0xC = positive, 0xD = negative).
    Byte count = ceil((digits + 1) / 2).
    [VERIFIED — DMSII_SPEC section 2.2]

    Example: encode_numeric(123456, 6)
        nibbles: [0xC, 1, 2, 3, 4, 5, 6] + pad → [0xC1][0x23][0x45][0x60]
    """
    sign_nibble = 0xC if value >= 0 else 0xD
    abs_val = abs(value)

    # Build nibble list: [sign, d_most_significant, ..., d_least_significant]
    nibbles = [sign_nibble]
    for i in range(digits - 1, -1, -1):
        nibbles.append((abs_val // (10 ** i)) % 10)

    # Pad to even count so nibbles pack into whole bytes
    if len(nibbles) % 2 != 0:
        nibbles.append(0)

    result = bytearray()
    for i in range(0, len(nibbles), 2):
        result.append((nibbles[i] << 4) | nibbles[i + 1])
    return bytes(result)


def decode_numeric(b: bytes, digits: int) -> int:
    """Decode signed DMSII packed BCD to Python int.

    Sign nibble 0xD = negative; anything else = positive.
    """
    nibbles: list[int] = []
    for byte_val in b:
        nibbles.append((byte_val >> 4) & 0xF)
        nibbles.append(byte_val & 0xF)

    is_negative = nibbles[0] == 0xD
    value = 0
    for i in range(1, digits + 1):
        if i < len(nibbles):
            value = value * 10 + nibbles[i]
    return -value if is_negative else value


def numeric_byte_count(digits: int) -> int:
    """Return the number of bytes needed for a signed NUMERIC(digits) field."""
    return (digits + 2) // 2  # ceil((digits + 1) / 2)


# ── REAL — 48-bit Burroughs floating point ────────────────────────────────────

def encode_burroughs_real(value: float) -> bytes:
    """Encode as 48-bit Burroughs floating point (6 bytes).

    Bit layout (MSB first):
      bit 47:     unused (0)
      bit 46:     sign  (0=positive, 1=negative)
      bit 45:     exp_sign (0=positive exponent, 1=negative exponent)
      bits 44-39: 6-bit exponent (base 8)
      bits 38-0:  39-bit mantissa, value = mantissa × 8^(±exp)
    [VERIFIED — DMSII_SPEC section 2.3]
    """
    if value == 0.0:
        return b"\x00" * 6

    sign_bit = 1 if value < 0 else 0
    abs_val = abs(value)

    # Normalize: find exp such that mantissa = abs_val / 8^exp ∈ [0.125, 1.0)
    exp = math.ceil(math.log(abs_val, 8))
    mantissa = abs_val / (8 ** exp)

    while mantissa >= 1.0:
        exp += 1
        mantissa /= 8
    while mantissa > 0 and mantissa < 0.125:
        exp -= 1
        mantissa *= 8

    exp_sign = 1 if exp < 0 else 0
    exp_val = abs(exp) & 0x3F                       # 6-bit exponent
    mantissa_int = int(mantissa * (2 ** 39)) & 0x7FFFFFFFFF  # 39-bit mantissa

    word = 0
    word |= sign_bit     << 46
    word |= exp_sign     << 45
    word |= exp_val      << 39
    word |= mantissa_int
    return word.to_bytes(6, "big")


def decode_burroughs_real(b: bytes) -> float:
    """Decode 48-bit Burroughs floating point to Python float."""
    word = int.from_bytes(b, "big")
    if word == 0:
        return 0.0

    sign_bit    = (word >> 46) & 1
    exp_sign    = (word >> 45) & 1
    exp_val     = (word >> 39) & 0x3F
    mantissa_int = word & 0x7FFFFFFFFF

    mantissa = mantissa_int / (2 ** 39)
    exp = -exp_val if exp_sign else exp_val
    value = mantissa * (8 ** exp)
    return -value if sign_bit else value


# ── DATE ──────────────────────────────────────────────────────────────────────

def encode_date(d: Optional[date]) -> bytes:
    """Encode date as 4-byte big-endian YYYYMMDD integer (or 4 zero bytes for None).

    [DECISION — see DMSII_SPEC section 2.4]
    """
    if d is None:
        return b"\x00" * 4
    value = d.year * 10000 + d.month * 100 + d.day
    return struct.pack(">I", value)


def decode_date(b: bytes) -> Optional[date]:
    """Decode 4-byte YYYYMMDD back to date, or None if zero."""
    value = struct.unpack(">I", b)[0]
    if value == 0:
        return None
    year  = value // 10000
    month = (value % 10000) // 100
    day   = value % 100
    try:
        return date(year, month, day)
    except ValueError:
        return None


# ── Absolute Address (AA word — set pointer) ──────────────────────────────────

def encode_aa(byte_offset: int) -> bytes:
    """Encode a record's file byte-offset as a 6-byte Absolute Address word.

    [DECISION — simplified from BAF/WAF; see DMSII_SPEC section 3.5]
    Null pointer = all zeros (use constants.NULL_PTR).
    """
    return byte_offset.to_bytes(6, "big")


def decode_aa(b: bytes) -> int:
    """Decode a 6-byte Absolute Address to a file byte offset.

    Returns 0 for the null pointer.
    """
    return int.from_bytes(b, "big")


# ── Word-boundary padding ─────────────────────────────────────────────────────

def pad_to_word(b: bytes) -> bytes:
    """Append zero bytes until length is a multiple of WORD_SIZE (6)."""
    remainder = len(b) % WORD_SIZE
    if remainder == 0:
        return b
    return b + b"\x00" * (WORD_SIZE - remainder)
