"""Candidate byte encodings for CFM fields. The FIS docs give digit counts, not storage.

Numbers (N):
  packed_left  sign nibble first, then digits, then a pad nibble if needed (this mock)
  packed_right pad nibble if needed, digits, sign nibble last (IBM COMP-3 style)
  zoned        one EBCDIC digit per byte (F0-F9); the last byte's zone carries the sign
Dates are numbers whose digits mean:
  date5  julian_yyddd (YYDDD) or days_since_1900
  date8  yyyymmdd or mmddyyyy
Text (AN): EBCDIC cp037, right-padded with spaces (0x40).
"""
from dataclasses import dataclass
from datetime import date, timedelta

NUMBER_ENCODINGS = ("packed_left", "packed_right", "zoned")
DATE5_FORMATS = ("julian_yyddd", "days_since_1900")
DATE8_FORMATS = ("yyyymmdd", "mmddyyyy")
_BASE_1900 = date(1900, 1, 1)


@dataclass(frozen=True)
class Encoding:
    number: str = "packed_left"
    date5: str = "julian_yyddd"
    date8: str = "yyyymmdd"


def number_width(digits: int, enc: str) -> int:
    return digits if enc == "zoned" else (digits + 2) // 2  # packed: ceil((digits + 1) / 2)


def encode_number(value: int, digits: int, enc: str) -> bytes:
    if abs(value) >= 10 ** digits:
        raise ValueError(f"{value} does not fit in {digits} digits")
    sign = 0xD if value < 0 else 0xC
    ds = [int(c) for c in str(abs(value)).rjust(digits, "0")]
    if enc == "zoned":
        out = bytearray(0xF0 | d for d in ds)
        out[-1] = (sign << 4) | ds[-1]
        return bytes(out)
    pad = [0] * (2 * number_width(digits, enc) - digits - 1)
    nibbles = [sign] + ds + pad if enc == "packed_left" else pad + ds + [sign]
    return bytes((nibbles[i] << 4) | nibbles[i + 1] for i in range(0, len(nibbles), 2))


def decode_number(raw: bytes, digits: int, enc: str) -> int:
    if enc == "zoned":
        ds = [b & 0xF for b in raw]
        sign = raw[-1] >> 4
    else:
        nibbles = [n for b in raw for n in (b >> 4, b & 0xF)]
        if enc == "packed_left":
            sign, ds = nibbles[0], nibbles[1:1 + digits]
        else:
            sign, ds = nibbles[-1], nibbles[-1 - digits:-1]
    value = int("".join(map(str, ds)))
    return -value if sign == 0xD else value


def date_to_number(d: date | None, fmt: str) -> int:
    if d is None:
        return 0
    if fmt == "julian_yyddd":
        return (d.year % 100) * 1000 + d.timetuple().tm_yday
    if fmt == "days_since_1900":
        return (d - _BASE_1900).days
    if fmt == "yyyymmdd":
        return d.year * 10000 + d.month * 100 + d.day
    if fmt == "mmddyyyy":
        return d.month * 1000000 + d.day * 10000 + d.year
    raise ValueError(fmt)


def number_to_date(n: int, fmt: str) -> date | None:
    """Inverse of date_to_number. julian_yyddd assumes years 1950-2049."""
    if n == 0:
        return None
    if fmt == "julian_yyddd":
        yy, ddd = divmod(n, 1000)
        return date(1900 + yy if yy >= 50 else 2000 + yy, 1, 1) + timedelta(days=ddd - 1)
    if fmt == "days_since_1900":
        return _BASE_1900 + timedelta(days=n)
    if fmt == "yyyymmdd":
        return date(n // 10000, n // 100 % 100, n % 100)
    if fmt == "mmddyyyy":
        return date(n % 10000, n // 1000000, n // 10000 % 100)
    raise ValueError(fmt)


def encode_text(value: str, width: int) -> bytes:
    raw = value.encode("cp037")[:width]
    return raw + b"\x40" * (width - len(raw))
