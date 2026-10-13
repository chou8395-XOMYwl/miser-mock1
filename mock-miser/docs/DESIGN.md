# Mock Core — Design Document

## Purpose

Mock Core is a faithful simulation of FIS Affinity Edge (formerly Miser), a credit union
core banking system running on Unisys MCP mainframes with a DMSII database. The mock
accepts data through a local web UI and produces DMSII-format data files and audit trail
files that conform to what the real system produces. A future separate project will
parse/extract those files, so format fidelity is the primary constraint.

---

## Critical Technical Context

### What is FIS Affinity Edge / Miser?

FIS Affinity Edge is a credit union core banking system originally called Miser. It runs on
**Unisys ClearPath MCP** mainframes and stores all data in **DMSII** (Data Management System
II), a hierarchical/network database system created by Burroughs Corporation in 1972. The
schema is defined in **DASDL** (Data And Structure Definition Language).

### DMSII Hardware Platform Constraints

The entire DMSII format is shaped by the Unisys A-Series hardware:

- **Word size**: 48 bits (6 bytes)
- **Character encoding**: EBCDIC (not ASCII)
- **Byte order**: Big-endian
- **Record alignment**: Records occupy integral numbers of 48-bit words
- **Numeric fields**: Packed BCD (Binary Coded Decimal) for NUMERIC types
- **Real/binary numbers**: 48-bit Burroughs floating point format

These constraints mean our mock must produce EBCDIC-encoded text, big-endian binary
integers, packed BCD numbers, and 6-byte-aligned records to be faithful.

---

## Tech Stack

### Backend: Python 3.13 + FastAPI

**Why Python:**
- `struct` module gives explicit byte-level packing with endianness control
- `codecs` module has built-in EBCDIC (code page 037) support — `codec.encode(s, 'cp037')`
- FastAPI provides a clean, modern web framework with Jinja2 templating
- Python 3.13 is already installed — zero setup
- Readable binary manipulation code (easier to audit for correctness)

**Specific packages:**
- `fastapi` — async HTTP framework
- `uvicorn` — ASGI server (local dev)
- `jinja2` — HTML templating (installed with FastAPI)
- `python-multipart` — form submission parsing

### Frontend: HTMX + Jinja2 Templates

**Why HTMX:**
- Banking data entry is form-heavy — HTMX with HTML forms is ideal
- Server-side validation and state (appropriate for financial data)
- No build step, no npm, no bundler
- Jinja2 handles server-side rendering cleanly

### Storage: DMSII Files Only

**The DMSII files ARE the database.** There is no SQLite or other relational database.

The real FIS Affinity Edge stores everything in DMSII. This mock does the same:

1. **On startup**: Parse all existing DMSII dataset files from `data/output/` into an
   in-memory `Store`.
2. **On every write**: Encode the record in DMSII binary format, write to the dataset file
   (append for new records, overwrite-in-place for updates), update in-memory `Store`,
   and append to the live audit trail.
3. **Web UI reads**: Served directly from the in-memory `Store` — fast, no file I/O needed
   for reads.

This approach:
- Makes DMSII files the single source of truth (no export step, no sync problem)
- Matches how the real system behaves (writes go to DMSII directly)
- Keeps the implementation simple (in-memory for reads, append/overwrite for writes)

---

## Data Model (Miser/Affinity Edge Entities)

These map to DMSII datasets in the real system.

### MEMBER
The root entity. Everything belongs to a member.

| Field         | DASDL Type    | Size   | Description                    |
|---------------|---------------|--------|--------------------------------|
| MEMBER-NBR    | NUMERIC(6)    | 6 dig  | Primary key (member number)    |
| LAST-NAME     | ALPHA(25)     | 25 ch  | Last name (EBCDIC)             |
| FIRST-NAME    | ALPHA(15)     | 15 ch  | First name (EBCDIC)            |
| MIDDLE-NAME   | ALPHA(15)     | 15 ch  | Middle name (EBCDIC)           |
| SSN           | NUMERIC(9)    | 9 dig  | Social Security Number         |
| DATE-OF-BIRTH | DATE          | 8 ch   | YYYYMMDD                       |
| ADDR-LINE-1   | ALPHA(30)     | 30 ch  | Street address                 |
| ADDR-LINE-2   | ALPHA(30)     | 30 ch  | Apt/Suite                      |
| CITY          | ALPHA(20)     | 20 ch  | City                           |
| STATE         | ALPHA(2)      | 2 ch   | State code                     |
| ZIP           | ALPHA(10)     | 10 ch  | ZIP+4                          |
| PHONE-HOME    | NUMERIC(10)   | 10 dig | Home phone                     |
| PHONE-WORK    | NUMERIC(10)   | 10 dig | Work phone                     |
| EMAIL         | ALPHA(50)     | 50 ch  | Email address                  |
| OPEN-DATE     | DATE          | 8 ch   | Date member joined             |
| STATUS        | ALPHA(1)      | 1 ch   | A=Active, C=Closed, S=Suspended|
| MEMBER-TYPE   | ALPHA(2)      | 2 ch   | Member type code               |

