# Miser audit tools — run guide for the client's environment

This folder holds everything needed to read VyStar's DMSII audit files inside their environment (the
Citrix VM) and turn them into change events. It needs **Python 3.10 or newer and nothing else**: no
installs, no internet, no administrator rights. Nothing in it comes from the mock Miser; the only
test data is the self-test's own, created in a temporary folder and deleted afterwards.

If you are new to this project, read `docs/END_TO_END_GUIDE.md` first: it explains every concept
used below (audit files, blocks, records, images, DASDL, layouts, the cursor) in plain language.

---

## 0. What is in this folder

| Item | What it is |
|---|---|
| `audit_tools.py` | The one entry point for every tool (commands below) |
| `audit_tools.ps1`, `audit_tools.bat` | Windows shortcuts: same commands, find Python for you |
| `selftest.py` | The self-test (run it first) |
| `datastream/`, `shared/` | The tools' code |
| `data/` | Where datastream writes its cursor, events and logs (empty when shipped) |
| `docs/` | All documentation (list in section 10) |
| `VERSION.json` | Which version this is (commit, build date) |

Commands (every one prints its own help with `--help`):

```
python audit_tools.py selftest     check this machine can run the tools
python audit_tools.py version      which version this is
python audit_tools.py scan         learn how the audit files are packaged; write the settings file
python audit_tools.py dasdl        turn the DASDL into layout files
python audit_tools.py inspect      show audit records decoded with the settings and layouts
python audit_tools.py run          datastream: audit files -> change events, continuously
```

On Windows you can type `.\audit_tools.ps1 selftest` (PowerShell) or `audit_tools.bat selftest`
(Command Prompt) instead of `python audit_tools.py selftest`.

---

## 1. Before you start: questions for VyStar IT

1. **Is Python 3.10 or newer installed on the VM?** Check with `python --version` or `py -3 --version`.
   If not, ask for it (python.org installer, "install for current user" needs no admin rights). If
   Python is not allowed at all, a standalone `.exe` can be built instead (separate step; unsigned
   executables may be blocked by security software).
2. **How do files get into the VM?** (Citrix drive mapping, an approved transfer tool, internal Git.)
   Does the package need a review first? It is plain Python source and Markdown, easy to review.
3. **What may come out of the VM?** Plan to bring out only redacted output (section 6).
4. **Where are the audit files, and can the VM read that folder?** Copies of a few files are enough
   for discovery; the live folder is needed only for continuous running.
5. **Is the DASDL available**, and if possible a compiler listing with `$ TEST` and `STORE` set,
   produced in a non-production environment? (`docs/END_TO_END_GUIDE.md`, Q&A on DASDL source vs
   listing.)
6. **Can we create a test customer** in the lower environment and change it one field at a time?
7. **Is a Kafka broker reachable** from the VM? (Not used yet; events go to a file.)

---

## 2. Unpack and self-test

1. Copy `miser-audit-tools-<commit>.zip` into the VM and unzip it anywhere you can write, e.g.
   `C:\Users\<you>\miser-audit-tools`.
2. Open PowerShell in that folder (in Explorer: type `powershell` in the address bar).
3. Run:
   ```
   python audit_tools.py version
   python audit_tools.py selftest
   ```
   The self-test builds a small synthetic audit trail (deliberately not shaped like the mock) and runs
   every tool on it: DASDL → layout, scan → settings, refusal of unfilled settings, inspect, datastream
   → events. Every line should say `PASS` and the last line `selftest PASSED`. If any line says `FAIL`,
   stop and bring the output back (it contains no client data).

---

## 3. Day 1: learning the format (discovery)

Work on **copies** of the audit files in a folder of your own, e.g. `C:\work\audit_copies`. Nothing
here writes to the audit files; copies just keep the live system out of the loop while exploring.

### 3.1 Scan the audit files and write the settings file

```
python audit_tools.py scan C:\work\audit_copies --write-settings C:\work\audit_settings.json
```
- Prints a report of what was found: block size, block header and trailer, padding byte, where each
  record's length and type are, how header bytes behave.
- Writes `audit_settings.json`: measured values filled in; values a scan cannot know marked
  `TO FILL IN` with the evidence. Datastream will not start until those are filled in.
- A folder argument takes the audit files in it (any naming `<prefix><number>`, in number order).
- Full report as JSON: add `--json`. Safe to take out of the VM: add `--redact` (section 6).
- Text in another code page than EBCDIC 037 (US): add `--encoding cp500` (or the right one).

