# Transaction payload flow (generator → identify endpoints)

How the mock generates screen-shaped audit records and how the identify endpoints work out
which RCIF transaction each one came from. Everything transaction-specific comes from
`docs/fis_reference/transaction_fields.csv`; nothing is decoded.

> **Assumption.** This flow models a *transaction or message journal*, where each record's
> payload is a screen's inputs in index order. A DMSII audit trail instead holds whole
> database-record images (see `ARCHITECTURE.md`). Only a real sample can confirm which log
> VyStar provides.

```
transaction_fields.csv ──► screen layouts (71) ──┬──► generator builds payloads ──► audit files + answer key
                                                 │                                        │
                                                 └──► endpoints compare payloads ◄─────────┘
```

## 1. Screen layouts are built from the CSV

`load_templates` in `core/app/txn_templates.py` turns each transaction page in
`transaction_fields.csv` into one layout (71 in all):

- fields in page order, which equals index order on every page
- each field's width from its CSV size and type: text (AN) is one byte per character; numbers
  (N) are one byte per digit when zoned, or (digits + 1) ÷ 2 bytes, rounded up, when packed
- index ranges such as "3–6" expanded into one field per index
- rows with no size (mostly display-only outputs) skipped and listed in the layout

Seven of the 78 transactions have no layout: five overview pages (NC(x), CM(x), CC(x), CR(x),
the general CIQ page), MA2 (documented as the same screen as MAM) and PRE (no screen fields).

## 2. The generator makes one random payload per transaction

```bash
cd core
python -m app.synthetic.txn_generator --mode payload --transactions NC0,MAM,CM1 --count 50 --seed 7
```

For each transaction it picks one of the requested codes (or any of the 71) and fills that
layout field by field (`sample_payload`): random letters, digits and spaces in EBCDIC, padded
with spaces, for text fields; a random number of the right digit count, in the chosen encoding
(`--number-encoding`, zoned by default), for number fields. The values are filler; only the
shape matters.

## 3. Each transaction is written as its own audit transaction

Using the mock audit writer (`shared/dmsii/audit.py`):

| Record | Contents |
|---|---|
| BTR | 10-byte header + transaction number + process id |
| DSM | 10-byte header + 6-byte dataset id + 6-byte address + **payload** |
| ETR | 10-byte header + transaction number + process id |
| QP | quiet point after each completed transaction |

Records are packed into 5,400-byte blocks in `MISER_AUDIT_0001`, `0002`, … under
`core/data/generated/payload/`, never the live core's data folder.

## 4. The generator writes the answer key

It reads its own files back, groups each BTR → DSM → ETR by transaction number and writes:

- `answer_key.jsonl` — one line per transaction: true `code` and `template_key`,
  `payload_length`, `number_encoding`, and `records_hex` (BTR, DSM, ETR as hex)
- `batch_request.json` — the same lines wrapped as `{"items": [...]}`, ready to post

## 5. Records are sent to the core

With the core running (`./start-core.sh`; the datastream plays no part):

| Endpoint | Send |
|---|---|
| `POST /api/audit/identify-transaction` | one record: `{"record_hex": "<DSM hex>"}` |
| `POST /api/audit/identify-transactions` | many: the contents of `batch_request.json` |

```bash
curl -s -X POST http://localhost:8000/api/audit/identify-transactions \
  -H "Content-Type: application/json" -d @data/generated/payload/batch_request.json
```

Both endpoints identify each record with the same function (`_identify_hex` → `identify`).
The batch endpoint only adds picking the payload record (the first record in `records_hex`
that isn't a BTR, ETR or QP) and scoring against the expected code.

## 6. The header is read and the payload cut out

Fixed mock layout: byte 0 is the record type, bytes 1–2 the length (must match the bytes sent).
A BIO or DSM's payload is everything after the first 22 bytes; for other types, after 10.
BTR, ETR and QP are control records with no payload and are rejected (422); malformed hex or
truncated records are rejected too.

## 7. The payload is compared with every layout

`identify` in `core/app/txn_templates.py`, for each layout and each number encoding (all three
when `number_encoding` is `auto`, the default):

1. **Length check.** The layout must be exactly the payload's length, or shorter with only
   `00`/`40` bytes padding it to the next 6-byte word (`padding`: `word` default, `any`, `none`).
2. **Byte-type check.** Each byte is put in a category (letter, digit, space, sign) and scored
   against its field's CSV type: full credit for a letter or space in a text field, half credit
   for a digit in a text field, full credit for a valid digit or sign in a number field.
3. **Fit** = credit ÷ layout length, from 0 to 1.

## 8. Layouts are ranked and the answer labelled

- best fit first; exact length breaks ties; each layout keeps its best-fitting encoding
- `indistinguishable_from` — layouts with the same length and field shapes (e.g. LSM and MI)
- `margin` — the nearest *different* layout and how far behind it is
- `confidence` — `tie` if the answer has identical twins; otherwise `clear` (lead ≥ 0.05,
  payload ≥ 10 bytes, and not all zeros/spaces) or `close`. An all-blank payload is also marked
  `blank_payload: true`
- `detected_number_encoding` — the encoding under which the winner fit best; `null` when the
  winning screen has no number fields (the encoding can't be seen in its payload)

## 9. Batch only: results are scored

Each top answer is compared with the item's `template_key` (or `code`) and marked `right`,
`tie` (an identical screen) or `wrong`. The summary totals them, broken down by confidence,
with a list of confusions. The true answers are used only for scoring.

## What the round trip shows

The generator and the endpoints build layouts from the same CSV with the same code, so the
round trip shows that the matching works and how well the 71 screens can be told apart. In an
end-to-end run of 2,100 generated records (700 per number encoding, all 71 screens, `auto`
encoding), 99.6–99.7% were right or an honest tie, every `clear` answer was right, and the 7
wrong answers were all tiny CIQ screens labelled `tie`. Screens of 20 bytes or more were always
identified. It does not show that a real Miser journal lays out payloads this way.

## Fixed rules (not from the CSV)

General rules that apply to every transaction alike: the mock record header, bytes per digit
for each number encoding, which bytes count as text/digit/sign, `00`/`40` as padding to a
6-byte word, and half credit for digits in text fields.