### SHARE (Savings/Deposit Accounts)

| Field           | DASDL Type  | Size   | Description                      |
|-----------------|-------------|--------|----------------------------------|
| MEMBER-NBR      | NUMERIC(6)  | 6 dig  | FK to MEMBER                     |
| SHARE-ID        | NUMERIC(4)  | 4 dig  | Account suffix (e.g. 0001)       |
| SHARE-TYPE      | ALPHA(2)    | 2 ch   | S=Savings, D=Draft, C=Cert, M=MM |
| OPEN-DATE       | DATE        | 8 ch   | Account open date                |
| STATUS          | ALPHA(1)    | 1 ch   | A=Active, C=Closed, F=Frozen     |
| BALANCE         | NUMERIC(12) | 12 dig | Current balance (2 implied dec)  |
| AVAIL-BALANCE   | NUMERIC(12) | 12 dig | Available balance                |
| INTEREST-RATE   | NUMERIC(7)  | 7 dig  | Rate (4 implied dec, e.g. 5.125%)|
| DIVIDEND-RATE   | NUMERIC(7)  | 7 dig  | Dividend rate                    |
| MATURITY-DATE   | DATE        | 8 ch   | For certificates                 |
| MINIMUM-BALANCE | NUMERIC(12) | 12 dig | Minimum required balance         |
| YTD-DIVIDENDS   | NUMERIC(12) | 12 dig | Year-to-date dividends           |
| LAST-ACTIVITY   | DATE        | 8 ch   | Last transaction date            |

### LOAN

| Field           | DASDL Type  | Size   | Description                      |
|-----------------|-------------|--------|----------------------------------|
| MEMBER-NBR      | NUMERIC(6)  | 6 dig  | FK to MEMBER                     |
| LOAN-ID         | NUMERIC(4)  | 4 dig  | Loan suffix                      |
| LOAN-TYPE       | ALPHA(2)    | 2 ch   | CO=Consumer, AU=Auto, MT=Mortgage|
| OPEN-DATE       | DATE        | 8 ch   | Origination date                 |
| MATURITY-DATE   | DATE        | 8 ch   | Final payment due date           |
| STATUS          | ALPHA(1)    | 1 ch   | A=Active, P=Paid, D=Default      |
| ORIGINAL-AMT    | NUMERIC(12) | 12 dig | Original loan amount             |
| CURRENT-BALANCE | NUMERIC(12) | 12 dig | Remaining principal              |
| INTEREST-RATE   | NUMERIC(7)  | 7 dig  | Annual rate (4 implied dec)      |
| PAYMENT-AMT     | NUMERIC(12) | 12 dig | Regular payment amount           |
| PAYMENT-FREQ    | ALPHA(1)    | 1 ch   | M=Monthly, B=Biweekly, W=Weekly  |
| NEXT-DUE-DATE   | DATE        | 8 ch   | Next payment due date            |
| DAYS-PAST-DUE   | NUMERIC(3)  | 3 dig  | Days delinquent                  |
| YTD-INTEREST    | NUMERIC(12) | 12 dig | Interest paid this year          |

### TRANSACTION

