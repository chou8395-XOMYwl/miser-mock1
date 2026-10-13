"""Annotated hex dump of DMSII dataset and audit files.

Usage:
    python3 -m app.dmsii.hexdump <file-path> <dataset-type>

Dataset types: member, share, loan, transaction, audit

Examples:
    python3 -m app.dmsii.hexdump data/output/MISER_MEMBER_DATA member
    python3 -m app.dmsii.hexdump data/output/MISER_AUDIT_0001 audit
"""
import struct
import sys
from pathlib import Path
from typing import Callable

from shared.dmsii.constants import (
    MEMBER_RECORD_SIZE, SHARE_RECORD_SIZE, LOAN_RECORD_SIZE, TRANSACTION_RECORD_SIZE,
    AUDIT_BLOCK_BYTES, AUDIT_BLOCK_HEADER_SIZE, AuditRecordType,
)
from shared.dmsii.encoding import (
    decode_alpha, decode_numeric, decode_date, decode_burroughs_real,
)


# ── Field spec type ────────────────────────────────────────────────────────────
# Each entry: (field_name, start, end, decode_func)
# decode_func receives the raw bytes slice and returns a string for display.

def _d_alpha(b: bytes) -> str:
    return f'"{decode_alpha(b)}"'

def _d_date(b: bytes) -> str:
    d = decode_date(b)
    return str(d) if d else "(null)"

def _d_real(b: bytes) -> str:
    return str(int(decode_burroughs_real(b)))

def _d_aa(b: bytes) -> str:
    val = int.from_bytes(b, "big")
    return f"0x{val:012X}" if val else "NULL"

def _d_header(b: bytes) -> str:
    hdr = struct.unpack(">H", b)[0]
    status = (hdr >> 12) & 0xF
    words  = hdr & 0x0FFF
    status_names = {0x4: "NORMAL", 0x2: "DELETED", 0x0: "FREE"}
    return f"{status_names.get(status, f'0x{status:X}')} {words} words ({words*6} bytes)"

def _d_numeric(digits: int) -> Callable[[bytes], str]:
    return lambda b: str(decode_numeric(b, digits))

def _d_zeros(b: bytes) -> str:
    return "(zeros)" if all(x == 0 for x in b) else b.hex()


# ── Field layouts per dataset ──────────────────────────────────────────────────

_MEMBER_FIELDS = [
    ("HEADER",         0,   2,   _d_header),
    ("TRANSTAMP",      2,   8,   _d_zeros),
    ("RSN",            8,   14,  _d_real),
    ("MEMBER-NBR",     14,  18,  _d_numeric(6)),
    ("LAST-NAME",      18,  43,  _d_alpha),
    ("FIRST-NAME",     43,  58,  _d_alpha),
    ("MIDDLE-NAME",    58,  73,  _d_alpha),
    ("SSN",            73,  78,  _d_numeric(9)),
    ("DOB",            78,  82,  _d_date),
    ("ADDR-LINE-1",    82,  112, _d_alpha),
    ("ADDR-LINE-2",    112, 142, _d_alpha),
    ("CITY",           142, 162, _d_alpha),
    ("STATE",          162, 164, _d_alpha),
    ("ZIP",            164, 174, _d_alpha),
    ("PHONE-HOME",     174, 180, _d_numeric(10)),
    ("PHONE-WORK",     180, 186, _d_numeric(10)),
    ("EMAIL",          186, 236, _d_alpha),
    ("OPEN-DATE",      236, 240, _d_date),
    ("STATUS",         240, 241, _d_alpha),
    ("MEMBER-TYPE",    241, 243, _d_alpha),
    ("SHARES-HEAD-PTR",243, 249, _d_aa),
    ("LOANS-HEAD-PTR", 249, 255, _d_aa),
    ("PADDING",        255, 258, _d_zeros),
]

