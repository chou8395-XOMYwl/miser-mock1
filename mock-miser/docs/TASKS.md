# Mock Core — Task List

This file is the persistent, step-by-step task tracker for the mock-core project.
Work through tasks in order. Mark each task with a status:
  [ ] = not started
  [~] = in progress
  [x] = complete
  [!] = blocked / needs research

Each task includes a brief "why" so context is preserved across sessions.

---

## PHASE 0 — Design & Research

- [x] 0.1  Research FIS Affinity Edge / Miser system — data entities, subsystems, field names
- [x] 0.2  Research DMSII file format — physical layout, record structure, data types
- [x] 0.3  Research DMSII audit trail format — audit blocks, record types, coordinates
- [x] 0.4  Research tech stack options
- [x] 0.5  Choose tech stack — Python 3.13 + FastAPI + HTMX; DMSII files as sole storage
- [x] 0.6  Create DESIGN.md — architecture, data model, project structure
- [x] 0.7  Create DMSII_SPEC.md — binary format spec (updated with research)
- [x] 0.8  Create TASKS.md — this file
- [x] 0.9  Research Bitsavers A-Series manual + Unisys ClearPath MCP 21.0 DASDL docs
          RESULT: Got official data type specs from Unisys DASDL reference.
          SOURCE: support.unisys.com/aseries/docs/ClearPath-MCP-21.0/86000213-423/
- [x] 0.10 Research Databridge/Rocket Software audit trail documentation
          RESULT: Got audit coordinates (ABSN=REAL, AFN=NUMBER(4)), block size (900 words).
          SOURCE: docs.rocketsoftware.com
- [x] 0.11 Resolve design decisions — all [TODO]/[DECISION NEEDED] items in DMSII_SPEC.md
          RESOLVED:
            - ALPHA: n bytes, EBCDIC cp037, byte-aligned ✓
            - NUMERIC: packed BCD, sign at LEFTMOST nibble (0xD=neg), ceil((n+1)/2) bytes
            - REAL: 6 bytes, 48-bit Burroughs float [1unused][1sign][1exp-sign][6exp][39mantissa]
            - DATE: 4-byte big-endian uint32 storing YYYYMMDD as integer [DECISION]
            - Set pointers: 6-byte AA word (BAF 20 bits + WAF) [VERIFIED structure]
            - Filenames: MISER_AUDIT_0001 (underscores) with FILEMAP.txt [DECISION]
            - Audit record type codes: assigned 0x01-0x0A [DECISION — not in public docs]
            - Record header: 2-byte short header [DECISION]

  ⚠️  CRITICAL DESIGN NOTE:
      The exact byte-level format of DMSII AUDIT RECORDS (BTR, ETR, BIO, DSM) is
      PROPRIETARY and not in any public documentation. The byte codes and field layouts
      in DMSII_SPEC.md sections 4.4-4.6 are OUR DECISIONS, not the actual format.
      Data records (DMSII_SPEC.md sections 2-3) are much more reliable — derived
      from official Unisys documentation.
      See DMSII_SPEC.md section 7.3 for full implications.

---

## PHASE 1 — Project Initialization

- [x] 1.1  Create requirements.txt and requirements-dev.txt — installed successfully
- [x] 1.2  Create directory structure — all dirs + __init__.py files in place
- [x] 1.3  Create app/config.py — OUTPUT_DIR, DATA_DIR, PORT, HOST, DB_NAME
- [x] 1.4  Create main.py — FastAPI app, static mount, lifespan startup, uvicorn
- [x] 1.5  Downloaded htmx.min.js (50KB) to static/htmx.min.js
- [x] 1.6  Created templates/layout.html, templates/dashboard.html, static/style.css

---

## PHASE 2 — Pydantic Models (complete — models are storage-independent)