| Field           | DASDL Type  | Size   | Description                      |
|-----------------|-------------|--------|----------------------------------|
| TRANS-SEQ       | NUMERIC(12) | 12 dig | Unique sequence number (PK)      |
| MEMBER-NBR      | NUMERIC(6)  | 6 dig  | FK to MEMBER                     |
| ACCOUNT-ID      | NUMERIC(4)  | 4 dig  | Share or Loan suffix             |
| ACCOUNT-TYPE    | ALPHA(1)    | 1 ch   | S=Share, L=Loan                  |
| TRANS-CODE      | ALPHA(3)    | 3 ch   | DEP=Deposit, WIT=Withdrawal, etc |
| TRANS-DATE      | DATE        | 8 ch   | Transaction date                 |
| TRANS-TIME      | NUMERIC(6)  | 6 dig  | HHMMSS                           |
| AMOUNT          | NUMERIC(12) | 12 dig | Transaction amount               |
| BALANCE-AFTER   | NUMERIC(12) | 12 dig | Balance after transaction        |
| DESCRIPTION     | ALPHA(30)   | 30 ch  | Transaction description          |
| TELLER-ID       | ALPHA(6)    | 6 ch   | Originating teller/source        |
| TRACE-NBR       | ALPHA(15)   | 15 ch  | External trace/reference number  |
| REVERSAL-FLAG   | ALPHA(1)    | 1 ch   | Y=Reversal, N=Original           |

Transaction codes (TRANS-CODE values):
- DEP — Deposit
- WIT — Withdrawal
- TRF — Transfer
- LNP — Loan Payment
- INT — Interest/Dividend Posting
- FEE — Fee
- ADJ — Adjustment
- NSF — Non-Sufficient Funds
- REV — Reversal

### GENERAL LEDGER (GL)

| Field         | DASDL Type  | Size   | Description              |
|---------------|-------------|--------|--------------------------|
| GL-ACCOUNT    | NUMERIC(10) | 10 dig | GL account number        |
| DESCRIPTION   | ALPHA(40)   | 40 ch  | Account description      |
| ACCOUNT-TYPE  | ALPHA(1)    | 1 ch   | A=Asset, L=Liability, etc|
| BALANCE       | NUMERIC(14) | 14 dig | Current balance          |

---

## DMSII Dataset Relationships (Network Model)

```
MEMBER (root)
  ├── SHARE-SET → SHARE records (one member, many shares)
  │     └── SHARE-TRANS-SET → TRANSACTION records per share
  └── LOAN-SET → LOAN records (one member, many loans)
        └── LOAN-TRANS-SET → TRANSACTION records per loan
```

In DMSII, these relationships are implemented as **linked sets** with pointer chains
rather than foreign keys. Each SHARE record has a forward pointer to the next SHARE
owned by the same MEMBER, and a back-pointer to the MEMBER record.

---

## DMSII File Output Structure

### Data Files
Named following MCP conventions. The names below were the original design; the
implementation uses Affinity Edge dataset prefixes instead (CFM = customer master,
SAVINGS = share accounts, and separate history files per account type):

| Original design            | Actual file (as implemented) |
|----------------------------|------------------------------|
| `MISER_MEMBER_DATA`        | `MISER_CFM_DATA`             |
| `MISER_SHARE_DATA`         | `MISER_SAVINGS_DATA`         |
| `MISER_LOAN_DATA`          | `MISER_LOAN_DATA`            |
| `MISER_TRANSACTION_DATA`   | `MISER_SAVINGS_HIST` + `MISER_LOAN_HIST` |
| `MISER_GL_DATA`            | not implemented              |

### Audit Trail Files
```
MISER_AUDIT_0001
MISER_AUDIT_0002
... (rolls to new file when current file reaches configured size)
```

### Description File (Schema Metadata)
```
MISER_DESCRIPTION
```
Contains DASDL-compiled metadata: field offsets, types, sizes, relationships.

---

## Project Directory Structure

