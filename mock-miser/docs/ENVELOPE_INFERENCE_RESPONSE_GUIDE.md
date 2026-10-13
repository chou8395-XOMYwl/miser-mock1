# Envelope Inference — Response Guide (plain language)

What every field in the response from `POST /api/audit/envelope/analyze` (or `/analyze-hex`) means,
what its value tells you, and how you use it to get from **an unknown audit file** to
**JSON change events**.

Two real responses are used as examples:
- **Full sample**: `core/data/output/MISER_AUDIT_0001` (416 records, 88 blocks).
- **Small sample**: `core/data/samples/five_records/MISER_AUDIT_0001` (one transaction, 5 records).

The mock's audit format is our own invention, so these examples show that the tool can *discover* a
format. They say nothing yet about VyStar's real format.

---

## 0. The goal, and where each field fits

```
 audit file (bytes)
   │  1. How is the file packaged?          framing
   │  2. Where does each record start/end?  boundary_rule, record_spans
   │  3. What is in a record header?        record_header
   │  4. What kinds of record are there?    discriminator, groups
   │  5. Which records belong together?     pairings
   │  6. What do the payload bytes mean?    groups (text, length-deciding byte) + a dataset layout
   ▼
 JSON event: {"operation": "MODIFY", "dataset": "CFM", "before": {...}, "after": {...}}
```

The tool does steps 1–5 from the bytes alone, and gives clues for step 6. Step 6 (turning payload
bytes into named fields like `last_name`) also needs the dataset's field layout (its DASDL or copybook).
Section 6 walks the small sample all the way to its real JSON event.

---

## 1. Quick check: six fields

| Look at | Good sign | Meaning |
|---|---|---|
| `found_boundaries` | `true` | The file was split into records. |
| `analysis.boundary_ambiguous` | `false` | Only one explanation fits. |
| `analysis.size_table_agrees` | `true` | A second, independent method found the same records. |
| `analysis.framing` | e.g. `5400` / `20` | How the file is packaged. |
| `analysis.boundary_rule` | e.g. length at bytes 1–2 | How to find each record. |
| `analysis.caveats` | read them | What could not be decided, and why. |

If `found_boundaries` is `false`, look for `analysis.possible_layouts` (section 5).

---

## 2. Can I trust it?

**`found_boundaries`**
- **What it is:** yes/no — did the tool find one way to cut the whole file into records?
- **Full sample:** `true`. **Small sample:** `false`.
- **Why it matters:** everything else in the response depends on the boundaries. If they are wrong,
  every record is misread.
- **How to use it:** `true` → continue with the fields below. `false` → read `caveats`; if it says the
  sample is too small, read `possible_layouts`.

**`analysis.boundary_ambiguous`**
- **What it is:** whether a *different* cut of the file fits the bytes equally well.
- **Full sample:** `false` — only one cut fits.
- **What `true` would mean:** two or more layouts both fit; the one shown might not be the real one.
  The alternatives are listed (`length_rule_alternative`, `shifted_alternatives`).
- **How to use it:** `true` → check the shown layout against a record whose values you know before
  relying on it.

**`analysis.size_table_agrees`**
- **What it is:** the result of an independent second method. It ignores the length field and instead
  learns "records of this kind are N bytes long". If it cuts the file in exactly the same places, the
  answer is very unlikely to be a coincidence.
- **Full sample:** `true`.
- **Values:** `true` agree (strongest evidence you can get) · `false` disagree (treat as unconfirmed) ·
  `null` the second method found nothing to compare.

**`analysis.caveats`** — plain-English notes: what could not be decided, which checks passed, what
was rejected and why. Always read these. Example: *"Header end is between 10 and 11"* means byte 10
could be the last header byte or the first payload byte.

---

## 3. How the file is cut into records

**`analysis.framing`** — how the file is packaged.
- **`block_size: 5400`** — the file is a series of fixed 5,400-byte chunks ("blocks"). That is the
  mock's size; DASDL lets each site choose (its default is 54,000). `null` would mean no blocks:
  records follow each other with no packaging.
