# End-to-end guide: from VyStar's audit files to change events

Plain-language explanation of how the whole thing works, what each tool does, how to use it in
VyStar's environment, and what is still missing or unconfirmed. The questions asked while it was built
are answered in section 7. Written 2026-10-12; see `CHANGELOG.md` for later changes.

Related: `docs/SETTINGS_GUIDE.md` (filling in settings), `docs/LAYOUT_FORMAT.md` (layout files and
the DASDL tools), `docs/ENVELOPE_INFERENCE.md` (the scanner in depth).

---

## 1. The big picture

VyStar's core banking system (Miser / FIS Affinity Edge) runs on a Unisys mainframe with a DMSII
database. Every change to the database (a new customer, an updated address, a closed account) is
written by DMSII into **audit files**. We read those files as they are written, work out what changed,
and publish each change as an **event**: "customer 4021's city changed from LISLE to AURORA".

The hard part: audit files are binary and undocumented. We built tools to discover their format, and
tools to decode them once it is known.

```
VyStar mainframe ──writes──▶ audit files (…4721, …4722) in a folder the VM can read
                                  │
          ┌───────────────────────┴───────────────────────────┐
  DISCOVERY (once, by a person)                 DATASTREAM (continuous)
  scanner ─▶ settings file (+ redacted report)  reader ─▶ parser ─▶ assembler
  DASDL parser ─▶ layout files                  ─▶ decoder (layouts) ─▶ validation
  inspection tool ─▶ check against known data   ─▶ events file / quarantine / stale log
```

---

## 2. Concepts

**Audit file.** A binary file DMSII writes continuously, numbered in sequence (the **AFN**, audit
file number). When one fills, DMSII starts the next. Real numbers rarely start at 1.

**Block.** Each audit file is a series of fixed-size chunks:
`[block header][records…][padding][trailer]`.
- *Block header*: a few bytes about the block (serial number, record count).
- *Records*: the change notes.
- *Padding*: filler to the end of the block, all one byte value (the **fill byte**, usually `00`).
- *Trailer*: optional bytes after the padding, e.g. a **checksum word**.

**Checksum word.** On this machine a *word* is 48 bits (6 bytes). A checksum is a number calculated
from a block's contents; on reading, DMSII recalculates it to detect damage. DASDL adds one per audit
block by default. For us it is 6 bytes to skip, found automatically by the scanner.

**Record.** One note inside a block: `[record header][payload]`. The header says what kind of record it
is (**type code**), how long it is (**length field**), and usually when (**timestamp**).

