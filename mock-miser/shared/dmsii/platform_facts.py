"""Facts of the Unisys ClearPath / DMSII platform that the tools rely on, and nothing site-specific.

Everything here holds for any DMSII database: the 48-bit word, and the names of DMSII's audit record
types. The mock's own choices (block size, record sizes, data set numbers) live in constants.py, which
is not part of the package for the client's environment.
"""
from enum import IntEnum

WORD_SIZE = 6           # 48-bit words = 6 bytes  [VERIFIED, DASDL manual]


class AuditRecordType(IntEnum):
    """DMSII audit record types, by name [VERIFIED]. The packaged tools use only the names: which byte
    code means which type is a setting (record_type_codes). The numeric values here are the codes the
    mock writes [DECISION, DMSII_SPEC 4.5] and are not used to read real files."""
    BTR   = 0x01   # Begin Transaction
    ETR   = 0x02   # End Transaction
    BIO   = 0x03   # Before Image Operation
    DSM   = 0x04   # Data Set Modification (after image)
    DSD   = 0x05   # Data Set Descriptor
    DSC   = 0x06   # Data Set Change
    CCD   = 0x07   # Control Checkpoint
    LGRR  = 0x08   # Logical Group Record
    STRDC = 0x09   # Structure Data Change
    QP    = 0x0A   # Quiet Point