- **`block_header_size: 20`** — the first 20 bytes of every block describe the block itself (a serial
  number, how many records it holds, …) and are not part of any record.
- **`block_trailer_size: 0`** — bytes at the very end of every block, after the padding, that are not
  part of any record (e.g. a checksum word; DASDL adds one by default). `0` means none was found.
  `block_trailer_evidence` shows how the padded blocks voted.
- **`retries`** (only when the first attempt failed or looked doubtful) — each other block size /
  trailer the scanner tried on its own, whether it found records, and how many. If the answer came
  from a retry, `block_size_source` is `assumed: retry` and a caveat says what changed.
- **`block_cycles`** — the found "records" start at a fixed period in a short repeating pattern,
  which is what blocks read with the wrong block size look like. The answer is marked ambiguous and
  was retried with that period; check the caveats for whether the retry did better.
- **How to use it:** a reader must skip 20 bytes at the start of every 5,400-byte block before reading
  records. Picture block 1: bytes 0–19 = block header, records start at byte 20.

**`analysis.fill_byte`**, **`fill_byte_source`**, **`fill_byte_evidence`** — the padding byte.
- **What it is:** the byte used to fill the unused end of each block (after the last record).
- **Full sample:** `"0x00"`, source `"detected: mode of trailing runs"`. Other files may pad with
  `"0x40"` (an EBCDIC space) or `"0xFF"`.
- **How it is found:** each block's last byte value and how long it repeats at the end of the block;
  runs of 16+ bytes count. `fill_byte_evidence` has `blocks`, `blocks_with_run` (how many blocks end
  that way), `share` (fraction of those runs using the fill byte) and `runner_up` (the next most
  common value, if any).
- **What `"assumed: no padding run detected"` means:** no block ended in a long run of one byte
  (blocks are full, or end differently each time), so `0x00` was used without evidence. A caveat says so.
- **Why it matters:** "where the records stop" in each block is where the fill begins. With the
  wrong fill byte every walk fails, so this is reported with its evidence.

**`analysis.boundary_strategy`**
- **`length_field`** — each record says how long it is (the easy, reliable case).
- **`size_table`** — no length is stored; the length is looked up from the record's type byte(s)
  (e.g. "type 01 = 20 bytes"). Works only for record types present in the sample.

**`analysis.boundary_rule`** — the exact recipe for finding the next record. Example
`{block_header_size 20, len_offset 1, len_width 2, byte_order "big", scale 1, delta 0}`:

| Part | Value | Plain meaning |
|---|---|---|
| `len_offset` | `1` | The length starts at byte 1 of each record (byte 0 is something else, here the type code). |
| `len_width` | `2` | The length uses 2 bytes, so a record can be up to 65,535 bytes long. |
| `byte_order` | `"big"` | **The first byte is the "big" part of the number.** A record starting `03 01 18 …` has length bytes `01 18`, read as 1 × 256 + 24 = **280**. With `"little"` the same two bytes would mean 24 × 256 + 1 = 6,145. IBM and Unisys mainframes store numbers big-endian, so `"big"` is what we expect. |
| `scale` | `1` | The length counts bytes. `6` would mean it counts 6-byte words (multiply by 6). |
| `delta` | `0` | The length covers the whole record, including the header. A non-zero delta means the length counts only the bytes *after* the length field, so the tool adds that many. |
| `align` | `1` | Record starts are rounded up to a multiple of this many bytes (counted from the start of the data area); the skipped bytes are fill and belong to no record. `1` = records follow each other directly. `6` = each record is padded to a 6-byte word, as on a 48-bit-word machine; the padding is not part of any `record_spans` entry. |

So: *"to get the next record, read bytes 1–2 of this record as a big-endian number; jump that many
bytes."* Walking the file this way lands exactly on every record and on the padding at the end of
every block — that is the proof.

For `size_table` answers the rule instead has `key_offsets` (which byte(s) decide the length) and
`table` (value → length, or value → second value → length).

**`analysis.records`** — `416`: how many records were found.

