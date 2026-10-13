# Changelog

Notable changes to the mock and its tools, newest first. Entries before 2026-10-07 were
reconstructed from git history (commit messages and changed files), so they are summaries rather
than exact records. Commit hashes are given so you can look up the details.

## Standup summary: 2026-10-09 to 2026-10-13

The short version of the detailed entries below, in plain language.

**The goal these days:** get everything ready so that, once we're inside VyStar's environment, we can
read their real audit files and turn them into change events, with as little rework as possible.

**What we built**
- **A ready-to-use toolkit for VyStar's VM.** One zip file with all our tools in it. It runs with
  plain Python, needs no installs, and has nothing from our mock in it. It includes a self-test you
  run first to prove the tools work on that machine.
- **A smarter scanner.** The tool that works out how the audit files are packaged now handles more
  real-world cases by itself (checksums at the end of blocks, blocks with no spare space), retries
  when its first guess fails, and warns when two answers fit instead of quietly picking one.
- **A settings file the scanner fills in for us.** It records everything the scan measured and marks
  the few things a person has to decide with "TO FILL IN" and the evidence. The pipeline refuses to
  start until those are filled in, so it can't run half-configured.
- **Tools that read the database description (DASDL).** Once VyStar gives us their DASDL, one command
  turns it into "layout files" that say where every customer field sits, and the pipeline uses them
  to decode records. No code changes needed when the real layout arrives.
- **A way to see exactly what changed.** For an update, we can now say "city: LISLE → AURORA" instead
  of just "the record changed".
- **An inspection tool for day one.** Point it at the audit files and it shows each record, decoded as
  far as we know so far, so we can check our settings against a test customer we change on purpose.
- **Privacy-safe output.** A "redact" option strips all customer data from what we bring out of
  VyStar's environment, keeping only the technical structure.

**What we made more reliable**
- Events now go out as soon as each transaction finishes, instead of waiting for occasional
  checkpoints that a busy system may rarely write.
- After a restart, nothing is lost and nothing is sent twice, even if it stopped mid-transaction.
- A transaction that never finishes (cancelled, or a misread setting) no longer blocks progress: it's
  set aside and logged for review.
- Real audit files are numbered differently from our mock's; the pipeline would have sat idle without
  any error. Fixed.
- Nothing about our mock's format is assumed for real data anymore: where records keep their ids, the
  text encoding, the record layout and the file names are all settings now.

**What we found and fixed along the way**
- Our first pass at the DASDL changes had bugs: it could cut real data off blocks and made our
  existing audit files unreadable. Caught when we ran the full tests, and fixed.
