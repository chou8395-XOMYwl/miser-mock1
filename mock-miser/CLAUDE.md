# Mock Miser — CLAUDE.md

## What this project is

A faithful simulation of **FIS Affinity Edge** (formerly Miser), a credit union core banking
system running on Unisys ClearPath MCP mainframes with a DMSII database. The mock accepts
data through a local web UI and produces **DMSII-format binary files** and **audit trail
files** that mimic what the real system produces. A separate future project will parse/extract
those files — format fidelity is the primary constraint.

---

## How to run

```bash
# Start the core service (from repo root) — or use ./start-core.sh / ./start-core.ps1
cd core && python -m uvicorn main:app --reload
# Default: http://localhost:8000

# Start the datastream service (reads audit files → emits JSONL events)
# — or use ./start-stream.sh / ./start-stream.ps1
cd datastream && python main.py

# Generate synthetic activity through the real Store (from the core directory)
cd core && python -m app.synthetic.generator --count 5                       # batch of new customers
cd core && python -m app.synthetic.generator --mode stream --iterations 100 --interval 2
cd core && python -m app.synthetic.generator --mode realistic --iterations 50 --seed 7   # deposits/updates/closures
cd core && python -m app.synthetic.generator --mode concurrent --iterations 30 --seed 5  # interleaved txns (tagged)

# Run tests
cd core && python -m pytest
cd .. && python -m pytest datastream/tests
```

Package for the client's VM: `python scripts/build_vm_package.py` (see `docs/VM_PACKAGE.md`,
`docs/VM_RUN_GUIDE.md`).

Key env toggles for the datastream: `EVENT_FORMAT=cloudevents` (CloudEvents 1.0 output),
`AUDIT_TXN_TAGGED_IMAGES=true` (read txn-tagged images for concurrent workloads),
`DEDUPE_PATH` (published-id log for exactly-once-style delivery).

Output files land in `core/data/output/`. Reset with `./reset.sh`.
See `README.md` for a plain-English overview, `docs/POC_ENHANCEMENTS.md` for the
rationale, risks, and real-implementation notes behind each enhancement, and
`docs/ARCHITECTURE.md` for the proposed production architecture and hosting recommendation.

---

## Repo structure

```
mock-miser/
├── core/               — Mock FIS Affinity Edge (FastAPI + HTMX)
│   ├── main.py         — Entry point; loads Store from DMSII files on startup
│   ├── app/
│   │   ├── config.py
│   │   ├── models/     — Pydantic domain models (Member, Share, Loan, Transaction)
│   │   ├── dmsii/      — Core-specific DMSII code (record.py, store.py)
│   │   └── api/        — FastAPI route handlers
│   ├── templates/      — Jinja2 HTML templates
│   ├── static/         — htmx.min.js, style.css
│   ├── data/output/    — Generated DMSII binary files (gitignored)
│   └── tests/
├── datastream/         — Audit log reader → JSONL CDC event publisher
│   ├── main.py
│   └── app/            — assembler.py, cursor.py, decoder.py, reader.py, service.py,
│                         envelope_inference.py (blind envelope recovery from raw bytes)
├── shared/dmsii/       — Pure DMSII format code shared by core + datastream
│   ├── encoding.py     — EBCDIC, packed BCD, Burroughs float, DATE encoding
│   ├── constants.py    — Record sizes, field offsets, audit codes, dataset IDs
│   ├── audit.py        — AuditWriter (writes MISER_AUDIT_NNNN files)
│   ├── dataset.py      — DatasetFile (binary file append/read/overwrite-in-place)
│   └── hexdump.py      — Annotated hex dump utility
└── docs/
    ├── ARCHITECTURE.md — Proposed production architecture, diagrams, hosting decision
    ├── DESIGN.md       — Core mock design, data model, open questions (with status)
    ├── DMSII_SPEC.md   — DMSII binary format specification
    ├── POC_ENHANCEMENTS.md — Each enhancement, risks, real-implementation notes
    ├── TRANSACTION_PAYLOAD_FLOW.md — Payload generator → identify-transaction endpoints
    ├── notes.md        — Portable quick reference
    └── TASKS.md        — Step-by-step task tracker (persistent)
```

---

## Import conventions

```python
# Within core files:
from app.X import Y

# Shared DMSII format code (repo root added to sys.path via main.py / conftest.py):
from shared.dmsii.X import Y

# Core model-dependent DMSII code:
from app.dmsii.record import ...
from app.dmsii.store import ...
```

---

## Architecture: DMSII files ARE the database

There is **no SQLite**. Every write goes directly to DMSII binary files in `core/data/output/`.

- **On startup**: `Store.load()` parses all DMSII dataset files into in-memory dicts.
- **On every write**: encode record → append/overwrite DMSII file → write to audit trail → update in-memory dict.
- **On reads**: served from in-memory `Store` — no file I/O needed.

The `Store` class (`core/app/dmsii/store.py`) is the single runtime interface to all data,
attached to `app.state.store` at startup.

---

## DMSII format — the critical details

### Data types