- [x] 2.1  Create app/models/member.py — Member, MemberCreate, MemberStatus enum
- [x] 2.2  Create app/models/share.py — Share, ShareCreate, ShareType, ShareStatus
- [x] 2.3  Create app/models/loan.py — Loan, LoanCreate, LoanType, LoanStatus, PaymentFreq
- [x] 2.4  Create app/models/transaction.py — Transaction, TransactionCreate, TransCode, AccountType

---

## PHASE 3 — DMSII Encoding & File I/O

- [x] 3.1  Create app/dmsii/constants.py
          WHY: Central home for all DMSII format constants.
          CONTENT:
            - WORD_SIZE = 6  (48-bit words)
            - EBCDIC_SPACE = 0x40
            - Record status flags: NORMAL=0b0100, DELETED=0b0010, FREE=0b0000
            - Audit record type codes: BTR=0x01, ETR=0x02, BIO=0x03, DSM=0x04, QP=0x05
            - Dataset IDs: MEMBER=1, SHARE=2, LOAN=3, TRANSACTION=4
            - AUDIT_BLOCK_WORDS = 900, AUDIT_BLOCK_BYTES = 5400
            - Fixed record sizes for each dataset (computed from DASDL layout)

- [x] 3.2  Create app/dmsii/encoding.py
          WHY: Core encoding/decoding primitives for all DMSII field types.
          FUNCTIONS:
            - encode_alpha(s: str, size: int) -> bytes        — EBCDIC cp037, pad with 0x40
            - decode_alpha(b: bytes) -> str                   — EBCDIC decode, strip 0x40
            - encode_numeric(n: int, digits: int) -> bytes    — packed BCD, sign at left
            - decode_numeric(b: bytes, digits: int) -> int    — packed BCD decode
            - encode_date(d: date | None) -> bytes            — 4-byte big-endian YYYYMMDD
            - decode_date(b: bytes) -> date | None            — reverse of above
            - pad_to_word(b: bytes) -> bytes                  — pad bytearray to 6-byte boundary
          NOTE: NUMERIC sign nibble is LEFTMOST (0xD=neg, 0xC=pos) — NOT IBM convention
          SEE: DMSII_SPEC.md sections 2.1–2.3

- [x] 3.3  Write tests/test_encoding.py
          WHY: Encoding bugs produce silently wrong binary output — must catch them early.
          TEST CASES:
            - encode_alpha: 'SMITH'→25 bytes, verify EBCDIC, verify padding, round-trip
            - encode_numeric: 0, max value, negative, NUMERIC(6), NUMERIC(12)
            - encode_date: known date pair (20240115 → specific bytes), None → 4 zero bytes
            - pad_to_word: length 0,1,5,6,7,11,12 → always multiple of 6

- [x] 3.4  Create app/dmsii/record.py
          WHY: Packs/unpacks a complete DMSII record (2-byte header + fields + padding)
               for each dataset. One pack_* and unpack_* function per dataset.
          CONTENT:
            - pack_member(m: Member) -> bytes
            - unpack_member(b: bytes) -> Member
            - pack_share(s: Share) -> bytes
            - unpack_share(b: bytes) -> Share
            - pack_loan(l: Loan) -> bytes
            - unpack_loan(b: bytes) -> Loan
            - pack_transaction(t: Transaction) -> bytes
            - unpack_transaction(b: bytes) -> Transaction
          RECORD FORMAT: [2-byte header][data fields][0–5 pad bytes to next word boundary]
          HEADER BYTES: [status flags: 0x04=NORMAL][reserved: 0x00]

- [x] 3.5  Create app/dmsii/dataset.py
          WHY: Manages a single DMSII dataset binary file.
               Supports append (new record) and overwrite-in-place (update existing).
          CONTENT:
            - DatasetFile class:
                __init__(path: Path, record_size: int)
                append(record_bytes: bytes) -> int   — returns byte offset of written record
                read_at(offset: int) -> bytes         — read one record by offset
                overwrite_at(offset: int, record_bytes: bytes)  — in-place update
                read_all() -> list[tuple[int, bytes]] — [(offset, bytes), ...] all records
                close()

