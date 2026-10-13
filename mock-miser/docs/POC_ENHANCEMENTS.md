# Mock Miser — POC Enhancements, Risks, and Real-Implementation Notes

This document explains the enhancements made to the mock-miser POC, why each was
needed, how it works, the risks that surfaced while building it, and possible solutions
for a real end-to-end implementation. For a plain-English overview and how to run
things, start with the [README](../README.md).

**The POC in one sentence:** prove that Miser's DMSII binary **audit log** can be
reliably turned into **JSON change events** (CREATE / MODIFY / DELETE) — in near real
time, in the CloudEvents standard, without losing or duplicating changes.

**How to read this document:**
- **Part 1** — each enhancement: what was added, why, and its honest limits.
- **Part 2** — the three risks that matter most, explained simply, with their current status.
- **Part 3** — how a real implementation would address those risks.

For how these pieces fit into a proposed production architecture — including diagrams,
security, and the Unisys-vs-Azure hosting recommendation — see
[ARCHITECTURE.md](ARCHITECTURE.md).

---

## Glossary (read this first if the terms are new)

| Term | Plain meaning |
|------|---------------|
| **Miser / Affinity Edge** | The real credit-union core banking system this repo imitates. Runs on a Unisys mainframe. |
| **DMSII** | Miser's proprietary mainframe database. Stores records as fixed-layout binary. |
| **Audit log / audit trail** | A running binary record of every change the database makes. It is the source we read to detect changes. |
| **Before image / after image** | A snapshot of a record *before* a change and *after* it. Together they describe exactly what changed. |
| **BTR / ETR** | "Begin transaction" / "end transaction" markers in the audit log. Everything between them is one unit of work. |
| **BIO / DSM** | The audit-log record types that carry a **before image** (BIO) and an **after image** (DSM). |
| **QP (quiet point)** | A marker meaning "all transactions are committed; it is safe to stop or restart here." The reader publishes events and saves its bookmark at QPs. |
| **ABSN / AFN** | Sequence numbers: ABSN numbers each audit block in order; AFN numbers each audit *file*. Used for ordering and resuming. |
| **Cursor** | The reader's saved bookmark (which file, which byte) so it can resume after a restart. |
| **CFM / CFN** | The customer master table. The repo calls it CFM; the SOW calls it CFN. |
| **CloudEvents** | An industry-standard envelope for describing an event (`id`, `source`, `type`, `time`, `data`). Required by the SOW. |
| **Idempotent / dedupe** | Delivering each event exactly once even if the reader restarts and re-reads the same data. |
| **Transaction tagging** | An opt-in mock feature that stamps each before/after image with its transaction id so overlapping transactions can be told apart. |

---

## At a glance

| # | Enhancement | Why it matters for the POC | Status |
|---|-------------|----------------------------|--------|
| 1 | Synthetic generator (batch / stream / **realistic** / **concurrent**) | Repeatable, realistic change traffic instead of hand-clicking the UI | Done |
| 2 | End-to-end audit→event tests | Proves decoded events are *correct*, not just present | Done |
| 3 | Integrity checksums | Detects data altered in transit; traceability to raw bytes | Done |
| 4 | Configurable audit schema | Adapts the reader to the (unknown) real layout without code changes | Done (layout metadata only) |
| 5 | Decoder diagnostics | Undecodable records are logged and kept, never silently dropped | Done |
| 6 | Kafka / Postgres / ODBC / NFS scaffolds | Starting points for downstream integration | **Scaffold only — not wired in** |
| 7 | CloudEvents output | Explicit SOW success criterion | Done (opt-in via `EVENT_FORMAT`) |
| 8 | Realistic + concurrent generation | Exercises MODIFY/DELETE and overlapping transactions | Done |
| 9 | Idempotency + restart safety | No duplicate events after a crash/restart | Done |
| 10 | Transaction tagging (concurrency) | Correct grouping of interleaved transactions | Done (opt-in; mock simplification) |

---

## Part 1 — Enhancements (detailed)

### 1. Synthetic data generator

**Files:** `core/app/synthetic/generator.py`, `core/app/synthetic/__init__.py`

**What it adds**
- `SyntheticCoreGenerator`, which creates members, savings accounts, and loans by
  calling the real `Store` methods (`add_member`, `add_share`, `add_loan`).
- Four CLI modes (`python -m app.synthetic.generator --mode ...`):
  - `batch` — a fixed number of new customers in one run (`--count N`).
  - `stream` — repeated new customers over time (`--iterations N --interval S`).
  - `realistic` — a weighted mix of deposits, withdrawals, address changes, closures,
    and some new customers on *existing* customers (see section 8).
  - `concurrent` — several transactions open at once with interleaved, tagged records
    (see sections 8 and 10).

