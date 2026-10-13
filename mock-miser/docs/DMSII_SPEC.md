# DMSII Format Specification

This document captures everything known about the physical binary format of DMSII files
and audit trails, derived from:
- **Unisys ClearPath MCP 21.0 DASDL Programming Reference Manual** (official, verified)
- **Micro Focus / Rocket Software Databridge 7.0 documentation** (verified)
- **Web research**: Burroughs A-Series architecture sources, comp.sys.unisys, Wikipedia

Status legend:
  [VERIFIED]  - Confirmed from official Unisys/Databridge documentation
  [INFERRED]  - Reasonable inference from architecture; likely correct, not confirmed
  [UNKNOWN]   - Not found in public sources; implementation decision required
  [DECISION]  - We made an explicit implementation choice; document it

---

## 1. Hardware Platform

| Property         | Value                                    | Status     |
|------------------|------------------------------------------|------------|
| Architecture     | Unisys A-Series (formerly Burroughs)     | VERIFIED   |
| Word size        | 48 bits (6 bytes)                        | VERIFIED   |
| Digit size       | 4 bits (one nibble)                      | VERIFIED   |
| Character set    | EBCDIC (8-bit, code page 037 US)         | VERIFIED   |
| Byte order       | Big-endian                               | VERIFIED   |
| Numeric encoding | Packed BCD (4 bits per decimal digit)    | VERIFIED   |
| Floating point   | 48-bit Burroughs format (base-8 exp)     | VERIFIED   |

---

## 2. DMSII Data Types

All types verified from: Unisys ClearPath MCP 21.0 DASDL Programming Reference Manual,
section-000019642.html "Data Item Types".

### 2.1 ALPHA(n)

| Property    | Value                                                |
|-------------|------------------------------------------------------|
| Encoding    | EBCDIC 8-bit characters                              |
| Byte size   | n bytes (exactly)                                    |
| Alignment   | 8-bit (byte) boundary                               |
| Padding     | EBCDIC space = 0x40 (right-padded)                  |
| Max length  | 65,535 bytes                                         |

Python encoding: `text.encode('cp037').ljust(n, b'\x40')[:n]`

### 2.2 NUMERIC(n)

| Property       | Value                                              |
|----------------|----------------------------------------------------|
| Encoding       | Packed BCD (4 bits per decimal digit)              |
| Digit boundary | 4-bit (nibble) boundaries                          |
| Sign           | Leftmost 4-bit nibble (different from IBM EBCDIC!) |
| Sign values    | 0xD (1101) = negative; anything else = positive    |
| Positive norm  | 0xC (1100) = canonical positive                    |
| Unsigned size  | ceil(n / 2) bytes                                  |
| Signed size    | ceil((n + 1) / 2) bytes (leftmost nibble = sign)  |
| Max digits     | 23 unsigned, 22 signed                             |

**Important**: DMSII puts the sign nibble at the LEFTMOST position.
This is opposite to IBM EBCDIC packed decimal (which puts sign at rightmost).

Layout for signed NUMERIC(6) storing value 123456:
```
Nibble positions: [S][1][2][3][4][5][6]
Byte positions:   [byte0  ][byte1  ][byte2  ][byte3  ]
                  [0xC1   ][0x23   ][0x45   ][0x60   ]
  S=0xC (positive), digits=1,2,3,4,5,6, pad nibble=0 at end
```
Wait — "sign occupying the leftmost digit" with n=6: 1 sign + 6 data = 7 nibbles = 4 bytes.

Signed NUMERIC(6) byte count: ceil((6+1)/2) = ceil(3.5) = 4 bytes
  Bytes: [Sgn+D1][D2+D3][D4+D5][D6+pad]
         [0xC1  ][0x23 ][0x45 ][0x60  ]  for value 123456 (positive)
         [0xD1  ][0x23 ][0x45 ][0x60  ]  for value -123456 (negative)

Unsigned NUMERIC(6) byte count: ceil(6/2) = 3 bytes
  Bytes: [D1+D2][D3+D4][D5+D6]
         [0x12 ][0x34 ][0x56 ]  for value 123456

Python packing (signed NUMERIC(n)):
```python
def encode_numeric_signed(value: int, digits: int) -> bytes:
    # Total nibbles = digits + 1 (sign)
    total_nibbles = digits + 1
    byte_count = (total_nibbles + 1) // 2

    sign_nibble = 0xC if value >= 0 else 0xD
    abs_val = abs(value)

    # Build nibble list: [sign, d1, d2, ..., dn] left to right
    nibbles = [sign_nibble]
    for i in range(digits - 1, -1, -1):
        nibbles.append((abs_val // (10 ** i)) % 10)

    # Pad to even count
    if len(nibbles) % 2 != 0:
        nibbles.append(0)

    # Pack pairs into bytes
    result = bytearray()
    for i in range(0, len(nibbles), 2):
        result.append((nibbles[i] << 4) | nibbles[i+1])

    return bytes(result)
```