- [x] 3.6  Create app/dmsii/audit.py
          WHY: Writes live DMSII audit trail records to MISER_AUDIT_* files.
          CONTENT:
            - AuditWriter class:
                begin_txn() -> int                   — write BTR, return txn_id
                commit_txn(txn_id: int)              — write ETR
                write_create(dataset_id, addr, after_bytes)
                write_modify(dataset_id, addr, before_bytes, after_bytes)
                write_delete(dataset_id, addr, before_bytes)
                write_quiet_point()                  — written when all txns committed
                _roll_file()                         — close current file, open next AUDIT nnnn
          AUDIT BLOCK: 900 words = 5400 bytes; roll file when block would exceed size
          ABSN: monotonically increasing 6-byte Burroughs REAL, incremented per block

- [x] 3.7  Create app/dmsii/store.py
          WHY: The in-memory runtime database backed by DMSII binary files.
               Replaces what SQLite repos would have done — but data lives in DMSII files.
          CONTENT:
            - Store class (singleton, set on app.state.store at startup):
                # Data
                members:      dict[int, Member]
                shares:       dict[tuple[int,int], Share]
                loans:        dict[tuple[int,int], Loan]
                transactions: list[Transaction]   # append-only, newest last

                # File offset index (for in-place updates)
                _member_offsets: dict[int, int]
                _share_offsets:  dict[tuple[int,int], int]
                _loan_offsets:   dict[tuple[int,int], int]
                _txn_count:      int              # for assigning trans_seq

                # I/O handles
                _datasets: dict[str, DatasetFile]
                _audit:    AuditWriter

                # Methods
                load(output_dir: Path)            — parse files into memory on startup
                add_member(data: MemberCreate) -> Member
                update_member(member_nbr, **fields) -> Member
                get_member(member_nbr) -> Member | None
                all_members() -> list[Member]
                search_members(query: str) -> list[Member]

                add_share(data: ShareCreate) -> Share
                update_share_balance(member_nbr, share_id, new_balance, date) -> Share
                close_share(member_nbr, share_id) -> Share
                get_share(member_nbr, share_id) -> Share | None
                shares_for_member(member_nbr) -> list[Share]

                add_loan(data: LoanCreate) -> Loan
                update_loan_balance(member_nbr, loan_id, new_balance, **kwargs) -> Loan
                close_loan(member_nbr, loan_id) -> Loan
                get_loan(member_nbr, loan_id) -> Loan | None
                loans_for_member(member_nbr) -> list[Loan]

                post_transaction(data: TransactionCreate, balance_after: int) -> Transaction
                txns_for_account(member_nbr, account_id, account_type) -> list[Transaction]
                txns_for_member(member_nbr) -> list[Transaction]
                recent_txns(limit: int) -> list[Transaction]

                counts() -> dict  — {members, shares, loans, transactions}

- [x] 3.8  Update main.py lifespan — initialize Store from disk
          WHY: App startup must load existing DMSII files into the Store.
          CONTENT: store = Store(); store.load(OUTPUT_DIR); app.state.store = store

- [x] 3.9  Write tests/test_store.py
          WHY: Verify the full write→read round-trip through DMSII files.
          TEST: Using a tmp_path, create store → add member → add share → post txn →
                create new store from same dir → verify all data reloaded correctly.

---

## PHASE 4 — HTTP API Layer (FastAPI)

- [x] 4.1  Update app/api/router.py
- [x] 4.2  Create app/api/member_routes.py
- [x] 4.3  Create app/api/share_routes.py
- [x] 4.4  Create app/api/loan_routes.py
- [x] 4.5  Create app/api/transaction_routes.py
- [x] 4.6  Create app/api/export_routes.py

---

## PHASE 5 — Web UI (HTMX + Jinja2)

Templates layout.html, dashboard.html, style.css already created in Phase 1.

