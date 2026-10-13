# Filling in `audit_settings.json`

The scanner writes the file (`--write-settings`). Datastream reads it (`AUDIT_SETTINGS_FILE`, or
`audit_tools.py run --settings`) and will not start while any value still begins with `TO FILL IN`.
Environment variables (README, "Settings") override the file.

**For real data every setting below must be filled in.** The packaged `run` command (and
`AUDIT_REQUIRE_COMPLETE_SETTINGS=true`) refuses to start if any is missing and names it: no mock value
is ever used in its place. (Only in local development against the mock may a line be removed to keep
the mock's default.) The inspection tool, by contrast, works with a half-filled file: use it to find
the values (section 2).

To see the scan fields named below, run the scanner with `--json` (add `--redact` if the output leaves
the client's environment).

## 1. Filled in by the scanner: check, don't choose

| Setting | Comes from (scan JSON) | Check |
|---|---|---|
| `block_size` | `framing.block_size` | `block_size_source` says `inferred`; if `default` or `assumed: retry`, confirm with the DASDL `AUDIT TRAIL BLOCKSIZE` (words × 6) |
| `block_header_size` | `framing.block_header_size` | |
| `block_trailer_size` | `framing.block_trailer_size` | the DASDL default is `CHECKSUM = TRUE`, so 6 is expected |
| `record_length_offset` | `boundary_rule.len_offset` | only when `boundary_strategy` is `length_field` |
| `record_length_width` | `boundary_rule.len_width` | |
| `record_length_byte_order` | `boundary_rule.byte_order` | |
| `record_type_offset` | `discriminator.offset` | |
| `file_pattern` | the scanned file names | e.g. `DBAUDIT{afn:04d}` |

If `boundary_rule` has `scale` ≠ 1, `delta` ≠ 0 or `align` ≠ 1, or the strategy is `size_table`, the
reader cannot use it yet; the scanner leaves those settings as `TO FILL IN` with the reason.
If `boundary_ambiguous` is `true`, read the caveats before trusting the rule.

## 2. Chosen by a person, from the evidence

### `record_type_codes` — which code is which record type

The file lists every code seen at `discriminator.offset` (with counts). Write a name for each. The
scan's `groups` (one per code: record count and record lengths) and `pairings` are the evidence:

| Name | What to look for |
|---|---|
| `BTR` / `ETR` | Two codes with (almost) the same count, short records of one fixed length, and a `pairing` between them (both carry the same transaction id). The one that comes first in the stream is BTR. |
| `DSM` (after image) | Long records whose lengths match a data set's record size plus a fixed amount of bookkeeping; appear for creates and updates. |
| `BIO` (before image) | Same lengths as DSM, a lower count (no creates), each followed by a DSM with the same record in an update. |
| `QP` (quiet point) | Short, fixed length, appear between transactions, carry a counter. |
| others (`DSD`, `DSC`, `CCD`, `LGRR`, `STRDC`) | Rare. Leave them named if known; an unnamed code is ignored by datastream. |

Confirm with one known transaction: update one field of a test customer, and the records of that
transaction must appear as BTR, BIO, DSM, ETR in that order. PRINTAUDIT output, if available, names
the codes directly.

### `timestamp_offset`

A 6-byte header position that only increases. The placeholder lists the header's monotonic positions;
pick the 6-byte one whose `decodings` include `burroughs_real`. Use `null` if there is none.

### `record_header_size` — where each record's payload starts

The placeholder gives the scan's range (`record_header.definite_end` to `upper_end`). Bytes in that
range behave like header but could be payload that never varies. Start with `definite_end`, then
check: the transaction id read from a BTR payload must equal the one in its ETR, and a CFM image
must start where the known customer's first field is.

### `dataset_ids`

Which id in an image record means which data set (`{"1": "CFM"}`). Not visible to the scanner: make
a change to a known test customer and see which id its image records carry. The name must match a
layout file (`CFM.json`).

### `layout_dir`

The folder of layout files from `python audit_tools.py dasdl <DASDL> --dataset CFM --layout-dir DIR`
(development: `python -m shared.dmsii.dasdl …`). In JSON, Windows paths need doubled backslashes:
`"C:\\work\\layouts"`.

### `payload` — the audit bookkeeping in each record kind

After each record's header (`record_header_size` bytes) comes DMSII's own bookkeeping, then, for image
records, the database record. The scanner cannot see what the bookkeeping means; `payload` says where
each value sits, as **offset** (bytes from the end of the record header), **width** (bytes) and
**encoding**: `real` (Unisys 48-bit float, 6 bytes), `uint` (unsigned, big-endian), `uint_le`
(little-endian), `packed` (unsigned packed decimal).

```json
"payload": {
  "transaction_marker": {"txn_id": {"offset": 0, "width": 6, "encoding": "real"},
                         "process_id": {"offset": 6, "width": 4, "encoding": "uint"}},
  "image": {"dataset_id": {"offset": 0, "width": 6, "encoding": "uint"},
            "record_addr": {"offset": 6, "width": 6, "encoding": "uint"},
            "image_offset": 12},
  "quiet_point": {"absn": {"offset": 0, "width": 6, "encoding": "real"}}
}
```
(This is the mock's arrangement, as an example only; VyStar's will differ.)

| Kind | Used for | Values |
|---|---|---|
| `transaction_marker` | BTR and ETR | `txn_id` (required), `process_id` |
| `image` | BIO and DSM | `dataset_id`, `record_addr` (required), `txn_id` (if images carry it), `image_offset` (required: where the database record starts) |
| `quiet_point` | QP | `absn`, `pending_txns` (both optional; `{}` is fine) |

How to find them with known test changes (`audit_tools.py inspect … --find <known value>`):
- `image.image_offset`: where the test customer's first field (per the layout) begins in a DSM
  record, minus `record_header_size`.
- `transaction_marker.txn_id`: bytes that are equal in a transaction's BTR and its ETR and differ
  between transactions.
- `image.txn_id`: the same value appearing in that transaction's BIO/DSM records (if it does; if not,
  leave it out: images are then tied to the most recently begun transaction).
- `image.dataset_id`: bytes equal in every CFM image and different for other data sets.
- `image.record_addr`: bytes equal in the BIO and DSM of the same record, different between records.
Inspect again after each change: the ids appear in the output once the layout is right.

## 3. Defaults that usually stay

`link_field` (`txn_id`), `word_size` (6). `txn_tagged_images` only selects between the mock's two
example layouts in development; with `payload` set, put `txn_id` under `image` instead.

## 4. Then verify end to end

Run datastream against copies of the files and compare its events with the known changes: one event
per change, the right operation (CREATE / MODIFY / DELETE), before and after values matching what was
entered. A quarantined event (`events_quarantine.jsonl`) names the field or setting that failed.