_SHARE_FIELDS = [
    ("HEADER",      0,  2,  _d_header),
    ("TRANSTAMP",   2,  8,  _d_zeros),
    ("RSN",         8,  14, _d_real),
    ("MEMBER-NBR",  14, 18, _d_numeric(6)),
    ("SHARE-ID",    18, 21, _d_numeric(4)),
    ("SHARE-TYPE",  21, 23, _d_alpha),
    ("OPEN-DATE",   23, 27, _d_date),
    ("STATUS",      27, 28, _d_alpha),
    ("BALANCE",     28, 35, _d_numeric(12)),
    ("AVAIL-BAL",   35, 42, _d_numeric(12)),
    ("INT-RATE",    42, 46, _d_numeric(7)),
    ("DIV-RATE",    46, 50, _d_numeric(7)),
    ("MAT-DATE",    50, 54, _d_date),
    ("MIN-BAL",     54, 61, _d_numeric(12)),
    ("YTD-DIV",     61, 68, _d_numeric(12)),
    ("LAST-ACT",    68, 72, _d_date),
    ("OWNER-PTR",   72, 78, _d_aa),
    ("NEXT-PTR",    78, 84, _d_aa),
    ("PREV-PTR",    84, 90, _d_aa),
    ("TRANS-HEAD",  90, 96, _d_aa),
]

_LOAN_FIELDS = [
    ("HEADER",      0,  2,  _d_header),
    ("TRANSTAMP",   2,  8,  _d_zeros),
    ("RSN",         8,  14, _d_real),
    ("MEMBER-NBR",  14, 18, _d_numeric(6)),
    ("LOAN-ID",     18, 21, _d_numeric(4)),
    ("LOAN-TYPE",   21, 23, _d_alpha),
    ("OPEN-DATE",   23, 27, _d_date),
    ("MAT-DATE",    27, 31, _d_date),
    ("STATUS",      31, 32, _d_alpha),
    ("ORIG-AMT",    32, 39, _d_numeric(12)),
    ("CUR-BAL",     39, 46, _d_numeric(12)),
    ("INT-RATE",    46, 50, _d_numeric(7)),
    ("PMT-AMT",     50, 57, _d_numeric(12)),
    ("PMT-FREQ",    57, 58, _d_alpha),
    ("NEXT-DUE",    58, 62, _d_date),
    ("DAYS-PAST",   62, 64, _d_numeric(3)),
    ("YTD-INT",     64, 71, _d_numeric(12)),
    ("OWNER-PTR",   71, 77, _d_aa),
    ("NEXT-PTR",    77, 83, _d_aa),
    ("PREV-PTR",    83, 89, _d_aa),
    ("TRANS-HEAD",  89, 95, _d_aa),
    ("PADDING",     95, 96, _d_zeros),
]

_TXN_FIELDS = [
    ("HEADER",        0,   2,   _d_header),
    ("TRANSTAMP",     2,   8,   _d_zeros),
    ("RSN",           8,   14,  _d_real),
    ("TRANS-SEQ",     14,  21,  _d_numeric(12)),
    ("MEMBER-NBR",    21,  25,  _d_numeric(6)),
    ("ACCOUNT-ID",    25,  28,  _d_numeric(4)),
    ("ACCOUNT-TYPE",  28,  29,  _d_alpha),
    ("TRANS-CODE",    29,  32,  _d_alpha),
    ("TRANS-DATE",    32,  36,  _d_date),
    ("TRANS-TIME",    36,  40,  _d_numeric(6)),
    ("AMOUNT",        40,  47,  _d_numeric(12)),
    ("BALANCE-AFTER", 47,  54,  _d_numeric(12)),
    ("DESCRIPTION",   54,  84,  _d_alpha),
    ("TELLER-ID",     84,  90,  _d_alpha),
    ("TRACE-NBR",     90,  105, _d_alpha),
    ("REVERSAL-FLAG", 105, 106, _d_alpha),
    ("OWNER-PTR",     106, 112, _d_aa),
    ("NEXT-PTR",      112, 118, _d_aa),
    ("PREV-PTR",      118, 124, _d_aa),
    ("PADDING",       124, 126, _d_zeros),
]

_DATASET_SPECS = {
    "member":      (MEMBER_RECORD_SIZE,      _MEMBER_FIELDS),
    "share":       (SHARE_RECORD_SIZE,        _SHARE_FIELDS),
    "loan":        (LOAN_RECORD_SIZE,         _LOAN_FIELDS),
    "transaction": (TRANSACTION_RECORD_SIZE,  _TXN_FIELDS),
}