### 2.3 REAL

| Property    | Value                                                |
|-------------|------------------------------------------------------|
| Encoding    | 48-bit Burroughs floating point                      |
| Byte size   | 6 bytes (one 48-bit word)                            |
| Alignment   | 8-bit (byte) boundary                               |
| Max digits  | 12 unsigned, 11 signed (informational only)          |

**48-bit Burroughs floating point bit layout** [VERIFIED]:
```
Bit 47:      Unused (always 0)
Bit 46:      Sign of number (0 = positive, 1 = negative)
Bit 45:      Sign of exponent (0 = positive exp, 1 = negative exp)
Bits 44-39:  6-bit exponent value (base 8 = octal)
Bits 38-0:   39-bit mantissa (fractional part in octal base)
```

The value represented is: (-1)^sign × mantissa × 8^(exp_sign ? -exp : exp)

For RSNs (Record Serial Numbers) stored as REAL: sequential integers (1, 2, 3...)
encoded as Burroughs floating point.

Python encoding for integer RSNs:
```python
import struct

def encode_burroughs_real(value: float) -> bytes:
    """Encode value as 48-bit Burroughs floating point."""
    if value == 0.0:
        return b'\x00' * 6

    sign_bit = 1 if value < 0 else 0
    abs_val = abs(value)

    # Find exponent in base 8: abs_val = mantissa × 8^exp
    # where 1/8 <= mantissa < 1 (normalized)
    import math
    exp = math.ceil(math.log(abs_val, 8))
    mantissa = abs_val / (8 ** exp)

    # Adjust if mantissa >= 1 (shouldn't happen but guard)
    while mantissa >= 1.0:
        exp += 1
        mantissa /= 8
    while mantissa < 1/8 and mantissa > 0:
        exp -= 1
        mantissa *= 8

    exp_sign = 1 if exp < 0 else 0
    exp_val = abs(exp) & 0x3F  # 6 bits

    # 39-bit mantissa: mantissa × 2^39 as integer
    mantissa_int = int(mantissa * (2**39)) & 0x7FFFFFFFFF

    # Pack into 48 bits
    word = 0
    word |= sign_bit << 46
    word |= exp_sign << 45
    word |= exp_val << 39
    word |= mantissa_int

    return word.to_bytes(6, 'big')
```

### 2.4 DATE

| Property    | Value                                                |
|-------------|------------------------------------------------------|
| Encoding    | Binary integer (not packed BCD)                      |
| Byte size   | 4 bytes [INFERRED — see note]                       |
| Format      | YYYYMMDD as integer (e.g., 20240115 = Jan 15, 2024) |
| Range       | 10000000 to 89999999                                 |
| Alignment   | [INFERRED] byte boundary                            |

**Note on DATE byte size**: The official Unisys docs specify range 10000000-89999999
(8 decimal digits), which requires 4 bytes as an unsigned integer
(max value 99,999,999 = 0x5F5E0FF < 2^32). One Databridge source mentioned "3 bytes"
for DATE, likely referring to a legacy YYMMDD format. Modern DMSII uses YYYYMMDD = 4 bytes.

**[DECISION]**: We implement DATE as 4-byte big-endian unsigned integer (YYYYMMDD).
This aligns with the official Unisys range documentation.

```python
def encode_date(d: date) -> bytes:
    value = d.year * 10000 + d.month * 100 + d.day
    return struct.pack('>I', value)  # big-endian uint32
```

### 2.5 NUMBER(n)

| Property    | Value                                                |
|-------------|------------------------------------------------------|
| Encoding    | Unsigned integer in binary                           |
| Byte size   | [INFERRED] ceil(n * log2(10) / 8) bytes, word-padded|
| Notes       | n-digit number as binary integer                     |

For NUMBER(4) (AL-AFN field): max value 9999 fits in 2 bytes (uint16).
**[DECISION]**: NUMBER(4) = 2 bytes big-endian uint16.

### 2.6 FIELD(n bits)

| Property    | Value                                                |
|-------------|------------------------------------------------------|
| Encoding    | Unsigned binary integer                              |
| Bit size    | n bits                                               |
| Storage     | Rounded up to next 4-bit (nibble) boundary          |
| Max size    | 48 bits                                              |
| Max value   | (2^39) - 1 when n > 39, else (2^n) - 1             |
| Alignment   | 4-bit (digit/nibble) boundary                       |