What to look at in the report:
- `block size ... inferred` (good) or `default` / `assumed: retry` (check with the DASDL's AUDIT TRAIL).
- `boundary rule` and `cross-check ... same boundaries` (good); `ambiguous` (read the caveats).
- `block trailer` 6 bytes is expected (DASDL checksum on by default).

### 3.2 Turn the DASDL into layout files (if you have the DASDL)

```
python audit_tools.py dasdl C:\work\VYSTAR.DASDL
python audit_tools.py dasdl C:\work\VYSTAR.DASDL --dataset CFM --layout-dir C:\work\layouts
```
- The first command lists every data set, what kinds of items each has, the AUDIT TRAIL options
  (compare BLOCKSIZE × 6 and CHECKSUM with the scan), skipped statements and `$INCLUDE` files.
- The second writes `C:\work\layouts\CFM.json`. Repeat `--dataset` for others.
- A data set it cannot understand is reported with the line and text; the others are unaffected.
- Dates are numbers in the DASDL; to show them as dates, edit the layout file: add
  `"interpret": "date:YYYYMMDD"` (or the right format) to that field (`docs/LAYOUT_FORMAT.md`).

### 3.3 Make known changes to a test customer

In the lower environment: create a test customer with distinctive values (an unusual name, city, tax
id, phone). Then change **one field at a time** (only the city; then only the phone), noting the time
of each. These are the known answers the next steps are checked against.

### 3.4 Fill in the settings file

Open `audit_settings.json` in a text editor. For every `TO FILL IN`, follow `docs/SETTINGS_GUIDE.md`.
In short:
- `record_type_codes`: name each code the scan saw (BTR, ETR, BIO, DSM, QP, …).
- `timestamp_offset`: the 6-byte increasing header position, or `null`.
- `record_header_size`: where each record's payload starts.
- `dataset_ids`: which id means which data set, e.g. `{"7": "CFM"}`.
- `layout_dir`: the folder from 3.2, e.g. `"C:\\work\\layouts"` (double backslashes in JSON).
- `payload`: where the transaction id, data set id, record address and image start sit in each
  record kind (offset, width, encoding). Found with the inspection tool (3.5).

### 3.5 Inspect records and check against the known changes

```
python audit_tools.py inspect C:\work\audit_copies --settings C:\work\audit_settings.json --find ZEBRAFISH
python audit_tools.py inspect C:\work\audit_copies --settings C:\work\audit_settings.json --type DSM --limit 20
```
- Shows each record: file and block, type code and name (`?` if not named yet), length, ids, the
  first bytes in hex, and for images the decoded fields.
- `--find` takes a known value (EBCDIC text); `--type`, `--limit` narrow the list; `--json` for one
  JSON object per record; `--redact` to hide values.
- Check: the test customer's records appear as BTR, (BIO), DSM, ETR; decoded fields equal what was
  entered; a one-field change shows exactly that field different between BIO and DSM.
- **Works before the settings are complete** (discovery). It needs only what the scan measured (block
  and record envelope). Anything not filled in is treated as unknown and never defaulted: unnamed type
  codes show as `?`, an unfilled `payload` means the bookkeeping is not read (look at the hex), no
  `layout_dir` means images are not decoded. It lists the settings still unfilled at the top.
- Typical day-1 loop: inspect → name a type code or fill in part of `payload` → inspect again →
  until the known transaction reads correctly.

### 3.6 If the scan reports competing answers

- `smaller_header_alternative`: another rule with a shorter block header finds more records. The
  shown rule may be hiding each block's first record in the block header (happens when every block
  starts with the same kind of record and records end in zero bytes). Try both rules in the settings
  file and inspect a known transaction: the right one shows that transaction's first record (BTR).
- `shifted_alternatives`: rules whose boundaries are all moved by a few fill bytes. Same check.
- `size_table_agrees: false`: the independent cross-check disagrees. It is a weaker method; check with
  a known transaction as above.
- Two rules "with identical record boundaries" are only two descriptions of one length field; the
  settings file takes the wider one, so longer records later are still read.

---

## 4. Running datastream (continuous)

When the settings file is complete and inspect shows the known transaction correctly:

```
python audit_tools.py run --settings C:\work\audit_settings.json --source C:\work\audit_copies
```
- Start on the **copies** and compare the events with the known changes (section 5). Then point
  `--source` at the live audit folder.
- It refuses to start if the settings file is incomplete, naming what is missing: for real data no
  default of any kind is used (only platform facts: 6-byte words, transaction-id linking).
- It keeps running, checking for new blocks every half second; stop it with **Ctrl+C**. Started again,
  it continues where it stopped (the cursor) and never sends an event twice (the published-ID log).
- Options: `--data DIR` (where its files go, default `data/` here), `--format cloudevents`
  (CloudEvents 1.0 envelopes; default is the plain format).
- How it decides when to publish and where to resume: `docs/END_TO_END_GUIDE.md`, 4.D6–4.D8.

---

## 5. What it writes, and how to check it

All under `data/` (or `--data`):

| File | Contents | What to check |
|---|---|---|
| `events.jsonl` | One change event per line (CREATE / MODIFY / DELETE, before and after fields) | One event per known change, right operation, values as entered |
| `events_quarantine.jsonl` | Events whose image could not be decoded, with the raw bytes and the reason | Should be empty; each entry names the field or setting that failed |
| `stale_transactions.jsonl` | Transactions dropped for never ending (no ETR after `STALE_TXN_BLOCKS` blocks) | Should be empty or rare; if it fills, the type codes or transaction id position are wrong |
| `datastream_cursor.json` | The bookmark: file number and byte position to resume at | Moves forward while running |
| `datastream_published.log` | Ids of every event already sent | Grows with the events |

