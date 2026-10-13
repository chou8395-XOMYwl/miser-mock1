# Mock Miser

A local, fake version of **FIS Affinity Edge (formerly "Miser")** — a credit union core
banking system that runs on a Unisys mainframe and stores its data in a proprietary
database called **DMSII**.

## What this project is for (plain English)

The real Miser system keeps customer data locked inside the mainframe. The goal of the
proof of concept (POC) is to show that **every time data changes in Miser, we can
automatically produce a small JSON message ("event") describing that change** — in near
real time — so cloud, analytics, and other systems can react to it.

Miser already writes an **audit log**: a running record of every change, including a
"before" and "after" snapshot of the record. The idea is to read that log and turn each
change into an event.

Because we can't develop against the real mainframe, this repo fakes both halves:

| Part | What it pretends to be | What it actually does |
|------|------------------------|-----------------------|
| `core/` | The Miser core system | A small web app that stores members, accounts, and loans as **DMSII-style binary files** and writes a realistic **audit log** |
| `datastream/` | The future "extractor" | Watches the audit log and converts each change into a **JSON event** |

If the extractor works against the fake, we've de-risked the approach for the real thing.

## How data flows

```
You (UI or generator) make a change
        │
        ▼
core writes a binary record + an audit-log entry
  (BTR "begin" → BIO "before image" / DSM "after image" → ETR "end" → QP "safe point")
        │
        ▼
datastream reads completed audit blocks
        │
        ▼
groups the before/after images by transaction, decodes them into fields
        │
        ▼
adds integrity checksums, skips anything already published
        │
        ▼
writes a JSON event (native format, or CloudEvents)
        │
        ▼
core/data/events.jsonl   (and the Events tab in the UI)
```

Each event says what happened (`CREATE`, `MODIFY`, or `DELETE`), which record, and the
`before` and `after` values.

