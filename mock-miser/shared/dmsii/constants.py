"""DMSII format constants.

Sources: Unisys ClearPath MCP 21.0 DASDL reference, Databridge 7.0 docs.
Status markers: [VERIFIED] from official docs, [DECISION] our choice.
"""
import struct
from enum import IntEnum

from shared.dmsii.platform_facts import AuditRecordType, WORD_SIZE  # noqa: F401  (platform facts; re-exported)

# The mock's own format choices (block size, record sizes and offsets, data set numbers). Not part of
# the package for the client's environment; platform facts are in platform.py.

# ── Hardware ──────────────────────────────────────────────────────────────────
EBCDIC_SPACE = 0x40     # EBCDIC space character  [VERIFIED]
NULL_PTR = b'\x00' * WORD_SIZE  # Null Absolute Address (empty set pointer)

# ── Record header status flags (high nibble of header word) ──────────────────
RECORD_STATUS_NORMAL  = 0x4   # 0b0100 — active record   [DECISION based on DMSII_SPEC 3.4]
RECORD_STATUS_DELETED = 0x2   # 0b0010 — logically deleted
RECORD_STATUS_FREE    = 0x0   # 0b0000 — free space

# ── Audit trail ───────────────────────────────────────────────────────────────
AUDIT_BLOCK_WORDS = 900                          # [DECISION — the mock's size; DASDL default is 9000, see DMSII_SPEC 4.3]
AUDIT_BLOCK_BYTES = AUDIT_BLOCK_WORDS * WORD_SIZE  # 5400 bytes
AUDIT_BLOCK_HEADER_SIZE = 20                     # [DECISION — see DMSII_SPEC 4.4]
AUDIT_DATA_AREA_SIZE = AUDIT_BLOCK_BYTES - AUDIT_BLOCK_HEADER_SIZE  # 5380 bytes
MAX_BLOCKS_PER_AUDIT_FILE = 50                   # [DECISION] roll at 270,000 bytes

# ── Dataset identifiers ───────────────────────────────────────────────────────
# Names align with real Affinity Edge DASDL dataset prefixes.
class DatasetID(IntEnum):
    CFM          = 1   # Customer Master File (CFM-)  — members / CIF
    SAVINGS      = 2   # Savings accounts (S-)
    LOAN         = 3   # Loan accounts (L-)
    SAVINGS_HIST = 4   # Savings transaction history (SH-)
    LOAN_HIST    = 5   # Loan transaction history (LH-)

# ── Audit record type codes ───────────────────────────────────────────────────
# AuditRecordType (names [VERIFIED]; the mock's byte codes [DECISION], DMSII_SPEC 4.5) is defined in
# platform.py and imported above.

# ── Fixed on-disk record sizes ────────────────────────────────────────────────
# All must be multiples of WORD_SIZE (6 bytes). See DMSII_SPEC section 6.
#
#   CFM:          2 + 12 + 230 + 12 (2 head ptrs) = 256  → pad 2  → 258  (43 words)
#                 230 = 4+25+15+15+5+1+4+30+30+20+2+10+6+6+50+4+1+2
#   SAVINGS:      2 + 12 +  58 + 24 (own/nxt/prv/hist-head) = 96          (16 words)
#                 58  = 4+3+2+4+1+7+7+4+4+4+7+7+4
#   LOAN:         2 + 12 +  57 + 24 = 95 → pad 1 → 96                     (16 words)
#                 57  = 4+3+2+4+4+1+7+7+4+7+1+4+2+7
#   SAVINGS_HIST / LOAN_HIST:
#                 2 + 12 +  91 + 18 (own/nxt/prv) = 123 → pad 3 → 126    (21 words)
#                 91  = 7+4+3+1+2+4+4+7+7+30+6+15+1

MEMBER_RECORD_SIZE      = 258
SHARE_RECORD_SIZE       = 96
LOAN_RECORD_SIZE        = 96
TRANSACTION_RECORD_SIZE = 126

# ── Byte offsets for pointer fields (within on-disk record) ──────────────────
# Used for partial in-place updates of just the pointer bytes.

# CFM pointers (after header[0:2] + ext[2:14] + 230 field bytes = 244)
MEMBER_SHARES_HEAD_OFFSET = 244   # 6 bytes [244:250]  → first SAVINGS record
MEMBER_LOANS_HEAD_OFFSET  = 250   # 6 bytes [250:256]  → first LOAN record

# SAVINGS pointers (after header[0:2] + ext[2:14] + 58 field bytes = 72)
SHARE_OWNER_PTR_OFFSET  = 72   # → CFM                [72:78]
SHARE_NEXT_PTR_OFFSET   = 78   # → next SAVINGS       [78:84]
SHARE_PREV_PTR_OFFSET   = 84   # → prev SAVINGS       [84:90]
SHARE_TRANS_HEAD_OFFSET = 90   # → first SAVINGS_HIST [90:96]

# LOAN pointers (after header[0:2] + ext[2:14] + 57 field bytes = 71)
LOAN_OWNER_PTR_OFFSET   = 71   # → CFM                [71:77]
LOAN_NEXT_PTR_OFFSET    = 77   # → next LOAN          [77:83]
LOAN_PREV_PTR_OFFSET    = 83   # → prev LOAN          [83:89]
LOAN_TRANS_HEAD_OFFSET  = 89   # → first LOAN_HIST    [89:95]

# SAVINGS_HIST / LOAN_HIST pointers (after header[0:2] + ext[2:14] + 91 field bytes = 105)
TXN_OWNER_PTR_OFFSET = 105   # → SAVINGS or LOAN     [105:111]
TXN_NEXT_PTR_OFFSET  = 111   # → next history record  [111:117]
TXN_PREV_PTR_OFFSET  = 117   # → prev history record  [117:123]