**These files contain member data** (events and quarantine hold record values). They stay in the VM.

---

## 6. What may leave the VM

Only output with no member data in it:
- `python audit_tools.py scan <folder> --redact --json > scan_redacted.json` — structure only (sizes,
  offsets, rules, header codes); text samples, raw bytes, search terms and payload values removed.
- The settings file's `evidence` section is redacted; the settings themselves are format facts. Review
  before sharing anyway.
- `python audit_tools.py inspect <folder> --settings <file> --redact` — record structure without values.
- The self-test output (synthetic data only).

Never take out: audit files, `events*.jsonl`, `stale_transactions.jsonl`, unredacted scan or inspect
output, the DASDL (unless VyStar allows it). The tools cannot know every place a site keeps personal
data; read redacted output before it leaves.

---

## 7. Starting over

- Re-read everything from the start: stop datastream, delete `data/datastream_cursor.json` **and**
  `data/datastream_published.log` (deleting only the log would publish everything again).
- A transaction stuck open without the safety net, or a cursor to move by hand: stop datastream, edit
  `datastream_cursor.json` to a later block boundary where no transaction is open, start it again.
- New settings or layouts: stop datastream, edit, start it again (settings are read at start).

---

## 8. Troubleshooting

| Symptom | Likely cause | What to do |
|---|---|---|
| `Python was not found` / version error | No Python 3.10+ | Section 1, question 1 |
| selftest `FAIL` | The machine cannot run the tools as packaged | Bring the selftest output back (no client data in it) |
| scan: `no boundary rule found` | Too few blocks, unusual format, variable-size blocks | Scan more files; read the last caveat (it lists what was searched); see `docs/END_TO_END_GUIDE.md` 6.8 |
| scan: block size `default` or `assumed: retry` | No padding to measure it | Check against DASDL AUDIT TRAIL BLOCKSIZE × 6; pass `--block-size` if known |
| inspect: every type is `?` | `record_type_codes` not filled in | `docs/SETTINGS_GUIDE.md` |
| inspect: names look like gibberish | wrong code page, or wrong field positions | `--encoding`; check the layout and `payload.image.image_offset` |
| run: `settings missing` | the settings file is incomplete | Fill in what it names |
| run: `layout_dir ... is not a folder` | wrong path in the settings | Fix `layout_dir` (double backslashes in JSON) |
| everything quarantined | layout or `dataset_ids` wrong, or image start (`payload.image.image_offset`) wrong | inspect a known record; read the quarantine reasons |
| `stale_transactions.jsonl` filling up | ETR not recognised: type codes or transaction id position wrong | inspect a known transaction's BTR and ETR |
| no events, cursor not moving | no new complete blocks yet, or `file_pattern` does not match the file names | `inspect` the folder; check `file_pattern` |

---

## 9. Settings and options reference

The settings file (`audit_settings.json`) is explained setting by setting in `docs/SETTINGS_GUIDE.md`.
Environment variables override it (README "Settings"). Datastream options that are not part of the
audit format:

| Variable | Default | Meaning |
|---|---|---|
| `AUDIT_TOOLS_DATA` | `data/` beside `audit_tools.py` | Folder for everything datastream writes |
| `POLL_MS` | 500 | Milliseconds between checks for new blocks |
| `EVENT_FORMAT` | `native` | `cloudevents` for CloudEvents 1.0 envelopes (or `run --format`) |
| `EVENT_SOURCE`, `EVENT_TYPE_PREFIX` | `/miser-core/dmsii`, `com.miser.core` | CloudEvents `source` and `type` prefix |
| `STALE_TXN_BLOCKS` | 10000 | Blocks a transaction may stay open without an ETR before it is dropped and logged (0 = never) |

---

## 10. All documentation in `docs/`

| Document | Read it for |
|---|---|
| `END_TO_END_GUIDE.md` | The whole flow in plain language; every concept and tool; what is missing; Q&A |
| `SETTINGS_GUIDE.md` | Filling in `audit_settings.json`, setting by setting |
| `LAYOUT_FORMAT.md` | Layout files, the DASDL parser, the decoder and diff |
| `ENVELOPE_INFERENCE.md` | The scanner in depth: how it decides, its limits, redaction |
| `ENVELOPE_INFERENCE_WALKTHROUGH.md` | The scanner step by step, for a first read |
| `ENVELOPE_INFERENCE_RESPONSE_GUIDE.md` | Every field of the scanner's JSON output |
| `DMSII_SPEC.md` | What is known (and decided) about DMSII formats, with sources |
| `VM_PACKAGE.md` | How this package was built and checked (piece 10) |
| `VM_RUN_GUIDE.md` | This guide |
| `CHANGELOG.md` (top level) | Every change, newest first |