- A few hidden bugs that only real data would have shown (records of one transaction landing in
  another, a restart skipping a transaction's start, events out of order). All fixed, with tests.
- Some tests were quietly unreliable (they depended on the computer's process number). Fixed.

**Documentation**
- A plain-language guide to the whole flow, with every question we've discussed answered
  (`docs/END_TO_END_GUIDE.md`).
- A step-by-step guide for using the toolkit inside VyStar's VM (`docs/VM_RUN_GUIDE.md`).
- A setting-by-setting guide for the settings file (`docs/SETTINGS_GUIDE.md`).

**Where things stand**
- All tests pass (334 in total). The toolkit was checked end to end from the zip itself: it produced
  exactly the same events as our main pipeline, on both Python 3.13 and the oldest supported version,
  Python 3.10.

**What we need from VyStar to move forward**
- Their DASDL (the database description), and if possible the compiler listing that shows exact field
  positions.
- Sample audit files from the lower environment, ideally with PRINTAUDIT output.
- A test customer we can create and change one field at a time.
- Details about the VM: which Python version, how files get in and out, and access to the audit folder.

**Not done yet:** sending events to Kafka, masking personal data in events, and handling audit
blocks of varying size (if VyStar's files turn out to have them).

## 2026-10-13 — Package validated on Python 3.10

The package's minimum, Python 3.10, had only been syntax-checked. It has now been run on it.

- **Python used:** the official Python 3.10.11 Windows embeddable zip from python.org (portable, no
  installer, nothing installed on this machine). Its MD5 matched the one python.org publishes
  (`f1c0538b060e03cbb697ab3581cb73bc`). It has no site-packages, so the run proves the standard
  library is enough.
- **Package:** `miser-audit-tools-4f6291c8.zip`, unzipped into a clean folder outside the repo.
- **Results, all on 3.10.11:** every packaged file compiles; the self-test PASSED (all 10 checks);
  `scan`, `dasdl`, `inspect`, `run` help work; scan of the mock's audit files measured the envelope
  exactly (cross-check agreeing) and wrote the settings file; `--redact --json` worked; discovery
  inspect on the half-filled settings used no mock values; `run` refused the half-filled settings,
  naming each missing one; after filling in, inspect decoded and redacted correctly; the DASDL command
  turned the manual's Example 3 into a layout; `run` published 187 events, **identical to the in-repo
  pipeline on Python 3.13 (same ids, same before and after values)**, none undecoded, nothing
  quarantined or stale, cursor at the end; a restart published nothing again.
- So the package works on 3.10 and on 3.13; any version in between is expected to as well.

## 2026-10-13 — Piece 10 audit

The package was audited after it was built. Two problems were found and fixed (`662992a0`), then
every check was repeated on the final build (`miser-audit-tools-662992a0.zip`).

### Found and fixed

- **Mock constants in the package**: `shared/dmsii/constants.py` (the mock's block size, record sizes
  and offsets, data set numbers) was packaged because the record-type names live there. Platform facts
  (48-bit word, DMSII record-type names) moved to `shared/dmsii/platform_facts.py`; `constants.py`
  re-exports them for the mock and is no longer packaged (the build refuses it).
- **A mock data set fallback in the assembler**: events named an unmapped data set id with the mock's
  numbering (1 = CFM, …). Names now come only from `dataset_ids` (an unmapped id shows as the number).
- (Found while committing, before the audit) Windows shortcuts were stored with LF line endings; the
  build now always writes them with CRLF (`cb70e539`).

### Checks (final build)

- **Package in isolation** (unzipped outside the repo, `python -S -I`): 43 files, clean
  `VERSION.json` (commit, no uncommitted changes, `pyodbc` listed as optional), no caches, empty
  `data/`; self-test PASSED; `scan`, `dasdl`, `inspect`, `run` help all work; unknown command refused;
  every file parses as Python 3.10 (only 3.13 is installed here, so a 3.10 run itself was not possible;
  this checks syntax, not newer standard-library calls).
- **Day 1 from the unzipped package on copies of the mock's audit files**, step by step as the run
  guide says: scan measured the envelope exactly (5,400-byte blocks, 20-byte header, length at [1:3],
  type at 0, file pattern) with the cross-check agreeing; discovery inspect worked on the half-filled
  settings (6 settings listed as unfilled, every type `?`, hex only: no mock value used); `run` refused
  the half-filled file naming each missing setting; after filling in, inspect decoded DSM records
  correctly and `--redact` hid every value; `run` wrote 187 events (110 CREATE, 77 MODIFY) with event
  ids identical to the in-repo pipeline's, no undecodable images, no quarantine, no stale
  transactions, cursor at the end of the last file; a restart published nothing again; with
  `--format cloudevents` every event was a CloudEvents 1.0 envelope with the same ids.
- **Mock values left in packaged code**: only comments and help-text examples, the scanner's
  documented fallback sizes, and the development defaults of `AuditSchemaConfig` (`schema.py`), which
  the packaged `run` never uses (it refuses settings missing them) and discovery `inspect` replaces
  with "unknown".
- **Docs vs code**: every `audit_tools.py <command> --option` in the run guide, settings guide,
  end-to-end guide, package doc and README exists in that command; all 9 documents the run guide lists
  are in the package.
- Tests: datastream 125 passed, core 209 passed (at `662992a0`; the only later change is a comment).

### Known limits carried forward

- Python 3.10 itself not run (syntax checked only). *Resolved: see "Package validated on Python 3.10".*
- `AuditSchemaConfig`'s development defaults are still in the packaged `schema.py` (unused for real
  data); removing them would mean reworking how the mock and its tests build settings.
- Variable-size audit blocks, Kafka delivery, and personal-data masking are not implemented
  (`docs/END_TO_END_GUIDE.md`, section 6).

## 2026-10-13 — Piece 10: the package for the client's VM

One zip (`python scripts/build_vm_package.py` → `dist/miser-audit-tools-<commit>.zip`) with every tool
needed in VyStar's VM, runnable with Python 3.10+ only, containing nothing from the mock, and using no
mock value for real data. Every step is documented in `docs/VM_PACKAGE.md`; how to use it in
`docs/VM_RUN_GUIDE.md` (the package's README).

### Changes

- **Audit bookkeeping is a setting** (`payload`, `schema.py`, `audit_format.py`): where the
  transaction id, data set id, record address and image start sit per record kind, as offset, width
  and encoding (`real`, `uint`, `uint_le`, `packed`). The mock's arrangement is only the development
  default (`mock_payload_layout`). Validated.
- **No silent mock defaults for real data**: `schema_from_env(require_complete=True)` /
  `AUDIT_REQUIRE_COMPLETE_SETTINGS` refuses to start unless every format setting is given; the packaged
  `run` always requires it. The decoder's built-in data set ids (1 = CFM…) were removed. The scanner's
  settings file writes every required setting.
- **Text code page is a setting**: layout `text_encoding` (default `cp037`); scanner and inspection
  `--encoding`; the scanner's text bytes are computed from the code page.
- **Output folder** `AUDIT_TOOLS_DATA` for cursor, published-ID log, events, quarantine and stale log.
  Unused audit settings with mock values removed from `datastream/app/config.py`.
- **Inspection tool works for discovery**: with a half-filled settings file, unknowns stay unknown
  (unnamed codes `?`, no payload reading without `payload`, no decoding without `layout_dir`) and the
  unfilled settings are listed. It previously required complete settings, which it is used to find.
- **Scanner**: reports `smaller_header_alternative` (ambiguous, with a caveat) when a rule with a
  shorter block header walks every block and finds more records than the one shown, the case where
  each block's first record is hidden in the block header. A ranking change to choose the fuller rule
  was tried and reverted: it broke the small-sample guard against coincidental rules. The warning
  requires the trap's signature (exactly one more record per block, different boundaries), so it does
  not fire on mock data (checked with ten process ids). The settings file takes the widest of
  equivalent length-field descriptions.
- **Flaky tests fixed**: mock audit files carry the process id, so scans in tests varied per run (some
  ids make a small sample genuinely ambiguous). Tests that scan mock files fix the id; inspection
  tests no longer scan.
- **Package**: `scripts/vm_package/` (`audit_tools.py` entry point with `selftest`, `version`,
  `scan`, `dasdl`, `inspect`, `run`; `selftest.py`; `audit_tools.ps1` / `.bat`);
  `scripts/build_vm_package.py` (allow-list copy, forbidden-file guard, import check that allows only
  the standard library, the package and guarded optional imports (`pyodbc`), self-test run from the
  staged copy with `python -S -I`, `VERSION.json`, zip).
- **Docs**: new `docs/VM_RUN_GUIDE.md`, `docs/VM_PACKAGE.md`; updated `SETTINGS_GUIDE.md` (payload,
  strict settings, discovery), `END_TO_END_GUIDE.md`, `LAYOUT_FORMAT.md`, README, CLAUDE.md;
  `.gitignore` covers the quarantine and stale logs.

### Verification

- New tests: payload settings (a different arrangement read through settings alone; validation),
  strict settings refuse missing values, code page from the layout (cp500 vs cp037) and the computed
  cp037 text set, discovery inspection defaults nothing, the hidden-first-record warning, and
  `test_vm_package.py` (allow-list contents, imports, self-test from the unzipped copy with
  `python -S -I`, every command's help, `run` refusing incomplete settings, `version`).
- Tests: datastream 124 passed, core 209 passed.
- Audit: see the next entry.

## 2026-10-12 — Stale-transaction safety net, inspection tool, end-to-end guide

### Changes

- **Safety net** (`assembler.expire_stale`, `service.py`): a transaction still open after
  `STALE_TXN_BLOCKS` blocks (default 10,000; 0 disables) is dropped, logged to `STALE_TXN_FILE`
  (`stale_transactions.jsonl`: id, where it began, which records), and the cursor moves on. No events
  are made from it. Before, a transaction with no ETR held the cursor back forever.
- **Image-to-transaction fallback fixed** (`assembler._state_for`): untagged images went to the
  *oldest* open transaction, so while one transaction was stuck, every later transaction's images were
  attached to it and lost. They now go to the most recently begun open transaction.
- **Inspection tool** (`python -m datastream.app.inspect_audit`): each audit record with its type
  code, length and ids, image fields decoded with the current settings and layouts; `--find`,
  `--type`, `--limit`, `--redact`, `--json`. Unnamed type codes are shown, not hidden.
- **`docs/END_TO_END_GUIDE.md`**: the whole flow in plain language, every tool's inputs, outputs,
  purpose and limits, day-1 steps, the cursor and publishing rules, what is missing, the questions and
  answers from these sessions, and what is needed from VyStar.
- README: `AUDIT_SETTINGS_FILE`, `STALE_TXN_BLOCKS`, `STALE_TXN_FILE`.

### Verification

- New tests: a transaction that never ends is dropped and logged while six later transactions publish
  and the cursor moves on (this test found the fallback bug); the inspection tool finds a known
  customer and decodes its fields, lists every record type, and redacts values and raw bytes.
- Tests: datastream 109 passed, core 209 passed.

## 2026-10-12 — Publish at end of transaction; safe cursor; settings guide

### Changes

- **Events published at every ETR** (`service.py`), not only at quiet points (QP), which a busy
  system may write rarely. QPs still publish too.
- **Cursor saved only at block boundaries, never past an open transaction**
  (`TransactionAssembler.safe_resume_point`): at the block where the oldest still-open transaction
  began, or the next unread block when none is open; on restart, replayed events are skipped by id.
  This also fixes a latent bug: a QP mid-block saved the position past the whole block, so a
  transaction beginning after the QP in that block would have been skipped on restart (the mock
  always writes the QP last in a block, which hid it).
- **Events within a transaction in audit order** (`assembler.py`): they came from a set, in
  arbitrary order.
- **DASDL parser**: a data set it cannot understand is recorded in `errors` and skipped; the other
  data sets still parse (previously one unknown construct stopped the whole file). The command line
  reports it and the audit-trail defaults when none is declared.
- **`docs/SETTINGS_GUIDE.md`**: every setting in `audit_settings.json`, the scan field it comes from,
  and how to decide the ones a person fills in (record-type codes, timestamp, payload start, dataset
  ids); the settings file points to it.

### Verification

- New tests (`datastream/tests/test_service_commit.py`): events published from a file with no QP at
  all; with a transaction open across blocks the cursor stays where it began, and a restart completes
  it, publishing each event once and in audit order. DASDL: an unknown construct fails only its own
  data set.
- Tests: datastream 106 passed, core 209 passed. One existing test's stand-in reader gained the
  `position` property the service now reads when idle.

## 2026-10-12 — DASDL text parser

The client's DASDL source can now be turned into layout files directly, with no hand-typing.

### Changes

- **`shared/dmsii/dasdl.py`**: general DASDL from the manual's syntax, not tied to any database.
  Reads card images (columns 1-72; sequence numbers in 73-80 ignored), skips `$` control lines, `%`
  remarks, `COMMENT ...;` and strings (including strings continued past column 72). Parses data sets
  (any type, `DATA SET` or `DATASET`, variable-format parts `n: (...)`, options such as `EXTENDED`) and
  items: ALPHA, NUMBER([S]n[,m]), REAL[(...)], BOOLEAN, FIELD(n or named bits), GROUP, RECORD TYPE,
  COUNT, POPULATION, FILLER SIZE, links, sets and embedded data sets. OCCURS, SIZE VARYING and STORED
  OPTIONALLY are recorded (the calculator refuses them until confirmed). Anything unrecognised inside a
  data set stops it with the line and text. Other statements are skipped and counted; AUDIT TRAIL
  BLOCKSIZE / CHECKSUM are captured; `$INCLUDE` lines are listed.
- **Command line**: `python -m shared.dmsii.dasdl FILE [--dataset CFM --layout-dir DIR]`.
- **Layout calculator**: FILLER placed after the data items of its part, byte-aligned (manual rule);
  SIZE VARYING and STORED OPTIONALLY refused like OCCURS.

### Verification

- New tests (`datastream/tests/test_dasdl.py`): the manual's Example 3 and Example 1 parsed from text
  give the STORE printout / Figure C-3 positions; the manual's FILLER example; comments, remarks,
  sequence numbers, a continued string, a group with OCCURS; AUDIT TRAIL options; sets, links and an
  embedded data set taking no record-area space; an unknown declaration reported with its line;
  `$INCLUDE` reported; the command line writing a layout and refusing an unconfirmed COUNT.
- Tests: datastream 104 passed, core 209 passed.

## 2026-10-12 — Scanner writes datastream's settings file; real audit file numbers

### Changes

- **Real AFNs** (`reader.py`, `audit_format.audit_file_numbers`). A fresh cursor starts at AFN 1, and
  when that file was missing the reader looked only at AFNs up to 1, so on real files (whose numbers
  rarely start at 1) datastream would have read nothing, silently. When the cursor's file is missing it
  now lists the matching files and continues with the next higher one, or starts over at the lowest.
- **`--write-settings PATH`** (scanner) writes `audit_settings.json` via `audit_format.settings_file`:
  measured settings, the file name pattern from the scanned names, and `TO FILL IN` placeholders with
  evidence for record-type codes (one per code seen), timestamp, payload start, dataset ids and the
  layout folder. Its evidence section is redacted.
- **`AUDIT_SETTINGS_FILE`** (`schema.py`): datastream loads that file, refuses to start while a
  placeholder is left (naming each), and lets environment variables override it. `schema_from_env`
  is now one table of setting → variable → converter.
- **Scanner folder loading** no longer assumes `MISER_AUDIT_*`: it takes the largest group of files
  named `<prefix><number>`, in number order.

### Verification

- New tests: the reader finds the right file on a first run at AFN 4721, after a purge and after a
  reset; scan → settings file → refused with every placeholder named → filled → the same records as the
  defaults → an environment variable overrides; folder loading in number order with other files
  ignored. The existing environment-variable test passes unchanged.
- Tests: datastream 95 passed, core 209 passed.

## 2026-10-12 — `--redact` for scanner output that leaves the client's environment

### Changes

- **`redact(result)`** and **`--redact`** (`envelope_inference.py`): keep sizes, offsets, rules,
  lengths, counts, kinds, header codes and block-header values; replace text samples, hex previews of
  blocks and record starts, `--known-text` search terms, and values seen at payload positions (past
  the record header's upper end) with `[redacted]` or numbered placeholders that keep the counts.
  Marks the result `"redacted": true` and adds a caveat. The text report works on redacted results.
- `docs/ENVELOPE_INFERENCE.md`: what is removed and kept, and a reminder to review before sharing.

### Verification

- New tests: on the full mock scan, five strings present in the unredacted output (a known search
  term, a name, an address, an email domain) appear in neither the redacted JSON nor the text report,
  as text or as EBCDIC hex; structure is unchanged; payload positions keep only counts; the original
  result is not modified. A first draft kept the payload values that `modes_by_group` uses as keys;
  the test caught it.
- Tests: datastream 90 passed, core 209 passed.

## 2026-10-12 — Audit record format in one module, envelope as settings

Everything that defines the audit file's own format now lives in `datastream/app/audit_format.py`.
The envelope (file names, block trailer, where each record's type, length and timestamp sit) is
settings; only the per-type payloads (BTR/ETR, BIO/DSM, QP) are code. A client file with a different
envelope needs settings, not code; different payloads need changes in that one module.

### Changes

- **`datastream/app/audit_format.py`**: `ParsedRecord`, `parse_record`, `records_in_block`,
  `audit_file_name`, and `settings_from_envelope` (envelope scanner result → settings: framing,
  length field, type byte). It deliberately does not derive record-type codes, the timestamp, or where
  the payload starts: the scanner's header extent is behavioural, and in a uniform sample it put the
  header end at 12 bytes instead of 10.
- **New settings** (`schema.py`, environment, README): file pattern, block trailer size, record type
  offset, record length offset / width / byte order, timestamp offset (or none). The old "record
  header at least 10 bytes" check, a mock assumption, is replaced by checks derived from these.
- `reader.py` keeps only file following and block reading; `source.py` and the core classify,
  profile and transaction-generator modules use the new module.

### Verification

- New tests (`datastream/tests/test_audit_format.py`): a file with another name pattern, a 16-byte
  block header, a 6-byte trailer, a little-endian length at offset 0, the type at offset 2 and no
  timestamp, read through settings alone; settings from a scanner run read the same records as the
  defaults; refusals.
- Tests: datastream 88 passed, core 209 passed.

## 2026-10-12 — Datastream decodes through layout files (no core code)

Datastream no longer borrows the mock's hard-coded unpackers (`core/app/dmsii/record.py`). It decodes
every image through a layout file, so real data needs only a folder of layouts built from the
client's DASDL and `AUDIT_LAYOUT_DIR` pointing at it. Events for the mock are unchanged.

### Changes

- **`datastream/app/decoder.py`** rewritten: loads `{AUDIT_LAYOUT_DIR}/{DATASET}.json` (cached),
  decodes with `decode_record`, converts to JSON (`json_values`: Decimal → float, date → ISO text).
  An image with no layout or any field problem becomes `{"_raw_hex", "_problems"}` and is quarantined
  as before. Cents → dollars now comes from the layouts' `scale`, not a hard-coded field list.
- **Mock layouts as data**: `core/app/dmsii/mock_layouts.py` describes the mock's five record types
  and writes `core/data/layouts/*.json` (committed; `reset.sh` does not touch them).
- **`text:digits` interpretation** (layout format, decoder, encoder): a number that is really an
  identifier (tax ID, phone) comes out as zero-padded text, `""` when zero.
- **`AUDIT_LAYOUT_DIR`** setting (`schema.py`, README); `datastream/main.py` no longer adds `core/` to
  the import path.
- Docs: `docs/LAYOUT_FORMAT.md` (where layouts are found), `CLAUDE.md`.

### Verification

- `core/tests/test_mock_layouts.py`: each mock record type decodes through its layout exactly as the
  hard-coded unpacker plus the old cents conversion did; the committed JSON matches the code.
- Decoder tests rewritten (a bad digit and a missing layout keep the raw hex with the problem).
- Unchanged and passing: the generator end-to-end test that compares whole event payloads, and the
  service test that quarantines a too-short image.
- Tests: datastream 84 passed, core 209 passed.

## 2026-10-12 — Record encoder and DASDL-packed test records

Builds record images whose bytes follow the DASDL rules, so the layout calculator, decoder and diff
are tested together on realistic records (numbers starting mid-byte) rather than on the mock's
byte-padded layout.

### Changes

- **`shared/dmsii/record_encode.py`**: `encode_record(values, layout)`, the inverse of
  `decode_record`, for any layout. Refuses unknown field names and numbers that don't fit.
- **`datastream/tests/test_dasdl_records.py`**: an invented CFM-style declaration (EXTENDED, signed
  and scaled numbers, phones that start mid-byte, BOOLEAN, REAL, a set) run through calculator →
  encoder → decoder → diff. The current mock (`record.py`) is unchanged.

### Verification

- New tests: mid-byte starts confirmed, values round-trip exactly, a two-field change diffs to exactly
  those fields with nothing unmapped, encoder refusals.
- Tests: datastream 84 passed, core 202 passed.

## 2026-10-12 — Layout calculator (DASDL alignment rules)

Works out field positions from declared DASDL items, so a layout can be built from the client's
DASDL. The DASDL text parser that produces the item list comes later, with the real file.

### Changes

- **`shared/dmsii/layout_calc.py`**: `compute_layout` places ALPHA, NUMBER (signed, scaled), REAL,
  BOOLEAN, FIELD, RECORD TYPE and GROUP items by the manual's Appendix C rules: record type first,
  the first data item and ALPHA/REAL/GROUP on bytes, numbers digit by digit, the variable part after
  the fixed part's data, the EXTENDED words first, records in whole words. Links and sets take no
  record-area space. COUNT, POPULATION and OCCURS are refused: the manual's examples don't confirm
  their sizes (Figure C-4 is ambiguous).

### Verification

- New tests (`datastream/tests/test_layout_calc.py`): exact match with the manual's Example 3
  compiler printout, Example 1 as drawn in Figure C-3, mid-byte signed/scaled numbers, a group, the
  EXTENDED words, refusal of unconfirmed kinds.
- Tests: datastream 80 passed, core 202 passed.

## 2026-10-12 — Field-by-field before/after diff

Turns a before and an after image into named changes ("CITY: LISLE → AURORA") through a layout file,
for any dataset. Not yet used by datastream.

### Changes

- **`shared/dmsii/record_diff.py`**: `diff_records(before, after, layout)` → `create` / `modify` /
  `delete`, the changed fields in layout order with both values, and `unmapped` digit ranges that
  changed but belong to no field (on real data: the layout is missing or misplacing a field). A field
  counts as changed when its stored digits change. A change of record type (variable-format records)
  covers the fields of both variants.
- `docs/LAYOUT_FORMAT.md` gains a section on it.

### Verification

- New tests (`datastream/tests/test_record_diff.py`): a single changed field on the mock CFM record,
  several changes in layout order, a change outside every field reported as unmapped, create and
  delete, a record-type change on the manual's Example 3.
- Tests: datastream 74 passed, core 202 passed.

## 2026-10-12 — Layout-driven record decoder

Decodes any record image with a layout file, so the real CFM layout from the client's DASDL can be
dropped in without code changes. Not yet used by datastream (that is a later step).

### Changes

- **`shared/dmsii/record_decode.py`**: `decode_record(image, layout)` → values by field name, the
  record type for variable-format records, and problems. Works digit by digit, so packed numbers that
  start mid-byte decode like byte-aligned ones. Handles ALPHA (EBCDIC), NUMBER (signed, implied
  decimals → `Decimal`), REAL, BOOLEAN, FIELD, BINARY, BYTES, and date interpretations. A bad value
  (non-decimal digit, impossible date, short image) becomes `None` with a problem; other fields still
  decode.
- `docs/LAYOUT_FORMAT.md` gains a decoding section.

### Verification

- New tests (`datastream/tests/test_record_decode.py`): the manual's Example 3 values packed digit by
  digit (fixed and variant parts), a signed scaled number starting mid-byte, bad values contained to
  their field, a short image, and the mock CFM record decoded through a layout giving the same values
  as the hard-coded `unpack_member`.
- Tests: datastream 68 passed, core 202 passed.

## 2026-10-12 — Record layout file format

First piece of decoding from the client's DASDL instead of the mock's hard-coded positions: one
documented file format for where each field of a record sits. Nothing reads it yet; the
layout-driven decoder is next.

### Changes

- **`shared/dmsii/layout.py`**: `RecordLayout` / `LayoutField`, `load_layout`, `save_layout`,
  `layout_from_dict`. Positions and sizes are in 4-bit digits, the unit of the DASDL compiler's
  `STORE` listing, so numbers starting mid-byte are expressible. Types: ALPHA, NUMBER (signed, scale),
  REAL, BOOLEAN, FIELD, BINARY, BYTES; optional date interpretation and variable-format variants.
  Invalid files are refused with every problem listed.
- **`docs/LAYOUT_FORMAT.md`**: the format reference.
- **Finding from the manual's Example 3**: the `STORE` listing gives data items in the record area
  but link items on disk, so their offsets overlap. A layout describes one image, and which one the
  audit images hold is still to be confirmed.

### Verification

- New tests (`datastream/tests/test_layout_format.py`): the manual's Example 3 as a layout, the
  record-area / disk mix refused, every problem reported at once, save/load round trip.
- Tests: datastream 63 passed, core 202 passed.

## 2026-10-12 — Scanner retries what the bytes cannot show (no options needed)

The scanner should handle edge cases on a plain `python -m datastream.app.envelope_inference FILE`.
Two values can only be assumed when blocks have no padding: the block trailer, and a block size that
cannot be inferred. They are now retried automatically.

### Changes

- **Automatic retries** (`infer_envelope`, now a wrapper around one attempt, `_infer_once`). When the
  first attempt finds no record boundaries, it tries other block sizes first (the other fallback,
  54,000 or 5,400), then 6/12/18-byte trailers (only when no padded block voted on a trailer). The
  first retry that finds boundaries is returned. Every attempt is listed in the new `retries` key;
  `block_size_source` is `assumed: retry` when a retry supplied the size.
- **Block-shaped "records" flagged and retried** (`_block_cycle`). Reading a file with the wrong block
  size could return its blocks as records (e.g. alternating 5- and 5,395-byte pieces of 5,400-byte
  blocks), reported only as ambiguous. Such answers now get `block_cycles` and are retried with that
  period as the block size. The retry wins only if it explains more records, because a repeated
  transaction shape also gives cyclic records.
- **`block_trailer_size` parameter** on `infer_envelope`, used by the retries. It can also be given
  directly, but normal use needs no options.
- **Fixes to the 2026-10-09 trailer code**, found by the new tests: a forced trailer was recorded but
  not removed, and file offsets of records starting in the last 12 bytes before a trailer were
  mapped back with the trimmed block size (off by the trailer size).

### Verification

- New tests: trailer found by retry in blocks with no padding (all 400 spans exact), the other
  fallback size found by retry (1,200 spans exact, after the block-shaped first answer), random data
  still refused after every retry, the cycle detector on block pieces vs varied records, and the
  rule that a retry never replaces an answer unless it explains more records.
- Tests: datastream 58 passed, core 202 passed. The datastream suite now takes about 6 min instead of
  3: tests whose correct outcome is "nothing found" (random data) run up to 7 retries first. A file
  that is found on the first attempt costs nothing extra.
- Mock audit files (`core/data/output`): same result as before, no retries.

## 2026-10-09 — Block trailers and block-size default from the DASDL manual

The Unisys DASDL Programming Reference Manual (MCP 21.0) gives two audit-trail defaults the tools did
not allow for: BLOCKSIZE 9,000 words (54,000 bytes), and `CHECKSUM = TRUE`, which appends a checksum
word to every block. A real file built on those defaults has a block trailer after its padding, which
the scanner's search did not cover.

### Changes

- **Block trailer inferred for the whole file** (`envelope_inference.py`). `infer_block_trailer` picks
  one trailer size (0/6/12/18 bytes) from the blocks that end in padding (≥90% must agree, ≥3 votes).
  The trailer is stripped before any search and record offsets are mapped back to the file. New result
  keys: `block_trailer_size`, `block_trailer_evidence`, `framing.block_trailer_size`,
  `suggested_reader_config.block_trailer_size`. Fill-byte and block-size detection also look for
  padding just before a possible trailer.
- **Scanner fallback block size is 54,000** (`DEFAULT_BLOCK_SIZE`), used only when inference fails.
- **Mock can write trailers.** `AuditWriter(checksum_trailers=True)` (and `Store(checksum_trailers=True)`)
  ends each block with a 6-byte placeholder checksum; off by default. The reader ignores it (it reads
  `data_len` from the block header).
- **Mock block size unchanged at 5,400, now labelled a decision.** `constants.py` and DMSII_SPEC §4.3 no
  longer call 900 words the "verified default"; §4.3.1 documents the checksum default. Existing files in
  `core/data/output` stay readable.

### Corrections to the first commits (`56b48986`, `2f06f262`)

Those commits chose a trailer per block, which cut real bytes off full blocks whose last word follows a
zero byte, broke the file-offset mapping, failed `test_true_rule_survives_sparse_payload` and slowed the
datastream suite about 6×. They also moved the mock writer and reader to 54,000-byte blocks, which made
the existing 5,400-byte audit files unreadable, and the writer overflowed on full blocks with trailers
on. All fixed in the commit that adds this entry. Their claimed verification ran ad-hoc scripts, not
the test suites.

The 54,000 fallback alone made a sample shorter than three such blocks unanalysable (a one-block
sample returned nothing; a header-less 85 KB stream was refused). The fallback is now 54,000, or 5,400
when the file is under 3 × 54,000 bytes, and the caveat says which.

### Verification

- New tests: trailer round-trip (the same 40 transactions written with and without trailers give
  identical records), full blocks giving no trailer evidence, writer filling blocks with trailers on,
  both fallback sizes.
- Tests: datastream 54 passed (about 170 s), core 202 passed.
- Mock audit files (`core/data/output`): unchanged result — block size 5,400 inferred, fill `0x00`,
  no trailer, header 20 bytes, length at [1:3]; the size-table cross-check agrees.

## 2026-10-07 to 2026-10-08 — Envelope inference rests on one assumption

`datastream/app/envelope_inference.py` (the blind audit-envelope inference tool) used to assume a
5,400-byte block, `0x00` padding, every block well-formed and records packed back to back. It now
assumes only that **record headers have a consistent structure across the file**. Everything else is
discovered from the bytes and reported with evidence. Where a value is only a search bound, the
report says so when nothing is found.

Why: real VyStar audit files may break any of the old assumptions, and the tool would then have
reported "no rule found" without saying why.

### Changes

- **Header check no longer needs a busy payload** (`41760bea`). A candidate layout used to pass only
  if header bytes varied less than the payload, which fails on mostly blank records (spaces, zeros).
  A position that behaves like an enum, a counter or a monotonic value now also counts. Records that
  are first in their block are left out of this check, so the block header's own counter can't make
  a wrong layout pass.
- **Fill byte detected** (`de88c466`). The padding byte is the most common byte among long runs
  (16+ bytes) at block ends. If none dominates, `0x00` is assumed and a caveat says so. New result
  keys: `fill_byte`, `fill_byte_source`, `fill_byte_evidence`.
- **Unexplained blocks tolerated and reported** (`b425e818`). With at least 20 blocks of data, a
  per-block rule may leave up to 5% (at least 1) unwalked, e.g. a label block, a short final block or
  a corrupt block. They are listed in `unexplained_blocks` with a hex preview and left out of
  profiling. A rule that explains every block always ranks above one that does not.
- **Word-aligned filler between records** (`a8fc046a`). Rules may skip filler to the next 6-byte
  boundary after each record (`align: 6`). The aligned variant is tried only when the packed one
  fails.
- **Block size inferred** (`e8a22e1d`). Multiples of 6 (600–65,520) and powers of two (512–65,536)
  are scored on two signs: padding at block ends, and a constant byte in the block header. The
  smallest clear winner is chosen; otherwise 5,400 is used with a caveat. A size given with
  `--block-size` is used as given, with a caveat if the bytes suggest another. New result keys:
  `block_size_source`, `block_size_evidence`.
- **Assumption and search bounds stated** (`5495b23e`). The module docstring and the Limits section
  of `docs/ENVELOPE_INFERENCE.md` state the single assumption and the remaining search bounds. When
  no rule is found, the last caveat lists exactly what was searched.

### Verification

- Tests: datastream 50 passed (about 134 s), core 202 passed.
- Mock audit files (`core/data/output`): block size inferred as 5,400, fill byte `0x00` detected,
  boundary rule "block header 20 bytes; length at [1:3] big-endian". The independent size-table
  cross-check gives the same boundaries.

### Still out of scope

The tool reports behaviour, not meaning. Naming fields ("byte 0 is the record type") is still a
step to do with a DBA or a format specification. See `docs/ENVELOPE_INFERENCE.md` → Limits for the
search bounds.

## 2026-10-06 to 2026-10-07 — Blind envelope inference tool

A new tool that reads raw audit-file bytes and finds where records start and end with no layout
given, then describes how each record-header byte behaves. It is meant for the first look at real
VyStar audit files, whose record format is undocumented.

- **First version** (`ec113961`, 2026-10-06). `datastream/app/envelope_inference.py`: finds a
  length field inside each block, or learns a size table (record length decided by a type byte)
  when there is no length field. Each candidate is checked by walking every block exactly. Profiles
  each header position (enum, constant, counter, monotonic). CLI:
  `python -m datastream.app.envelope_inference FILE`. Docs: `docs/ENVELOPE_INFERENCE.md`.
- **Records crossing blocks, HTTP endpoints, more docs** (`31ce9441`, 2026-10-07).
  - Handles records that cross block boundaries, files with no block headers, and files that start
    or end part-way through a record.
  - New endpoints `POST /api/audit/envelope/analyze` (file upload) and `.../analyze-hex` (hex text)
    in `core/app/api/envelope_routes.py`.
  - New docs: `ENVELOPE_INFERENCE_WALKTHROUGH.md` (how it works, step by step) and
    `ENVELOPE_INFERENCE_RESPONSE_GUIDE.md` (what each output field means).
- **Small samples** (`24c952d0`, 2026-10-07). With fewer than 3 blocks of data the tool now refuses
  to confirm a layout, because a coincidental layout could pass. It lists unconfirmed
  `possible_layouts` instead. Adds a 5-record sample in `core/data/samples/five_records/`.
- **Documentation** (`30ebe4ad`, 2026-10-07). The response guide was rewritten as a plain-language
  field guide with a worked example; the main doc gained a "how much data is needed" section.

## 2026-10-05 — Transaction identification and audit analysis endpoints

`bb83aafb`. Tools to recognise what an audit record is and which transaction produced it:

- **Classification** (`core/app/api/audit_classify_routes.py`): submit raw audit bytes and get back
  the record type, dataset and change type (CREATE / MODIFY / DELETE), a before/after byte diff, or a
  guess at the record shape.
- **Learned decode schemas** (`core/app/audit_inference.py`, `audit_profile_routes.py`): infer a
  record layout from many samples (packed decimals, dates, pointers, text fields), save it and decode
  new records with it.
- **Transaction identification** (`txn_identify_routes.py`, `app/txn_templates.py`): match a
  record's payload against the screen fields of each RCIF transaction and rank the candidates.
- **Transaction generator** (`core/app/synthetic/txn_generator.py`): writes audit logs for chosen RCIF
  transactions, either as whole CFM records or as screen-shaped records.
- **Layout fuzzer** (`core/app/fuzz/`): draws random CFM layouts, simulates activity on them, and
  scores how well layout inference recovers the true layout.
- **FIS reference data** (`docs/fis_reference/`): datasets, fields and transactions taken from the
  FIS knowledge base, with the scripts that collected them (`scripts/fis_kb/`).
- Doc: `docs/TRANSACTION_PAYLOAD_FLOW.md`.

## 2026-09-30 to 2026-10-01 — Event delivery and generator improvements

- **CloudEvents, idempotent delivery, concurrency** (`4aec2cee`, 2026-09-30).
  - CloudEvents 1.0 output (`EVENT_FORMAT=cloudevents`).
  - Restart-safe publishing: events are deduplicated by id, and the id is recorded before the cursor
    is saved, so a restart does not re-emit events.
  - Opt-in transaction tagging so interleaved (concurrent) transactions are reassembled correctly.
  - Generator modes `--mode realistic` (deposits, withdrawals, updates, closures) and
    `--mode concurrent` (interleaved transactions).
  - Start scripts for both Windows (`.ps1`) and Mac/Linux (`.sh`). New `docs/ARCHITECTURE.md`
    (proposed production architecture).
- **Generator runs inside the core; docs** (`8f59bcf6`, 2026-10-01). When a core is already running,
  the generator CLI sends its work through `POST /api/synthetic/run`, so only one process ever writes
  the files (two writers would duplicate member numbers and audit serials). Quarantine for events
  that fail to decode; doc updates across README, ARCHITECTURE, DESIGN and DMSII_SPEC.

## 2026-09-29 — Synthetic data, end-to-end tests, configurable schema

`7c74095f`.

- **Synthetic generator** (`core/app/synthetic/`): creates members, shares and loans through the
  real Store, so the binary records and audit logs are genuine. Single, batch and streaming modes.
- **End-to-end tests**: generate records, read the real audit files, rebuild events and compare the
  decoded before/after values for CREATE, MODIFY and DELETE.
- **Event integrity**: required-field checks and checksums on each event and on the raw audit
  record bytes.
- **Configurable audit schema** (`datastream/app/schema.py`): block/record sizes, record-type codes
  and dataset IDs can be set by environment variable; DMSII stays the default.
- **Decoder diagnostics**: decode failures are logged and the raw hex is kept instead of failing
  silently.
- **Optional scaffolds** for Kafka, Postgres, ODBC and NFS (not wired into the running service).
- Doc: `docs/POC_ENHANCEMENTS.md` (rationale and risks for each enhancement).

## 2026-09-24 — Initial version

`7aa24f88`, `a64d352a`.

- **Core mock** (`core/`): FastAPI + HTMX web UI for members, shares and loans. DMSII binary files
  are the database (no SQLite); every write also goes to the audit trail.
- **Shared DMSII format code** (`shared/dmsii/`): EBCDIC, packed decimal, Burroughs float and date
  encoding; dataset files; the audit writer (`MISER_AUDIT_NNNN`, 5,400-byte blocks); hex dumps.
- **Datastream** (`datastream/`): reads the audit files and emits CDC events as JSONL, with a cursor
  so it resumes where it left off.
- Docs: `DESIGN.md`, `DMSII_SPEC.md`, `TASKS.md`.

Housekeeping: Mac metadata files were added back (`ca83b845`) and later removed (`746519d8`,
2026-10-06).
