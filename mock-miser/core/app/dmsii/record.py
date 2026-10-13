"""DMSII record packing and unpacking for each dataset.

Each record on-disk layout:
  [2-byte header][12-byte extended prefix][data fields][set pointers][padding]

Header (2 bytes, [DECISION — DMSII_SPEC 3.4]):
  bits 15-12: status flags  (0x4 = NORMAL)
  bits 11-0:  word count    (total record bytes / 6)

Extended prefix (12 bytes, [VERIFIED — DMSII_SPEC 3.3]):
  bytes 0-5:  Transtamp (lock word — we store zeros)
  bytes 6-11: RSN (Record Serial Number) as Burroughs REAL

Set pointer fields are 6-byte Absolute Address words (NULL_PTR = all zeros).

Record sizes (bytes):
  CFM (member):         258  (43 words)
  SAVINGS (share):       96  (16 words)
  LOAN:                  96  (16 words)
  SAVINGS_HIST/LOAN_HIST: 126 (21 words)
"""
import struct
from datetime import date
from typing import Optional

from shared.dmsii.constants import (
    RECORD_STATUS_NORMAL, NULL_PTR, WORD_SIZE,
    MEMBER_RECORD_SIZE, SHARE_RECORD_SIZE, LOAN_RECORD_SIZE, TRANSACTION_RECORD_SIZE,
)
from shared.dmsii.encoding import (
    encode_alpha, decode_alpha,
    encode_numeric, decode_numeric, numeric_byte_count,
    encode_burroughs_real, decode_burroughs_real,
    encode_date, decode_date,
)
from app.models.member import Member, MemberStatus
from app.models.share import Share, ShareType, ShareStatus
from app.models.loan import Loan, LoanType, LoanStatus, PaymentFreq
from app.models.transaction import Transaction, TransCode, AccountType


# ── Header + record assembly ──────────────────────────────────────────────────

def _make_header(total_bytes: int) -> bytes:
    assert total_bytes % WORD_SIZE == 0, f"record size {total_bytes} not word-aligned"
    word_count = total_bytes // WORD_SIZE
    return struct.pack(">H", (RECORD_STATUS_NORMAL << 12) | word_count)


def _make_ext_prefix(rsn: int) -> bytes:
    return b"\x00" * 6 + encode_burroughs_real(float(rsn))


def _assemble(content: bytes) -> bytes:
    total_raw = 2 + len(content)
    pad = (WORD_SIZE - total_raw % WORD_SIZE) % WORD_SIZE
    total = total_raw + pad
    header = _make_header(total)
    return header + content + b"\x00" * pad


def _check_status(record_bytes: bytes) -> bool:
    if len(record_bytes) < 2:
        return False
    status = (record_bytes[0] >> 4) & 0xF
    return status == RECORD_STATUS_NORMAL


def get_rsn(record_bytes: bytes) -> int:
    return int(decode_burroughs_real(record_bytes[8:14]))


def get_ptr_bytes(record_bytes: bytes, offset: int) -> bytes:
    return record_bytes[offset: offset + 6]


# ── CFM (Customer Master) ─────────────────────────────────────────────────────
# Field byte offsets within the on-disk record:
#   [0:2]    header
#   [2:14]   ext prefix  (Transtamp [2:8], RSN [8:14])
#   [14:18]  CFM-ACCT-NBR  NUMERIC(6) = 4 bytes
#   [18:43]  LAST-NAME     ALPHA(25)
#   [43:58]  FIRST-NAME    ALPHA(15)
#   [58:73]  MIDDLE-NAME   ALPHA(15)
#   [73:78]  TAX-ID-NBR    NUMERIC(9) = 5 bytes
#   [78:79]  TAX-ID-TYPE   ALPHA(1)
#   [79:83]  BIRTH-DATE    DATE       = 4 bytes
#   [83:113] ADDR-LINE-1   ALPHA(30)
#   [113:143] ADDR-LINE-2  ALPHA(30)
#   [143:163] CITY         ALPHA(20)
#   [163:165] STATE        ALPHA(2)
#   [165:175] ZIP          ALPHA(10)
#   [175:181] PHONE-HOME   NUMERIC(10) = 6 bytes
#   [181:187] BUS-PHONE    NUMERIC(10) = 6 bytes
#   [187:237] EMAIL        ALPHA(50)
#   [237:241] DT-OPENED    DATE       = 4 bytes
#   [241:242] STATUS       ALPHA(1)
#   [242:244] CUST-TYPE    ALPHA(2)
#   [244:250] SHARES-HEAD-PTR (6 bytes)
#   [250:256] LOANS-HEAD-PTR  (6 bytes)
#   [256:258] padding (2 bytes)