### 2.7 BOOLEAN

| Property    | Value                              |
|-------------|------------------------------------|
| Encoding    | 4-bit nibble, LSB only significant |
| Values      | TRUE = 0x1, FALSE = 0x0           |
| Alignment   | 4-bit (nibble) boundary           |

---

## 3. Record Structure

### 3.1 Alignment Rules [VERIFIED]

Source: Unisys DASDL section-000019406.html

Items within a record align by category:

| Boundary         | Data Types                                          |
|------------------|-----------------------------------------------------|
| Word (6 bytes)   | Record itself, embedded link/dataset references     |
| Byte (1 byte)    | ALPHA, Group items, REAL items, Filler             |
| Digit (4 bits)   | NUMERIC, FIELD, BOOLEAN, Link items, control items |

**Records always begin on word (6-byte) boundaries.** [VERIFIED]

Between records: padding bytes (0x00) inserted to reach next 6-byte boundary.

### 3.2 Field Layout Within a Record

Fields are laid out in DASDL declaration order. Because NUMERIC/FIELD/BOOLEAN use
nibble alignment (not byte alignment), you must track a "current bit offset" within
the record and align each field to its required boundary.

Example: MEMBER-NBR NUMERIC(6) + STATUS ALPHA(1)
```
Offset  Size     Field
------  -------  -----
bit 0   32 bits  MEMBER-NBR: signed NUMERIC(6) = ceil(7/2) = 4 bytes
         [sign nibble][digit nibbles] — starts at bit 0
bit 32  8 bits   STATUS: ALPHA(1) byte-aligned — must advance to next byte boundary
                 bit 32 is already byte-aligned (32/8 = 4)
```

### 3.3 Extended Record Prefix [VERIFIED]

When a dataset is declared with the EXTENDED attribute, each record gets a 12-byte
prefix before the data fields:

```
Offset  Size  Content
------  ----  -------
0       6     Transtamp word (lock word for concurrency control)
6       6     RSN (Record Serial Number) — stored as REAL (6-byte Burroughs float)
12+     N     User-defined data fields (in DASDL declaration order)
```

FIS Miser likely uses EXTENDED on all datasets (RSN is required for audit trail
before/after images to reference specific records). **[INFERRED]**

### 3.4 Record Header [INFERRED — official binary format not found in public docs]

DMSII data set records have a control header. Based on available documentation
(B1700 DMSII Reference Manual architecture + general DMSII design):

**Short record header (2 bytes, for records < 4096 words)**:
```
Bits 15-12: Status flags (4 bits)
             0b0100 (0x4) = normal active record
             0b0010 (0x2) = deleted record
             0b0000 (0x0) = free space
Bits 11-0:  Record length in 48-bit words (12 bits, max 4095)
```

**Long record header (4 bytes, for records >= 4096 words)**:
```
Bits 31-28: Status flags (4 bits, same values)
Bit 27:     Long header indicator (= 1)
Bits 26-0:  Record length in 48-bit words (27 bits)
```

**[DECISION]**: We implement the short record header (2 bytes) for all records.
Records in a credit union mock will be well under the 4,095-word limit.

Record length is in 48-bit WORDS (6 bytes each), not bytes.
Total record bytes = header_bytes + word_length × 6

### 3.5 Absolute Address (AA) Word [VERIFIED — structure; WAF bits INFERRED]

The AA (Absolute Address) is used for set pointers (forward/back/owner links).
Size: 6 bytes (one 48-bit word).

```
Bits 47-28: BAF (Block Address Field) — 20 bits, identifies the block in the file
Bits 27-16: [INFERRED] WAF (Word Address Field) — word offset within block
Bits 15-0:  [INFERRED] Reserved/zeros
```

A null (empty) pointer is represented as all-zeros: `\x00\x00\x00\x00\x00\x00`

For our mock, we use a simplified encoding:
- BAF = record sequence number (record index in file)
- WAF = 0 (one record per "block" in our simplification)

---

## 4. DMSII Audit Trail Format

### 4.1 Audit File Naming [VERIFIED]

Format: `{DATABASENAME}AUDIT{nnnn}` where nnnn is the AFN (Audit File Number, 0001-9999).

For mock-miser (database name = MISER):
```
MISERAUDIT0001
MISERAUDIT0002
...
```
Note: No spaces. The database name and AUDIT literal are concatenated directly.

**[DECISION]**: Store as files named `MISER_AUDIT_0001` in `data/output/` directory.
(A `FILEMAP.txt` mapping to MCP names was planned but is not implemented; the mapping is
the fixed pattern above.)