```
mock-miser/
├── TASKS.md                        # Step-by-step task tracker (editable)
├── DESIGN.md                       # This file
├── DMSII_SPEC.md                   # DMSII binary format specification
├── requirements.txt                # Python dependencies
├── requirements-dev.txt            # Dev/test dependencies
├── main.py                         # Entry point — starts uvicorn, loads Store
├── app/
│   ├── __init__.py
│   ├── config.py                   # Settings (port, data-dir, output-dir)
│   ├── models/                     # Pydantic domain models (validated input/output)
│   │   ├── __init__.py
│   │   ├── member.py               # Member model + validation
│   │   ├── share.py                # Share (account) model
│   │   ├── loan.py                 # Loan model
│   │   └── transaction.py          # Transaction model + TransCode enum
│   ├── dmsii/                      # DMSII format + storage (the core of the project)
│   │   ├── __init__.py
│   │   ├── constants.py            # Record type codes, field sizes, flags
│   │   ├── encoding.py             # EBCDIC, packed BCD, Burroughs float, DATE helpers
│   │   ├── record.py               # DMSII record packer/unpacker per dataset
│   │   ├── dataset.py              # Binary file read/append/overwrite-in-place
│   │   ├── audit.py                # Live audit trail writer
│   │   └── store.py                # In-memory Store backed by DMSII files
│   └── api/
│       ├── __init__.py
│       ├── router.py               # FastAPI router registration
│       ├── member_routes.py        # Member UI + API endpoints
│       ├── share_routes.py         # Share endpoints
│       ├── loan_routes.py          # Loan endpoints
│       ├── transaction_routes.py   # Transaction posting
│       └── export_routes.py        # Hex dump / debug export trigger
├── templates/
│   ├── layout.html                 # Base Jinja2 layout with navigation
│   ├── dashboard.html              # Overview / stats page
│   ├── members.html                # Member list + add form (HTMX)
│   ├── member_detail.html          # Member detail + accounts + transactions
│   ├── share_form.html             # Add share modal/partial
│   ├── loan_form.html              # Add loan modal/partial
│   ├── transaction_form.html       # Post transaction partial
│   └── export.html                 # Debug / hex dump page
├── static/
│   ├── htmx.min.js                 # HTMX (local copy — no CDN)
│   └── style.css                   # Minimal banking admin CSS
└── data/
    └── output/                     # DMSII binary files (generated, gitignored)
        ├── MISER_MEMBER_DATA
        ├── MISER_SHARE_DATA
        ├── MISER_LOAN_DATA
        ├── MISER_TRANSACTION_DATA
        └── MISER_AUDIT_0001
```

---

## In-Memory Store Design

The `Store` class (`app/dmsii/store.py`) is the runtime interface to all data.
It is initialized once at app startup and shared via FastAPI app state.

```python
class Store:
    # Live data (source of truth = DMSII files; memory = fast read cache)
    members:      dict[int, Member]
    shares:       dict[tuple[int,int], Share]        # (member_nbr, share_id)
    loans:        dict[tuple[int,int], Loan]          # (member_nbr, loan_id)
    transactions: list[Transaction]                   # append-only

    # File offset index for in-place record updates
    _member_offsets: dict[int, int]                  # member_nbr → byte offset
    _share_offsets:  dict[tuple[int,int], int]
    _loan_offsets:   dict[tuple[int,int], int]
```

**Startup (`Store.load()`):**
1. For each dataset file: read all records, decode fields, populate dicts/list.
2. Record each record's byte offset for later in-place updates.
3. Initialize the AuditWriter (rolls to new audit file if last one is full).

**Write path (e.g. `Store.add_member()`):**
1. Validate / assign member_nbr.
2. Encode record to DMSII binary bytes.
3. Append bytes to `MISER_MEMBER_DATA`, note offset.
4. Write create record to audit trail (BTR → DSM → ETR).
5. Update in-memory dict.

**Update path (e.g. `Store.update_share_balance()`):**
1. Capture before-image bytes from file (seek to stored offset, read N bytes).
2. Encode new record.
3. Seek to offset, overwrite bytes in-place.
4. Write modify record to audit trail (BTR → BIO → DSM → ETR).
5. Update in-memory dict.

---

## EBCDIC in Python

```python
# ASCII → EBCDIC (code page 037)
ebcdic_bytes = text.encode('cp037')

# EBCDIC → ASCII
text = ebcdic_bytes.decode('cp037')

# Padded ALPHA field (EBCDIC space = 0x40)
def encode_alpha(s: str, size: int) -> bytes:
    encoded = s.encode('cp037')
    return encoded[:size].ljust(size, b'\x40')
```

## Python struct for Binary Packing

```python
import struct

# Big-endian unsigned 4-byte int
struct.pack('>I', 123456)

# Fixed-length binary buffer assembly
buf = bytearray()
buf += encode_alpha('SMITH', 25)       # ALPHA(25) field
buf += encode_packed_bcd(123456, 6)    # NUMERIC(6) field
buf += encode_date(date(2024, 1, 15))  # DATE field
```

---

## Key Architectural Decisions