**Record types** (DMSII's names; the codes in real files are not yet known):
BTR begin transaction · ETR end transaction · BIO before image · DSM after image · QP quiet point (a
moment when no transaction is half done). An update looks like BTR → BIO → DSM → ETR.

**Image.** A copy of a database record inside an audit record (before or after the change).

**Envelope vs payload.** The envelope is how records are packaged (block size, header, trailer, where
the length and type are). The payload is what is inside each record. The scanner can measure the
envelope; the meaning of the payload needs the DASDL and known test data.

**DASDL.** The language the database's structure is written in. VyStar's DASDL file says, for example,
"CFM has a field CFM-CITY, 20 characters". It describes records in the database, not the audit file.
- *DASDL source*: the text file a DBA writes (input to the DASDL compiler).
- *Compiler listing*: the compiler's printed report; with the `TEST` and `STORE` options it lists
  every item's exact offset and size. Usually not produced unless asked for.
- *DESCRIPTION file*: the compiler's binary output that DMSII uses; not readable.

**Layout file.** Our JSON file saying exactly where each field sits in a record and how it is stored
(one per data set, e.g. `CFM.json`).

**Digit (half-byte).** DMSII stores numbers one decimal digit per half-byte ("packed decimal"), so a
number can start in the middle of a byte. Layout positions are therefore counted in half-bytes.

**EBCDIC vs ASCII.** A computer stores letters as numbers; the table saying which number is which
letter is the encoding. ASCII (modern computers): "A" = hex `41`, space = `20`. EBCDIC (IBM/Unisys
mainframes): "A" = `C1`, space = `40`. Same letter, different number, so mainframe text must be read
as EBCDIC or it is gibberish. Text fields padded with `40` are padded with EBCDIC spaces.

**Cursor.** Our bookmark of where we have finished reading (see 4.D). It is ours alone: DMSII keeps
track of where *it* writes internally and never sees our cursor. We only read audit files.

---

## 3. The tools: what goes in, what comes out, why it matters, limits

| Tool | Command / file | In → Out |
|---|---|---|
| Scanner | `python -m datastream.app.envelope_inference` | audit files → envelope report, settings file, redacted copy |
| Settings file | `--write-settings`, `AUDIT_SETTINGS_FILE` | scan → `audit_settings.json` → datastream's configuration |
| DASDL parser | `python -m shared.dmsii.dasdl` | DASDL source → data sets and fields → layout files |
| Layout calculator | `shared/dmsii/layout_calc.py` (used by the parser) | field list → exact positions |
| Layout files | `shared/dmsii/layout.py` | JSON, one per data set |
| Decoder | `shared/dmsii/record_decode.py` | record bytes + layout → named values |
| Diff | `shared/dmsii/record_diff.py` | before + after bytes + layout → changed fields |
| Encoder | `shared/dmsii/record_encode.py` | values + layout → record bytes (tests only) |
| Inspection tool | `python -m datastream.app.inspect_audit` | audit files + settings + layouts → each record, decoded |
| Audit format | `datastream/app/audit_format.py` | blocks + settings → parsed records |
| Datastream | `python datastream/main.py` | audit folder + settings + layouts → events |
| Mock | `core/` | fake Miser writing realistic audit files (development only) |

**Scanner.** Finds how the audit file is packaged, with no documentation.
*Why*: without it we cannot even find where records start. *How*: tries every plausible block size,
trailer, header size and length position; the right answer is the one where jumping from record to
record lands exactly on the padding in every block; a second independent method cross-checks; if
nothing fits it retries what it could only assume. *Limits*: reports behaviour, not meaning ("byte 0
is a code with values 01–0A", not "01 = BTR"); needs at least 3 blocks with data, preferably many;
cannot always tell where the record header ends; searches block headers up to 64 bytes and length
fields of 1/2/4 bytes in the first 16; assumes fixed-size blocks; untested on large real files.

**Settings file.** Carries what the scanner measured into datastream without retyping, marks what a
person must decide as `TO FILL IN` with evidence, and stops datastream starting half configured.
*Limit*: the person's choices (record-type names, payload start) must be right. Guide:
`docs/SETTINGS_GUIDE.md`.

**DASDL parser.** Reads the whole DASDL file (card images, columns 1–72; `$` control lines, `%`
remarks, comments and strings handled) and lists every data set with its fields, types and sizes;
writes a layout file per data set on request; reports the declared audit trail BLOCKSIZE and
CHECKSUM (if the DASDL declares an AUDIT TRAIL; otherwise the defaults are 9000 words and checksum on).
*Why*: turns the database's official description into positions without hand-typing. *Limits*: an
unrecognised construct makes only its own data set fail (reported with line and text); `$INCLUDE`
files are listed, not read; COUNT, POPULATION, OCCURS, SIZE VARYING and STORED OPTIONALLY are
recognised but refused by the calculator until their storage is confirmed; tested on the manual's
examples, not yet a real file.

**Layout calculator.** The DASDL gives fields in order with types; the calculator applies Unisys's
placement rules (text and REAL start on a byte, numbers on any half-byte, fillers last, the two
EXTENDED words first) to get positions. Matches the manual's compiler printout exactly. *Limit*: it
gives the record as programs see it in memory; the audit image may be the on-disk form (see 6).

**Decoder.** Uses the layout's `type` for each field: ALPHA → EBCDIC text, trailing spaces trimmed;
NUMBER → one digit per half-byte, leading sign digit if `signed` (D = negative), then `scale`
implied decimals; REAL → Unisys 48-bit float; BOOLEAN → one bit; FIELD → bits as a number; BINARY →
unsigned integer; BYTES → hex. `interpret` adds a final step (a date format, or "an ID: keep leading
zeros"); dates cannot come from the DASDL (a date is just a NUMBER there) and are marked by hand. A
field that fails comes back empty with the problem noted.

**Diff.** Says which fields changed (old → new) and flags changed bytes that belong to no field; on
real data that flag means the layout is incomplete. Not yet added to published events.

**Inspection tool.** Shows each audit record (type code, length, ids) and, for images, the decoded
fields; `--find` a known value, `--type DSM`, `--redact` for output leaving the VM. *Why*: the
day-1 tool for checking settings and layouts against known test changes.

**Datastream.** The continuous pipeline (section 4.D). Output: events (JSONL file and screen, plain or
CloudEvents), a quarantine file for undecodable images, a stale-transactions log, the cursor.

---

## 4. The flow, step by step

### A. Setting up in the VM (the package, piece 10)

`python scripts/build_vm_package.py` makes `dist/miser-audit-tools-<commit>.zip`: datastream, the
shared DMSII code, the scanner, the DASDL parser, the layout tools and the inspection tool, one entry
point (`audit_tools.py`), a self-test, Windows shortcuts and all the docs. Python 3.10+ only; nothing
from the mock. Unzip it in the VM and run `python audit_tools.py selftest` first. Exact steps:
`docs/VM_RUN_GUIDE.md` (the package's README). How it was built and checked: `docs/VM_PACKAGE.md`.
Command-line tools rather than the web upload endpoint: no installs, no web server to approve, and
large files are read from the folder instead of uploaded. (Below, development commands are shown as
`python -m …`; in the package the same tools are `python audit_tools.py scan|dasdl|inspect|run`.)

### B. Day 1 in VyStar's environment

1. Confirm the environment: Python runs; the audit folder is readable.
2. **Scan** copies of the audit files:
   `python -m datastream.app.envelope_inference <folder> --write-settings audit_settings.json`
   (`--redact --json` for a report that may leave the VM).
3. **Parse the DASDL**, if available: `python -m shared.dmsii.dasdl <DASDL> --dataset CFM --layout-dir layouts`.
   Seconds of work; gives the candidate layout to test. Compare its AUDIT TRAIL values with the scan.
4. **Make known changes** in the lower environment: a test customer with distinctive values, then one
   change at a time (only the city, then only the phone).
5. **Inspect** those records:
   `python audit_tools.py inspect <folder> --settings audit_settings.json --layout-dir layouts --find <value>`.
   It works with a half-filled settings file (unknowns shown as unknown, never defaulted). Confirm
   where the image sits and whether it is the whole record; name the type codes; find the transaction
   id and dataset id and fill in `payload`; check the decoded values. Repeat until the known
   transaction reads correctly.
6. **Fill in the settings file** (`docs/SETTINGS_GUIDE.md`).
7. **Run datastream** on the copies, compare its events with the known changes, then point it at
   the live folder.

Manual field-by-field mapping is needed only if the DASDL is unavailable or does not match the image.

### C. How a layout is made from the DASDL

The parser reads the DASDL and lists each data set's fields in order with their types (`ALPHA(20)`,
`NUMBER(S7,2)`, …). Order plus types, run through the calculator's placement rules, give exact
positions, saved as `layouts/CFM.json`. Datastream loads that folder (`AUDIT_LAYOUT_DIR`). The DASDL
describes the database record; that the audit image is a copy of it, in the same order, is the
assumption checked in step B5.

### D. Datastream, the continuous pipeline

Started with `AUDIT_SETTINGS_FILE=audit_settings.json` and `AUDIT_SOURCE_ROOT=<audit folder>` (a
folder, local or mounted). It refuses to start while a `TO FILL IN` remains.

**D1. Reader: following the files.** On start it reads the cursor. On a first run, or when the
cursor's file is gone, it lists the matching files and starts at the next file after the missing one,
or at the lowest. It reads whole blocks only; a block still being written is waited for. At the end
of a file it waits for the next number.

**D2. Splitting blocks into records** (`audit_format.py`, using the scanner's settings; the DASDL plays
no part here). For each block: cut off the header and trailer; read the first record's length where
the settings say it is; jump that many bytes to the next record; repeat until padding. Like train
carriages with their length painted on the front. The scanner's job was to find which number is the
length, proved by every jump landing exactly on the padding.

**D2b. Reading each record.** The type code and timestamp from the header, then the payload by type.
The payload has two parts:
```
[ record header ][ txn id ][ dataset id ][ record address ][ IMAGE ............ ]
                  ← DMSII's audit bookkeeping (the mock's invention) → ← the DASDL describes this
```
The image is the database record (DASDL). The bookkeeping before it is DMSII's own and documented
nowhere public. Where each value sits is the `payload` setting (offset, width, encoding per record
kind; `docs/SETTINGS_GUIDE.md`), found with known test changes and the inspection tool. The mock's
own arrangement is only an example; for real data it must be stated (6.1).

**D3. Assembler: records into changes.** It keeps a list of open transactions. A BTR adds its
transaction id (and the block it began in); image records are attached to their transaction; an ETR
with the same id removes it and turns it into events: after image only → CREATE; before and after →
MODIFY; before only → DELETE (before and after paired by data set and record address). Events within
a transaction keep audit order.
How images find their transaction: if image records carry the transaction id ("tagged",
`txn_tagged_images`), exactly; if not, the most recently begun open transaction, which is right when
one writer works at a time. Which applies to VyStar's files is part of step B5.

**D4. Decoder.** The data set id is mapped to a name (`dataset_ids`, e.g. 1 → CFM), `CFM.json` is
loaded and the images are decoded into named fields. If there is no layout, or any field fails, the
image is kept as raw hex with the problem.

**D5. Validation.** An event with an undecodable image goes to the quarantine file with the reason,
never published. Every event carries checksums of its content and of the original audit bytes.

**D6. Publishing.** Each transaction's events are published the moment its ETR is read (QPs also
trigger a publish), to a JSONL file and the screen, plain or CloudEvents (`EVENT_FORMAT=cloudevents`,
CloudEvents 1.0 structured mode, tested). Each event id is written to the published-ID log before
the cursor can pass it.

**D7. The cursor (bookmark).** A small file, `datastream_cursor.json`: `{"afn": 4721, "byte_offset":
54000}` = "resume in file 4721 at byte 54,000". Location: `CURSOR_PATH`.
- It moves only **between blocks**. When datastream finishes a block and starts the next, it checks
  the open-transaction list: empty → the bookmark moves to the next block; not empty → it goes to the
  block where the oldest open transaction began, so a restart never skips a transaction's beginning.
  It also checks when idle.
- Publishing and the bookmark are independent: events publish at every ETR regardless; only the
  bookmark waits for open transactions.
- On restart, everything from the bookmark is reread; events already published are recognised in the
  published-ID log (`DEDUPE_PATH`) and skipped. Nothing lost, nothing sent twice.
- Example (1,000-byte blocks): block 0 has txn A start and end (A published) and txn B start →
  bookmark 0; block 1 more of B → still 0; block 2 B ends (B published) → bookmark 3000.
- Block sizes: the bookmark is a byte position, so any sizes work for it; the reader and scanner
  assume fixed-size blocks (see 6.8).
- To start over: delete the cursor and the published-ID log (`reset.sh`). Deleting only the log would
  republish everything.

**D8. Safety net: a transaction that never ends.** If no ETR ever comes (a cancelled transaction
ending with another kind of record, a crash, or record-type settings set wrongly), the transaction
would stay on the open list and hold the bookmark back forever; other events would still publish, but
every restart would reread from that block. So a transaction still open after `STALE_TXN_BLOCKS`
blocks (default 10,000; 0 disables) is dropped, written to `STALE_TXN_FILE`
(`stale_transactions.jsonl`: its id, where it began, which records it had), and the bookmark moves on.
No events are made from it: a transaction that never ended never committed. A stale log that fills up
means the type codes or the transaction-id position are probably wrong.

---

## 5. What an event looks like (roughly)

```json
{
  "event_id": "4721-54000-101-1-1032",
  "dataset": "CFM",
  "operation": "MODIFY",
  "record_addr": 1032,
  "before": { "CFM-NBR": 4021, "CFM-CITY": "LISLE",  "...": "..." },
  "after":  { "CFM-NBR": 4021, "CFM-CITY": "AURORA", "...": "..." },
  "checksums": { "...": "..." }
}
```
Field names are the DASDL names. With CloudEvents on, the same content sits in a CloudEvents envelope
(`specversion`, `id`, `source`, `type`, `time`, `data`).

---

## 6. What is missing or unconfirmed (most important first)

1. **The payload bookkeeping of each record type.** Where the transaction id, data set id, record
   address and image start sit is unknown for VyStar's files. It is a setting (`payload`), found with
   known test changes (ideally confirmed by PRINTAUDIT output). Only a different *structure* (e.g. the
   image not following the bookkeeping, or an id spread over non-adjacent bytes) would need code, in
   `datastream/app/audit_format.py`.
2. **Record-type codes.** Which code means BTR, ETR, BIO, DSM, QP. The scanner finds the position and
   lists the codes; a person names them (guide: `docs/SETTINGS_GUIDE.md`).
3. **The transaction model.** Assumed: begin and end markers around each change; separate before and
   after images; images linkable to their transaction; quiet points or ETRs to publish at. Unknown:
   whole records or only changed parts in images; how images are tied to transactions when many
   users write at once; how a cancelled transaction is marked (until known, the safety net in 4.D8).
   The manual hints images may not be plain record copies: a `DATAEXCHANGE` option adds a special
   image that "will include the data record image", "informational… not used for RECOVERY".
4. **How a data set is identified in audit records.** We map a numeric id to a name; real records may
   use DMSII structure numbers (shown in a compiler listing). A settings change.
5. **Which image form the audit file holds.** Record-in-memory (what the calculator produces) or
   on-disk (with links, sets and system fields). Settled by decoding one known image (step B5).
6. **DASDL constructs refused by the calculator**: COUNT, POPULATION, OCCURS, SIZE VARYING, STORED
   OPTIONALLY, until a compiler listing or a real image confirms their storage.
7. **Kafka is not wired in.** Events go to a file and the screen; a Kafka producer scaffold exists,
   unconnected.
8. **Variable-size blocks.** The manual says DMSII "can generate audit blocks up to four times larger
   than declared". The reader and scanner assume one block size; variable blocks would need their
   length read from each block's header. The scanner would show the problem on day 1 (no size found,
   or many unexplained blocks).
9. **No masking of personal data.** Events carry names, tax ids, phones. The SOW asks for
   tokenisation, masking and access control; not started.
10. **The diff is not in the events.** Events carry the whole before and after records; a
    `changes` list (field: old → new) is a small addition.
11. **Smaller assumptions.** Datastream treats a zero type byte as padding (if VyStar pads with another
    value, the length check still stops safely); audit file numbers are assumed to have no gaps (a gap
    would stall datastream); speed on large real files is untested.

---

## 7. Questions and answers

**What will the DASDL tell us that we don't know now?** Where each field sits in a CFM record and how
it is stored (text or packed number, digits, decimals, sign); the real audit block size and checksum
setting if declared; the database name (hence audit file names); the key fields that identify a
customer; which fields hold personal data. It does not describe the audit record's own header and
bookkeeping.

**So the DASDL gives the transaction payload layout?** It gives the layout of the *image* inside the
payload (the copy of the CFM record), if the log is the DMSII audit trail. The record header and the
audit bookkeeping before the image are not in the DASDL. If the log were an FIS transaction journal
(screen-shaped payloads), the DASDL would not describe it.

**Does knowing where fields sit in the database record tell us where they sit in the audit log?** Not
explicitly. Audit files exist for recovery, so they must hold enough to rebuild the record, which
makes "the image is the record, fields in DASDL order and encoding" a sound working assumption. It
might be only the changed part, or the on-disk form; one known image settles it (step B5).

**Is the DASDL field order the order in the audit log?** It is the order of fields inside one record.
Order says what comes next; type says how big it is and how it is encoded. Together, through the
placement rules, they give positions inside the image. It says nothing about the order of audit
records.

**Does the DASDL say the audit block size and checksum?** Only if the DBA declared an `AUDIT TRAIL
(BLOCKSIZE = …, CHECKSUM = …)`; the parser captures it. Otherwise the defaults apply (9,000 words,
checksum on). These are declared values; the scanner measures the real file; compare them.

**Can a DASDL parser be general? Will it need updating for the real file?** It is general (the DASDL
language, not CFM). It may need small additions for constructs VyStar uses that the manual examples
did not cover; it reports exactly what and where, and only that data set is affected.

**Will it read the whole DASDL file?** Yes, every data set. Non-layout statements are skipped and
counted; `$INCLUDE` files are listed (parse them too).

**Do we have the decoder logic? Is it dynamic?** Yes: any record image plus any layout file. No
dataset is built in. Real layouts drop in without code changes.

**How does the decoder know which decoding method to use?** From each field's `type` in the layout
(see section 3, Decoder); the parser fills in type, sign and scale from the DASDL declarations.

**Are calculator, layout files and decoder hooked up?** The parser command runs the calculator and
writes the layout files; datastream loads them from `AUDIT_LAYOUT_DIR`. Manual: setting that folder
and checking the layout against real data (the inspection tool).

**Does the scan set datastream's settings automatically?** It writes them to a settings file; a
person reviews it and fills in the meanings a scan cannot know; datastream refuses to start until
that is done. Fully automatic configuration would risk silently publishing wrong events.

**Are there instructions for filling in the settings file?** `docs/SETTINGS_GUIDE.md`: each setting,
the scan field it comes from, and how to decide the rest.

**Can AUDIT_SOURCE_ROOT point at a local file?** At a local folder (it is a folder of files named by
the file pattern). Local copies work like the live share.

**Is there a cursor in VyStar's system?** No. DMSII tracks where it writes, internally. Our cursor is
our own reading bookmark; we never write to audit files.

**How does the cursor work?** Section 4.D7. It moves between blocks, never past the start of an open
transaction; publishing happens at every ETR independently.

**Do publishing and the bookmark only move on ETR?** Publishing happens at ETR (and QP). The bookmark
moves at block boundaries, once no transaction in the finished blocks is still open; an ETR makes that
possible but does not move it by itself, because a block can hold one transaction ending and another
starting.

**How does it know a transaction is still open?** The assembler's open list: BTR adds, ETR with the
same id removes.

**What if a transaction never gets an ETR?** Other events still publish; that transaction's events
are not published (correct: it never committed); the bookmark would be held back. The safety net
(4.D8) drops it after `STALE_TXN_BLOCKS` and logs it. Before the safety net, the manual fix was to stop
datastream, set the cursor file to a later safe block, and restart (never delete the published-ID
log).

**Would it be better to publish at ETR or on a timer than at QPs?** Yes; datastream now publishes at
every ETR and saves the bookmark at block boundaries (4.D6, 4.D7), so rare QPs do not delay events.

**Are blocks of different sizes a problem for the cursor?** Not for the cursor (a byte position); the
reader and scanner assume one block size (6.8).

**Is the CloudEvents envelope ready?** Yes (CloudEvents 1.0, tested). Delivery to Kafka is not.

**How does the assembler group records?** By transaction id: BTR and ETR carry the same id; images are
attached by their own id if tagged, otherwise to the most recently begun open transaction (4.D3).

**What does "the payload is the mock's invented format" mean?** The audit bookkeeping before the image
(4.D2b). The image itself comes from the DASDL. Since piece 10 the bookkeeping is the `payload`
setting, so VyStar's arrangement is filled in, not coded; for real data no mock value is used.

**Is anything hard-coded in the package?** No mock code or data. No mock value is used for real
data: the packaged `run` requires every format setting. Fixed in code are only facts of the Unisys
platform from the manual (packed decimal, the REAL format, field placement rules, DMSII record-type
names) and the scanner's documented fallback block sizes (always reported when used). The text code
page defaults to EBCDIC 037 and is a setting. See `docs/VM_PACKAGE.md`.

**Without PRINTAUDIT, can we work out the payload format?** Yes, more slowly: scan for boundaries; make
known changes to a test customer; find the known values in the records with the inspection tool; bytes
that repeat within a transaction but differ between transactions are likely the transaction id; bytes
constant for every CFM image are likely the data set id; a one-field update shows which record is
before and which after. PRINTAUDIT names the parts directly.

**What are record-type codes?** One byte at the same position in every record says its kind. The
scanner finds the position and the values seen; it cannot know which value means BTR. A person names
them from the evidence (BTR/ETR come in pairs and share an id; images are long; QPs are short and sit
between transactions).

**What is the transaction model?** Our assumptions about how a change appears: begin/end markers,
separate before and after images, images linkable to their transaction, quiet points (6.3).

**DASDL source vs compiler listing: will VyStar have both?** Not certainly. The source must exist
(possibly held by FIS, as Miser is their product). A listing with `TEST`/`STORE` probably does not
exist yet: it must be produced by compiling with those options, carefully, in a non-production
environment, as compiling can update the database description. Ask for the source, and the listing if
possible; the parser and calculator work from the source alone.

**Should the scanner be an upload endpoint or a script in the VM?** Script: no installs, no web server
to approve, large files read in place. The endpoint exists (`POST /api/audit/envelope/analyze`) if
ever wanted.

**What gets packaged for the VM (piece 10)?** Section 4.A.

**What is a checksum word? EBCDIC vs ASCII?** Section 2.

**Can REA (github.com/morluto/rea) help?** No: it reverse-engineers programs with known formats
(executables, apps) through external disassemblers; it has no logic for undocumented data formats,
EBCDIC, packed decimal or record-boundary inference.

---

## 8. What we need from VyStar

1. The DASDL source for the Miser database; if possible a compiler listing with `TEST` and `STORE`,
   produced in a non-production environment.
2. Sample audit files from the lower environment, ideally with PRINTAUDIT output for the same
   transactions.
3. A test customer with distinctive values, created and then changed one field at a time.
4. Answers: are audit images whole records or changed parts? Is the DASDL the version that wrote these
   files? How is a cancelled transaction marked?
5. VM: Python available? How files get in and out? Can the VM read the audit folder? Is a Kafka
   broker reachable?

---

## 9. Short version

Ready: the scanner, the settings file and guide, the DASDL parser and calculator, the decoder, diff and
inspection tool, and datastream's file following, publishing at ETR, safe cursor, duplicate
protection, quarantine and stale-transaction safety net. Set by a person from evidence: record-type
names, timestamp, payload start, data set ids. Waiting on VyStar's files: the payload bookkeeping and
the transaction model. Not started: Kafka delivery, personal-data masking.