- [x] 5.1  Create templates/members.html
- [x] 5.2  Create templates/member_detail.html
- [x] 5.3  Create templates/export.html
- [x] 5.4  Update app/api/router.py dashboard handler

---

## PHASE 6 — Testing & Validation

- [x] 6.1  Complete tests/test_encoding.py  (32 tests)
- [x] 6.2  Write tests/test_record.py       (42 tests — size, alignment, header, round-trips, pointers)
- [x] 6.3  Write tests/test_store.py        (38 tests — CRUD, persistence, edge cases)
- [x] 6.4  Integration test: tests/test_api.py → POST to API → verify DMSII file bytes
- [x] 6.5  Audit trail test: parse MISER_AUDIT_0001 — BTR/ETR pairs, ABSN monotone, BIO lengths
- [x] 6.6  Add app/dmsii/hexdump.py — annotated hex dump for all 4 datasets + audit files

---

## PHASE 7 — Polish & Documentation

- [x] 7.1  Write README.md
          RESULT: Plain-English overview, data-flow diagram, 5-step quick start for
          macOS/Linux/Git Bash/PowerShell, settings tables, and known limits.
- [x] 7.2  Add sample data generator
          RESULT: core/app/synthetic/generator.py (instead of scripts/seed.py).
          Modes: batch, stream, realistic (weighted deposits/withdrawals/updates/
          closures on existing customers), concurrent (interleaved txn-tagged workload).
- [ ] 7.3  Add export format documentation (docs/export-format.md)
- [ ] 7.4  Ongoing: Update DMSII_SPEC.md as format details are verified

## PHASE 8 — POC enhancements (beyond the original plan)

See docs/POC_ENHANCEMENTS.md for full detail on each.

- [x] 8.1  End-to-end audit→event tests (CREATE / MODIFY / DELETE, field-level)
- [x] 8.2  Event integrity checksums (raw audit record + emitted JSON)
- [x] 8.3  Configurable audit schema (sizes, record-type codes, dataset ids, source root)
- [x] 8.4  Decoder diagnostics (log + keep raw hex on decode failure)
- [x] 8.5  CloudEvents 1.0 output (EVENT_FORMAT=cloudevents)
- [x] 8.6  Idempotent, restart-safe publishing (dedupe on event id; commit before cursor)
- [x] 8.7  Opt-in transaction tagging for interleaved-transaction correlation
- [~] 8.8  Kafka / Postgres / ODBC / NFS integration scaffolds (not wired into the service)
- [ ] 8.9  PII masking / tokenization + data-classification tag (SOW security pillar)
- [ ] 8.10 Wire Kafka producer to publish CloudEvents keyed by member_nbr
- [ ] 8.11 Throughput / lag metrics
- [ ] 8.12 Make the audit filename pattern configurable (real: MISERAUDIT0001; mock: MISER_AUDIT_0001)
- [ ] 8.13 Make EBCDIC code page configurable (default cp037)
- [ ] 8.14 Bound the dedupe (published-id) store
- [ ] 8.15 Model aborted transactions in the audit writer; define extractor behaviour
- [ ] 8.16 Model a layout/update-level change; prove schema-version switching
- [ ] 8.17 Add CloudEvents partitionkey + sequence extensions to output
- [x] 8.18 Blind audit-envelope inference (datastream/app/envelope_inference.py): record
          boundaries by two independent strategies (length field; size table from header
          shape for formats with no length field), header extent, per-position
          behaviour/encoding; reports ties and undecidable ranges; names nothing. Tested
          blind on mock files, a different layout, a no-length-field layout, and a layout
          where neither strategy can work.

## PHASE 9 — SOW deliverables (architecture & assessment)

See docs/ARCHITECTURE.md.

- [x] 9.1  Architecture document with diagrams and rationale (docs/ARCHITECTURE.md)
- [x] 9.2  Hosting decision framed: Unisys-adjacent vs. Azure → deliver as POC
          recommendation, hybrid default (ARCHITECTURE.md §4)