def pack_member(
    m: Member,
    rsn: int,
    shares_head: bytes = NULL_PTR,
    loans_head:  bytes = NULL_PTR,
) -> bytes:
    content = bytearray()
    content += _make_ext_prefix(rsn)                                         # [2:14]
    content += encode_numeric(m.member_nbr, 6)                              # [14:18]
    content += encode_alpha(m.last_name, 25)                                # [18:43]
    content += encode_alpha(m.first_name, 15)                               # [43:58]
    content += encode_alpha(m.middle_name, 15)                              # [58:73]
    content += encode_numeric(int(m.tax_id_nbr) if m.tax_id_nbr else 0, 9) # [73:78]
    content += encode_alpha(m.tax_id_type or "S", 1)                       # [78:79]
    content += encode_date(m.birth_date)                                     # [79:83]
    content += encode_alpha(m.addr_line_1, 30)                              # [83:113]
    content += encode_alpha(m.addr_line_2, 30)                              # [113:143]
    content += encode_alpha(m.city, 20)                                     # [143:163]
    content += encode_alpha(m.state, 2)                                     # [163:165]
    content += encode_alpha(m.zip, 10)                                      # [165:175]
    content += encode_numeric(int(m.phone_home) if m.phone_home else 0, 10) # [175:181]
    content += encode_numeric(int(m.bus_phone) if m.bus_phone else 0, 10)  # [181:187]
    content += encode_alpha(m.email, 50)                                    # [187:237]
    content += encode_date(m.dt_opened)                                     # [237:241]
    content += encode_alpha(m.status.value, 1)                              # [241:242]
    content += encode_alpha(m.cust_type, 2)                                 # [242:244]
    content += shares_head                                                   # [244:250]
    content += loans_head                                                    # [250:256]
    record = _assemble(bytes(content))
    assert len(record) == MEMBER_RECORD_SIZE, f"CFM record {len(record)} != {MEMBER_RECORD_SIZE}"
    return record


def unpack_member(b: bytes) -> Optional[Member]:
    if not _check_status(b):
        return None
    try:
        raw_tax_id = decode_numeric(b[73:78], 9)
        return Member(
            member_nbr  = decode_numeric(b[14:18], 6),
            last_name   = decode_alpha(b[18:43]),
            first_name  = decode_alpha(b[43:58]),
            middle_name = decode_alpha(b[58:73]),
            tax_id_nbr  = str(raw_tax_id).zfill(9) if raw_tax_id else "",
            tax_id_type = decode_alpha(b[78:79]) or "S",
            birth_date  = decode_date(b[79:83]),
            addr_line_1 = decode_alpha(b[83:113]),
            addr_line_2 = decode_alpha(b[113:143]),
            city        = decode_alpha(b[143:163]),
            state       = decode_alpha(b[163:165]),
            zip         = decode_alpha(b[165:175]),
            phone_home  = str(decode_numeric(b[175:181], 10)) if decode_numeric(b[175:181], 10) else "",
            bus_phone   = str(decode_numeric(b[181:187], 10)) if decode_numeric(b[181:187], 10) else "",
            email       = decode_alpha(b[187:237]),
            dt_opened   = decode_date(b[237:241]) or date.today(),
            status      = MemberStatus(decode_alpha(b[241:242]) or "A"),
            cust_type   = decode_alpha(b[242:244]) or "RE",
        )
    except Exception:
        return None