### 1. DMSII Files as Primary Storage
No SQLite. No export step. Every write goes directly to DMSII binary files.
The in-memory Store is a read cache rebuilt from the files on startup, not a separate
source of truth. This matches how the real Affinity Edge system works.

### 2. Real-Time Audit Trail
Every write through the API appends to the audit trail immediately. This matches real
DMSII behavior where the audit trail is a live transaction log, not a batch export.

### 3. EBCDIC Everywhere
All ALPHA fields in DMSII files use EBCDIC encoding. Python's cp037 codec handles this.

### 4. Packed BCD for Numerics
NUMERIC(n) fields use packed BCD. Sign nibble at LEFTMOST position (0xD=neg, 0xC=pos).
This differs from IBM mainframe convention — see DMSII_SPEC.md.

### 5. 48-bit Word Alignment
Records are padded to the next 6-byte boundary. Required by A-Series hardware.

### 6. Amounts as Integer Cents in Pydantic Models
Pydantic models and in-memory Store use integer cents (e.g. $12.34 = 1234) to avoid
floating-point errors. The DMSII encoding layer handles converting to packed BCD with
implied decimal.

---

## Open Questions (Requiring More Research)

Each question is annotated with its **current status** and **impact on the event POC**, so
readers can tell what is truly blocking from what is a lower-priority fidelity detail.
The main unblocker for the remaining items is **access to the real system**: the CFM DASDL
(for record order/offsets and any site customizations), a few sample audit files, and a
DMSII/DBA SME. (The CFM *field catalog* itself is now available from FIS AffinityEdge RCIF
help — see questions #4 and #8 and DMSII_SPEC.md §5.1.) See
`docs/ARCHITECTURE.md` for how the mock's mitigations fit the target architecture, and
`docs/POC_ENHANCEMENTS.md` for the detail behind each mitigation.

1. **Exact audit record byte layout** — public docs describe the logical structure but not
   the exact binary header format. Byte codes 0x01–0x0A are our decision; see DMSII_SPEC.md.
   - **Status:** Open. This is the **#1 risk** for the real POC. It cannot be resolved
     without sample real audit files.
   - **Mitigation in the mock:** the datastream's audit layout is configurable
     (block/record header sizes, record-type codes, dataset ids), so the extractor adapts
     once the real layout is known rather than being rewritten. Decode failures are logged
     and the raw bytes preserved, so a wrong guess is visible, not silent.
   - **Recovery tool:** `datastream/app/envelope_inference.py` infers the envelope from raw
     bytes with no layout given — record boundaries, the header's extent, and each header
     position's *behaviour* (constant, enumeration, counter, monotonic, length, pairing) and
     consistent decodings. Boundaries come from two independent, self-validating strategies:
     a **length field** found by exhaustive search, and — for a format with no length field —
     a **size table** (record length decided by key header bytes) proposed by the header's
     recurring byte-class shape and confirmed by walking every block. It names nothing: an
     inferred enumeration is reported as "5 values", never as "the record type". Verified
     blind against the mock's own files (both strategies recover the same 20-byte block
     header, 10-byte record header and all 5 codes), against a deliberately different layout,
     against a layout with no length field, and against one where neither strategy can work
     (it reports failure rather than guessing). So the open question changes from
     "unknowable without a spec" to "recoverable from sample files, then confirmed with a
     DBA". It does not help with payload *meaning* (codes/flags still need the DASDL).
   - **Impact:** High — blocks byte-exact compatibility; does not block proving the approach.

2. **MCP file naming conventions** — DMSII_SPEC §4.1 records the real pattern as
   `{DATABASENAME}AUDIT{nnnn}` (e.g. `MISERAUDIT0001`, no separators); the mock writes
   `MISER_AUDIT_0001`. The extractor hard-codes the mock pattern today.
   - **Status:** Open, low effort. Make the filename pattern configurable; confirm the real
     names when sample files are obtained.
   - **Impact:** Low — a small reader change once the real naming is confirmed.

3. **ABSN assignment** — how the 10-digit Audit Block Serial Number is calculated.
   - **Status:** Open, but **de-prioritized for the event POC**. The extractor only needs
     ABSN for ordering and restart (the cursor); the mock's monotonic increment satisfies
     that. The exact real formula matters only for byte-exact fidelity.
   - **Impact:** Low for event generation.