**Why it was needed**
- Previously the only way to create data was the web UI. That is manual and
  not repeatable, so it cannot drive automated tests or realistic load.
- Because the generator uses the real `Store`, it writes genuine DMSII binary records
  and a genuine audit trail. Anything tested downstream exercises the true pipeline,
  not a shortcut or fake event.

**How it works**
- Each create goes through the normal `Store` → record packing → `AuditWriter`
  path, producing BTR → DSM → ETR → QP audit records, exactly like UI-driven writes.

**Key nuance**
- The generator does not run in the background automatically; it runs only when
  invoked. Longer `--iterations` with an `--interval` simulates continuous activity.

---

### 2. End-to-end audit-to-event tests

**File:** `core/tests/test_generator.py`

**What it adds**
- A test that:
  1. Generates records through the real store.
  2. Reads the resulting **binary** audit files with the datastream's `AuditReader`.
  3. Reconstructs events with the `TransactionAssembler`.
  4. Compares each reconstructed event against independently computed expected values.
- Coverage includes **CREATE**, **MODIFY** (via `store.update_member`), and **DELETE**
  (via the audit writer's `write_delete`), checking operation, record identity, and
  decoded before/after field values.

**Why it was needed**
- "An event was produced" is not proof of correctness. This test proves the decoded
  values match expectations across the full chain, which is the central claim of the
  POC.
- It also acts as a regression guard: if decoding, assembly, or cents→dollars scaling
  breaks, the test fails.

**Key nuance**
- The store has no public "delete" API, so the delete case uses the audit writer's
  `write_delete` directly to exercise the delete path end to end.

---

### 3. Event integrity + checksums

**Files:** `datastream/app/validation.py`, `datastream/app/service.py`,
`datastream/app/assembler.py`, `datastream/app/reader.py`

**What it adds**
- `EventIntegrityValidator` with:
  - `_structure_errors` — required-field checks and before/after rules per operation
    (CREATE = before null + after object; MODIFY = both objects; DELETE = before
    object + after null).
  - `seal` — validates then attaches `event_checksum` (SHA-256 of canonical JSON).
  - `validate` — recomputes the checksum, reports invalid or non-JSON payloads.
- `source_record_checksum` on every event — a SHA-256 of the **original raw audit
  record bytes** (before decoding). The reader now retains those raw bytes
  (`ParsedRecord.raw_bytes`) so the assembler can hash the complete BIO/DSM records.
- The running service seals each event, re-reads the serialized JSON, and validates
  it before writing; a failure stops processing rather than emitting a bad event.

**Why it was needed**
- To detect whether an event changed after it was created (`event_checksum`) and to
  tie each event back to the exact source bytes that produced it
  (`source_record_checksum`) for traceability.

**Key nuance (important honesty point)**
- A checksum proves data did **not change** — it does **not** prove the decode was
  **correct**. A wrong-but-stable decode still passes. Correctness is verified by the
  expected-results test, not the checksum.

---

### 4. Configurable audit schema

**Files:** `datastream/app/schema.py`, `datastream/app/config.py`,
`datastream/app/reader.py`, `datastream/app/assembler.py`, `datastream/app/decoder.py`

**What it adds**
- `AuditSchemaConfig` describing: `name`, `block_header_size`, `record_header_size`,
  `block_size`, `word_size`, `link_field`, `record_type_codes`, `dataset_ids`.
- `default_dmsii_schema()` (unchanged DMSII defaults) and `schema_from_env()` (reads
  env vars, including JSON maps for record-type codes and dataset IDs).
- The reader parses blocks/records using the configured sizes and type codes; the
  decoder maps dataset IDs via the schema; the assembler uses configured dataset names.

**Why it was needed**
- The real audit format is not fully known. This lets the pipeline adapt to **known
  variations** through configuration instead of code edits, while keeping the current
  DMSII behavior as the default.

**Key limits (be precise)**
- It covers layout metadata, not arbitrary formats: decoding still assumes DMSII-style
  record definitions, and the assembler requires `link_field == "txn_id"` (it rejects
  other link fields, because before/after records can only be correlated by
  transaction in this model).

---

### 5. Decoder diagnostics

**Files:** `datastream/app/decoder.py`, `core/tests/test_record.py`

**What it adds**
- On decode failure (unknown dataset, `None` from an unpacker, or an exception), the
  decoder logs the dataset ID, byte length, and a hex preview, then returns
  `{"_raw_hex": ...}` so data is preserved rather than dropped.
- A regression test confirms the failure is logged and raw hex is retained.
- The datastream **quarantines** any event carrying `_raw_hex`. Such an event is
  well-formed and would pass the integrity check, but it has no usable field values. It
  is written to `core/data/events_quarantine.jsonl` (`QUARANTINE_FILE`) with a
  `QUARANTINED …` warning instead of being published. This is a mock of the production
  dead-letter topic (ARCHITECTURE.md §3).

**Why it was needed**
- Silent failures are the hardest to diagnose. This makes unexpected or corrupt
  records visible and keeps the original bytes for investigation.

---

### 6. Optional integration scaffolds

**Files:** `datastream/app/kafka_producer.py`, `datastream/app/postgres_sink.py`,
`datastream/app/source.py`, `datastream/app/validation.py` (`OdbcValidator`),
`datastream/requirements-optional.txt`

**What it adds**
- `KafkaEventProducer` — publish events to a Kafka topic (lazy import).
- `PostgresEventSink` — append events and a current-state table (lazy import),
  including `schema_sql()` and `ingest_event()`.
- `AuditSource` / `LocalAuditSource` / `NfsAuditSource` — a source abstraction for
  local vs mounted audit paths.
- `OdbcValidator` — optional validation hook against a DMSII-compatible ODBC source.

**Why it was needed**
- To show a realistic downstream/integration direction without making the default POC
  depend on external infrastructure. Their dependencies live in
  `requirements-optional.txt` so a normal install stays lean.

**Key status**
- These are **scaffolds**, not wired into the running datastream. They are foundations
  to build on, not finished integrations.

---

### Supporting setup fixes

**Files:** `core/requirements.txt`, `datastream/requirements.txt`,
`datastream/requirements-optional.txt`, `start-core.sh`, `start-stream.sh`, `.gitignore`

- Corrected the unavailable `psycopg[binary]` pin so installs succeed.
- Moved optional Kafka/Postgres deps out of the default requirements.
- Start scripts use the active `python` (not `python3`) so they honor the venv.
- Generated runtime output (`events.jsonl`, `datastream_cursor.json`) is no longer
  tracked.

---

### 7. CloudEvents-compliant output (SOW requirement)

**Files:** `datastream/app/cloudevents.py`, `datastream/app/service.py`,
`datastream/app/config.py`

**What it adds**
- `to_cloudevent(...)` wraps a native event in a CloudEvents 1.0 structured-mode
  envelope: `specversion`, `id` (event id), `source` (`/miser-core/dmsii/<DATASET>`),
  `type` (`com.miser.core.<dataset>.created|modified|deleted`), `subject`, RFC-3339
  `time`, `datacontenttype`, and `data` (the full native event incl. checksums).
- Enabled with `EVENT_FORMAT=cloudevents`; native format remains the default.

**Why it was needed**
- The SOW names CloudEvents compliance as an explicit success criterion, and the
  standard envelope lets Kafka/Kinesis/EventBridge consumers read events without a
  bespoke contract.

---

### 8. Realistic and concurrent activity generation

**File:** `core/app/synthetic/generator.py`

**What it adds**
- `generate_realistic_activity(...)` / `--mode realistic` — a seedable weighted mix of
  new customers, deposits, withdrawals, address changes, and closures on **existing**
  customers, via existing `Store` methods. Produces MODIFY/DELETE events with populated
  before-images, not just CREATEs.
- `generate_concurrent_activity(...)` / `--mode concurrent` — several transactions open
  at once with interleaved, txn-tagged records; the concurrency case the single-threaded
  `Store` cannot produce. Writes the audit trail directly; read with
  `AUDIT_TXN_TAGGED_IMAGES=true`.

**Why it was needed**
- The POC must prove it captures *changes*; CREATE-only traffic never exercised MODIFY
  or DELETE, and never exercised concurrent correlation.

---

### 9. Idempotency and restart safety

**Files:** `datastream/app/idempotency.py`, `datastream/app/service.py`

**What it adds**
- `DedupeStore` persists published event ids (`DEDUPE_PATH`); the service skips ids
  already published.
- The service flushes and records each event as published **before** advancing the
  cursor, so a crash between publish and cursor-save cannot cause a duplicate.

**Why it was needed**
- Publishing is at-least-once by construction; this yields effective exactly-once keyed
  on the stable event id (a named SOW reliability concern).

**Limit**
- The dedupe log grows unbounded; a production build would bound or expire it.

---

### 10. Concurrency: transaction-tagged images (opt-in)

**Files:** `shared/dmsii/audit.py`, `datastream/app/schema.py`,
`datastream/app/reader.py`, `datastream/app/assembler.py`, `scripts/demo_concurrency.py`

**What it adds**
- `AuditWriter(tag_transactions=True)` prefixes BIO/DSM records with their `txn_id`.
- `AuditSchemaConfig(txn_tagged_images=True)` / `AUDIT_TXN_TAGGED_IMAGES=true` parses
  the tag; the assembler groups images by exact transaction instead of "first open".
- `scripts/demo_concurrency.py` shows misattribution without tags vs correct
  reconstruction with them.

**Why it was needed**
- Real audit trails interleave concurrent transactions and the images are not tagged, so
  before/after can be misattributed — silently wrong, plausible-looking events.

**Key nuance (be precise)**
- Off by default so the on-disk format is unchanged; writer and reader settings must
  match. Real DMSII correlates by audit-stream position/stack, so per-record tagging is a
  mock simplification that achieves the same correctness.

---

## Part 2 — Potential issues (explained simply)

These are the three risks that matter most for a real audit-to-event pipeline. Each
notes what the **mock** does about it today, so you can tell what is already handled
from what remains for the real implementation.

### Issue 1: Duplicates on restart (at-least-once)
The reader writes an event, then saves its "I got this far" bookmark (cursor). If it
crashed between those steps, on restart it would re-read from the old bookmark and
re-send events it already sent. Nothing errors; downstream just sees duplicates.

**Status in the mock: handled** (section 9). Every published event id is recorded
*before* the bookmark moves, and already-published ids are skipped on restart.

### Issue 2: Silently-wrong decoding
The data is packed tightly in binary. If a field is read from slightly the wrong spot
or with the wrong encoding, the result still *looks* valid — and it still passes the
checksum, because the checksum only detects change, not correctness.

**Status in the mock: mitigated, not eliminated.** The end-to-end tests catch wrong
decoding for the mock's own format (section 2). Against the *real* Miser format this
risk remains until the real layout is confirmed with sample files and the DASDL — the
single biggest open item for the real POC.

### Issue 3: Mixing up overlapping transactions
By default the reader assumes only one transaction is open at a time. Real systems run
many at once, and the before/after audit records are not tagged with which transaction
they belong to. If they are grouped wrong, an event gets the wrong before/after data —
still plausible-looking, but incorrect (and a change can be lost).

**Status in the mock: handled, opt-in** (section 10). Transaction tagging groups images
by exact transaction. It is off by default to keep the on-disk format unchanged, and it
is a mock simplification — the real system correlates by position in the audit stream.
`scripts/demo_concurrency.py` shows the wrong result without tagging and the correct
result with it.

---

## Part 3 — Possible solutions for real implementation

### For duplicates on restart
1. **Idempotency key + dedupe** — stable event ID; the destination ignores IDs it has
   already seen (DB unique constraint or consumer-side dedupe), making replays
   harmless.
2. **Transactional outbox / atomic commit** — write the event and advance the cursor
   atomically so you can never be left half-done.
3. **Replay-safe consumers** — combine with idempotency for effective exactly-once.

### For silently-wrong decoding
1. **Validate against the real source** — periodically compare decoded events to the
   actual source record (ODBC/DMSII query).
2. **Contract/sample tests in CI** — known-good records with expected outputs (like the
   current end-to-end test).
3. **Range/sanity checks** — flag impossible values (negative balances, invalid dates,
   out-of-range codes) so bad decodes surface loudly.
4. **Trusted source checksum** — if the source system emits its own checksum, compare
   it to catch corruption that happened before the bytes were read.

### For overlapping-transaction correlation
1. **Correlate by the real transaction key** — use whatever the audit trail provides
   (transaction ID, ABSN/stack) instead of "first open transaction."
2. **Track many open transactions** — keep per-transaction state; emit only when that
   specific transaction commits.
3. **Handle spanning + interleaving** — buffer partial transactions until their commit
   marker arrives, even across blocks/files.
4. **Concurrency tests** — prove correct grouping when transactions overlap.

### Cross-cutting (production hardening)
- **Quarantine path** for failed/invalid events instead of stopping or silently
  continuing.
- **Metrics & alerts** — counts by operation, decode failures, validation failures,
  and lag.
- **PII protection** — mask/encrypt sensitive fields (tax IDs, names); restrict access
  to audit files and the event store.
- **Schema versioning** — tag events with a schema version so layout changes over time
  do not break consumers.

**Design early:** idempotency/exactly-once is architectural — retrofitting dedupe later
is far harder than building it in from the start.

### Where these fit
The production placement of each of these (extractor, Kafka backbone, dead-letter topic,
tokenization, observability) and the hosting recommendation are documented in
[ARCHITECTURE.md](ARCHITECTURE.md), sections 3–6. The current status of every open
technical question is in [DESIGN.md → Open Questions](DESIGN.md#open-questions-requiring-more-research).

---

## One-line throughline

The mock proves the translation works in a clean setting; the real risks are failures
that still look successful — duplicates, wrong decoding, and mis-grouped transactions —
so correctness must be checked with known data, not just "no errors."