# ── SAVINGS (S-) ──────────────────────────────────────────────────────────────
# Field byte offsets:
#   [0:2]   header
#   [2:14]  ext prefix
#   [14:18] CIF-NBR       NUMERIC(6) = 4 bytes
#   [18:21] ACCT-NBR      NUMERIC(4) = 3 bytes
#   [21:23] ACCT-TYPE     ALPHA(2)
#   [23:27] OPENING-DT    DATE
#   [27:28] STATUS        ALPHA(1)
#   [28:35] ACCT-BAL      NUMERIC(12) = 7 bytes
#   [35:42] AVAIL-BAL     NUMERIC(12) = 7 bytes
#   [42:46] INT-RATE      NUMERIC(7)  = 4 bytes
#   [46:50] DIV-RATE      NUMERIC(7)  = 4 bytes
#   [50:54] MAT-DT        DATE
#   [54:61] MIN-BAL       NUMERIC(12) = 7 bytes
#   [61:68] YTD-INT       NUMERIC(12) = 7 bytes
#   [68:72] DT-LAST-ACT   DATE
#   [72:78] OWNER-PTR     (→ CFM)
#   [78:84] NEXT-PTR      (→ next SAVINGS in CFM set)
#   [84:90] PREV-PTR      (→ prev SAVINGS)
#   [90:96] HIST-HEAD-PTR (→ first SAVINGS_HIST for this account)

def pack_share(
    s: Share,
    rsn: int,
    owner_ptr:  bytes = NULL_PTR,
    next_ptr:   bytes = NULL_PTR,
    prev_ptr:   bytes = NULL_PTR,
    trans_head: bytes = NULL_PTR,
) -> bytes:
    content = bytearray()
    content += _make_ext_prefix(rsn)
    content += encode_numeric(s.member_nbr, 6)        # [14:18]
    content += encode_numeric(s.acct_nbr, 4)           # [18:21]
    content += encode_alpha(s.share_type.value, 2)    # [21:23]
    content += encode_date(s.opening_dt)               # [23:27]
    content += encode_alpha(s.status.value, 1)        # [27:28]
    content += encode_numeric(s.balance, 12)          # [28:35]
    content += encode_numeric(s.avail_balance, 12)    # [35:42]
    content += encode_numeric(s.interest_rate, 7)     # [42:46]
    content += encode_numeric(s.dividend_rate, 7)     # [46:50]
    content += encode_date(s.maturity_date)           # [50:54]
    content += encode_numeric(s.minimum_balance, 12)  # [54:61]
    content += encode_numeric(s.ytd_int, 12)          # [61:68]
    content += encode_date(s.dt_last_act)             # [68:72]
    content += owner_ptr                              # [72:78]
    content += next_ptr                               # [78:84]
    content += prev_ptr                               # [84:90]
    content += trans_head                             # [90:96]
    record = _assemble(bytes(content))
    assert len(record) == SHARE_RECORD_SIZE, f"SAVINGS record {len(record)} != {SHARE_RECORD_SIZE}"
    return record


def unpack_share(b: bytes) -> Optional[Share]:
    if not _check_status(b):
        return None
    try:
        return Share(
            member_nbr      = decode_numeric(b[14:18], 6),
            acct_nbr        = decode_numeric(b[18:21], 4),
            share_type      = ShareType(decode_alpha(b[21:23]) or "S"),
            opening_dt      = decode_date(b[23:27]) or date.today(),
            status          = ShareStatus(decode_alpha(b[27:28]) or "A"),
            balance         = decode_numeric(b[28:35], 12),
            avail_balance   = decode_numeric(b[35:42], 12),
            interest_rate   = decode_numeric(b[42:46], 7),
            dividend_rate   = decode_numeric(b[46:50], 7),
            maturity_date   = decode_date(b[50:54]),
            minimum_balance = decode_numeric(b[54:61], 12),
            ytd_int         = decode_numeric(b[61:68], 12),
            dt_last_act     = decode_date(b[68:72]),
        )
    except Exception:
        return None