### 4.2 Audit Location Coordinates [VERIFIED]

Source: Databridge 7.0 documentation, DMSII Client DASDL

Position within the audit trail is tracked using 4 values, from the DMSII Client DASDL:

```dasdl
AL-STRNUM:  NUMBER(4)  INITIALVALUE 0   -- structure number
AL-RECTYPE: NUMBER(3)  INITIALVALUE 0   -- record type
AL-MODE:    NUMBER(1)  INITIALVALUE 0   -- mode flag
AL-AFN:     NUMBER(4)  INITIALVALUE 0   -- Audit File Number (1-9999)
AL-ABSN:    REAL(S11)  INITIALVALUE 0   -- Audit Block Serial Number (10-digit)
AL-SEG:     REAL(S11)  INITIALVALUE 0   -- Segment
AL-INX:     REAL(S11)  INITIALVALUE 0   -- Index
AL-TIME:    REAL       INITIALVALUE 0   -- Timestamp
AL-HOSTINFO:REAL       INITIALVALUE 0   -- Host information
```

Key details:
- **AFN**: NUMBER(4) = 4-digit integer, 2 bytes (max 9999)
- **ABSN**: REAL type (S11) = 6-byte Burroughs float, 10-digit value, monotonically increasing
- **SEG**: REAL type (S11) = 6-byte Burroughs float, segment within block
- **INX**: REAL type (S11) = 6-byte Burroughs float, index within segment
- **AL-TIME**: REAL = 6-byte Burroughs float timestamp

### 4.3 Audit Block Size [VERIFIED — DASDL manual; mock size is a DECISION]

Source: Unisys DASDL Programming Reference Manual 8600 0213-423 (MCP 21.0). This replaces the earlier
900-word "default" attributed to Databridge documentation, which the manual contradicts.

| Property         | Value                    |
|------------------|--------------------------|
| Default BLOCKSIZE| 9,000 words = 54,000 bytes |
| Maximum BLOCKSIZE| 65,460 words             |
| Minimum BLOCKSIZE| [UNKNOWN]                |

BLOCKSIZE is declared in the DASDL AUDIT TRAIL section, and the manual notes that DBS "can generate
audit blocks up to four times larger than declared". A site's real size must come from its DASDL.

**[DECISION]** The mock writes 900-word (5,400-byte) blocks. Any size is valid DASDL, and the envelope
scanner infers the size from the bytes (its fallback when inference fails is the 54,000-byte default).
Changing the mock's size makes existing files in `core/data/output` unreadable; reset them if you do.

### 4.3.1 Audit Block Checksum [VERIFIED — exists by default; layout UNKNOWN]

The manual gives `CHECKSUM = TRUE` as the audit-trail default: a checksum word is appended to the end of
each block. Its position relative to the block's padding and its algorithm are not documented.

- The envelope scanner treats a 0-3 word block trailer as a search bound: one size for the whole file,
  inferred from blocks whose padding is followed by non-fill bytes (`infer_block_trailer`).
- The mock can write a 6-byte trailer (`AuditWriter(checksum_trailers=True)`, off by default); its
  checksum is a placeholder byte sum, not the DMSII algorithm.

### 4.4 Audit Block Structure [INFERRED — proprietary format not public]

An audit file consists of sequential fixed-size blocks (900 words in the mock).
Each block contains a header followed by audit records.

**Proposed block header** (our implementation):
```
Offset  Bytes  Field       Description
------  -----  -----       -----------
0       6      ABSN        Audit Block Serial Number (48-bit Burroughs REAL)
6       2      AFN         Audit File Number (uint16, big-endian)
8       2      BLOCK-SEQ   Block sequence within file (uint16, big-endian)
10      2      RECORD-COUNT Number of audit records in this block (uint16)
12      6      TIMESTAMP   Block creation time (48-bit Burroughs REAL)
18      2      DATA-LEN    Length of data area in bytes (uint16)
20      N      RECORDS     Audit records (variable, see 4.5)
5380    20     PADDING     Zero fill to 5,400 bytes (900 words)
```

### 4.5 Audit Record Types [VERIFIED — names; byte codes UNKNOWN]

| Code   | Name                  | Description                              |
|--------|-----------------------|------------------------------------------|
| BTR    | Begin Transaction     | Marks start of atomic transaction        |
| ETR    | End Transaction       | Marks commit of transaction              |
| BIO    | Before Image Op       | Before-image of a modified record        |
| DSM    | Data Set Modification | After-image / data change record         |
| DSD    | Data Set Descriptor   | Schema/metadata record                   |
| DSC    | Data Set Change       | Dataset structural change               |
| CCD    | Control Checkpoint    | Checkpoint/sync record                   |
| LGRR   | Logical Group Record  | Logical grouping record                  |
| STRDC  | Structure Data Change | Structural change record                 |
| QP     | Quiet Point           | Database idle checkpoint                 |