# ── Formatters ─────────────────────────────────────────────────────────────────

def _hex_line(data: bytes, max_bytes: int = 20) -> str:
    """Format up to max_bytes as hex, truncating with '…' if longer."""
    if len(data) <= max_bytes:
        return data.hex(" ")
    return data[:max_bytes].hex(" ") + " …"


def dump_record(record: bytes, fields: list, record_num: int, offset: int) -> None:
    print(f"  Record {record_num}  offset 0x{offset:06X}  ({len(record)} bytes)")
    for name, start, end, decode in fields:
        chunk = record[start:end]
        hex_str = _hex_line(chunk)
        try:
            decoded = decode(chunk)
        except Exception as e:
            decoded = f"<decode error: {e}>"
        print(f"    [{start:03X}-{end:03X}]  {hex_str:<50s}  {name:<18s} = {decoded}")
    print()


def dump_dataset(path: Path, dataset_type: str) -> None:
    rec_size, fields = _DATASET_SPECS[dataset_type]
    data = path.read_bytes()
    total = len(data) // rec_size
    print(f"=== {path.name}  ({dataset_type.upper()} dataset, {rec_size} bytes/record, {total} records) ===\n")
    for i in range(total):
        offset = i * rec_size
        rec = data[offset: offset + rec_size]
        dump_record(rec, fields, i + 1, offset)


# ── Audit dump ─────────────────────────────────────────────────────────────────

_AUDIT_TYPE_NAMES = {e.value: e.name for e in AuditRecordType}


def dump_audit(path: Path) -> None:
    data = path.read_bytes()
    total_blocks = len(data) // AUDIT_BLOCK_BYTES
    print(f"=== {path.name}  (AUDIT, {AUDIT_BLOCK_BYTES} bytes/block, {total_blocks} blocks) ===\n")

    for b_idx in range(total_blocks):
        block = data[b_idx * AUDIT_BLOCK_BYTES: (b_idx + 1) * AUDIT_BLOCK_BYTES]
        absn       = decode_burroughs_real(block[0:6])
        afn        = struct.unpack(">H", block[6:8])[0]
        block_seq  = struct.unpack(">H", block[8:10])[0]
        rec_count  = struct.unpack(">H", block[10:12])[0]
        data_len   = struct.unpack(">H", block[18:20])[0]

        print(f"  Block {b_idx}  ABSN={int(absn)}  AFN={afn}  SEQ={block_seq}  "
              f"records={rec_count}  data={data_len}B")

        pos = AUDIT_BLOCK_HEADER_SIZE
        end = AUDIT_BLOCK_HEADER_SIZE + data_len
        r_idx = 0
        while pos + 3 <= end:
            rtype     = block[pos]
            total_len = struct.unpack(">H", block[pos+1:pos+3])[0]
            if total_len == 0 or pos + total_len > end:
                break
            type_name = _AUDIT_TYPE_NAMES.get(rtype, f"0x{rtype:02X}")
            payload   = block[pos+10: pos+total_len]
            print(f"    rec[{r_idx}]  {type_name:<6s}  total={total_len}B  "
                  f"payload={_hex_line(payload, 16)}")
            pos += total_len
            r_idx += 1
        print()


# ── CLI entry point ────────────────────────────────────────────────────────────

def main() -> None:
    if len(sys.argv) < 3:
        print("Usage: python3 -m app.dmsii.hexdump <file> <type>")
        print("Types: member  share  loan  transaction  audit")
        sys.exit(1)

    path = Path(sys.argv[1])
    dtype = sys.argv[2].lower()

    if not path.exists():
        print(f"File not found: {path}", file=sys.stderr)
        sys.exit(1)

    if dtype == "audit":
        dump_audit(path)
    elif dtype in _DATASET_SPECS:
        dump_dataset(path, dtype)
    else:
        print(f"Unknown type: {dtype!r}.  Valid: {', '.join(_DATASET_SPECS)} audit",
              file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
