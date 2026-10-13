# Piece 10: the package for the client's VM — how it was built and checked

This records every step of piece 10: what was done, why, how it works, and what was found on the way.
How to *use* the package is in `docs/VM_RUN_GUIDE.md` (which is also the package's `README.md`).

## Goal

One zip that can be copied into VyStar's Citrix VM, unzipped and run with nothing but Python 3.10+
(no installs, no internet, no admin rights), containing every tool needed there and nothing from the
mock: no mock code, no mock data, and no mock value used silently for real data.

## Build it

```
python scripts/build_vm_package.py            # -> dist/miser-audit-tools-<commit>.zip
```
The build stops (and makes no zip) if a packaged file imports anything outside the Python standard
library and the package, or if the package's self-test fails when run from the staged copy with
site-packages disabled (`python -S -I`). `VERSION.json` in the zip records the commit, whether there
were uncommitted changes, the build time and the Python version used.

---

## Step 1. Audit bookkeeping became settings

**Before:** where the transaction id, data set id, record address and image start sit in each record
kind was code in `audit_format.py` (the mock's invented layout: a 6-byte REAL transaction id, 6-byte
address words, the image after them).

**Now:** a `payload` setting describes it per record kind, each value as offset, width and encoding
(`real` = Unisys 48-bit float, `uint` = unsigned big-endian, `uint_le` = little-endian, `packed` =
unsigned packed decimal), plus the image start:
```json
"payload": {
  "transaction_marker": {"txn_id": {"offset": 0, "width": 6, "encoding": "real"},
                         "process_id": {"offset": 6, "width": 4, "encoding": "uint"}},
  "image": {"dataset_id": {"offset": 0, "width": 6, "encoding": "uint"},
            "record_addr": {"offset": 6, "width": 6, "encoding": "uint"}, "image_offset": 12},
  "quiet_point": {"absn": {"offset": 0, "width": 6, "encoding": "real"}}
}
```
(that is the mock's layout, `schema.mock_payload_layout()`; offsets are bytes from the end of the
record header). Image records may also carry `txn_id`, which then ties images to their transaction
exactly. `quiet_point` may be empty.

**Why:** if VyStar's bookkeeping is the same kind of information arranged differently, that is now a
settings change. Only a different *structure* (e.g. the image not after the bookkeeping) needs code.
**Checks:** the settings are validated (unknown kinds or values, missing required ones, a REAL not 6
bytes). Test: a different arrangement (little-endian ids, a packed-decimal data set id, the image at
another offset) read through settings alone.

## Step 2. No silent mock defaults for real data

**Before:** any setting missing from the settings file fell back to the mock's value (block size
5,400, record header 10, timestamp at 4, `MISER_AUDIT_` names, the mock's type codes and data set ids).

**Now:** `schema_from_env(require_complete=True)` (or `AUDIT_REQUIRE_COMPLETE_SETTINGS=true`) refuses
to start unless every format-specific setting comes from the settings file or the environment:
`block_size, block_header_size, block_trailer_size, record_header_size, record_type_offset,
record_length_offset, record_length_width, record_length_byte_order, timestamp_offset, file_pattern,
record_type_codes, dataset_ids, layout_dir, payload`. Only platform facts keep defaults (6-byte words,
transaction-id linking). The packaged `run` command always requires it. The decoder's built-in
fallback (id 1 = CFM, 2 = SAVINGS…) was removed: a data set id not in `dataset_ids` is reported and
quarantined. The scanner's settings file now writes every required setting (with `TO FILL IN` where
it cannot know).
**Development is unchanged:** without `require_complete` the mock defaults still apply, so the mock,
its tests and its start scripts keep working.

## Step 3. Text code page became a setting

**Before:** EBCDIC code page 037 (US English) was fixed in the decoder, encoder, scanner and
inspection tool.
**Now:** layout files carry `text_encoding` (default `cp037`; checked to be a known code page); the
scanner and inspection tool take `--encoding`. The scanner's set of "text-looking" bytes is computed
from the code page (a test confirms the computed cp037 set equals the classic hand-written one).

## Step 4. Output files under one folder

Datastream's cursor, published-ID log, events, quarantine and stale-transaction log go under
`AUDIT_TOOLS_DATA` (development: `core/data`; packaged: `data/` beside `audit_tools.py`, or `run
--data`). Unused copies of audit settings in `datastream/app/config.py` (five with mock values) were
removed: the audit format is configured only through the settings file.

## Step 5. One entry point, a self-test, Windows shortcuts

- `audit_tools.py` (`scripts/vm_package/`, copied to the package root): `selftest`, `version`, `scan`,
  `dasdl`, `inspect`, `run`. Each delegates to the same code used in development; `run` checks the
  settings file and source folder exist, sets strict settings and the data folder, checks
  `layout_dir`, then starts datastream.
- `audit_tools.ps1` / `audit_tools.bat`: find Python (`py -3` launcher, else `python`) and pass the
  arguments through.
- `selftest.py`: in a temporary folder, builds a synthetic audit trail deliberately unlike the mock
  (file names `TESTAUDIT`, 1,020-byte blocks, 16-byte block header, 6-byte trailer, little-endian
  length at offset 0, type at offset 2, no timestamp, its own payload layout, a 3-item DASDL), then:
  parses the DASDL into a layout; scans and checks the envelope found; checks no competing boundaries;
  writes the settings file and checks the measured values; checks unfilled settings are refused; fills
  them as a person would; checks they load strictly; inspects and decodes a known record; runs the real
  datastream service and checks all 240 transactions (120 updates) came out with correct values,
  nothing quarantined or stale. Prints PASS/FAIL per check.