**[DECISION]**: Since exact byte codes are not public, we assign our own:
```python
class AuditRecordType(IntEnum):
    BTR  = 0x01   # Begin Transaction
    ETR  = 0x02   # End Transaction
    BIO  = 0x03   # Before Image Operation
    DSM  = 0x04   # Data Set Modification (after image)
    DSD  = 0x05   # Data Set Descriptor
    DSC  = 0x06   # Data Set Change
    CCD  = 0x07   # Control Checkpoint
    LGRR = 0x08   # Logical Group Record
    STRDC= 0x09   # Structure Data Change
    QP   = 0x0A   # Quiet Point
```

### 4.6 Audit Record Structure [DECISION — based on documented logical structure]

Every audit record:
```
Offset  Bytes  Field         Description
------  -----  -----         -----------
0       1      RECORD-TYPE   Type code (see 4.5)
1       2      RECORD-LEN    Total length of this record in bytes (uint16, big-endian)
3       1      FLAGS         Status/operation flags (0x00 normally)
4       6      TIMESTAMP     Operation timestamp (48-bit Burroughs REAL)
10      (type-specific data follows)
```

**BTR (Begin Transaction Record)**:
```
10      6      TXN-ID        Transaction ID (48-bit Burroughs REAL — sequential)
16      4      PROCESS-ID    Initiating process (uint32)
```
Total BTR: 20 bytes + header = 30 bytes

**ETR (End Transaction Record)**:
```
10      6      TXN-ID        Transaction ID matching BTR
16      4      PROCESS-ID    Process ID
```
Total ETR: 20 bytes + header = 30 bytes

**BIO (Before Image Operation)**:
```
10      6      DATASET-ID    Dataset identifier (AA word)
16      6      RECORD-ADDR   Address of affected record (AA word)
22      N      BEFORE-IMAGE  Raw bytes of record before modification
```
Total BIO: 22 + record_size bytes

**DSM (Data Set Modification — After Image)**:
```
10      6      DATASET-ID    Dataset identifier (AA word)
16      6      RECORD-ADDR   Address of record (AA word)
22      N      AFTER-IMAGE   Raw bytes of record after modification
```
Total DSM: 22 + record_size bytes

**QP (Quiet Point)**:
```
10      6      ABSN          ABSN of this quiet point (48-bit REAL)
16      4      TXN-COUNT     Number of transactions since last QP (uint32)
```
Total QP: 30 bytes

### 4.7 Transaction Boundaries [VERIFIED — concept; structure DECISION]

Every database update is wrapped:
```
BTR → [BIO if modify/delete] → [DSM] → ETR
```

For CREATE:  BTR → DSM (after image only) → ETR
For MODIFY:  BTR → BIO (before image) → DSM (after image) → ETR
For DELETE:  BTR → BIO (before image only) → ETR

### 4.8 Quiet Points [VERIFIED — concept; format DECISION]

A quiet point occurs when all active transactions have committed (txn count = 0).
Written automatically when the last ETR is written.
Databridge uses quiet points to establish safe restart positions.

---

## 5. DASDL Schema for Mock Miser

This is the inferred DASDL schema. Field sizes and types match standard Miser conventions.
All datasets declared with EXTENDED to include RSN.