- [x] 9.3  Open questions annotated with status/impact (DESIGN.md)
- [ ] 9.4  Confirm CFN = CFM with Core Team (FIS RCIF docs show CFM is the customer master; no CFN dataset)
- [ ] 9.5  Obtain CFM DASDL + sample real audit files; confirm audit byte layout and CFM record order/offsets
          (run envelope_inference on the sample files first; confirm its behavioural map with the DBA)
- [ ] 9.6  Confirm real transaction-correlation mechanism with DMSII SME
- [ ] 9.7  Confirm audit-file access method (share / transfer), active-file readability, and Azure reachability
- [ ] 9.8  Measure extractor lag and event volume under realistic + concurrent load
- [ ] 9.9  Define PII classification and RBAC roles with data governance
- [ ] 9.10 Feasibility Assessment Report: refined architecture, hosting recommendation,
          roadmap with effort/timeline/cost
- [ ] 9.11 Confirm Miser's DMSII database is audited (DASDL AUDIT option)
- [ ] 9.12 Confirm whether ClearPath MCP on Azure is on the client's roadmap (hosting B vs D)
- [ ] 9.13 Confirm how aborted transactions appear in the audit trail; define downstream policy
- [ ] 9.14 Confirm DASDL reorganization frequency / update-level communication
- [ ] 9.15 Confirm required event latency and Event Hubs tier / retention needs

---

## KNOWN RISKS & OPEN QUESTIONS

The authoritative, status-annotated list is in **docs/DESIGN.md → Open Questions**
(11 items, each with status, mitigation, and impact). Summary:

| # | Question | Impact on event POC | Status |
|---|----------|---------------------|--------|
| 1 | Real audit record byte layout (codes 0x01–0x0A are ours) | **High** — #1 risk | Open; extractor layout is configurable |
| 2 | MCP filename conventions (MISERAUDIT0001 vs MISER_AUDIT_0001) | Low | Open; task 8.12 |
| 3 | ABSN assignment formula | Low | Open; de-prioritized |
| 4 | Description file binary format | Low–Medium | **Mostly solved** — CFM field catalog (len+class) is public (DMSII_SPEC §5.1); need record order from DASDL |
| 5 | Pointer chain (AA word) layout | Low | Open; not needed for events |
| 6 | EBCDIC variant | Low–Medium | Open; task 8.13 |
| 7 | Real transaction-correlation key | **High** under concurrency | Open; task 9.6 |
| 8 | CFN vs CFM naming | Medium | **Resolved** — FIS RCIF confirms CFM is the customer master; no CFN dataset |
| 9 | Hosting: Unisys-adjacent vs Azure (incl. MCP-on-Azure) | High for roadmap/cost | Deferred → POC recommendation (ARCHITECTURE.md §4) |
| 10 | Aborted transactions / reversals | **High** — silent error | Open; tasks 8.15, 9.13 |
| 11 | DMSII reorganizations / update levels | Medium–High over lifetime | Open; tasks 8.16, 9.14 |

---

## TECH STACK REFERENCE

| Layer            | Choice                         | Rationale                                  |
|------------------|--------------------------------|--------------------------------------------|
| Language         | Python 3.13                    | Already installed; good binary I/O support |
| Web framework    | FastAPI + uvicorn              | Modern, typed, async; great HTMX support   |
| Frontend         | HTMX 2.x + Jinja2             | Form-heavy UI, no build step               |
| Storage          | DMSII binary files (this proj) | No SQLite — DMSII IS the database          |
| DMSII encoding   | Custom (this project)          | No existing library                        |
| EBCDIC           | Python codecs cp037            | Built into Python stdlib                   |
| Packed BCD       | Custom (struct module)         | ~50 lines of code                          |
| Testing          | pytest                         | Standard Python testing                    |
