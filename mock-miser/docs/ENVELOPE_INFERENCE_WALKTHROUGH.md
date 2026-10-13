# Envelope Inference — End-to-End Walkthrough

A plain-language tour of what `datastream/app/envelope_inference.py` does with an audit file, step
by step, for both cases: records that carry a **length field** and records that do **not**.
For the reference (options, output fields, limits) see `ENVELOPE_INFERENCE.md`.

---

## 1. The problem

An audit file is a long run of bytes. Somewhere in it are records (one per database change,
transaction start, transaction end, ...), each with a header and a payload. We do not know where
records start, how long they are, or what the header bytes mean. The tool's job is to find the
record boundaries from the bytes alone, prove them, and then describe the header.

It never assumes meaning. It tries many possible descriptions of the file and keeps only those the
bytes support exactly.

## 2. Words used here

| Word | Meaning |
|---|---|
| **Block** | A fixed-size chunk of the file (5,400 bytes for DMSII). The size is worked out from the bytes unless given. |
| **Block header** | Bytes at the start of every block that belong to the block, not to a record (may be 0 bytes). |
| **Data area** | The rest of the block, where records live. Usually ends in **padding**: a run of one repeated **fill byte** (`00` in the mock), which the tool detects. |
| **Record** | One audit entry: a **record header** followed by a **payload**. |
| **Length field** | Header bytes whose number tells you how long the record is. |
| **Size table** | When there is no length field: "records whose type byte is X are N bytes long". |
| **Walk** | Start at a record, use the rule to jump to the next record, repeat to the end. |
| **Rule** | One complete guess: block-header size + how to get each record's length. |

## 3. The big picture

```
 raw bytes
    │
    ├─ find the block size (inferred from padding + a constant block-header byte, or given),
    │  the padding byte, and cut into blocks
    │
    ├─ PATH A: is there a length field?
    │     A1  try length rules inside each block ........ records stay in blocks
    │     A2  if none fit: try them across blocks ........ records may cross blocks
    │
    ├─ PATH B: no length field — learn a size table
    │     B1  inside each block
    │     B2  across blocks
    │
    ├─ choose the answer (or say "ambiguous", or "no rule found")
    │
    └─ describe the result: header fields, record kinds, text, pairings, block header
```

Every candidate on every path goes through the same idea: **walk the file with it; if any step
fails, throw it away.** Surviving candidates then face extra checks and a ranking.

---

## 4. Path A — records with a length field

### A1. Length rules inside each block

**What it tries.** Every combination of:
- block-header size: 0 to 64 bytes;
- where the length sits in the record: offset 0 to 16;
- how many bytes it uses: 1, 2 or 4, read big- or little-endian;
- what it counts: bytes, or 6-byte words (×6); the whole record, or only the bytes after the field.

That is about 22,000 rules.

**How one rule is tested.** Take the mock file and the rule "block header 20 bytes, length in
bytes 1–2, big-endian":

```
block:  [ 20-byte block header ][ 01 00 14 00 05 9A ... ][ 02 00 14 ... ][ 04 00 76 ... ] ... [ 00 00 00 ... ]
                                  ^ record 1               ^ record 2       ^ record 3          padding
                                    bytes 1–2 = 00 14        00 14            00 76
                                    = 20 → jump 20           = 20 → jump 20   = 118 → jump 118
```

Skip the block header, read the length, jump that far, and repeat. The rule **passes a block**
only if:
- every jump lands inside the block,
- the walk ends exactly where the padding begins,
- no "record" is all fill bytes apart from its length bytes.

It must pass **every** block, except that with 20 or more blocks of data up to 5% (at least 1) may
be left unexplained: a label block, a short last block, a corrupt block. Those are listed in the
result and left out of the analysis, and a rule that explains every block always ranks higher. A
wrong rule reads some other number as the length, lands in the middle of something, and fails
almost at once. With dozens of blocks each needing an exact finish, a wrong rule passing by luck is
very unlikely.

If no rule fits, each is tried once more with **word alignment**: after every record, skip fill
bytes to the next 6-byte boundary (records padded to a 48-bit word).

**Extra checks on rules that pass.**
1. *It must split blocks into several records.* A rule that sees one record per block has found a
   block-level "bytes used" number, not records.
2. *The records must share a consistent header.* Some header position (not the length itself)
   must take clearly fewer distinct values than the records' own payload. Real headers have type
   bytes and constants. Wrong boundaries cut records at random points, so every position looks
   like payload. (If records are too short to have a payload, it falls back to "takes few values".)