**`analysis.record_lengths`** — `{"20": 258, "118": 99, "148": 30, "280": 29}`: how many records have
each size. Several sizes = several kinds of record. Many short records (here 20 bytes) are usually
control records (transaction start/end); longer ones carry data.

**`analysis.record_spans`** — every record's position: `[start, length]`. `[40, 280]` = a record starts
at byte 40 of the file and is 280 bytes long. **This is the list a reader or decoder actually uses.**
In Python, `extract_records(data, result)` returns each record's bytes from it.

**`analysis.records_crossing_blocks`** — `0`: every record fits inside a block. A non-zero value
means some records start in one block and finish in the next; a reader must join the pieces (skipping
the next block's header).

**`analysis.leading_fragment_bytes` / `trailing_fragment_bytes`** — `0` / `0`. Non-zero means the file
starts (ends) part-way through a record that began in the previous (continues in the next) audit file.
A reader processing files in order must carry those bytes over.

**`analysis.unexplained_blocks`**, **`unexplained_block_previews`** — blocks the chosen rule does not
explain (present only when there are some).
- **What it is:** block numbers (0 = the first block of the file) that do not walk under the rule, and
  the first 32 bytes of each in hex, e.g. `{"0": "C1 E4 C4 C9 E3 40 D3 C1 …"}` (EBCDIC "AUDIT LA…").
- **When it can appear:** only with 20 or more blocks containing data, and at most 5% of them (at
  least 1). With fewer blocks every block must fit.
- **What it means:** the rest of the file follows the rule; these blocks do not. At the start of a file
  that is often a label or header block; elsewhere it may be corrupt or hold a different kind of record.
- **How to use it:** their records are left out of `record_spans` and of the header analysis. Look at
  the preview; if many blocks are unexplained, or they are spread through the file, treat the rule with
  caution.

**`analysis.block_size`, `block_size_source`, `block_size_evidence`** — the block size and how it was
decided.
- **`block_size_source`:** `"inferred: period of block-header shape and padding"` (found from the
  bytes), `"given"` (you passed it), or `"default: could not be inferred"` (5,400 used; a caveat says why).
- **`block_size_evidence`:** `size` and `score` of the chosen size (0–1); `padding_share` (share of its
  blocks ending in the fill byte); `header_shape_share` (share of blocks with the same non-fill byte at
  one of the first 16 positions — a constant in the block header); `runner_up` (best size that is not a
  multiple or divisor, and its score); `candidates_scored`; `rejected` (why, if not accepted).
- **Full sample:** 5400, inferred, score 1.0 (every block ends in fill and has the same marker byte).
- **Why it matters:** with a wrong block size every block is cut in the wrong place and nothing is found.
  If the source is `default`, check the caveat and pass the block size if you know it.

**`analysis.blocks`, `trailing_bytes_ignored`** — 88 whole blocks; `0` leftover bytes (a non-zero
value suggests the block size is wrong or the file was cut).

---

## 4. What is inside the records

### `analysis.record_header` — the header map

Every record starts with a header: bytes laid out the same way in every record (type, length, time…),
followed by the payload (the actual data). The tool lines up all 416 records and describes each of the
first bytes by how it **behaves**.

- **`analyzed_prefix: 20`** — it compared the first 20 bytes (the shortest record is 20 bytes).
- **`definite_end: 10`, `upper_end: 11`** — the header is 10 bytes, possibly 11. Bytes listed after
  that are the start of the payload, described the same way.
- **`fields`** — one entry per field. Each has `offset` (first byte), `width` (number of bytes) and
  `kind`:

| `kind` | Plain meaning | Usually | Example in the full sample |
|---|---|---|---|
| `enum` | a handful of values that keep changing | a type code | byte 0: `01 02 03 04 0A` |
| `length` | the record's length (the boundary rule's field) | length | bytes 1–2 |
| `constant` | the same value in every record | marker, version, flags, unused high bytes | bytes 3–5: `00 05 9A` |
| `monotonic` | never goes down | timestamp or sequence | bytes 6–9 |
| `counter` | goes up by exactly 1 | sequence number | (block header byte 9) |
| `group_dependent` | its value depends on the record type | a sub-type flag, or payload | byte 10 |
| `varies` | no pattern | payload | byte 11 |