# ── LOAN (L-) ─────────────────────────────────────────────────────────────────
# Field byte offsets:
#   [0:2]   header
#   [2:14]  ext prefix
#   [14:18] CIF-NBR     NUMERIC(6) = 4 bytes
#   [18:21] ACCT-NBR    NUMERIC(4) = 3 bytes
#   [21:23] LOAN-TYPE   ALPHA(2)
#   [23:27] OPENING-DT  DATE
#   [27:31] MAT-DT      DATE
#   [31:32] STATUS      ALPHA(1)
#   [32:39] ORIG-AMT    NUMERIC(12) = 7 bytes
#   [39:46] CUR-BAL     NUMERIC(12) = 7 bytes
#   [46:50] INT-RATE    NUMERIC(7)  = 4 bytes
#   [50:57] PMT-AMT     NUMERIC(12) = 7 bytes
#   [57:58] PMT-FREQ    ALPHA(1)
#   [58:62] NEXT-DUE-DT DATE
#   [62:64] DAYS-PAST   NUMERIC(3)  = 2 bytes
#   [64:71] YTD-INT     NUMERIC(12) = 7 bytes
#   [71:77] OWNER-PTR   (→ CFM)
#   [77:83] NEXT-PTR    (→ next LOAN)
#   [83:89] PREV-PTR    (→ prev LOAN)
#   [89:95] HIST-HEAD-PTR (→ first LOAN_HIST)
#   [95:96] padding

def pack_loan(
    l: "Loan",
    rsn: int,
    owner_ptr:  bytes = NULL_PTR,
    next_ptr:   bytes = NULL_PTR,
    prev_ptr:   bytes = NULL_PTR,
    trans_head: bytes = NULL_PTR,
) -> bytes:
    content = bytearray()
    content += _make_ext_prefix(rsn)
    content += encode_numeric(l.member_nbr, 6)         # [14:18]
    content += encode_numeric(l.acct_nbr, 4)            # [18:21]
    content += encode_alpha(l.loan_type.value, 2)     # [21:23]
    content += encode_date(l.opening_dt)               # [23:27]
    content += encode_date(l.maturity_date)            # [27:31]
    content += encode_alpha(l.status.value, 1)        # [31:32]
    content += encode_numeric(l.orig_amt, 12)          # [32:39]
    content += encode_numeric(l.cur_bal, 12)           # [39:46]
    content += encode_numeric(l.interest_rate, 7)     # [46:50]
    content += encode_numeric(l.pmt_amt, 12)           # [50:57]
    content += encode_alpha(l.pmt_freq.value, 1)      # [57:58]
    content += encode_date(l.next_due_dt)              # [58:62]
    content += encode_numeric(l.days_past_due, 3)     # [62:64]
    content += encode_numeric(l.ytd_int, 12)           # [64:71]
    content += owner_ptr                               # [71:77]
    content += next_ptr                                # [77:83]
    content += prev_ptr                                # [83:89]
    content += trans_head                              # [89:95]
    record = _assemble(bytes(content))
    assert len(record) == LOAN_RECORD_SIZE, f"LOAN record {len(record)} != {LOAN_RECORD_SIZE}"
    return record


def unpack_loan(b: bytes) -> Optional["Loan"]:
    if not _check_status(b):
        return None
    try:
        return Loan(
            member_nbr    = decode_numeric(b[14:18], 6),
            acct_nbr      = decode_numeric(b[18:21], 4),
            loan_type     = LoanType(decode_alpha(b[21:23]) or "CO"),
            opening_dt    = decode_date(b[23:27]) or date.today(),
            maturity_date = decode_date(b[27:31]),
            status        = LoanStatus(decode_alpha(b[31:32]) or "A"),
            orig_amt      = decode_numeric(b[32:39], 12),
            cur_bal       = decode_numeric(b[39:46], 12),
            interest_rate = decode_numeric(b[46:50], 7),
            pmt_amt       = decode_numeric(b[50:57], 12),
            pmt_freq      = PaymentFreq(decode_alpha(b[57:58]) or "M"),
            next_due_dt   = decode_date(b[58:62]),
            days_past_due = decode_numeric(b[62:64], 3),
            ytd_int       = decode_numeric(b[64:71], 12),
        )
    except Exception:
        return None