3. *The last record in a block must not swallow padding.* If the last record of each block ends
   in far more zero bytes than the other records do, the rule is only "fitting" by running into
   the padding, and it is rejected.

**Ranking the survivors.** Several rules can survive and describe the same records (a 2-byte
length `00 14` can also be read as a 1-byte length `14` one byte later). Those are the same answer
and the tool says so. Rules that give *different* boundaries are ranked by:
1. the first record of each block looking like the other records (a rule that shifts every
   boundary makes each block's first record start with block-header bytes);
2. records starting at their first non-zero byte;
3. how little the walk runs into the final padding;
4. most records.

If two rules differ only by every boundary moving the same number of bytes, and the moved bytes are
zero everywhere (zero filler at record ends), the data genuinely cannot decide. The tool picks by
the convention in 2, marks the result **ambiguous** and lists the other rule.

### A2. Length rules across blocks

If no rule fits each block on its own, the records may **cross block boundaries**: a record starts
near the end of one block and finishes after the next block's header.

```
block 1: [hdr][ record A ][ record B (first part) ]
block 2: [hdr][ record B (rest) ][ record C ][ ...
```

**Step 1 — propose rules without knowing the block header.** For each length rule, look inside one
or two sample blocks for the longest chain of valid jumps that stays inside the block. The true rule
chains through every record in the block, whatever the payload looks like. Rules that read payload
as a length break quickly, or chain from almost everywhere (a 1-byte "length" over text), which is
discounted. The best-scoring rules, and any tied with them, go forward.

**Step 2 — remove the block headers and join.** For each block-header size 0–64 (0 = no blocks
at all), cut that many bytes off every block and join the rest into one continuous stream:

```
stream: [ record A ][ record B (first part) + record B (rest) ][ record C ] ...
```

**Step 3 — walk the whole stream.** From a few proposed starting points (including 0), walk with
the rule. The walk must:
- land exactly on every record to the end of the file (padding allowed only at the very end; no
  unexplained blocks are allowed on this path);
- allow a **leading fragment**: the file may begin with the tail of a record from the previous file;
- allow a **trailing fragment**: the last record may be cut off because it continues in the next file;
- keep each fragment shorter than the longest record, and no record longer than a tenth of the file.

Joining blocks means the "exact finish" test happens once per file instead of once per block, which
on its own is weak (random text can be walked with a 1-byte "length"). So the **consistent header**
check from A1 is required here too. It is what rejects lucky walks.

**Step 4 — rank the survivors.** Walks shifted by a few bytes can also pass. They are ranked by:
1. where header structure starts in each record: a walk shifted earlier starts every record with
   the previous record's payload, so its structure starts late;
2. how far the walk runs into the final padding: a walk shifted later swallows padding;
3. most records, then least information in the first 16 bytes.

Near-ties are reported as **ambiguous**.

The answer reports the block layout, the number of records crossing blocks, and the fragment sizes.

---

## 5. Path B — records with no length field

Without a length field there is nothing to jump by, so the tool has to **learn** each record's
length. The idea: records of the same kind are usually the same size, and the kind is written in
the header. If byte 0 is a type code, "type 01 → 28 bytes, type 02 → 64 bytes, ..." is a size table.
Sometimes one byte is not enough (type 03 comes in two sizes), so a second byte decides:
"type 03 with byte 1 = 40 → 128 bytes, = 50 → 200 bytes".

The difficulty is a chicken-and-egg problem: to learn sizes you need to know where records start,
and to find starts you need the sizes. The tool breaks it in three moves: **propose** starts,
**learn** a table from them, **prove** the table by walking.

### B1. Size tables inside each block

**Propose starts.** Turn every byte into a class: `Z` zero, `L` low (below 0x20), `T` EBCDIC text,
`H` anything else. A header's *values* change from record to record, but its *classes* tend to
repeat. For example a type byte, then zeros, then a counter might always read `LZZZZH`. The tool
looks for short class patterns (4–8 long) that occur far more often than chance would predict.
Each place a pattern occurs is a proposed record start (allowing the pattern to sit up to 12 bytes
into the header).

**Learn.** Cut the block at the proposed starts. For each candidate key offset (and pair of
offsets) within the first 32 bytes, ask: "is the record length decided by the byte here?" A key is
accepted only if each key value gives one length at least 90% of the time, and the table is not
built mostly from one-off values (which would "explain" anything).

**Prove.** Walk every block with the learned table alone: read the key byte, look up the length,
jump, repeat. Exactly the same pass/fail test as a length rule. Proposals that were wrong never
survive this step.

**Reject degenerate tables.** A table under which one "record" fills most of each block (for
example "every record is 2,042 bytes") has found the blocks, not records, and is thrown away.

### B2. Size tables across blocks

Only the proposal step changes. The table is learned from the gaps between consecutive pattern
hits **inside** each raw block, so it does not need the block-header size or where each block's
first record starts. A block that begins mid-record simply contributes no gap before its first hit.
The table is then proved exactly like A2: remove block headers (0–64), join, walk the whole stream
from proposed start points, require the consistent-header check, and rank shifted alternatives the
same way.

### Where Path B is weak

The proposal step depends on the header's class pattern standing out. It does not when:
- payloads are mostly zeros (zero runs drown the pattern), or
- blocks hold only one or two records (the block header's pattern dominates).

Then the result is usually **"no rule found"**. That is a failure to find, not a wrong answer.

---

## 6. Choosing the final answer

The paths are tried in this order:

1. **Per-block length rule and per-block size table both found.**
   - Same boundaries → use the length rule; report "cross-check: same boundaries" (strong evidence).
   - Different boundaries → compare how much repeated header structure each explains (records ×
     structured header positions). The stronger wins; the result is marked **ambiguous** and the
     other is listed. A coincidental length rule, such as a block header's "bytes used" number read
     as a record length, explains a few records and loses.
2. **Only a per-block length rule** → use it.
3. **No per-block length rule** → try records across blocks: length rules (A2) first, then size
   tables (B2), the latter only if they explain more records than the best per-block table.
4. **Only a per-block size table** → use it.
5. **Nothing** → "no record-boundary rule found", with the reasons (e.g. how many rules tiled every
   block but were rejected for having no consistent header).

## 7. After the boundaries: describing the records

With records lined up, every record's first bytes can be compared position by position:

| Behaviour | What it looks like |
|---|---|
| `length` | the field the boundary rule uses |
| `enum` | 2–32 values that keep changing between records (often a type code) |
| `constant` | same value in every record |
| `counter` | steps by exactly +1 (under some number encoding) |
| `monotonic` | never decreases (often a timestamp or sequence) |
| `group_dependent` | decided by the enum value (a sub-type flag or the start of the payload) |
| `varies` | none of the above |

The header ends where these explainable positions stop. Then, for each value of the enum: record
lengths, which byte decides the length, EBCDIC text runs, `--known-text` hits, and positions that
pair records one-to-one between two kinds (begin/end of a transaction share an ID). The block header
is profiled the same way, plus two checks only a block header can pass: "equals the number of
records in the block" and "equals the bytes used".

All of this is behaviour. Turning "byte 0 is an enum with values 01, 02, 03, 04, 0A" into "byte 0 is
the record type, 01 = begin transaction" is a human step, confirmed with a DBA.

## 8. What you get

- **Text report**: the rule, framing, records crossing blocks, fragments, alternatives, header
  table, groups, pairings, block header, caveats.
- **JSON** (`--json`): everything above plus `record_spans` — every record's start position in the
  raw file and its length.
- **`extract_records(data, result)`**: every record's bytes, with block headers inside it removed.

## 9. Two worked examples

**The mock file (`MISER_AUDIT_0001`, length field).**
A1 finds "block header 20 bytes, length in bytes 1–2, big-endian". Every one of 88 blocks ends
exactly at its padding, the records have a strong header (an enum at byte 0, the constant
`00 05 9A`, a monotonic field), and B1 independently learns a size table that gives the *same* 416 boundaries.
Result: unambiguous, cross-checked.

**The no-length file (`TEST_NO_LENGTH_AUDIT`).**
A1 finds one length rule that tiles every block: block header 12 bytes, length at bytes 2–3 plus 4,
40 records (two per block: a 4-byte "record" from block-header bytes, then one huge one — in effect
it reads the block header's own "bytes used" number as a record length). B1 learns "byte 0 = type, byte 1 = sub-type
→ 28 / 56 / 32 / 64 / 96 / 128 / 200 bytes" and walks all 1,178 records. The boundaries disagree,
the size table explains far more header structure, so it wins. The result is marked ambiguous and
the length rule is listed as an alternative.

## 10. When to trust the result

- **Strong**: cross-check agrees; not ambiguous; `extract_records` output matches a transaction
  whose values you know.
- **Check before relying on it**: marked ambiguous; only a size table; few records or few kinds.
- **Not found**: "no rule found". Usually a size-table case with zero-heavy payloads or sparse
  blocks. Known values from a controlled test event would be the next step.