```dasdl
DATABASE MISER
  AUDIT TRAIL
    BLOCKSIZE 900
    AUDIT TITLE "MISERAUDIT"
  END AUDIT

  DATASET MEMBER
    EXTENDED
    RECORD MEMBER-REC
      MEMBER-NBR    NUMERIC(6)           -- Primary key (6-digit member number)
      LAST-NAME     ALPHA(25)            -- 25 bytes EBCDIC
      FIRST-NAME    ALPHA(15)            -- 15 bytes EBCDIC
      MIDDLE-NAME   ALPHA(15)            -- 15 bytes EBCDIC
      SSN           NUMERIC(9)           -- Social security number
      DATE-OF-BIRTH DATE                 -- 4 bytes binary integer YYYYMMDD
      ADDR-LINE-1   ALPHA(30)
      ADDR-LINE-2   ALPHA(30)
      CITY          ALPHA(20)
      STATE         ALPHA(2)
      ZIP           ALPHA(10)
      PHONE-HOME    NUMERIC(10)
      PHONE-WORK    NUMERIC(10)
      EMAIL         ALPHA(50)
      OPEN-DATE     DATE
      STATUS        ALPHA(1)             -- A=Active, C=Closed, S=Suspended
      MEMBER-TYPE   ALPHA(2)
    END
    KEY MEMBER-NBR
  END

  DATASET SHARE
    EXTENDED
    RECORD SHARE-REC
      MEMBER-NBR     NUMERIC(6)
      SHARE-ID       NUMERIC(4)
      SHARE-TYPE     ALPHA(2)            -- S=Savings, D=Draft, C=Certificate, M=MoneyMkt
      OPEN-DATE      DATE
      STATUS         ALPHA(1)            -- A=Active, C=Closed, F=Frozen
      BALANCE        NUMERIC(12)         -- Balance in cents (2 implied decimal)
      AVAIL-BALANCE  NUMERIC(12)
      INTEREST-RATE  NUMERIC(7)          -- Rate × 10000 (e.g., 5125 = 5.125%)
      DIVIDEND-RATE  NUMERIC(7)
      MATURITY-DATE  DATE
      MIN-BALANCE    NUMERIC(12)
      YTD-DIVIDENDS  NUMERIC(12)
      LAST-ACTIVITY  DATE
    END
    KEY MEMBER-NBR, SHARE-ID
  END

  DATASET LOAN
    EXTENDED
    RECORD LOAN-REC
      MEMBER-NBR      NUMERIC(6)
      LOAN-ID         NUMERIC(4)
      LOAN-TYPE       ALPHA(2)           -- CO=Consumer, AU=Auto, MT=Mortgage
      OPEN-DATE       DATE
      MATURITY-DATE   DATE
      STATUS          ALPHA(1)           -- A=Active, P=Paid, D=Default
      ORIGINAL-AMT    NUMERIC(12)        -- Original amount in cents
      CURRENT-BALANCE NUMERIC(12)        -- Remaining principal in cents
      INTEREST-RATE   NUMERIC(7)
      PAYMENT-AMT     NUMERIC(12)        -- Regular payment in cents
      PAYMENT-FREQ    ALPHA(1)           -- M=Monthly, B=Biweekly, W=Weekly
      NEXT-DUE-DATE   DATE
      DAYS-PAST-DUE   NUMERIC(3)
      YTD-INTEREST    NUMERIC(12)        -- Interest paid this year in cents
    END
    KEY MEMBER-NBR, LOAN-ID
  END

  DATASET TRANSACTION
    EXTENDED
    RECORD TRANS-REC
      TRANS-SEQ     NUMERIC(12)          -- Unique sequence (primary key)
      MEMBER-NBR    NUMERIC(6)
      ACCOUNT-ID    NUMERIC(4)
      ACCOUNT-TYPE  ALPHA(1)             -- S=Share, L=Loan
      TRANS-CODE    ALPHA(3)             -- DEP, WIT, TRF, LNP, INT, FEE, ADJ, NSF, REV
      TRANS-DATE    DATE
      TRANS-TIME    NUMERIC(6)           -- HHMMSS as integer
      AMOUNT        NUMERIC(12)          -- Amount in cents
      BALANCE-AFTER NUMERIC(12)
      DESCRIPTION   ALPHA(30)
      TELLER-ID     ALPHA(6)
      TRACE-NBR     ALPHA(15)
      REVERSAL-FLAG ALPHA(1)             -- Y=Reversal, N=Original
    END
    KEY TRANS-SEQ
  END

  SET MEMBER-SHARES
    OWNER MEMBER
    MEMBER SHARE
    ORDER SORTED BY SHARE-ID
  END

  SET MEMBER-LOANS
    OWNER MEMBER
    MEMBER LOAN
    ORDER SORTED BY LOAN-ID
  END

  SET SHARE-TRANSACTIONS
    OWNER SHARE
    MEMBER TRANSACTION
    ORDER SORTED BY TRANS-DATE DESC, TRANS-SEQ DESC
  END

  SET LOAN-TRANSACTIONS
    OWNER LOAN
    MEMBER TRANSACTION
    ORDER SORTED BY TRANS-DATE DESC, TRANS-SEQ DESC
  END

END DATABASE
```

### 5.1 Real CFM (Customer Master) field specs [VERIFIED — FIS AffinityEdge RCIF help]

Source: FIS AffinityEdge (Miser) online help, RCIF → Database → Customer Master (CFM-)
dataset, Release 2026.2 (`secure.fidelityifs.com/miserhelp`). The help lists each field's
**length + data class** and flags (Changeable / History / Key). This is the authoritative
logical catalog; it does **not** publish declaration order or byte offsets (fields are listed
alphabetically), so exact record offsets and any site-specific/user-defined fields still
require the deployed institution's DASDL source. Data class: `AN` = alphanumeric,
`N` = numeric. Physical bytes below follow standard DMSII storage (ALPHA = 1 EBCDIC
byte/char; NUMBER = packed BCD ≈ ceil((digits+1)/2) bytes) as implemented in
`shared/dmsii/encoding.py`.