Extra keys you may see:
- `values` — each value seen (hex) → how many records had it. `"01": 86` = 86 records have `01` here.
- `transitions` — how often the value changes from one record to the next. `1` = every time.
- `value_hex` — the value of a `constant`.
- `decodings` — for `monotonic`/`counter`: how the number behaves when read different ways
  (`big_uint`, `little_uint`, `burroughs_real` = the Unisys 48-bit number format).
  `nondecreasing` = share of steps where it did not go down; `increasing` = went up;
  `plus_one` = went up by exactly 1.
- `may_extend_left_to: 3` — the field may really start at byte 3: the bytes before it never changed in
  this sample, so they could be the unused top part of the same number. (In the mock they are: the
  timestamp is bytes 4–9, its top bytes did not change during the test.)
- `modes_by_group` — for `group_dependent`: the most common value in each record type and how often.

**How to use it:** this is the header layout you take to a DBA, one question per line ("Is byte 0 the
record type? What does each code mean? Is bytes 6–9 a timestamp?"). The timestamp-like field gives
each event its time; the type code tells a reader what kind of record it is looking at.

### `analysis.discriminator` — the record types

- **`offset: 0`** — the byte used to sort records into types: the header `enum` that changes most.
- **`values`** — `{"01": 86, "02": 86, "03": 42, "04": 116, "0A": 86}`: five types and their counts.
  (In the mock: 01 begin transaction, 02 end, 03 before-image, 04 after-image, 0A checkpoint. The tool
  does not know these names; a DBA confirms them.)
- **`transitions`** — which type follows which. `"02": {"0A": 86}` = every type-02 record is followed by
  a type-0A record. This is the **order of events** (start → changes → end → checkpoint).
- **How to use it:** the reader uses the type byte to decide what to do with a record: start a
  transaction, collect a data change, finish the transaction, save a restart point.

### `analysis.groups` — what is inside each record type

One entry per type value.
- **`records`** — how many of that type.
- **`shapes`** — the sizes that type comes in. Type `04`: 118, 148 and 280 bytes = after-images of
  different tables.
- **`length_determinants`** — a byte whose value decides the record's size. Type `04`, byte 15:
  `01 → 280`, `02 → 118`, `03 → 118`, `04 → 148`. A byte that decides the size is almost always the
  **table (dataset) identifier** — which table changed. (In the mock: 1 members, 2 savings, 3 loans,
  4 savings history.)
- **`text_runs`** — readable EBCDIC text found at a fixed position, with a sample:
  `offset 40: "LASTNAME_1 FIRSTNAME_1"`. Proof the payload holds real customer data, and where.
- **`known_text`** — where text you supplied was found (empty unless you sent `known_text`).
- **How to use it:** the table identifier tells the decoder which field layout to apply; the text
  positions help line that layout up and check it.

### `analysis.pairings` — which records belong together

- `{"offset": 10, "width": 8, "groups": ["01", "02"], "pairs": 86, "fraction": 1}` — bytes 10–17 hold the
  same value in exactly one type-01 and one type-02 record, for all 86 pairs.
- **Meaning:** a shared ID linking a transaction's start and end: the **transaction ID**.
- **How to use it:** group all records between a start and its matching end into one transaction; that
  transaction becomes one event (or one event per changed record).
- The 99% pairings with type `0A` are a mock coincidence (its checkpoint number equals the transaction
  number); this is why meanings are confirmed by a DBA.

### `analysis.block_header` — the block's own 20 bytes

| Bytes | Kind | Meaning | Use |
|---|---|---|---|
| 0–5 | `counter` (+1 per block as a Unisys number) | probably the audit block serial number | order blocks, detect gaps |
| 10–11 | `equals_records_in_block` | the number of records in the block | check a reader read every record |
| 14–17 | `monotonic` | probably a block timestamp | — |
| 18–19 | `equals_bytes_used` | bytes of records in the block | where the padding starts |

### The alternatives that lost

- **`boundary_candidates`** — other length rules that also walked every block, best first, each with
  `records` and `bytes_explained` (total size of the records it found). The first is the winner. The
  others either find fewer records or run into the padding.
- **`size_table_candidates`** — the tables the second method learned; the first is the cross-check.
  `anchor.shape` is the byte pattern it started from (`Z` zero, `L` low, `T` text, `H` other).
- **`length_rule_alternative`**, **`shifted_alternatives`** — only when the answer is ambiguous: the
  layouts that fit equally well.
- **How to use them:** normally ignore. Look at them when the result is ambiguous, or to explain *why*
  the winner won.

### `analysis.suggested_reader_config`

A summary of everything a reader needs: block size, block-header size, header size, the length
rule (or size table), and the type byte's position and observed values. **How to use it:** it is the
spec for configuring or building the reader. Today's `AuditReader` uses only the block and header
sizes and assumes the mock's length field; other formats need reader changes first.

---

## 5. Small samples: `possible_layouts`

**When you get it:** fewer than 3 blocks of the file contain any data — for example one test
transaction. Then `found_boundaries` is `false`, `analysis.small_sample` is `true`, and instead of an
answer you get a short list. (It is a block count, not a record count: in the mock about 1–2
transactions; in full blocks it could be hundreds of records. A file with 3+ blocks but fewer than
10 records gets neither this list nor an answer — see "How much data is needed" in
`ENVELOPE_INFERENCE.md`.)

**What it means:** with that little data, several different layouts cut the bytes into records that
fit perfectly, so the tool cannot *prove* which one is real. It lists the ones that fit (up to 5),
best first. Think of it as "these are the possible ways to read this file; #1 is most likely".

Each entry:

| Field | Plain meaning |
|---|---|
| `rule` | The layout, same as `boundary_rule` above. |
| `records` | How many records that layout finds. |
| `record_spans` | Where each record would start and how long it would be. |
| `preview` | The first records under that layout, with their first 16 bytes in hex. **This is what you look at.** |
| `rank_key.overshoot` | How far the layout runs past the end of the data into empty padding. `0` = ends exactly where the data ends (good). |
| `rank_key.edge_penalty` | Signs that each block's first record looks unlike the others (bad). |
| `tied_with_best_on_fit` | `true` = fits as well as #1; a real contender. `false` = fits worse. |
| `equivalent_rules` | How many ways of describing the same cut exist (not extra evidence). |

**How to pick the right one:** under the correct layout, every record starts the same way. In the
small sample:

```
#1  record at  20:  01 00 14 00 05 9A ...   type 01, length 00 14 = 20  ✔ matches its size
    record at  40:  03 01 18 00 05 9A ...   type 03, length 01 18 = 280 ✔
    record at 320:  04 01 18 00 05 9A ...   type 04, length 280         ✔
    record at 600:  02 00 14 00 05 9A ...                               ✔
    record at 620:  0A 00 14 00 05 9A ...                               ✔
#3  record at  37:  00 27 A0 03 01 18 ...   starts in the middle of something else ✘
    record at 153:  40 D3 D5 40 40 40 ...   EBCDIC " LN   ": the end of "5 RECORD LN", inside an address field ✘
```

Layout #1 is right: one type byte, a length matching the record's size, then the same `00 05 9A`.
#2 (block header 40) is the same reading with the first record wrongly treated as part of the block
header; it finds one record fewer. #3–#5 cut records in the middle of data.

**How to use possible layouts to reach the final structure:**
1. **Shortlist.** Run a small sample (one transaction from the lower environment). Note #1 and any
   layouts tied with it.
2. **Check by eye.** Use the previews: does every record start the same way? Does the length match?
3. **Check with known values.** If you know what the transaction wrote (a member name, an amount),
   find it in the records of the candidate layout: it should sit at the same offset in records of the
   same type.
4. **Confirm with more data.** Generate a few dozen transactions (3+ blocks) and run the full analysis.
   It must arrive at the same layout, now with `found_boundaries: true` and the cross-check.
5. **Continue** with section 6 using the confirmed layout.

How reliable is #1? Measured on four formats: with 2 blocks of data, #1 was correct in 40 of 40
samples; with 1 block, in 31 of 40 (listed somewhere in 39 of 40).

**What a small sample cannot give:** the header map (needs many records), record types and pairings,
size tables (formats with no length field), records crossing blocks.

---

## 6. From the response to a JSON event (worked example)

The small sample is one MODIFY transaction. Here is how each piece of the response gets it to an
event.

| Step | From the response | What it gives |
|---|---|---|
| 1. Unpack blocks | `framing`: 5,400-byte blocks, 20-byte header | Records start at byte 20 of each block. |
| 2. Split records | layout #1: length = bytes 1–2, big-endian | 5 records: 20 + 280 + 280 + 20 + 20 bytes. |
| 3. Read the header | header map: byte 0 type, 1–2 length, 3 flags, 4–9 timestamp | Type, length and time of each record. |
| 4. Name the types | type codes + DBA: `01` begin, `03` before-image, `04` after-image, `02` end, `0A` checkpoint | Begin → before → after → end → checkpoint. |
| 5. Group the transaction | pairing: bytes 10–17 = transaction ID | All five records are transaction 1. |
| 6. Which table | byte 15 decides the length: `01` | Table 1 = CFM (members). |
| 7. Decode the payload | CFM's field layout (from the DASDL/copybook; the mock has it built in) | Before: city RICHMOND. After: city NORFOLK. |
| 8. Emit the event | a before-image + an after-image in one transaction = MODIFY | The JSON below. |

The event the datastream produced for this file (trimmed):

```json
{
  "event_id": "1-0-1-1-129258",
  "operation": "MODIFY",
  "dataset": "CFM",
  "dataset_id": 1,
  "record_addr": 129258,
  "txn_id": 1.0,
  "txn_timestamp_unix": 1791381775.578125,
  "source_afn": 1,
  "source_block_offset": 0,
  "before": {"member_nbr": 501, "last_name": "SAMPLE", "first_name": "PAT", "city": "RICHMOND", "state": "VA"},
  "after":  {"member_nbr": 501, "last_name": "SAMPLE", "first_name": "PAT", "city": "NORFOLK",  "state": "VA"}
}
```

Where each event field comes from:
- `operation` — which record types the transaction contained (before + after = MODIFY; after only =
  CREATE; before only = DELETE).
- `dataset`, `dataset_id` — the table identifier (step 6).
- `record_addr` — the record address next to it in the payload.
- `txn_id` — the pairing value (step 5).
- `txn_timestamp_unix` — the header's timestamp field (step 3).
- `source_afn`, `source_block_offset` — which file and block it came from, for traceability.
- `before` / `after` — the decoded payload (step 7).

---

## 7. What this means for VyStar

| Step | Can the tool do it from bytes alone? | What else is needed |
|---|---|---|
| 1–2. Blocks and record boundaries | **Yes**, proven with enough data | A sample with 3+ blocks (ideally hundreds of records). |
| 3. Header layout | **Yes**, as behaviour (type code, length, timestamp-like, …) | A DBA to confirm meanings and number formats. |
| 4. Record type names | Values yes, names no | A DBA (or test transactions of known kinds). |
| 5. Transaction grouping | **Yes**, finds the shared ID | Confirmation. |
| 6. Which table | **Yes**, finds the byte that decides it | The mapping of IDs to table names. |
| 7. Payload fields | Clues only (text positions, sizes) | VyStar's dataset layouts (DASDL / copybooks). |
| 8. JSON events | — | The datastream reader configured for the confirmed format. Today it assumes the mock's layout. |

In short: the tool turns "we cannot read the file without a spec" into a short, specific list of
questions for a DBA and a confirmed way to split the file into records. Decoding the data itself still
needs the dataset layouts.