New to the mainframe terms (DMSII, audit log, before/after image, quiet point)? There is a
plain-English glossary at the top of
[docs/POC_ENHANCEMENTS.md](docs/POC_ENHANCEMENTS.md#glossary-read-this-first-if-the-terms-are-new).

## Quick start

### 1. Create and activate a virtual environment (first time only)

From the repo root:

```bash
# macOS / Linux
python3 -m venv .venv
source .venv/bin/activate

# Git Bash on Windows
python -m venv .venv
source .venv/Scripts/activate
```

```powershell
# Windows PowerShell
python -m venv .venv
.venv\Scripts\Activate.ps1
# If scripts are blocked: Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned
```

On later sessions just run the `activate` line again. (Windows venvs only provide
`python`, not `python3`, so the commands below use `python`.)

### 2. Install dependencies

With the virtual environment active:

```bash
python -m pip install -r core/requirements.txt
python -m pip install -r datastream/requirements.txt
```

The default install is small. Kafka and Postgres are **optional** and live in a separate
file; you only need them if you are wiring up those integrations:

```bash
python -m pip install -r datastream/requirements-optional.txt
```

### 3. Start the two services

Open two terminals from the repo root. The start scripts find the repo's virtual
environment automatically, so they work even if you forgot to activate it.

**macOS / Linux / Git Bash on Windows**

```bash
./start-core.sh      # Terminal 1 — web UI + audit-log writer
./start-stream.sh    # Terminal 2 — reads the audit log, emits events
```

On a fresh clone you may need `chmod +x *.sh` first.

**Windows PowerShell**

```powershell
./start-core.ps1     # Terminal 1
./start-stream.ps1   # Terminal 2
```

Or run them directly (venv active, from the repo root):

```bash
cd core && python -m uvicorn main:app --reload    # Terminal 1
cd datastream && python main.py                   # Terminal 2
```

Then open <http://localhost:8000>. Start the core first; the datastream needs at least
one audit block to exist before it has anything to read.

### 4. Create some activity

Either use the web UI, or run the generator (see below). Events appear in
`core/data/events.jsonl` and in the Events tab.

### 5. Reset everything

```bash
./reset.sh                 # macOS / Linux / Git Bash
```

```powershell
bash ./reset.sh            # Windows PowerShell (uses Git Bash's bash)
```

Deletes the binary data files, the events log, the read-position "cursor", the
published-ids log, and the quarantine log so you start clean.

## Using the tools in the client's environment (VM package)

```bash
python scripts/build_vm_package.py      # -> dist/miser-audit-tools-<commit>.zip
```
One zip with the scanner, DASDL parser, layout tools, inspection tool and datastream, a single entry
point (`audit_tools.py selftest|scan|dasdl|inspect|run|version`), a self-test and the docs. Needs only
Python 3.10+; contains nothing from the mock; for real data no mock default is ever used. The build
refuses to finish unless the package's self-test passes with site-packages disabled. How to use it in
the VM: `docs/VM_RUN_GUIDE.md`. How it was built and checked: `docs/VM_PACKAGE.md`. The whole flow in
plain language: `docs/END_TO_END_GUIDE.md`.

## Generating synthetic activity

Clicking through the UI proves a person can create a record. The **generator** creates
activity automatically and repeatably, through the same code path the UI uses — so it
produces real binary records and a real audit log. Run it from the `core/` directory.

```bash
cd core

# Create 5 new customers (each with a savings account and a loan)
python -m app.synthetic.generator --count 5

# Keep creating customers over time, 2 seconds apart
python -m app.synthetic.generator --mode stream --iterations 100 --interval 2

# REALISTIC: a weighted mix of what a real bank does all day on EXISTING customers —
# deposits, withdrawals, address changes, account closures, and some new customers.
# This is what produces MODIFY (and closure) events with real "before" values.
# Add --seed for a repeatable run.
python -m app.synthetic.generator --mode realistic --iterations 50 --seed 7

# CONCURRENT: several transactions open at the same time, with their audit records
# interleaved. See "Handling simultaneous changes" below before using this.
python -m app.synthetic.generator --mode concurrent --iterations 30 --seed 5
```

Good to know:

- The generator only runs when you invoke it; nothing runs in the background.
- Start the core and datastream first if you want to watch events appear live.
- **If the core is running, the generator runs inside it** (it prints "Core is running …;
  generating through it"). Only one program ever writes the data files, so member numbers
  and audit block numbers never collide, and new records show up in the UI right away.
  If the core isn't running, the generator writes the files itself. Pressing Ctrl-C stops
  the run either way. (`CORE_URL` overrides where it looks for the core, default
  `http://127.0.0.1:8000`; `--local` forces direct writes, which is unsafe while a core is
  running.)
- `--mode concurrent` writes **only** the audit log (what the datastream reads), not the
  member/account data files, so its events appear in the Events output only.

## Settings you can change

All settings are environment variables with sensible defaults. You rarely need to touch
them, but they are what make the extractor adaptable.

### Event output

| Setting | Default | What it does |
|---------|---------|--------------|
| `EVENT_FORMAT` | `native` | `cloudevents` emits [CloudEvents 1.0](https://cloudevents.io/) envelopes — the industry-standard event format required by the POC, and what Kafka/cloud tools expect. The full native event (including checksums) is kept under `data`. |
| `EVENT_SOURCE` | `/miser-core/dmsii` | CloudEvents `source` prefix |
| `EVENT_TYPE_PREFIX` | `com.miser.core` | CloudEvents `type` prefix, e.g. `com.miser.core.cfm.modified` |

```bash
EVENT_FORMAT=cloudevents ./start-stream.sh          # macOS / Linux / Git Bash
```

```powershell
$env:EVENT_FORMAT="cloudevents"; ./start-stream.ps1  # Windows PowerShell
```

### Reliability

| Setting | Default | What it does |
|---------|---------|--------------|
| `DEDUPE_PATH` | `core/data/datastream_published.log` | Where already-published event ids are remembered |
| `QUARANTINE_FILE` | `core/data/events_quarantine.jsonl` | Where events go if a record image can't be decoded. They are **not** published, and a `QUARANTINED …` warning is printed. |
| `CURSOR_PATH` | `core/data/datastream_cursor.json` | Where the "how far have I read" bookmark is saved |
| `POLL_MS` | `500` | How often (ms) to check for new audit data |

**Why dedupe exists:** the datastream writes an event, *then* saves its bookmark. If it
crashed in between, on restart it would re-read and re-send that event. To prevent that,
every published event id is recorded — and recorded **before** the bookmark moves — so
restarts skip anything already sent. The one gap is a crash right after an event is
written but before its id is recorded: that event is sent again on restart, with the same
id. So consumers should also skip ids they have already seen.

### Audit-log format (advanced)

The exact byte layout of the real Miser audit log is proprietary and not publicly
documented, so this mock's layout is an educated guess. These settings let the reader
adapt to a known layout without code changes. Defaults match the mock.

| Setting | Default |
|---------|---------|
| `AUDIT_SOURCE_ROOT` | `core/data/output` — folder of audit files (can be a mounted path) |
| `AUDIT_BLOCK_SIZE` / `AUDIT_BLOCK_HEADER_SIZE` / `AUDIT_RECORD_HEADER_SIZE` | `5400` / `20` / `10` |
| `AUDIT_FILE_PATTERN` / `AUDIT_BLOCK_TRAILER_SIZE` | `MISER_AUDIT_{afn:04d}` / `0` |
| `AUDIT_RECORD_TYPE_OFFSET` / `AUDIT_RECORD_LENGTH_OFFSET` / `AUDIT_RECORD_LENGTH_WIDTH` / `AUDIT_RECORD_LENGTH_BYTE_ORDER` / `AUDIT_TIMESTAMP_OFFSET` | `0` / `1` / `2` / `big` / `4` (`none` if absent). The envelope scanner measures most of these on a real file; `datastream.app.audit_format.settings_from_envelope` turns its result into them. Record payloads per type are code in `datastream/app/audit_format.py`. |
| `AUDIT_TOOLS_DATA` | `core/data` — folder for datastream's cursor, published-ID log, events, quarantine and stale log (the VM package uses its own `data/`) |
| `AUDIT_REQUIRE_COMPLETE_SETTINGS` | `false` — `true` refuses to start unless every format setting is given (no mock defaults); the VM package always sets it |
| `AUDIT_PAYLOAD_LAYOUT` | unset (the mock's) — JSON: where the audit bookkeeping sits per record kind; see `docs/SETTINGS_GUIDE.md` |
| `AUDIT_SETTINGS_FILE` | unset — settings file written by the scanner (`--write-settings`); see `docs/SETTINGS_GUIDE.md` |
| `STALE_TXN_BLOCKS` / `STALE_TXN_FILE` | `10000` / `core/data/stale_transactions.jsonl` — a transaction open this many blocks without an ETR is dropped and logged (`0` disables) |
| `AUDIT_LAYOUT_DIR` | `core/data/layouts` (the mock's) — folder of record layout files, `{DATASET}.json`; see `docs/LAYOUT_FORMAT.md` |
| `AUDIT_RECORD_TYPE_CODES` | JSON map of byte code → record type, e.g. `{"1":"BTR"}` |
| `AUDIT_DATASET_IDS` | JSON map of dataset id → name, e.g. `{"1":"CFM"}` |
| `AUDIT_TXN_TAGGED_IMAGES` | `false` — see the next section |

## Handling simultaneous changes (concurrency)

**The problem.** A real core system has many transactions in flight at once, so their
audit records interleave. The "before" and "after" snapshots do **not** carry the id of
the transaction they belong to. By default the reader assumes only one transaction is
open at a time — fine for this single-threaded mock, but with overlapping transactions
a "before" from one change can get paired with an "after" from another. The result looks
like a normal event but is wrong, and one change can be lost entirely.

**The fix (opt-in).** Tag every before/after record with its transaction id, and have the
reader group by that id. It is off by default so the on-disk format stays unchanged.

```bash
# 1) Write interleaved, tagged audit data (from core/, into an empty/reset output dir)
python -m app.synthetic.generator --mode concurrent --iterations 30 --seed 5

# 2) Read it with tagging turned on
AUDIT_TXN_TAGGED_IMAGES=true ./start-stream.sh                 # macOS / Linux / Git Bash
```

```powershell
$env:AUDIT_TXN_TAGGED_IMAGES="true"; ./start-stream.ps1         # Windows PowerShell
```

**Important:** the writer and reader must agree. Reading tagged files without the flag
(or untagged files with it) will misparse silently.

To *see* the problem and the fix side by side without touching your data, run the
standalone demo (no services needed):

```bash
python scripts/demo_concurrency.py
```

It writes two overlapping changes to the same customer and shows the wrong result without
tagging and the correct two events with it.

## Classifying a single audit record

The core exposes endpoints that take raw audit bytes and say what they are. They use the
mock audit layout (`docs/DMSII_SPEC.md` §4.4–4.6), which is a guess, not the verified real
Miser format.

```bash
# 1. Get some real records (hex) from this core's audit files
curl -s "http://localhost:8000/api/audit/sample-records?limit=6"

# 2. Classify one record: audit record type, dataset, change type, decoded fields
curl -s -X POST http://localhost:8000/api/audit/classify \
  -H "Content-Type: application/json" -d '{"record_hex": "<one record_hex from step 1>"}'

# 3. Classify a whole transaction (BTR..ETR) to get a definite CREATE / MODIFY / DELETE
curl -s -X POST http://localhost:8000/api/audit/classify-transaction \
  -H "Content-Type: application/json" -d '{"records_hex": ["<BTR hex>", "<BIO hex>", "<DSM hex>", "<ETR hex>"]}'
```

One record can only narrow the change type. A DSM (after image) is `CREATE or MODIFY` and a
BIO (before image) is `MODIFY or DELETE`, because the answer depends on the rest of the
transaction. The transaction endpoint gives the definite answer. Interactive docs are at
`http://localhost:8000/docs`.

### Inferring the audit envelope from raw bytes (no layout given)

`/api/audit/profile` above learns record *payload* layouts but still reads the envelope
(block header, record header, type code, length) with the mock layout. The envelope scanner
does the opposite: given nothing but raw audit bytes, it works out the block size and padding
byte itself and finds where records start and end, how far the header reaches, and what each header position
*does* — constant, few-valued enumeration, counter, monotonic quantity, self-validating length,
value that pairs records across two groups — plus which decodings are consistent with that.

```bash
python -m datastream.app.envelope_inference core/data/output                 # readable report
python -m datastream.app.envelope_inference core/data/output --known-text LASTNAME_1
python -m datastream.app.envelope_inference path/to/real_audit_file --json   # full result
```

It deliberately assigns no meaning: it will say "enumeration at byte 0 with 5 values", not
"record type", and it reports ties and byte ranges it cannot decide instead of guessing.

Record boundaries are found two independent ways, each confirmed by the same test (the
implied records must fill every block exactly to its padding; with 20+ blocks, up to 5% may be
left unexplained and are reported):

- **length field** — try every plausible place a length could sit and keep the one that walks
  every block cleanly (a wrong guess falls apart within a few hops);
- **size table** — for formats with **no length field**: the header's recurring *byte-class
  shape* proposes where records start, a table of "this kind of record is N bytes" is
  learned from those proposals, and the table alone is then walked across every block.

When the length field exists the size table is reported as a cross-check ("same boundaries"
/ "DIFFERENT boundaries"); when it does not, the size table takes over. Run blind against
this mock's own files both strategies independently recover the 20-byte block header, the
10-byte record header, all five codes and the begin/end pairing; the test suite also checks
a deliberately different layout, a layout with no length field at all, and a layout where
neither strategy can work (it must say so rather than guess). Its `suggested_reader_config`
is the starting point for an `AuditSchemaConfig` once a DBA has confirmed what the fields are.

### Learning a decode schema from the data

Instead of the hard-coded layouts, the core can learn each record layout from many samples
and save it as a named schema, so different audit sources can use different schemas. Only
the envelope (record type, length, dataset id, address) uses the mock layout.

```bash
# Learn from this core's audit files (or pass {"records_hex": [...]}) and save it
curl -s -X POST http://localhost:8000/api/audit/profile \
  -H "Content-Type: application/json" -d '{"save_as": "mock-learned"}'

curl -s http://localhost:8000/api/audit/schemas            # list saved schemas

# Decode one record with a saved schema
curl -s -X POST http://localhost:8000/api/audit/decode \
  -H "Content-Type: application/json" -d '{"record_hex": "<DSM or BIO hex>", "schema_name": "mock-learned"}'
```

Generate varied activity first (`--mode realistic`). A boundary between two fields that never
change in the samples can't be learned, and fields get positional names (`f028`), not real names.

### Generating audit logs for chosen transactions

`app.synthetic.txn_generator` writes audit logs for the RCIF transactions you pick, in either
record format, to `core/data/generated/<mode>` (never the live core's folder):

```bash
cd core
# Whole CFM records: BTR -> BIO (full record before) -> DSM (full record after) -> ETR.
# Only fields the transaction sets in transaction_fields.csv change, plus side effects.
python -m app.synthetic.txn_generator --mode record --transactions MAM,CCM --count 50 --seed 7

# Screen-shaped payloads: BTR -> DSM (inputs in index order) -> ETR.
python -m app.synthetic.txn_generator --mode payload --transactions NC0,MAM,CM1 --count 50 --seed 7
```

Each run writes `answer_key.jsonl` (true code and every record's hex per transaction; in record
mode also the changed fields and their offsets) and, in record mode, `layout.json` (where each
CFM field sits). Payload mode also writes `batch_request.json`, the whole answer key wrapped as
`{"items": [...]}` for `/api/audit/identify-transactions`. Paste a key line's `records_hex` into
`/api/audit/diff-transaction` (record mode) or a DSM into `/api/audit/identify-transaction`
(payload mode). Add `--overwrite` to regenerate.

### Identifying the transaction behind a record

`POST /api/audit/identify-transaction` reads the record with the fixed mock header, then
matches the payload against each RCIF transaction's screen inputs, laid out in index order
with sizes and types from `docs/fis_reference/transaction_fields.csv`. It only compares the
payload's length and per-field byte types against those templates; it decodes nothing and
uses none of the mock's record layouts. It returns ranked candidates and flags screens with
identical inputs (e.g. LSM and MI).

```bash
curl -s -X POST http://localhost:8000/api/audit/identify-transaction \
  -H "Content-Type: application/json" -d '{"record_hex": "<record hex>"}'
curl -s http://localhost:8000/api/audit/transaction-templates/MAM   # offsets and widths

# Many at once: payload mode writes batch_request.json, ready to post as-is
curl -s -X POST http://localhost:8000/api/audit/identify-transactions \
  -H "Content-Type: application/json" -d @core/data/generated/payload/batch_request.json
```

Options: `number_encoding` (`auto` by default, which tries `zoned`, `packed_left` and
`packed_right` and reports `detected_number_encoding`); `padding` (`word` by default: a shorter
screen may match only if 00/40 bytes pad it to the next 6-byte word; `any`; `none`). Each
answer carries a `confidence` (`tie` for identical screens, else `clear` or `close`; payloads
under 10 bytes or all blank are never `clear`) and a `margin` to the nearest distinguishable
alternative. BTR/ETR/QP control records are rejected.

This assumes the payload is the transaction's inputs as entered (a transaction or message
journal). A DMSII audit trail holds whole database-record images instead, which this does
not describe. The full generator-to-endpoint flow is in
[docs/TRANSACTION_PAYLOAD_FLOW.md](docs/TRANSACTION_PAYLOAD_FLOW.md).

## Verifying it works

### Automated tests

```bash
cd core && python -m pytest                  # core: models, storage, records, end-to-end
cd .. && python -m pytest datastream/tests   # datastream: schema, checksums, CloudEvents, dedupe, concurrency
```

The single most convincing test generates data, reads the **real binary audit files**,
rebuilds the events, and checks every `CREATE` / `MODIFY` / `DELETE` field against what
was expected:

```bash
cd core
python -m pytest tests/test_generator.py::test_generated_audit_events_match_independent_expected_results
```

### What the checksums do (and don't)

Every event carries two SHA-256 fingerprints:

- `source_record_checksum` — of the **original raw audit bytes** the event came from
- `event_checksum` — of the **final JSON event**

They prove the data was **not altered** in transit. They do **not** prove the decoding was
*correct* — a wrong-but-consistent decode still has a valid checksum. Correctness is what
the end-to-end tests check.

## What's in the box

- **Synthetic generator** — batch, stream, realistic (weighted change mix), and concurrent
  (interleaved transactions) modes.
- **End-to-end tests** — reconstructed events verified field-by-field against expected values.
- **CloudEvents output** — `EVENT_FORMAT=cloudevents`.
- **Integrity checksums** — on the raw audit record and the emitted event.
- **Duplicate-safe delivery** — published ids remembered; commit-before-bookmark ordering.
- **Concurrency support** — opt-in transaction tagging to correlate interleaved transactions.
- **Configurable audit layout** — sizes, record codes, dataset ids, and source folder.
- **Decoder diagnostics** — undecodable records are logged and kept as raw hex, never dropped.
- **Optional scaffolds** — Kafka producer, Postgres sink, ODBC validation, NFS source.
  These are starting points and are **not** wired into the running service.

## Known limits (honest notes)

- The **audit-log byte layout is a guess**; the field layouts *inside* records come from
  official Unisys docs and are more reliable. Confirming against real files is the
  biggest open item.
- Transaction tagging is a **mock simplification**; the real system is believed to correlate
  by position in the audit stream (to be confirmed with a DMSII SME).
- **Aborted transactions and DASDL layout changes are not modeled** — both are real-world
  cases the extractor will need to handle.
- The dedupe log grows without bound (fine for a POC).
- Kafka / Postgres / ODBC are scaffolds only.

For the reasoning behind each enhancement, the risks found while building this, and
recommendations for a real implementation, see
[docs/POC_ENHANCEMENTS.md](docs/POC_ENHANCEMENTS.md).

For the proposed production architecture (diagrams, component rationale, security,
the Unisys-vs-Azure hosting recommendation, and what is still outstanding), see
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). For the status of each open technical
question, see [docs/DESIGN.md](docs/DESIGN.md#open-questions-requiring-more-research).