| DASDL type   | Python encoding                                     |
|--------------|-----------------------------------------------------|
| `ALPHA(n)`   | n bytes EBCDIC cp037, right-padded with 0x40        |
| `NUMERIC(n)` | Packed BCD, **sign nibble LEFTMOST** (0xC=pos, 0xD=neg), ceil((n+1)/2) bytes |
| `REAL`       | 6-byte Burroughs 48-bit float: `[1unused][1sign][1expsign][6exp(base8)][39mantissa]` |
| `DATE`       | 4-byte big-endian uint32 storing YYYYMMDD **[DECISION — not verified]** |
| Set pointer  | 6-byte big-endian byte offset (AA word) **[DECISION — simplified]** |

**⚠️ Sign nibble position**: DMSII NUMERIC uses sign at the LEFTMOST nibble — this differs
from IBM mainframe (rightmost) convention. See `shared/dmsii/encoding.py`.

### Record layout

- Records start on 6-byte word boundaries (48-bit words, Unisys A-Series hardware).
- Record header: `[0x04 status][0x00 reserved]` (2 bytes), followed by 12-byte EXTENDED prefix
  (Transtamp + RSN), then data fields, then padding to next word boundary.
- Set pointers (forward/back/owner): 6-byte AA words (big-endian byte offset).

### Audit trail

- Files: `MISER_AUDIT_0001`, `MISER_AUDIT_0002`, ... (roll on fill)
- Block: 900 words = 5,400 bytes; 20-byte block header + 5,380-byte data area
- ABSN: monotonically increasing integer encoded as Burroughs REAL (6 bytes)
- Record types: BTR (begin txn), ETR (end txn), BIO (before image), DSM (after image), QP (quiet point)
- **⚠️ AUDIT RECORD FORMAT IS PROPRIETARY** — byte codes 0x01–0x0A and field layouts are our
  decisions, not the actual Affinity Edge format. Data record formats are much more reliable.

### Amounts

Pydantic models and the in-memory Store hold **integer cents** (e.g. $12.34 = 1234). The
DMSII encoding layer converts to packed BCD with implied decimal. (Note: the JSONL events
emitted by the datastream use floats — that's a display conversion in the assembler/decoder.)

---

## Data entities (DMSII datasets)

| Entity              | File                  | Key                          |
|---------------------|-----------------------|------------------------------|
| MEMBER (CFM)        | `MISER_CFM_DATA`      | `member_nbr` (auto-increment)|
| SHARE (savings)     | `MISER_SAVINGS_DATA`  | `(member_nbr, acct_nbr)`     |
| LOAN                | `MISER_LOAN_DATA`     | `(member_nbr, acct_nbr)`     |
| SAVINGS transaction | `MISER_SAVINGS_HIST`  | `trans_seq` (auto-increment) |
| LOAN transaction    | `MISER_LOAN_HIST`     | `trans_seq` (auto-increment) |
| AUDIT               | `MISER_AUDIT_NNNN`    | ABSN (per block)             |

Set pointer chain: MEMBER → SHARE → SAVINGS_HIST; MEMBER → LOAN → LOAN_HIST.

---

## Datastream service

`datastream/` tails the DMSII audit files and emits CDC events as JSONL to `core/data/events.jsonl`
(and stdout). It uses a cursor file (`core/data/datastream_cursor.json`) to track position.
The `AuditReader` is block-safe (only parses complete 5,400-byte blocks) and QP-anchored
(cursor only advances at Quiet Point records). Events include `before` / `after` field images
decoded from the binary record bytes via record layout files (`{AUDIT_LAYOUT_DIR}/{DATASET}.json`,
default `core/data/layouts` for the mock; see `docs/LAYOUT_FORMAT.md`), plus integrity checksums.
Datastream imports no core code. Published event ids are
recorded in `core/data/datastream_published.log` so restarts do not re-emit duplicates.
Events whose image fails to decode (decoder `_raw_hex` fallback) are written to
`core/data/events_quarantine.jsonl` instead of being published.

The generator CLI routes through a running core (`POST /api/synthetic/run`,
`core/app/api/synthetic_routes.py`) when that core owns the same data folder, so only one
`Store`/`AuditWriter` ever writes the files. Two writers would duplicate member numbers and ABSNs.
Output can be the native flat JSON or CloudEvents 1.0 (`EVENT_FORMAT=cloudevents`).

---

## Current project status (as of September 2026)

Phases 0–6 complete. Phase 7 (Polish & Documentation):
- [x] 7.1 README.md — plain-English overview, quick start, settings, and limits
- [x] 7.2 Sample data generator — `core/app/synthetic/generator.py` (batch / stream / realistic / concurrent modes)
- [ ] 7.3 Export format docs
- [ ] 7.4 DMSII_SPEC.md ongoing updates (the audit-record byte layout remains an unverified decision)

POC enhancements beyond the original plan (CloudEvents output, idempotent delivery, configurable
audit schema, transaction tagging for concurrency, end-to-end tests) are documented in
`docs/POC_ENHANCEMENTS.md`. See `docs/TASKS.md` for the full task list.

---

## Known risks / open questions

1. **Audit record binary format** — proprietary; our 0x01–0x0A byte codes are decisions.
2. **DATE encoding** — implemented as 4-byte big-endian YYYYMMDD uint32; unverified.
3. **Pointer chain bit layout** — 6-byte AA word implemented as simple big-endian offset;
   the real BAF/WAF structure is more complex but unverified from A-Series hardware docs.
4. **MCP file naming** — real pattern is `MISERAUDIT0001` (DMSII_SPEC §4.1); we write `MISER_AUDIT_0001`.
5. **EBCDIC variant** — cp037 (US English) is assumed; may differ for some CUs.