4. **Description file binary format** — compiled DASDL metadata structure is undocumented.
   - **Status:** Open, but **largely solvable from public docs**. The extractor does not need
     to parse the compiled description file: the FIS AffinityEdge (Miser) RCIF help publishes,
     per CFM field, its **length and data class** (e.g. `CFM-FIRST-NAME` = `40 AN`,
     `CFM-BIRTH-DATE` = `8 N` format `YYYYMMDD`, `CFM-TAX-ID-NBR` = `10 N`, key field), plus
     Changeable/History/Key flags. Combined with standard DMSII storage rules the mock already
     implements (ALPHA = 1 EBCDIC byte/char, NUMBER = packed BCD), a decode catalog can be
     built directly from documentation. See DMSII_SPEC.md §5.1.
   - **Still needed:** the fields are listed *alphabetically*; the help does not give
     **declaration order / byte offsets**, nor does `N` distinguish DISPLAY vs packed storage.
     Exact offsets and any site-specific/user-defined fields (`CFM-EXP-*`) still require the
     deployed institution's **DASDL source**.
   - **Impact:** Low–Medium — the catalog is public; only record order and site customizations
     remain to be confirmed.

5. **Pointer chain layout** — exact bit layout of the 6-byte AA (Absolute Address) word.
   - **Status:** Open, but **not needed for the event POC**. Audit-to-event extraction reads
     record *images* (before/after contents); it does not navigate set pointer chains.
     Relevant only to the core mock's database fidelity.
   - **Impact:** Low for event generation.

6. **EBCDIC variant** — likely cp037 (US English) but may differ.
   - **Status:** Open, low effort. The decoder currently assumes cp037; making the code page
     configurable is a small change.
   - **Impact:** Low–Medium — a wrong variant garbles some characters (visible, not silent).

7. **Transaction correlation in the real audit trail** *(new)* — the mock's before/after
   images are not tagged with a transaction id; real DMSII is *believed* to correlate by
   audit-stream position (this is an inference, not a verified fact). The mock adds an
   opt-in per-record tag as a simplification.
   - **Status:** Open. Need to confirm the real correlation mechanism with a DMSII SME.
   - **Impact:** High for correctness under concurrency — mis-grouping produces
     plausible-looking but wrong events. The mock's tagged mode proves the grouping logic;
     the real key must be substituted once known.

8. **CFN vs CFM naming** *(new)* — the SOW targets the "CFN table"; this repo models the
   customer master as CFM.
   - **Status:** **Effectively resolved.** The FIS AffinityEdge (Miser) RCIF documentation
     shows the customer master is the **`CFM-` (Customer Master) dataset** ("one record exists
     for each customer"), and **no `CFN` dataset exists** in RCIF. The SOW's "CFN" is almost
     certainly CFM (the real field names — CFM-FIRST-NAME, CFM-TAX-ID-NBR, CFM-BIRTH-DATE —
     match the mock). Worth one confirming line from the Core Team in case "CFN" is internal
     shorthand.
   - **PII fields confirmed in CFM:** tax id (`CFM-TAX-ID-NBR`), names, birth date, address
     lines, phones — the inputs for the tokenization/masking work.
   - **Impact:** Medium — defines the POC's scope and which fields are PII; now well-grounded.

9. **Long-term hosting (Unisys-adjacent vs. Azure)** *(new)* — where the extractor and the
   event backbone should run — and whether Miser itself is moving to Azure (Unisys offers
   ClearPath MCP Software Series for Azure).
   - **Status:** Open. Recommendation: **do not decide now**; deliver as a POC recommendation
     with a hybrid default. See `docs/ARCHITECTURE.md` → "Hosting decision".
   - **Impact:** High for the production roadmap and cost; low for proving feasibility.

10. **Aborted transactions / reversals** *(new)* — how rolled-back transactions appear in the
    real audit trail and how the extractor should treat them (suppress vs. compensating event).
    - **Status:** Open. Not modeled in the mock at all.
    - **Impact:** High for correctness — emitting an event for work that was rolled back is a
      silent error.

11. **DMSII reorganizations (update levels)** *(new)* — a DASDL change alters the audit record
    layout from that point forward.
    - **Status:** Open. Events carry `schema_version`, but the extractor has no layout-switch
      logic.
    - **Impact:** Medium–High over the system's lifetime; low for the initial POC.