| Real field | Spec (len + class) | Flags | Mock field (`Member`) | Match |
|------------|--------------------|-------|-----------------------|-------|
| CFM-FIRST-NAME (60)  | 40 AN         | Changeable, History | `first_name` ALPHA(15) | name ✅; mock shorter |
| CFM-MIDDLE-NAME (61) | (see help)    | Changeable, History | `middle_name` ALPHA(15) | ✅ |
| CFM-LAST-NAME (62)   | (see help)    | Changeable, History | `last_name` ALPHA(25) | ✅ |
| CFM-TAX-ID-NBR (28)  | 10 N          | Key, Changeable, History | `tax_id_nbr` NUMERIC(9) | name ✅; **real = 10 digits, mock = 9** |
| CFM-TAX-ID-TYPE (29) | (see help)    | Changeable, History | `tax_id_type` ALPHA(1) | ✅ |
| CFM-BIRTH-DATE (1)   | 8 N, YYYYMMDD | Changeable, History | `birth_date` DATE (YYYYMMDD) | ✅ format confirmed |
| CFM-LINE{1-4} (80)   | array of 4    | Changeable, History | `addr_line_1/2` ALPHA(30) | real = **4 lines**, mock = 2 |
| CFM-CITY (64)        | (see help)    | Changeable, History | `city` ALPHA(20) | ✅ |
| CFM-STATE (65)       | (see help)    | Changeable, History | `state` ALPHA(2) | ✅ |
| CFM-ZIP (86)         | (see help)    | Changeable, History | `zip` ALPHA(10) | ✅ |
| CFM-HOME-PHONE (9)   | (see help)    | Changeable, History | `phone_home` NUMERIC(10) | ✅ |
| CFM-BUS-PHONE (2)    | (see help)    | Changeable, History | `bus_phone` NUMERIC(10) | ✅ |
| CFM-DT-OPENED (6)    | (see help)    | Changeable, History | `dt_opened` DATE | ✅ |
| CFM-STATUS (27)      | (see help)    | Changeable, History | `status` ALPHA(1) | ✅ |
| CFM-CUST-TYPE (5)    | (see help)    | Changeable, History | `cust_type` ALPHA(2) | ✅ |
| CFM-ACCT-NBR         | (see help)    | Key | `member_nbr` NUMERIC(6) | key ✅ |
| (email is a separate CFMEM- dataset) | — | — | `email` ALPHA(50) | mock inlines; real = CFMEM- |

**Notes for a real implementation**
- Only fully-verified specs are given numerically (`40 AN`, `8 N`, `10 N`); others are marked
  "(see help)" — confirm each field's length from its detail page before building a decoder.
- **Gaps to close from the real spec:** tax id is 10 digits (not 9); address is 4 lines (not
  2); email lives in the CFMEM- dataset, not inline on CFM.
- The `History` flag indicates the field is also tracked in the CIF History (CIFHS-) dataset;
  the `Changeable` flag indicates the field can change (and therefore produces MODIFY events).

---

## 6. Computed Record Sizes

Based on the DASDL schema and encoding rules. All sizes verified by calculation.

### MEMBER Record (with EXTENDED prefix)

| Field            | Type          | Bytes                     |
|------------------|---------------|---------------------------|
| Transtamp (ext)  | word          | 6                         |
| RSN (ext)        | REAL          | 6                         |
| MEMBER-NBR       | NUMERIC(6)s   | ceil(7/2) = 4             |
| LAST-NAME        | ALPHA(25)     | 25                        |
| FIRST-NAME       | ALPHA(15)     | 15                        |
| MIDDLE-NAME      | ALPHA(15)     | 15                        |
| SSN              | NUMERIC(9)s   | ceil(10/2) = 5            |
| DATE-OF-BIRTH    | DATE          | 4                         |
| ADDR-LINE-1      | ALPHA(30)     | 30                        |
| ADDR-LINE-2      | ALPHA(30)     | 30                        |
| CITY             | ALPHA(20)     | 20                        |
| STATE            | ALPHA(2)      | 2                         |
| ZIP              | ALPHA(10)     | 10                        |
| PHONE-HOME       | NUMERIC(10)s  | ceil(11/2) = 6            |
| PHONE-WORK       | NUMERIC(10)s  | ceil(11/2) = 6            |
| EMAIL            | ALPHA(50)     | 50                        |
| OPEN-DATE        | DATE          | 4                         |
| STATUS           | ALPHA(1)      | 1                         |
| MEMBER-TYPE      | ALPHA(2)      | 2                         |
| **Subtotal**     |               | **241**                   |
| Set pointers (MEMBER-SHARES owner + MEMBER-LOANS owner) | 2 × 6 | 12 |
| **Subtotal**     |               | **253**                   |
| Padding to 6-byte word boundary: ceil(253/6)×6 = 258 | 5 |  **5** |
| **Record header** | 2 bytes      | **2**                     |
| **Total stored** |               | **260 bytes**             |

