# Blind Audit Envelope Inference

`datastream/app/envelope_inference.py` reads raw audit-file bytes and reports, with evidence:
where records start and end, how the block framing works, and how each record-header position
behaves. It is given no layout. It is meant for the first look at real VyStar audit files, where
the Unisys/FIS audit-record format is undocumented (the mock's format is an invented placeholder).

It describes **behaviour, not meaning**. It reports "byte 0 takes 5 values and changes between
records", never "byte 0 is the record type". Names come from a DBA or a format specification.

## Usage

```bash
python -m datastream.app.envelope_inference core/data/output/MISER_AUDIT_0001
python -m datastream.app.envelope_inference core/data/output/            # all MISER_AUDIT_* files
python -m datastream.app.envelope_inference FILE --known-text "SMITH"     # block size inferred
python -m datastream.app.envelope_inference FILE --block-size 2048        # block size given
python -m datastream.app.envelope_inference FILE --redact --json > scan.json   # safe to take out of the client's environment
python -m datastream.app.envelope_inference FOLDER --write-settings audit_settings.json   # settings for datastream
python -m datastream.app.envelope_inference FILE --json > analysis.json
```

```python
from datastream.app.envelope_inference import infer_envelope, extract_records
data = open("MISER_AUDIT_0001", "rb").read()
result = infer_envelope(data, block_size=5400, known_text=["SMITH"])
records = extract_records(data, result)        # each record's bytes, block headers removed
```

Real files are binary; read them as bytes. If you only have hex text, convert with
`bytes.fromhex(...)` first.

### HTTP endpoints (core service, try them at `/docs`)

| Endpoint | Input |
|---|---|
| `POST /api/audit/envelope/analyze` | multipart form: `file` (the binary audit file), optional `block_size` (default: inferred), optional `known_text` (comma-separated, e.g. `SMITH, 1 MAIN ST`) |
| `POST /api/audit/envelope/analyze-hex` | JSON: `{"hex_data": "01 00 14 ...", "block_size": null, "known_text": []}` (`block_size` optional; null or absent = inferred); whitespace, `0x` and `: , _ -` separators are ignored |

Both return `input` (what was received), `found_boundaries`, `report` (the text report) and
`analysis` (the full result, as with `--json`). Limit 64 MB. Bad hex gives 400; noise gives 200 with
`found_boundaries: false`. Code: `core/app/api/envelope_routes.py`.

## What it can find

| Situation | Supported |
|---|---|
| Length field in the record header (offset 0–16, width 1/2/4, big/little endian, x1 or x6 words, length of whole record or of the bytes after the field) | Yes |
| No length field; length decided by one or two header bytes (a size table) | Yes, with limits below |
| Records stay inside blocks, padding at block ends (any fill byte, detected) | Yes |
| Records cross block boundaries | Yes |
| No block headers at all (records back to back) | Yes |
| File starts or ends part-way through a record (it continues in the previous/next file) | Yes |
| Records ending in zero filler | Yes; some alignments then cannot be decided and are reported as ambiguous |

## Settings file for datastream (`--write-settings`)

`--write-settings PATH` writes the datastream settings the scan measured (block size, block header and
trailer, length field, record-type position, file name pattern) and marks every value a scan cannot
establish with `"TO FILL IN: ..."` and its evidence:

- `record_type_codes`: one entry per type code seen (with how often); write BTR, ETR, BIO, DSM, QP, ...
- `timestamp_offset`: candidates are the monotonic header positions listed; or `null`.
- `record_header_size`: where the payload starts; the scan gives a range.
- `dataset_ids`, `layout_dir`.

How to fill in each value, setting by setting: `docs/SETTINGS_GUIDE.md`. Start datastream with
`AUDIT_SETTINGS_FILE=PATH`. It refuses to start while any `TO FILL IN` is left
and names each one; remove a line to keep its default. Environment variables override the file. The
file's `evidence` section is redacted, so the file can be shared.

A folder argument takes the largest group of files named `<prefix><number>`, in number order, so any
naming scheme works.

## Redacted output (`--redact`, `redact(result)`)

A scan of real files contains member data: text samples from records (names, addresses, emails),
hex previews of blocks, the `--known-text` search terms, and byte values seen at payload positions.
`--redact` keeps everything that describes the format (sizes, offsets, rules, lengths, counts, kinds,
header codes and block-header values) and replaces those values with `[redacted]` or numbered
placeholders (`#0`, `#1`, ... with their counts). The result says `"redacted": true`.

Header codes are kept on purpose: record-type codes and constants inside the record header describe
the format, not a member. Positions at or past the header's upper end count as payload. Review a
redacted file before sharing anyway; the tool cannot know every place a site might keep personal
data.

## Reading the output

Field-by-field explanation of a full response, with a worked example:
`ENVELOPE_INFERENCE_RESPONSE_GUIDE.md`. Step-by-step explanation of how it works:
`ENVELOPE_INFERENCE_WALKTHROUGH.md`.

```
records: 416  lengths: {'20': 258, '118': 99, '148': 30, '280': 29}
boundary rule: block header 20 bytes; length at [1:3] big-endian x1 +0
cross-check (size table from header shape, no length used): same boundaries
framing: 5400-byte blocks, 20-byte block header
```

- **boundary rule**: how to get from one record to the next. For a size table it prints the key
  byte offsets and the table (key value -> record length).
- **cross-check**: an independent size table reproduced the same boundaries. Strong evidence.
- **framing**: block size and block-header size, or "no block structure needed".
- **records cross block boundaries: N of M**, and **fragments of records in other files**, when they apply.
- **AMBIGUOUS**: more than one description fits; the caveats say which and why. Alternatives are
  listed as `alternative length rule (not used)` or `equally consistent shifted rule (not used)`.

Record header, one line per position: `enum` (few values, changes between records), `length`
(the boundary rule's field), `constant`, `monotonic` (never decreases), `counter` (steps by +1),
`group_dependent` (decided by the enum value; header flag or payload, undecidable), `varies`.
"definite end" / "upper end" bound where the header ends.

Then, per value of the enum position: record lengths, which byte decides the length, EBCDIC text
runs, `--known-text` hits, positions that pair records across groups one-to-one, and the block
header classified the same way (plus "equals records in block" / "equals bytes used").

JSON adds `framing`, `record_spans` (`[absolute start, record length]` per record),
`leading_fragment_bytes`, `trailing_fragment_bytes`, `records_crossing_blocks`, the candidate
lists, and `suggested_reader_config`.

## How it works

Nothing is assumed about what a record or a length is. The tool tries descriptions and keeps the
ones the bytes support.

0. **Block size.** Unless `--block-size` / `block_size` is given, it is inferred: every multiple of 6
   from 600 to 65,520 and every power of two from 512 to 65,536 is scored on the first 4 MiB. A size's
   score is (share of its blocks whose last byte is the fill byte) × (best share, over the first 16
   positions of a block, of blocks holding the same non-fill byte there — a constant in the block
   header). Sizes giving fewer than 8 blocks are not scored. Multiples of the true size score as high
   as it does and divisors lower, so among sizes within 5% of the best that divide or are divided by
   it, the smallest is taken. It is accepted if its score is at least 0.60 and 1.5× the best unrelated
   size; otherwise 54,000 (the DASDL audit default, 9,000 words) is used, or 5,400 when the file is
   too short to hold 3 blocks of 54,000, and a caveat says why. A
   given size is used as given, with a caveat if the bytes suggest another. (The fill byte for this
   step is the byte with the most bytes in runs of 16+ anywhere in the sample; the per-block detection
   below then reports it.) Padding is also counted when it ends just before a 6/12/18-byte trailer.
0. **Block trailer.** DASDL audit trails append a checksum word to each block by default. One trailer
   size (0, 6, 12 or 18 bytes) is chosen for the whole file: each block that ends in padding votes for
   where its padding stops (16+ fill bytes, then bytes that are not all fill). A non-zero size needs
   at least 90% of the votes and at least 3 of them; full blocks and all-fill blocks do not vote. The
   trailer is removed from every block before any search, and record offsets are mapped back to the
   file. Its contents are not interpreted. A per-block choice is not used: it would cut real data off
   full blocks whose last word follows a fill byte.
0. **Retries, so no options are needed.** Without padding, the bytes cannot show a trailer, and a
   block size that cannot be inferred is only assumed. So when the first attempt finds no record
   boundaries, the scanner retries those values itself and reports every attempt in `retries`:
   other block sizes first (the other fallback, 54,000 or 5,400), then trailers of 6, 12 and 18
   bytes (only when no padded block voted on a trailer). The first retry that finds boundaries wins;
   the exact walk and the consistent record header still have to confirm it.
   Reading a file with the wrong block size can produce "records" that are really the blocks: a short
   cycle of lengths whose starts recur at a fixed period (e.g. 5 + 5,395 for 5,400-byte blocks). Such
   an answer is flagged (`block_cycles`, `boundary_ambiguous`) and retried with that period as the
   block size. The retry replaces it only if it explains more records, because one repeated
   transaction shape can also produce cyclic records, and a correct answer must not be lost.
0. **Fill byte.** The padding byte is detected, not assumed: for each block, the trailing run of
   its last byte value; runs of at least 16 bytes count, and the most common value among them is the
   fill byte if it accounts for at least 80% of them. Every walk, padding check and "all-fill record"
   rejection uses it. If no block ends in such a run (full blocks) or no value dominates, 0x00 is
   assumed and a caveat says so.
0. **Blocks no rule explains.** With at least 20 data-bearing blocks, a per-block rule (length rule or
   size table) may leave up to 5% of them (at least 1) unwalked: a label block at the start of a file,
   a short final block, a corrupt block. Those blocks are reported (`unexplained_blocks`, with a hex
   preview) and excluded from records, header profiling and the block-header profile. A rule that
   explains every block always ranks above one that does not. With fewer than 20 data-bearing blocks
   every block must walk.

1. **Per-block length rules.** For every block-header size 0–64 and every length-field shape,
   jump record to record inside each block. If a rule fails on the sample blocks, its word-aligned
   variant (`align: 6`: after each record, skip fill bytes to the next 6-byte boundary) is tried; a
   rule that walks without alignment never gets an aligned twin. A rule passes only if, in every block, each jump lands
   inside the block and the walk ends exactly where the fill padding starts (no record may be all
   fill apart from its length). It must also split blocks into more than one record, its records
   must show a consistent header (below), and the last record of a block must not end in far more
   fill bytes than other records (that is a rule swallowing padding).
2. **Per-block size tables.** Recurring byte-class patterns (zero / low / text / high) propose where
   records start; the gaps between them are used to learn "key byte(s) -> length"; the table must
   then walk every block exactly. A table under which one "record" fills most of each block is
   rejected: it has found the blocks, not records.
3. **Records across blocks.** If no per-block length rule passes, block headers (0–64 bytes; 0 = none)
   are removed and the data areas joined into one stream. Length rules are proposed by the longest
   chains of valid jumps inside sample blocks (independent of payload content); size tables by gaps
   between pattern hits inside blocks. Each is walked over the whole stream from proposed start
   points. The walk must be exact; a fragment at the start or end of the file must be shorter than
   the longest record; no record may exceed a tenth of the file.

**Consistent header**: at least one leading position (other than the length field) behaves like a
header field. It qualifies if any of these holds:
- it takes at most half as many distinct values as the records' own payload (bytes beyond the first
  16, middle third of each record, trailing zero bytes left out so swallowed padding cannot count);
- it behaves as an enum (2 to n/4 values that keep changing), a counter or a monotonic quantity.
  For per-block rules this is judged only on records that are not first in their block (otherwise a
  rule whose records start inside the block header borrows the block header's counter), and only
  when there are at least 10 of them;
- the payload baseline has fewer than 4 distinct values (sparse images: zero/space-filled fields),
  or records are too short to have payload: then "takes few values" (at most n/4) is used instead.

Wrong boundaries cut records at arbitrary points, so every leading position then looks like payload.
A rule is also rejected if the last record of each block ends in far more zero bytes than the other
records, or, when there are fewer than 10 other records to compare with, if the typical last record is
at least half trailing zeros: it has swallowed the end-of-block padding.

**Choosing among passing descriptions.**
- A length rule and a size table that agree: reported as a cross-check.
- They disagree: the one explaining more repeated header structure (records x structured positions)
  wins; the result is marked ambiguous and the other is listed.
- Shifted alignments (every boundary moved by k bytes) can also pass. They are ranked by: the first
  record of each block looking like the others; where header structure starts in the record
  (a shift starts records with the previous record's payload); how far the walk runs into the
  final padding; record count; information in the first 16 bytes. Where the moved bytes are zero at
  every boundary, the data cannot decide: the tool starts records at their first non-zero byte (a
  convention), marks the result ambiguous and lists the shifted rule.

## How much data is needed

The thresholds are counted in **blocks** and in **records found by a layout**:

| Threshold | Constant | Effect |
|---|---|---|
| Fewer than 3 blocks contain any non-zero bytes | `MIN_DATA_BLOCKS = 3` | Small-sample response: no confirmed layout, `possible_layouts` listed instead. Block headers count, so an empty block whose header is non-zero (the mock writer adds one on close) counts as a block. |
| A layout explains fewer than 10 records | `MIN_RECORDS = 10` | The full analysis ignores that layout. |
| A small-sample layout explains fewer than 3 records | `SMALL_SAMPLE_MIN_RECORDS = 3` | Not listed in `possible_layouts`. |

How many records that means depends on how full the blocks are:
- The mock writer closes a block at every quiet point, so each transaction lands in its own block:
  about 2–3 transactions (10–15 records) reach 3 blocks.
- Full 5,400-byte blocks hold roughly 19 records of 280 bytes, or 270 of 20 bytes, so 3 full blocks
  can be anywhere from about 50 to 800 records.

What to aim for:
- **A confirmed boundary rule**: at least 3 blocks with data and at least 10 records.
- **A trustworthy header map, record kinds and pairings**: hundreds of records of several kinds
  across many blocks. Behaviours such as "constant" or "enum" only mean something with repetition.
- **Formats with no length field**: many records of each kind, so the size table can be learned.

**Known gap**: a file with 3 or more blocks but fewer than 10 records in total (for example 3 blocks
of 3 records) skips the small-sample response, because it has enough blocks, and fails the full
analysis, because no layout explains 10 records. The result is "no rule found" with no
`possible_layouts`. Add records to the sample.

## Limits

The only assumption is a consistent record-header structure across the file. Block size, fill byte,
alignment and unexplained blocks are detected. What remains are **search bounds** — a format outside
them is not found, and when nothing is found the last caveat lists them:

- **Framing**: a block header at the start of every block, 0–64 bytes, and a block trailer of 0, 6,
  12 or 18 bytes after the padding, the same for every block. A trailer is only seen in blocks that
  end in padding; in a file of full blocks it is not detected. The block size is inferred from
  multiples of 6 between 600 and 65,520 and powers of two between 512 and 65,536, and needs padding at
  block ends, a constant byte in the block header and at least 8 blocks; files whose records run from
  block to block with no padding, or with fewer than 8 blocks, fall back to 54,000, or 5,400 when
  shorter than 162,000 bytes (pass the block size explicitly for them).
- **Record header** at the start of every record; header behaviour is judged on its first 16 bytes.
- **Length field** at record offset 0–16, 1, 2 or 4 bytes, big- or little-endian, counting bytes or
  6-byte words (scale 1 or 6), the whole record or only the bytes after the field; records contiguous
  or aligned to 6 bytes.
- **Size table** (no length field): length decided by at most 2 bytes within the first 32 of the
  record, covering only record kinds present in the sample; record starts are proposed by a recurring
  byte-class pattern of 4–8 bytes within 12 bytes of the record start.
- **Records crossing blocks** (spanning strategies): walked strictly, every block must fit; the
  tolerance for unexplained blocks applies to per-block rules only. Spanning proposals try
  contiguous records only (no word alignment).

Other limits:
- **No length field + mostly-fill payloads, or sparse blocks (1–2 records each)**: record starts are
  proposed from byte patterns, which fill-heavy payloads and block headers drown out. Result: usually
  "no rule found", not a wrong answer. In rare layouts the size-table learner can also take the tail
  of a block header for a record kind; such a table is only reported if it walks every block.
- A format that genuinely holds exactly one record per block is not recovered.
- A last partial record ending in the fill byte cannot be told from padding and is rejected.
- Input smaller than one block returns "no complete block"; fewer than 3 blocks containing data
  returns "sample too small" (a single transaction is not enough evidence; earlier, such a sample
  could be cut into plausible-looking fake records). It then lists up to 5 `possible_layouts`
  (unconfirmed, best first, with previews of the first records). Measured on four formats: with two
  blocks of data the true layout was first in 40/40 samples; with one block, first in 31/40 and listed
  in 39/40 (weakest: records ending in zero filler). Only length-field layouts inside blocks are tried.
- Needs tens, preferably hundreds, of records of several kinds.
- Text detection assumes EBCDIC (cp037).
- Speed: a few seconds for small files; about 15–20 s for 2.7 MB when records cross blocks.

## Using the result

`suggested_reader_config` records what was found. The current `AuditReader`
(`datastream/app/reader.py`) can use only part of it: it takes `block_size`, `block_header_size`,
`record_header_size` and record-type names from `AuditSchemaConfig`, but always reads the length as
2 bytes big-endian at offset 1 and only within one block. A format with a different length field,
a size table, or records crossing blocks needs reader changes before it can be streamed.
`extract_records(data, result)` already returns the records for any format the tool found.

For real files, the useful sequence is: run the tool on a sample with many record kinds; check the
boundaries with `extract_records` against a transaction whose values you know; take the behavioural
map (enum values, pairings, text offsets) to a DBA to put names on it.

## Tests

- `datastream/tests/test_envelope_inference.py`: the mock format and other per-block layouts,
  no-length tables, ambiguity reporting, honest failure.
- `datastream/tests/test_envelope_spanning.py`: records crossing blocks with and without a length
  field, no block headers, files starting/ending mid-record, the size table beating a coincidental
  length rule, sparse blocks, and negative controls (random data, block headers over noise). Every
  generator records the true boundaries as it writes; tests compare exact spans and record bytes.