### Found while building the self-test

The self-test was first written with simplistic data and failed; each failure was examined before
anything was changed:
1. **A block header ending in zero bytes** (the padding value) made the header's end undecidable — a
   documented scanner limit. Real headers carry values; the synthetic one now does.
2. **Too few blocks** (5) for block-size inference (needs 8+). Now ~35 blocks, as real files have far
   more.
3. **Every block starting with the same record and every record ending in zero bytes** made the scanner
   choose a rule with a longer block header that hides each block's first record (805 records instead
   of 840). A ranking change to prefer the fuller rule was tried and **reverted**: it broke the guard
   against coincidental rules on tiny samples. Instead the scanner now **reports** the fuller rule
   (`smaller_header_alternative`, ambiguous, with a caveat saying how to check with a known
   transaction). Real data could look like this, so the run guide explains it (section 3.6). The
   self-test data now ends records the way real ones do (text, non-zero ids).
4. **Two descriptions of one length field** (1-byte vs 2-byte little-endian when every record is under
   256 bytes) give identical boundaries; the settings file now takes the **widest**, so a longer record
   later is still read.
5. **The inspection tool could not be used for discovery**: it required complete settings, but it is
   the tool for finding them. It now works with a half-filled settings file, treating anything unfilled
   as unknown (never defaulted): unnamed codes `?`, no payload reading without `payload`, no decoding
   without `layout_dir`.
6. **The new hidden-record warning first fired on mock data.** Rules that chop records into many small
   fragments, or that split a real block header into an extra "record", also find more records. The
   warning now requires the trap's exact signature: exactly one more record per block, and boundaries
   that differ from the shown rule's. Checked against mock data written with ten different process ids:
   no false warnings; the trap case is still reported.
7. **A pre-existing flaky test** surfaced: the mock's begin/end records carry the process id, so the
   bytes of every mock test file differed per test run, and with some ids two length rules fit a small
   sample equally well (the scanner then rightly says it is ambiguous). Tests that scan mock files now
   fix the process id; the inspection tests no longer depend on a scan at all. On real data the remedy
   for an ambiguous small sample is the one in the run guide: scan more files.

## Step 6. The build script

`scripts/build_vm_package.py` copies an explicit allow-list:
- code: `shared/dmsii/` (constants, encoding, layout, layout_calc, dasdl, record_decode, record_diff,
  record_encode) and `datastream/app/` (audit_format, assembler, cloudevents, config, cursor, decoder,
  envelope_inference, idempotency, inspect_audit, reader, schema, service, source, validation);
- the entry point, self-test and shortcuts; the docs (section 10 of the run guide) and `CHANGELOG.md`;
- an empty `data/` folder and `VERSION.json`.

**Never included** (and refused even if listed): `core/` (the mock and web UI), tests, data, the
Kafka and Postgres scaffolds, the mock's audit writer and data set files (`shared/dmsii/audit.py`,
`dataset.py`), the development entry point `datastream/main.py`.

`shared/dmsii/constants.py` (the mock's block size, record sizes and offsets, data set numbers) is
**not** included: the audit (step 9) found it in the first build, so platform facts were split into
`shared/dmsii/platform_facts.py` (the 48-bit word and the DMSII record-type names), which the
packaged modules now import; `constants.py` re-exports them for the mock. The record-type enum's
numeric values are the codes the mock writes; the packaged tools use only the names (which code means
which type is the `record_type_codes` setting).

Then the build: checks every import (standard library or package only, nothing from the mock's `app`
package; a third-party import guarded by `except ImportError` is allowed and listed in
`VERSION.json` as optional — the only one is `pyodbc`, for the optional ODBC validation, off by
default); runs `audit_tools.py selftest` from the staged copy with `python -S -I` (site-packages and
environment variables ignored, so no installed library can be relied on); empties `data/` and removes
caches; writes the zip with everything under one `miser-audit-tools/` folder.

## Step 7. Tests

`datastream/tests/test_vm_package.py` builds the package into a temporary folder, unzips it elsewhere,
and checks: only allow-listed files, nothing forbidden, no mock layouts, `VERSION.json` present; the
self-test passes from the unzipped copy with `python -S -I`; every command's `--help` works there;
`run` refuses an incomplete settings file. Plus the tests for each change above (payload settings,
strict settings, code page, discovery inspection, the hidden-record warning).

## Step 8. Documentation

New: `docs/VM_RUN_GUIDE.md` (the package README: before you start, self-test, day-1 steps with exact
commands, running datastream, outputs, what may leave the VM, starting over, troubleshooting, settings
reference, document list) and this file. Updated: `docs/SETTINGS_GUIDE.md` (payload, strict settings,
discovery inspection), `docs/END_TO_END_GUIDE.md`, `docs/LAYOUT_FORMAT.md` (text_encoding), README,
`CHANGELOG.md`.

## Step 9. Audit

See the changelog entries "Piece 10 audit" and "Package validated on Python 3.10" for what was
checked and the results. In short: the package was run from the zip, outside the repo, on Python
3.13 and on Python 3.10.11 (the official embeddable build, no site-packages): self-test, every
command, and the full day-1 flow on copies of the mock's audit files, producing events identical to
the in-repo pipeline's on both.

## Still not in the package (by decision)

- Kafka delivery (no broker known yet); events go to a file.
- A standalone `.exe` (only if the VM cannot have Python).
- The web upload endpoint (needs a web server and libraries; the commands cover the same).
- Personal-data masking of events (not started; SOW item).