# ── SAVINGS_HIST / LOAN_HIST (SH- / LH-) ─────────────────────────────────────
# Field byte offsets:
#   [0:2]    header
#   [2:14]   ext prefix
#   [14:21]  TRN-SEQ      NUMERIC(12) = 7 bytes
#   [21:25]  CIF-NBR      NUMERIC(6)  = 4 bytes
#   [25:28]  ACCT-NBR     NUMERIC(4)  = 3 bytes
#   [28:29]  ACCT-TYPE    ALPHA(1)
#   [29:31]  TRN-CODE     ALPHA(2)               ← 2-char Miser codes (DP, WD, TR, …)
#   [31:35]  TRN-DT       DATE
#   [35:39]  TRN-TM       NUMERIC(6)  = 4 bytes
#   [39:46]  AMT          NUMERIC(12) = 7 bytes
#   [46:53]  BAL-AFTER    NUMERIC(12) = 7 bytes
#   [53:83]  DESC         ALPHA(30)
#   [83:89]  TEL-NBR      ALPHA(6)
#   [89:104] TRACE-NBR    ALPHA(15)
#   [104:105] REV-FLAG    ALPHA(1)
#   [105:111] OWNER-PTR   (→ SAVINGS or LOAN)
#   [111:117] NEXT-PTR    (→ next history record)
#   [117:123] PREV-PTR    (→ prev history record)
#   [123:126] padding (3 bytes)

def pack_transaction(
    t: Transaction,
    rsn: int,
    owner_ptr: bytes = NULL_PTR,
    next_ptr:  bytes = NULL_PTR,
    prev_ptr:  bytes = NULL_PTR,
) -> bytes:
    content = bytearray()
    content += _make_ext_prefix(rsn)
    content += encode_numeric(t.trans_seq, 12)          # [14:21]
    content += encode_numeric(t.member_nbr, 6)          # [21:25]
    content += encode_numeric(t.acct_nbr, 4)            # [25:28]
    content += encode_alpha(t.account_type.value, 1)   # [28:29]
    content += encode_alpha(t.trn_code.value, 2)       # [29:31]
    content += encode_date(t.trn_dt)                   # [31:35]
    content += encode_numeric(t.trn_tm, 6)              # [35:39]
    content += encode_numeric(t.amt, 12)                # [39:46]
    content += encode_numeric(t.bal_after, 12)          # [46:53]
    content += encode_alpha(t.desc, 30)                 # [53:83]
    content += encode_alpha(t.tel_nbr, 6)               # [83:89]
    content += encode_alpha(t.trace_nbr, 15)           # [89:104]
    content += encode_alpha(t.rev_flag, 1)              # [104:105]
    content += owner_ptr                               # [105:111]
    content += next_ptr                                # [111:117]
    content += prev_ptr                                # [117:123]
    record = _assemble(bytes(content))
    assert len(record) == TRANSACTION_RECORD_SIZE, (
        f"HIST record {len(record)} != {TRANSACTION_RECORD_SIZE}"
    )
    return record


def unpack_transaction(b: bytes) -> Optional[Transaction]:
    if not _check_status(b):
        return None
    try:
        return Transaction(
            trans_seq    = decode_numeric(b[14:21], 12),
            member_nbr   = decode_numeric(b[21:25], 6),
            acct_nbr     = decode_numeric(b[25:28], 4),
            account_type = AccountType(decode_alpha(b[28:29]) or "S"),
            trn_code     = TransCode(decode_alpha(b[29:31]) or "DP"),
            trn_dt       = decode_date(b[31:35]) or date.today(),
            trn_tm       = decode_numeric(b[35:39], 6),
            amt          = decode_numeric(b[39:46], 12),
            bal_after    = decode_numeric(b[46:53], 12),
            desc         = decode_alpha(b[53:83]),
            tel_nbr      = decode_alpha(b[83:89]),
            trace_nbr    = decode_alpha(b[89:104]),
            rev_flag     = decode_alpha(b[104:105]) or "N",
        )
    except Exception:
        return None