NOTE: Nibble alignment means NUMERIC fields may not be byte-aligned. The byte
sizes above assume they fall at byte boundaries (which can be guaranteed by ordering
byte-aligned types first and nibble-aligned types after). For MEMBER, all NUMERIC fields
happen to have even total nibbles so they round to whole bytes cleanly.

### SHARE Record
Approximate: 12 (ext) + field bytes + set pointers + word padding ≈ 104 bytes [ESTIMATE]

### LOAN Record
Approximate: 12 (ext) + field bytes + set pointers + word padding ≈ 100 bytes [ESTIMATE]

### TRANSACTION Record
Approximate: 12 (ext) + field bytes + set pointers + word padding ≈ 110 bytes [ESTIMATE]

---

## 7. Implementation Notes

### 7.1 Record Builder Algorithm

When building a DMSII record for output:

1. Start with bit_offset = 0
2. For each field in DASDL declaration order:
   a. Determine alignment (ALPHA/REAL → byte; NUMERIC/FIELD/BOOL → nibble)
   b. If ALPHA/REAL: advance bit_offset to next byte boundary (round up to 8)
   c. If NUMERIC/FIELD: advance bit_offset to next nibble boundary (round up to 4)
   d. Write field bits starting at bit_offset
   e. Advance bit_offset by field bit size
3. After all fields: advance bit_offset to next word boundary (round up to 48)
4. Write header: 2 bytes containing status bits (0x4) and word count

### 7.2 Python Implementation Strategy

For simplicity in the mock, we'll handle nibble-level packing using a bytearray
where each byte position is tracked carefully. Since our credit union schema uses
NUMERIC fields that sum to even nibble counts in practice, we can implement byte-level
packing first and validate field offsets against calculated nibble offsets.

### 7.3 Critical Unknowns for Audit Trail Fidelity

The following are NOT in public documentation and were decided by us (see 4.5, 4.6):
- Exact byte values for record type codes (BTR=0x01, ETR=0x02, etc.)
- Exact audit block header byte layout
- Exact per-record-type field layouts

**Consequence**: If the future extraction tool reads BOTH mock files AND real
Affinity Edge files, the mock audit trail format will NOT match real files.
The data record format (sections 2-3) is much more reliable — derived from official docs.

**Recommendation**: Design the extraction tool to be configurable for both
format variants, or test against real files to discover actual byte codes.

---

## 8. Research Sources

### Verified Primary Sources
1. **Unisys ClearPath MCP 21.0 DASDL Programming Reference Manual**
   - URL: support.unisys.com/aseries/docs/ClearPath-MCP-21.0/86000213-423/
   - Sections used: 000019642 (Data Item Types), 000019407 (Record Formats),
     000019414 (Common Word Layouts), 000019406 (Alignment Rules)
   - **Covers**: data type encoding, alignment rules, record structure, AA format

2. **Micro Focus Databridge 7.0 DMSII Client Administrator's Guide**
   - Now at: docs.rocketsoftware.com (Databridge acquired by Rocket Software)
   - **Covers**: ABSN as REAL type, audit location coordinates, block size defaults

3. **Databridge Host Administrator's Guide 7.0**
   - **Covers**: REAL type as "12-hex-digit" RSN encoding, type mapping

### Supporting Sources
4. **Burroughs Large Systems** - Wikipedia, quadibloc.com, multiple sources
   - **Covers**: 48-bit float format (1+1+1+6+39 bit layout, base-8 exponent)
5. **EBCDIC code page 037** - Wikipedia, lookuptables.com
   - **Covers**: Character encoding tables
6. **General DMSII Architecture** - Wikipedia, dbdb.io, HandWiki
   - **Covers**: Logical structure, CODASYL model, sets/subsets

### Not Accessible
- Bitsavers A-Series DMSII Interpretive Interface Manual (1991) — 12MB PDF, too large
- Rocket Software Databridge docs portal — JavaScript-rendered, content blocked
- Micro Focus Databridge docs — migrated to OpenText, all 404
- Unisys DASDL appendix structure formats — JavaScript-rendered, content blocked
