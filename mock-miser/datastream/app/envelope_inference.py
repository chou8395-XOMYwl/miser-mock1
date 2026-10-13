"""Blind inference of an audit file's envelope — record boundaries, header extent, and the
behaviour and encoding of each header position — with no layout given.

The single assumption is that record headers have a consistent structure and layout across the
file. Everything else — block size, padding (fill) byte, block trailer, word alignment between records, and which
blocks no rule explains — is detected from the bytes and reported together with the evidence for
it; where a value is only a search bound, the report says so when nothing is found.

What this module deliberately does NOT do: assign meaning. It reports that a position is a
few-valued enumeration, a self-validating length, a counter, a monotonic quantity, or a value
that pairs records together — never that it is "the record type" or "the timestamp". Turning
the behavioural map into names is a human step, confirmed against a DBA or a format spec.

Pipeline
  1. Infer the block size (unless given) and the fill byte; split into fixed-size blocks.
  2. Find record boundaries by two independent strategies, each self-validating by the same
     test — the implied records must tile every block exactly to its fill padding (with enough
     blocks, up to 5% may be left unexplained and are reported):
       A. length field: a (block-header size, length offset/width/byte-order/scale/delta)
          under which jumping by the length value walks every block cleanly;
       B. size table: record length decided by one or two key bytes, where the record starts
          used to LEARN the table are proposed by the header's recurring byte-class shape (its
          encodings repeat even though its values change) and the table is then CONFIRMED by
          walking every block on its own. B needs no length field at all.
     Both must also show a consistent record header (relative to the records' own payload). When
     they disagree, the one explaining more repeated header structure wins and the result is
     marked ambiguous. A size table under which one "record" fills each block is rejected.
     A'/B'. If no rule fits each block on its own, records may cross blocks: block headers are
     removed, data areas joined, and length rules / size tables are walked over the whole stream,
     allowing a record fragment at the start and end of the file.
     Ties and disagreements are reported, not hidden; see docs/ENVELOPE_INFERENCE.md.
  3. Align all records and classify each leading position by how it behaves across the
     stream: constant / self-validating length / monotonic / counter / enumeration.
     The header is the contiguous prefix explained by such fields.
  4. Within each enumeration value ("group"), observe the payload: positions that pair
     records across two groups, positions whose value determines record length, EBCDIC
     text runs, and hits for any caller-supplied known text.
  5. Classify the block-header positions the same way, in block order, adding two checks
     only a block header can satisfy: value == records in block, value == bytes used.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, asdict, replace
from functools import cached_property
from pathlib import Path
from typing import Iterable, Optional

from shared.dmsii.encoding import decode_burroughs_real

DEFAULT_BLOCK_SIZE = 54000         # DASDL audit default BLOCKSIZE = 9000 words; fallback when not inferred
SMALL_FILE_BLOCK_SIZE = 5400       # fallback for a file too short to hold MIN_DATA_BLOCKS default blocks
WORD_SIZE = 6                      # [VERIFIED] 48-bit word

# Candidate block trailers: 0-3 words after the padding (DASDL audit CHECKSUM defaults to TRUE; the
# trailer's exact size and contents are not documented). Search bound, not a verified layout.
BLOCK_TRAILER_SIZES = (0, 6, 12, 18)
TRAILER_SHARE_MIN = 0.90           # share of padded blocks that must agree on a non-zero trailer size
BLOCK_CYCLE_MAX = 4                # "records" in a cycle of up to this many lengths may be block pieces

MONOTONIC_MIN = 0.98               # fraction of adjacent pairs that must be non-decreasing
COUNTER_MIN = 0.98                 # fraction of adjacent pairs that must step by exactly +1
ENUM_MAX_VALUES = 32
ENUM_MIN_TRANSITIONS = 0.30        # a discriminator changes value between most records
PAIRING_MIN = 0.95
TEXT_MIN = 0.98
MIN_RECORDS = 10
MIN_DATA_BLOCKS = 3                # fewer blocks with data than this: too little evidence to answer
MIN_BLOCK_COVERAGE = 0.95          # share of data-bearing blocks a rule must walk; the rest are reported unexplained
MIN_BLOCKS_FOR_TOLERANCE = 20      # below this many data-bearing blocks, every block must walk
UNEXPLAINED_PREVIEW_BYTES = 32     # bytes of each unexplained block shown in the result

_TEXT_PUNCTUATION = " .<(+&$*);-/,%_>?:#@'=\""


def text_bytes(encoding: str = "cp037") -> frozenset:
    """Byte values that are ordinary text in `encoding`: letters, digits, space, common punctuation."""
    out = set()
    for v in range(256):
        try:
            ch = bytes([v]).decode(encoding)
        except UnicodeDecodeError:
            continue
        if len(ch) == 1 and ((ch.isascii() and ch.isalnum()) or ch in _TEXT_PUNCTUATION):
            out.add(v)
    return frozenset(out)


# The code page text is read in (EBCDIC 037, US English, unless infer_envelope is given another) and
# its text bytes. Set for the duration of one infer_envelope call.
_TEXT = {"encoding": "cp037", "bytes": text_bytes("cp037")}


# ── Block trailer detection ──────────────────────────────────────────────────

def _padding_end(block: bytes, fill: int) -> Optional[int]:
    """Smallest trailer size after which this block's padding ends: the FILL_RUN_MIN bytes before it are
    fill and (for a non-zero size) the trailer itself is not. None when the block shows no padding."""
    for t in BLOCK_TRAILER_SIZES:
        end = len(block) - t
        if end < FILL_RUN_MIN:
            break
        if not _not_fill(block[end - FILL_RUN_MIN:end], fill) and (t == 0 or _not_fill(block[end:], fill)):
            return t
    return None


def infer_block_trailer(blocks: list[bytes], fill: int) -> tuple[int, dict]:
    """One trailer size for the whole file, like the block size: decided by the blocks that end in
    padding. Each such block votes for where its padding ends; a non-zero size is accepted only when
    at least TRAILER_SHARE_MIN of them (and at least MIN_DATA_BLOCKS) agree. Full blocks and all-fill
    blocks carry no evidence and do not vote.

    A per-block choice would cut real record bytes off full blocks whose data happens to hold a fill
    byte just before the last word, and would break the block-to-file position mapping."""
    votes = Counter(t for b in blocks if _not_fill(b, fill) and (t := _padding_end(b, fill)) is not None)
    voters = sum(votes.values())
    evidence: dict = {"padded_blocks": voters, "votes": {str(t): n for t, n in sorted(votes.items())}}
    if not voters:
        return 0, evidence
    size, count = votes.most_common(1)[0]
    evidence["share"] = round(count / voters, 3)
    if size and count >= MIN_DATA_BLOCKS and count / voters >= TRAILER_SHARE_MIN:
        return size, evidence
    return 0, evidence


def _strip_trailers(data: bytes, block_size: int, trailer: int) -> bytes:
    return b"".join(data[i:i + block_size - trailer] for i in range(0, len(data) - block_size + 1, block_size))


def _to_trimmed(pos: int, block_size: int, trailer: int) -> int:
    return (pos // block_size) * (block_size - trailer) + pos % block_size


def _from_trimmed(pos: int, block_size: int, trailer: int) -> int:
    return (pos // (block_size - trailer)) * block_size + pos % (block_size - trailer)

# ── Boundary rule ─────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class BoundaryRule:
    """How to get from one record start to the next.

    jump = int(record[len_offset : len_offset+len_width], byte_order) * scale + delta
    scale 6 covers a length stored in 48-bit words; delta len_offset+len_width covers a
    length that counts only the bytes after the length field. align > 1: after each record the next
    one starts at the next multiple of `align` (from the start of the data area); the skipped bytes
    must be fill and belong to no record.
    """
    block_header_size: int
    len_offset: int
    len_width: int
    byte_order: str          # "big" | "little"
    scale: int = 1
    delta: int = 0
    align: int = 1           # 1 or WORD_SIZE

    def jump(self, rec_start: bytes) -> int:
        raw = rec_start[self.len_offset:self.len_offset + self.len_width]
        return int.from_bytes(raw, self.byte_order) * self.scale + self.delta

    @property
    def min_record(self) -> int:
        return self.len_offset + self.len_width


def _not_fill(b: bytes, fill: int) -> bool:
    """Some byte of b differs from the fill byte."""
    return any(x != fill for x in b)


def _walk(area: bytes, rule: BoundaryRule, fill: int = 0) -> Optional[list[tuple[int, int]]]:
    """Record (start, length) spans in one block's data area, or None if the rule breaks.

    A walk is clean when it ends exactly at the end of the area or when every remaining
    byte is the fill byte (trailing padding). Any jump that is too small, or overruns, fails. A
    record that is all fill apart from its length field carries no information and is rejected: it
    is what a rule produces when it hops through padding or fill-only data by accident.
    """
    spans, pos, n = [], 0, len(area)
    content_end = len(area.rstrip(bytes([fill])))    # first byte of the trailing padding
    lo, hi = rule.len_offset, rule.len_offset + rule.len_width
    while pos < content_end:
        if pos + rule.min_record > n:
            return None
        length = rule.jump(area[pos:pos + rule.min_record])
        if length < max(1, rule.min_record) or pos + length > n:
            return None
        rec = area[pos:pos + length]
        if not _not_fill(rec[:lo], fill) and not _not_fill(rec[hi:], fill):
            return None
        spans.append((pos, length))
        pos += length
        pos = _skip_alignment(area, pos, rule, fill, content_end)
        if pos is None:
            return None
    return spans


def _skip_alignment(buf: bytes, pos: int, rule, fill: int, content_end: int) -> Optional[int]:
    """With align > 1, move pos to the next multiple of align; the skipped bytes must be fill (the rule
    claims alignment, and filler that is not fill contradicts it). None when they are not."""
    align = getattr(rule, "align", 1)
    if align <= 1 or pos >= content_end:
        return pos
    pad = (-pos) % align
    if pad and _not_fill(buf[pos:pos + pad], fill):
        return None
    return pos + pad


def _candidate_rules(max_block_header: int, max_len_offset: int) -> Iterable[BoundaryRule]:
    for bhs in range(0, max_block_header + 1):
        for off in range(0, max_len_offset + 1):
            for width in (1, 2, 4):
                for order in ("big", "little"):
                    if width == 1 and order == "little":
                        continue
                    for scale in (1, WORD_SIZE):
                        for delta in (0, off + width):
                            yield BoundaryRule(bhs, off, width, order, scale, delta)


def _evaluate_rule(blocks: list[bytes], rule: BoundaryRule, fill: int = 0, allowed: int = 0) -> Optional[dict]:
    """Walk every block under `rule`; None unless all but at most `allowed` blocks walk cleanly.

    A block that does not walk is recorded in `unexplained_blocks` and gets no records (an empty span
    list keeps every per-block consumer aligned). Blocks that are entirely fill walk trivially.

    `overshoot` is how far past the last non-fill byte the walk ended, summed over blocks. A
    clean walk always covers every non-fill byte, so the rule describing the real records ends
    nearest the true padding boundary; a rule that swallows padding into a bogus final record
    overshoots by the padding it swallowed.
    """
    total_records = total_consumed = overshoot = 0
    per_block: list[list[tuple[int, int]]] = []
    unexplained: list[int] = []
    for i, blk in enumerate(blocks):
        area = blk[rule.block_header_size:]
        spans = _walk(area, rule, fill)
        if spans is None:
            unexplained.append(i)
            if len(unexplained) > allowed:
                return None
            per_block.append([])
            continue
        per_block.append(spans)
        total_records += len(spans)
        total_consumed += sum(length for _, length in spans)
        end = spans[-1][0] + spans[-1][1] if spans else 0
        last_content_end = len(area.rstrip(bytes([fill])))
        overshoot += end - last_content_end
    return {"rule": rule, "records": total_records, "consumed": total_consumed,
            "overshoot": overshoot, "spans": per_block, "unexplained_blocks": unexplained}


def search_boundary_rules(blocks: list[bytes], *, max_block_header: int = 64,
                          max_len_offset: int = 16, probe_blocks: int = 8,
                          min_records: int = MIN_RECORDS, edge_min_records: int = MIN_RECORDS,
                          fill: int = 0, allowed_failures: int = 0) -> list[dict]:
    """All rules that walk every block cleanly, best first.

    Ranking: least overshoot past the padding boundary, then most records (a rule whose
    lengths line up at more internal boundaries has found more structure than one that
    explains a block as a single giant record). Rules tied on both describe the same record
    boundaries and are a genuine ambiguity: all are returned, and the caller reports it. Among
    them the lowest offset and then the narrowest width is listed first, as a parsimony
    preference only (extra bytes that are zero in every record add nothing).

    Cost control: a rule that splits no probe block into two or more records has found no
    internal structure — typically it has read some value that happens to equal the block's
    content length. Such rules are fully evaluated only if no structured rule passes, so a
    format that really does hold one record per block is still recoverable.

    `allowed_failures`: blocks that may fail to walk (reported as unexplained). The probe stage then
    tolerates one failing probe block, so a label block at the start of a file cannot screen out
    every rule before the full evaluation sees the rest. A rule that explains every block ranks
    above one that does not.
    """
    probe = blocks[:probe_blocks]
    probe_allowed = min(allowed_failures, 1)
    structured, unstructured = [], []

    def probe_walks(rule):
        spans = [_walk(blk[rule.block_header_size:], rule, fill) for blk in probe]
        walked = [s for s in spans if s is not None]
        return walked if walked and len(spans) - len(walked) <= probe_allowed else None

    for rule in _candidate_rules(max_block_header, max_len_offset):
        walked = probe_walks(rule)
        if walked is None:
            # Records padded to 6-byte words leave fill between them, which breaks the contiguous walk.
            # Tried only when the contiguous walk fails, so an aligned twin of a rule that already walks
            # (all records multiples of 6) never appears as a separate, identical answer.
            rule = replace(rule, align=WORD_SIZE)
            walked = probe_walks(rule)
            if walked is None:
                continue
        (structured if any(len(s) >= 2 for s in walked) else unstructured).append(rule)

    passing = []
    for pool, is_structured in ((structured, True), (unstructured, False)):
        for rule in pool:
            result = _evaluate_rule(blocks, rule, fill, allowed_failures)
            if result and result["records"] >= min_records:
                result["structured"] = is_structured
                passing.append(result)
        if passing:
            break
    for r in passing:
        r["edge_penalty"] = _first_record_penalty(blocks, r["rule"].block_header_size, r["spans"],
                                                  min_records=edge_min_records)
    # edge_penalty before overshoot: when records end in fill-byte filler, a rule that shifts every
    # boundary earlier ends each block inside the filler and so has LESS overshoot than the true rule.
    # What gives it away is the first record of each block, which then begins with block-header bytes.
    # A rule shifted LATER runs each block's last record into the padding: overshoot catches that.
    # If fill bytes sit on both sides of every boundary (filler AND a block header ending in fill, or a
    # header starting with fill-valued bytes), a run of them can be split anywhere and the data cannot
    # decide; the caller reports the shifted alternative as an ambiguity rather than settling it.
    passing.sort(key=lambda r: (len(r["unexplained_blocks"]), r["edge_penalty"], r["overshoot"], -r["records"],
                                r["rule"].len_offset, r["rule"].len_width, r["rule"].scale, r["rule"].delta,
                                r["rule"].align))
    return passing


def _fill_shift(blocks: list[bytes], a: list[list[tuple[int, int]]], abhs: int,
                b: list[list[tuple[int, int]]], bbhs: int, fill: int = 0) -> bool:
    """Same records, every boundary moved by one constant number of bytes, and the moved bytes are
    the fill byte at every boundary: the two segmentations then fit the data equally well."""
    starts_a = [(i, abhs + s) for i, blk in enumerate(a) for s, _ in blk]
    starts_b = [(i, bbhs + s) for i, blk in enumerate(b) for s, _ in blk]
    if len(starts_a) != len(starts_b) or not starts_a:
        return False
    shifts = {(x - y) for (_, x), (_, y) in zip(starts_a, starts_b)}
    if len(shifts) != 1 or shifts == {0}:
        return False
    for (i, x), (_, y) in zip(starts_a, starts_b):
        if _not_fill(blocks[i][min(x, y):max(x, y)], fill):
            return False
    return True


def _first_record_penalty(blocks: list[bytes], bhs: int, spans: list[list[tuple[int, int]]],
                          min_records: int = MIN_RECORDS) -> int:
    """Leading positions where records that are not first in their block almost always share one
    value but first-in-block records mostly do not. A true rule's first record in a block is an
    ordinary record; a misplaced block-header boundary makes it begin with block-header bytes.
    `min_records` first-in-block and other records are needed; small samples pass a lower number,
    which makes this a weaker (ranking-only) signal."""
    first, other = [], []
    for blk, s in zip(blocks, spans):
        area = blk[bhs:]
        for i, (a, n) in enumerate(s):
            (first if i == 0 else other).append(area[a:a + n])
    if not first or len(first) < min(min_records, len(blocks)) or len(other) < min_records:
        return 0
    penalty = 0
    for q in range(min(16, min(len(r) for r in first + other))):
        mode, count = Counter(r[q] for r in other).most_common(1)[0]
        if count >= EDGE_MODE_SHARE * len(other) and sum(r[q] == mode for r in first) < 0.5 * len(first):
            penalty += 1
    return penalty


# ── Strategy A': length field over a stream whose records may cross blocks ────
#
# With block headers stripped and data areas joined, the "ends exactly at the padding" test
# applies once per file instead of once per block, which is far too weak on its own: almost
# any 1-byte rule walks random payload. So a spanning walk is accepted only if its records
# also share a consistent header (some non-length leading position takes few values), and
# record starts are PROPOSED by recurring header shapes before any walk is attempted.

HEADER_MIN_STRUCTURED = 1          # non-length leading positions that must take few values
PAYLOAD_BASELINE_MIN = 4           # distinct payload values below which the payload is no reference
WHOLE_BLOCK_SHARE = 0.90           # one "record" this large a share of its block is the block itself
PADDING_SLACK = 8                  # trailing fill bytes a block's last record may exceed other records by
LAST_RECORD_FILL_SHARE_MAX = 0.5   # with nothing to compare: a last record this much trailing fill swallowed padding
EDGE_MODE_SHARE = 0.90             # a leading position this uniform among non-first records is header
SHIFTED_ALTERNATIVES_MAX = 16
ENTROPY_TIE_BITS = 1.0             # alignments this close in prefix information are reported as a tie


def _join(data: bytes, block_size: Optional[int], bhs: int) -> bytes:
    if not block_size or bhs == 0:
        return data
    return b"".join(data[i + bhs:i + block_size] for i in range(0, len(data), block_size))


def _to_abs(pos: int, block_size: Optional[int], bhs: int) -> int:
    if not block_size or bhs == 0:
        return pos
    area = block_size - bhs
    return (pos // area) * block_size + bhs + pos % area


def _to_stream(abs_pos: int, block_size: Optional[int], bhs: int) -> int:
    if not block_size or bhs == 0:
        return abs_pos
    return (abs_pos // block_size) * (block_size - bhs) + abs_pos % block_size - bhs


def _walk_span(stream: bytes, rule: BoundaryRule, start: int,
               fill: int = 0) -> Optional[tuple[list[tuple[int, int]], int]]:
    """Strict walk from `start` to the end of the stream: (spans, trailing fragment bytes) or None.

    Every jump must be valid and no record may be all fill apart from its length field. The walk
    must end exactly where the final fill padding starts, or with one last record whose header
    is present but whose length runs past the end of the file (it continues in the next file).
    """
    spans, pos, n = [], start, len(stream)
    content_end = len(stream.rstrip(bytes([fill])))
    lo, hi = rule.len_offset, rule.len_offset + rule.len_width
    while pos < content_end:
        if pos + rule.min_record > n:
            return None
        length = rule.jump(stream[pos:pos + rule.min_record])
        if length < max(1, rule.min_record):
            return None
        if pos + length > n:
            return (spans, n - pos) if content_end == n else None
        rec = stream[pos:pos + length]
        if not _not_fill(rec[:lo], fill) and not _not_fill(rec[hi:], fill):
            return None
        spans.append((pos, length))
        pos += length
        pos = _skip_alignment(stream, pos, rule, fill, content_end)
        if pos is None:
            return None
    return spans, 0


CHAIN_PROBE_BLOCKS = 2
CHAIN_MAX_RULES = 60
CHAIN_TIE_CAP = 150


def _chain_candidates(blocks: list[bytes], max_len_offset: int, fill: int = 0) -> list[tuple]:
    """(score, rule with block_header_size 0, raw start positions in block 0), best first.

    For each length rule, the longest chain of valid jumps that stays inside a raw block. The
    true rule chains through every record in the block whatever the payload looks like. A rule
    that reads payload as a length either breaks quickly or, if almost every byte is a valid
    jump (a 1-byte rule over text), chains from almost everywhere; the score discounts by the
    share of positions that chain to the block end, so only selective long chains rank high.
    Needs neither the block-header size nor where the first record starts.
    """
    probe = blocks[:CHAIN_PROBE_BLOCKS]
    out = []
    for proto in _candidate_rules(0, max_len_offset):
        off, w, order, scale, delta = proto.len_offset, proto.len_width, proto.byte_order, proto.scale, proto.delta
        floor = max(1, proto.min_record)
        score, starts0 = 0.0, []
        for bi, blk in enumerate(probe):
            n = len(blk)
            chain = [0] * (n + 1)
            for x in range(n - proto.min_record, -1, -1):
                j = int.from_bytes(blk[x + off:x + off + w], order) * scale + delta
                if j < floor or not (_not_fill(blk[x:x + off], fill) or _not_fill(blk[x + off + w:x + j], fill)):
                    continue                    # same rejection as the walk: an all-fill "record"
                chain[x] = 1 + chain[x + j] if x + j < n else 1
            best = max(chain)
            reach = sum(1 for c in chain if c >= 3) / n
            score += best * (1.0 - reach)
            if bi == 0 and best:
                starts0 = [x for x in range(n) if chain[x] >= best - 1][:32]
        if score >= MIN_RECORDS:
            out.append((score, proto, starts0))
    out.sort(key=lambda c: -c[0])
    if len(out) <= CHAIN_MAX_RULES:
        return out
    # Equivalent descriptions of one length field (a 1-byte length inside zero bytes read as 2 or 4
    # bytes, or from a neighbouring offset) score exactly alike; a plain cut could keep some and drop
    # the true one, so every rule tied with the last one kept goes through.
    floor_score = out[CHAIN_MAX_RULES - 1][0]
    return [c for c in out if c[0] >= floor_score][:CHAIN_TIE_CAP]


def _payload_distinct(recs: list[bytes], fill: int = 0) -> Optional[int]:
    """Distinct values among payload bytes, sampled to the same count as there are records: what a
    payload position looks like, for comparison with header positions. Payload = the middle third of
    each record, beyond the 16-byte header window. None when too few records are long enough to have
    any (e.g. header-only control records): then there is no payload to compare against.

    Each record's trailing fill bytes are left out first. A rule that ends records inside the block
    padding would otherwise get a padding-filled, near-constant baseline and fall back to the weaker
    absolute test; real sparse payloads keep their empty middles and are unaffected."""
    n = len(recs)
    bodies = [r.rstrip(bytes([fill])) for r in recs]
    background = [b for r in bodies for b in r[max(16, len(r) // 3):2 * len(r) // 3]]
    if sum(1 for r in bodies if 2 * len(r) // 3 > max(16, len(r) // 3)) < MIN_RECORDS:
        return None
    step = max(1, len(background) // n)
    return max(1, len(set(background[::step][:n])))


def _header_like(recs: list[bytes], q: int, d_bg: Optional[int], *, more_counts: bool = True) -> bool:
    """Position q differs from payload by at least a factor of two in distinct values: fewer for a
    type byte or constant, more for a counter or timestamp among text. Without a payload baseline,
    an absolute test: few values, scaled to the record count.

    "More" is not evidence that records were cut correctly: cutting at arbitrary points mixes
    header bytes into text columns, which also raises the count. Acceptance uses fewer only."""
    d = len({r[q] for r in recs})
    if d_bg is None:
        return d <= min(ENUM_MAX_VALUES, len(recs) // 4)
    return d * 2 <= d_bg or (more_counts and d >= 2 * d_bg)


def _baseline(recs: list[bytes], fill: int = 0) -> Optional[int]:
    """The payload baseline, or None when there is none to compare against: too few long records, or
    a payload too uniform (e.g. zero- or space-filled fields) to be a reference."""
    d_bg = _payload_distinct(recs, fill)
    return None if d_bg is not None and d_bg < PAYLOAD_BASELINE_MIN else d_bg


def _behaviour_positions(records: list[bytes], prefix: int, lo: int, hi: int) -> set[int]:
    """Leading positions (outside the length field [lo, hi)) that behave like header fields whatever
    the payload looks like: an enum (2..n/4 values that keep changing; with few records any byte has
    few values, which says nothing), or a monotonic/counter field of width 1, 2 or 4."""
    limit = min(ENUM_MAX_VALUES, len(records) // 4)
    out: set[int] = set()
    for p in range(prefix):
        if lo <= p < hi:
            continue
        col = [r[p] for r in records]
        distinct = len(set(col))
        changes = sum(a != b for a, b in zip(col, col[1:])) / max(1, len(col) - 1)
        if 2 <= distinct <= limit and changes >= ENUM_MIN_TRANSITIONS:
            out.add(p)
            continue
        for width in (4, 2, 1):
            if p + width <= prefix and not any(lo <= q < hi for q in range(p, p + width)) \
                    and _quick_monotonic(records, p, width):
                out.update(range(p, p + width))
                break
    return out


def _quick_monotonic(records: list[bytes], offset: int, width: int) -> bool:
    """Non-decreasing in at least MONOTONIC_MIN of steps, and increasing at least once, read as a big- or
    little-endian number. Stops at the first decrease too many, so payload columns fail in a few steps
    (this runs inside the acceptance gate for every candidate walk). The 48-bit Unisys float is not
    tried here: for positive values its big-endian bytes increase with it."""
    budget = int((1 - MONOTONIC_MIN) * (len(records) - 1))
    for order in ("big", "little"):
        prev, drops, rose = None, 0, False
        for r in records:
            v = int.from_bytes(r[offset:offset + width], order)
            if prev is not None:
                if v < prev:
                    drops += 1
                    if drops > budget:
                        break
                elif v > prev:
                    rose = True
            prev = v
        else:
            if rose:
                return True
    return False


def _block_records(blocks: list[bytes], bhs: int, spans: list[list[tuple[int, int]]]) -> tuple[list[bytes], list[bytes]]:
    """(all records, records that are not first in their block) for a per-block segmentation."""
    recs, non_first = [], []
    for blk, s in zip(blocks, spans):
        area = blk[bhs:]
        for i, (a, n) in enumerate(s):
            recs.append(area[a:a + n])
            if i:
                non_first.append(area[a:a + n])
    return recs, non_first


def _header_consistent(records: list[bytes], rule, non_first: Optional[list[bytes]] = None,
                       fill: int = 0) -> bool:
    """Some non-length leading position behaves like a header field.

    Mainly relative to the records' own payload, not an absolute "few values": text bytes always take
    few values, so an absolute test passes any walk that hops through text. A walk with wrong
    boundaries cuts records at arbitrary points, so every leading position looks like payload.
    A position also qualifies if it behaves as a counter, monotonic quantity or enum, because the
    relative test cannot succeed when the payload is itself nearly uniform (sparse images); for the
    same reason a degenerate baseline falls back to the absolute test.

    Behaviour is judged on `non_first` (records that are not first in their block) when given: a
    per-block rule whose records start inside the block header would otherwise borrow the block
    header's counter as "header behaviour". With fewer than MIN_RECORDS such records, behaviour is not
    used at all (prefer refusing). Spanning walks pass None: a block's first record is not special there.
    """
    d_bg = _baseline(records, fill)
    prefix = min(min(len(r) for r in records), 16)
    lo, hi = rule.len_offset, rule.len_offset + rule.len_width
    evidence = sum(1 for p in range(prefix)
                   if not lo <= p < hi and _header_like(records, p, d_bg, more_counts=False))
    if evidence >= HEADER_MIN_STRUCTURED:
        return True
    judged = records if non_first is None else non_first
    if len(judged) < MIN_RECORDS:
        return False
    prefix = min(prefix, min(len(r) for r in judged))
    return len(_behaviour_positions(judged, prefix, lo, hi)) >= HEADER_MIN_STRUCTURED


def search_spanning_rules(data: bytes, block_size: Optional[int], *, max_block_header: int = 64,
                          max_len_offset: int = 16, fill: int = 0) -> list[dict]:
    """Length rules that walk the whole file as one stream of records, best first.

    Records may cross block boundaries; block headers (size 0..max_block_header, 0 meaning
    none) are stripped before walking, and the first record may start part-way into the file.
    Proposals come from `_chain_candidates`; acceptance needs the strict walk AND a consistent
    record header.
    """
    chunk = block_size or DEFAULT_BLOCK_SIZE
    blocks = [data[i:i + chunk] for i in range(0, len(data), chunk)]
    proposals = [(proto, starts0) for _, proto, starts0 in _chain_candidates(blocks, max_len_offset, fill)]
    return _confirm_spanning(data, block_size, max_block_header, proposals, fill)


def _better_spanning_table(data: bytes, block_size: Optional[int], max_block_header: int,
                           table_candidates: list[dict], fill: int = 0) -> list[dict]:
    """Spanning size tables, but only if they explain more records than the best per-block table."""
    found = search_spanning_table_rules(data, block_size, max_block_header=max_block_header, fill=fill)
    if found and (not table_candidates or found[0]["records"] > table_candidates[0]["records"]):
        return found
    return []


def _block_cycle(spans: list) -> Optional[int]:
    """Period P (at least the smallest candidate block size) when the "records" look like pieces of
    fixed-size blocks: at most BLOCK_CYCLE_MAX lengths cover 90% of them, and 90% of record starts recur
    exactly P bytes later (e.g. 5 + 5395 = a 5400-byte block read with the wrong block size). None
    otherwise. A uniform workload can look the same, so this is a hint to retry, not a rejection."""
    if len(spans) < 8:
        return None
    lengths = Counter(n for _, n in spans[:-1])          # the last may be cut by the end of the file
    if sum(c for _, c in lengths.most_common(BLOCK_CYCLE_MAX)) < 0.9 * (len(spans) - 1):
        return None
    floor = min(_block_size_candidates())
    if len(lengths) == 1:
        (n, _), = lengths.items()
        return n if n >= floor else None
    starts = [s for s, _ in spans]
    diffs = Counter(starts[i + m] - starts[i] for m in range(1, BLOCK_CYCLE_MAX + 1) for i in range(len(starts) - m))
    period = next((d for d, _ in diffs.most_common() if d >= floor), None)
    if period is None:
        return None
    present = set(starts)
    eligible = [s for s in starts if s + period <= starts[-1]]
    hits = sum(1 for s in eligible if s + period in present)
    return period if eligible and hits >= 0.9 * len(eligible) else None


def _header_start(recs: list[bytes], prefix: int, rule, fill: int = 0) -> int:
    """First leading position that does not look like payload.

    Payload baseline: bytes from the middle third of each record, sampled to the same count as
    there are records. A position looks like payload when its number of distinct values is within
    a factor of two of the baseline's. Header positions differ either way: a type byte or constant
    takes far fewer values; a counter or timestamp takes far more than text does. A walk shifted
    k bytes early starts every record with k bytes of the previous record's payload, so its header
    starts at k. A degenerate baseline falls back to the absolute test, as in `_header_consistent`.
    """
    d_bg = _baseline(recs, fill)
    starts = [rule.len_offset] if rule.len_width else []
    for q in range(prefix):
        if _header_like(recs, q, d_bg):
            starts.append(q)
            break
    return min(starts) if starts else prefix


def _entropy(values: list[int]) -> float:
    n = len(values)
    return -sum(c / n * math.log2(c / n) for c in Counter(values).values())


def _trailing_fill(b: bytes, fill: int = 0) -> int:
    return len(b) - len(b.rstrip(bytes([fill])))


def _swallows_padding(blocks: list[bytes], bhs: int, spans: list[list[tuple[int, int]]], fill: int = 0) -> bool:
    """The last record of each block ends in far more fill bytes than records that are not last.

    A block walk is accepted once its last jump lands anywhere in the padding, which in sparse
    blocks admits almost any large jump. The true last record ends like every other record (fill
    in its own fields included); a wrong rule's last record has swallowed padding. With too
    few records that are not last to compare against, fall back to a direct test: the typical last
    record is mostly trailing fill (at least LAST_RECORD_FILL_SHARE_MAX of its length).
    """
    last, interior, last_share = [], [], []
    for blk, s in zip(blocks, spans):
        area = blk[bhs:]
        for i, (a, n) in enumerate(s):
            t = _trailing_fill(area[a:a + n], fill)
            if i == len(s) - 1:
                last.append(t)
                last_share.append(t / n)
            else:
                interior.append(t)
    if not last:
        return False
    if len(interior) < MIN_RECORDS:
        last_share.sort()
        return last_share[len(last_share) // 2] >= LAST_RECORD_FILL_SHARE_MAX
    interior.sort(); last.sort()
    typical = interior[int(0.9 * (len(interior) - 1))]
    return last[len(last) // 2] > 2 * typical + PADDING_SLACK


def _one_record_per_block(spans: list[list[tuple[int, int]]], area: int) -> bool:
    """In most blocks a single "record" covers nearly the whole data area. Counting records is not
    enough: a table can add 1-byte "records" taken from block-header bytes. The share is of the area,
    padding included, so a sparsely filled block holding one ordinary record is not mistaken for it."""
    whole = sum(1 for s in spans if s and max(n for _, n in s) >= WHOLE_BLOCK_SHARE * area)
    return whole * 2 > len(spans)


def _rule_cost(rule) -> tuple:
    """Parsimony order among otherwise equal rules: lowest offsets, narrowest, fewest table facts."""
    if isinstance(rule, SizeTableRule):
        return (rule.leaves(), rule.key1, rule.key2 if rule.key2 is not None else -1)
    return (rule.len_offset, rule.len_width, rule.scale, rule.delta, rule.align)


def _confirm_spanning(data: bytes, block_size: Optional[int], max_block_header: int,
                      proposals: list[tuple], fill: int = 0) -> list[dict]:
    """Walk each proposed rule (BoundaryRule or SizeTableRule, proposed with block_header_size 0)
    over the joined stream for every block-header size and proposed start; keep and rank the
    walks that are exact and have a consistent record header."""
    header_sizes = range(max_block_header + 1) if block_size else (0,)
    passing = []
    for bhs in header_sizes:                       # join once per header size, then walk every rule
        if block_size and bhs >= block_size:
            break
        stream = _join(data, block_size, bhs)
        for proto, starts0 in proposals:
            rule = replace(proto, block_header_size=bhs)
            for lead in sorted({0} | {x - bhs for x in starts0 if x >= bhs}):
                walked = _walk_span(stream, rule, lead, fill)
                if not walked or len(walked[0]) < MIN_RECORDS:
                    continue
                spans, trailing = walked
                longest = max(n for _, n in spans)
                if lead >= longest or trailing >= longest:
                    continue                  # a fragment is part of ONE record, not several
                if longest * MIN_RECORDS > len(stream):
                    continue                  # a few giant "records" explain nothing
                records = [stream[a:a + n] for a, n in spans]
                if not _header_consistent(records, rule, fill=fill):
                    continue
                end = spans[-1][0] + spans[-1][1]
                overshoot = 0 if trailing else max(0, end - len(stream.rstrip(bytes([fill]))))
                passing.append({"rule": rule, "lead": lead, "trailing": trailing, "overshoot": overshoot,
                                "records": len(spans), "spans": spans, "_recs": records})
    # A walk shifted by k bytes can tile just as well. Shifted later, it loses header bytes from
    # the front (fewer structured positions). Shifted earlier, every record begins with k bytes of
    # the previous record's payload, so its structure starts at k instead of 0 (header_start).
    for p in passing:
        recs, rule = p.pop("_recs"), p["rule"]
        limit = min(ENUM_MAX_VALUES, len(recs) // 4)
        prefix = min(min(len(r) for r in recs), 16)
        claimed = {q: "length" for q in range(rule.len_offset, rule.len_offset + rule.len_width)}
        fields = _profile_prefix(recs, prefix, claimed=claimed)
        p["header_start"] = _header_start(recs, prefix, rule, fill)
        p["structured_positions"] = sum(1 for q in range(prefix) if len({r[q] for r in recs}) <= limit)
        p["neighbour_penalty"] = _neighbour_penalty(recs, fields, prefix)
        p["prefix_entropy"] = round(sum(_entropy([r[q] for r in recs]) for q in range(prefix)), 2)
    # header_start ranks before record count: an early shift can gain one "record" by coincidence
    # (when the trailing fragment plus the shift equals the next record's length).
    # Overshoot (how far the walk runs into the final fill padding) separates a later shift when
    # payload bytes look like header bytes, as text does; it is 0 for the true walk unless the last
    # record itself ends in zeros.
    # prefix_entropy (bits of information in the first 16 bytes) separates shifts when payload bytes
    # are few-valued like header bytes (text): the true alignment holds the whole low-information
    # header in that window. It ranks after header_start, because for zero-heavy payloads a shift
    # that pulls zeros into the window would have lower entropy.
    passing.sort(key=lambda r: (r["header_start"], r["overshoot"], -r["records"], r["prefix_entropy"],
                                -r["structured_positions"], r["neighbour_penalty"], r["lead"], r["rule"].block_header_size,
                                _rule_cost(r["rule"])))
    return passing


# ── Strategy B: size table (for formats with no length field) ─────────────────
#
# Hypothesis: a record's length is decided by the value of one key byte (or two) at fixed
# offsets — "records of kind X are N bytes". If so, a table key -> length can be walked
# across every block exactly like a length field, and is self-validating in the same way.
#
# The table has to be learned without knowing where records start. Record starts are first
# PROPOSED by a recurring byte-class shape (the header's encodings repeat even though its
# values change), then the table learned from those proposals is CONFIRMED by walking all
# blocks with it alone. Shape hits that were false positives never make it into the walk,
# and a table learned from bad proposals fails the walk and is discarded.

_CLASS_TABLE = bytes(
    ord("Z") if b == 0 else ord("L") if b < 0x20 else ord("T") if b in _TEXT["bytes"] else ord("H")
    for b in range(256)
)
SHAPE_K = (8, 7, 6, 5, 4)
SHAPE_MAX_ANCHORS = 16
SHAPE_MAX_OFFSET = 12
TABLE_MIN_CONSISTENCY = 0.90
SINGLETON_MAX = 0.10               # a size table may not rest mainly on one-record groups


@dataclass(frozen=True)
class SizeTableRule:
    """Record length = table[byte at key1] or, where that is not decisive, table[key1][byte at key2]."""
    block_header_size: int
    key1: int
    key2: Optional[int]
    table: tuple          # ((v1, length | ((v2, length), ...)), ...) — frozen for hashing

    @property
    def min_record(self) -> int:
        return max(self.key1, self.key2 if self.key2 is not None else 0) + 1

    def leaves(self) -> int:
        """Number of (key -> length) facts the table asserts: its description length."""
        return sum(len(e) if isinstance(e, tuple) else 1 for _, e in self.table)

    def lookup(self) -> dict:
        return {v1: (dict(entry) if isinstance(entry, tuple) else entry) for v1, entry in self.table}

    # The same interface as BoundaryRule, so `_walk_span` can walk a table across blocks. There is
    # no length field, so the all-zero check covers the whole record.
    len_offset = 0
    len_width = 0

    @cached_property
    def _lookup(self) -> dict:
        return self.lookup()

    def jump(self, rec_start: bytes) -> int:
        entry = self._lookup.get(rec_start[self.key1])
        if isinstance(entry, dict):
            entry = entry.get(rec_start[self.key2])
        return entry or 0

    def as_json(self) -> dict:
        tbl = {f"{v1:02X}": ({f"{v2:02X}": n for v2, n in e.items()} if isinstance(e, dict) else e)
               for v1, e in self.lookup().items()}
        return {"strategy": "size_table", "block_header_size": self.block_header_size,
                "key_offsets": [self.key1] + ([self.key2] if self.key2 is not None else []), "table": tbl}


def _class_string(blk: bytes) -> str:
    return blk.translate(_CLASS_TABLE).decode("ascii")


def _mine_anchors(class_strings: list[str], min_count: int, fill: int = 0) -> list[str]:
    """Byte-class k-grams that recur far more often than chance, longest first.

    Ranking by raw count would be dominated by whatever the payload is made of (random bytes
    are mostly 'H', text is 'T'). A header shape instead stands out by LIFT: how many times
    more often it occurs than the independent-class model predicts. The trailing run of the fill
    byte's class (the padding) is stripped first so it cannot pose as a shape.
    """
    content = [s.rstrip(chr(_CLASS_TABLE[fill])) for s in class_strings]
    total = sum(len(s) for s in content)
    if not total:
        return []
    freq = Counter("".join(content))
    p = {c: n / total for c, n in freq.items()}
    out = []
    for k in SHAPE_K:
        counts: Counter = Counter()
        for s in content:
            for i in range(len(s) - k + 1):
                counts[s[i:i + k]] += 1
        scored = []
        for pat, c in counts.items():
            if c < min_count:
                continue
            expected = total
            for ch in pat:
                expected *= p.get(ch, 0.0)
            scored.append((c / expected if expected > 0 else float("inf"), c, pat))
        scored.sort(reverse=True)
        out.extend(pat for _, _, pat in scored[:SHAPE_MAX_ANCHORS])
    return out


def _proposed_starts(class_strings: list[str], pattern: str, offset: int) -> list[list[int]]:
    """Per block: positions where `pattern` occurs, shifted back by `offset` (the shape's
    position inside the header). Overlapping hits are all kept; the walk decides later."""
    out = []
    for s in class_strings:
        starts, i = [], s.find(pattern)
        while i >= 0:
            if i - offset >= 0:
                starts.append(i - offset)
            i = s.find(pattern, i + 1)
        out.append(starts)
    return out


def _learn_size_table(records: list[bytes], max_key: int = 32) -> Optional[tuple[int, Optional[int], tuple]]:
    """Find key offset(s) under which record length is (nearly) a function of the key bytes.

    Prefers a single key byte; falls back to a second byte for key values whose lengths
    the first byte alone does not decide. Returns (key1, key2, frozen table) or None.

    Anti-overfitting: a key whose groups are mostly singletons "explains" any lengths at
    all (each record is its own rule), so tables where more than SINGLETON_MAX of records
    sit in one-member groups are rejected.
    """
    limit = min(min(len(r) for r in records), max_key)
    n = len(records)
    for key1 in range(limit):
        by_v1: dict[int, Counter] = defaultdict(Counter)
        members: dict[int, list[bytes]] = defaultdict(list)
        for r in records:
            by_v1[r[key1]][len(r)] += 1
            members[r[key1]].append(r)
        singles = sum(1 for c in by_v1.values() if sum(c.values()) == 1)
        if singles > SINGLETON_MAX * n:
            continue
        undecided = [v for v, c in by_v1.items() if c.most_common(1)[0][1] < TABLE_MIN_CONSISTENCY * sum(c.values())]
        if not undecided:
            table = tuple(sorted((v, c.most_common(1)[0][0]) for v, c in by_v1.items()))
            return key1, None, table
        for key2 in range(limit):
            if key2 == key1:
                continue
            table_entries = []
            ok = True
            sub_singles = 0
            for v1, c in sorted(by_v1.items()):
                if v1 not in undecided:
                    table_entries.append((v1, c.most_common(1)[0][0]))
                    continue
                sub: dict[int, Counter] = defaultdict(Counter)
                for r in members[v1]:
                    sub[r[key2]][len(r)] += 1
                sub_singles += sum(1 for cc in sub.values() if sum(cc.values()) == 1)
                if any(cc.most_common(1)[0][1] < TABLE_MIN_CONSISTENCY * sum(cc.values()) for cc in sub.values()):
                    ok = False
                    break
                table_entries.append((v1, tuple(sorted((v2, cc.most_common(1)[0][0]) for v2, cc in sub.items()))))
            if ok and sub_singles <= SINGLETON_MAX * n:
                return key1, key2, tuple(table_entries)
    return None


def _walk_table(area: bytes, rule: SizeTableRule, lookup: dict, fill: int = 0) -> Optional[list[tuple[int, int]]]:
    spans, pos, n = [], 0, len(area)
    content_end = len(area.rstrip(bytes([fill])))
    while pos < content_end:
        if pos + rule.min_record > n:
            return None
        entry = lookup.get(area[pos + rule.key1])
        if isinstance(entry, dict):
            entry = entry.get(area[pos + rule.key2])
        if entry is None or entry < rule.min_record or pos + entry > n:
            return None
        if not _not_fill(area[pos:pos + entry], fill):
            return None
        spans.append((pos, entry))
        pos += entry
    return spans


def _evaluate_table_rule(blocks: list[bytes], rule: SizeTableRule, fill: int = 0, allowed: int = 0) -> Optional[dict]:
    """Like `_evaluate_rule` for a size table: at most `allowed` blocks may fail to walk."""
    lookup = rule.lookup()
    total_records = total_consumed = overshoot = 0
    per_block = []
    unexplained: list[int] = []
    for i, blk in enumerate(blocks):
        area = blk[rule.block_header_size:]
        spans = _walk_table(area, rule, lookup, fill)
        if spans is None:
            unexplained.append(i)
            if len(unexplained) > allowed:
                return None
            per_block.append([])
            continue
        per_block.append(spans)
        total_records += len(spans)
        total_consumed += sum(length for _, length in spans)
        end = spans[-1][0] + spans[-1][1] if spans else 0
        overshoot += end - len(area.rstrip(bytes([fill])))
    return {"rule": rule, "records": total_records, "consumed": total_consumed,
            "overshoot": overshoot, "spans": per_block, "unexplained_blocks": unexplained}


def _structure_score(blocks: list[bytes], bhs: int, spans: list[list[tuple[int, int]]]) -> tuple[int, int, int]:
    """(records x structured positions, structured positions, neighbour penalty).

    Structured positions: over the first 16 bytes of the aligned records, those that are
    constant, few-valued, or monotonic. Merging real records halves the record count while
    keeping the structure; splitting them keeps the count but misaligns the header so the
    structure vanishes. Only the true cut maximises the product. Contiguity is NOT required:
    a rarely-changing byte (e.g. the high byte of a length) must still count.

    Neighbour penalty: a segmentation shifted by a few bytes can be perfectly self-consistent
    (it learns a slightly shorter length for the last record of every block) and equally
    structured. What gives it away is that each segment then carries bytes that belong to
    its neighbour — its leading bytes are decided by the PREVIOUS segment's kind, or its
    trailing bytes by the NEXT segment's. A record's own bytes depend only on its own kind,
    so every such position counts against the segmentation.
    """
    records = [blk[bhs:][a:a + n] for blk, s in zip(blocks, spans) for a, n in s]
    if not records:
        return 0, 0, 0
    prefix = min(min(len(r) for r in records), 16)
    fields = _profile_prefix(records, prefix, claimed={})
    structured = sum(f["width"] for f in fields
                     if f["kind"] != "varies" or f.get("distinct", 256) <= ENUM_MAX_VALUES)
    return len(records) * structured, structured, _neighbour_penalty(records, fields, prefix)


def _determinacy(values: list[int], kinds: list[int]) -> float:
    """Fraction of records whose value is the modal value for their kind."""
    by_kind: dict[int, Counter] = defaultdict(Counter)
    for v, k in zip(values, kinds):
        by_kind[k][v] += 1
    return sum(c.most_common(1)[0][1] for c in by_kind.values()) / len(values)


def _neighbour_penalty(records: list[bytes], fields: list[dict], prefix: int, edge: int = 4) -> int:
    """Count of edge positions better explained by a neighbouring segment than by this one.

    Record LENGTH stands in for record kind: it needs no discriminator (which a wrongly cut
    segmentation would itself get wrong) and it is fixed by the segmentation under test.
    """
    if len(records) < 3:
        return 0
    kinds = [len(r) for r in records]
    prev_kinds = [kinds[-1]] + kinds[:-1]
    next_kinds = kinds[1:] + [kinds[0]]
    min_len = min(kinds)
    penalty = 0
    for p in range(min(edge, min_len)):
        col = [r[p] for r in records]
        if _determinacy(col, prev_kinds) > _determinacy(col, kinds) + 0.10:
            penalty += 1
    for q in range(1, min(edge, min_len) + 1):
        col = [r[-q] for r in records]
        if _determinacy(col, next_kinds) > _determinacy(col, kinds) + 0.10:
            penalty += 1
    return penalty


def _edge_split_penalty(rule: SizeTableRule, blocks: list[bytes], spans: list[list[tuple[int, int]]]) -> int:
    """Number of record kinds whose length differs only for the last record of a block.

    A segmentation shifted by s bytes can still tile every block: it treats the first s bytes
    of records as block header and makes the final record of each block s bytes short. To
    walk, it must then give that final record a length of its own, which it does by splitting
    its kind on a second key byte that happens to differ there. A real record kind has one
    length wherever it appears, so a kind whose only length exception is "last in block" is
    the signature of a misplaced boundary.
    """
    if rule.key2 is None:
        return 0
    edge_use: dict[tuple, set] = defaultdict(set)      # (v1, v2) -> {"edge", "interior"}
    for blk, s in zip(blocks, spans):
        area = blk[rule.block_header_size:]
        for i, (a, _) in enumerate(s):
            leaf = (area[a + rule.key1], area[a + rule.key2])
            edge_use[leaf].add("edge" if i == len(s) - 1 else "interior")
    penalty = 0
    for v1, entry in rule.table:
        if not isinstance(entry, tuple):
            continue
        sub = dict(entry)
        edge_only = {v2 for v2 in sub if edge_use.get((v1, v2)) == {"edge"}}
        interior = {v2 for v2 in sub if "interior" in edge_use.get((v1, v2), set())}
        if edge_only and interior and any(sub[e] != sub[i] for e in edge_only for i in interior):
            penalty += 1
    return penalty


def search_size_table_rules(blocks: list[bytes], *, mine_blocks: int = 100, fill: int = 0,
                            allowed_failures: int = 0) -> list[dict]:
    """Size-table rules that walk every block cleanly, best first (see Strategy B above).

    Anchors are mined from the first `mine_blocks` blocks; every candidate table is then
    confirmed against ALL blocks by the walk alone, with no further use of the anchors.

    Ranking: least overshoot, then most data explained as repeated header structure
    (`_structure_score`), then the fewest key->length facts. Record count alone would favour
    over-segmentation and table size alone would favour under-segmentation; the structure
    score penalises both.
    """
    class_strings = [_class_string(b) for b in blocks]
    anchors = _mine_anchors(class_strings[:mine_blocks], MIN_RECORDS, fill)
    seen: set = set()
    passing = []
    for pattern in anchors:
        for offset in range(SHAPE_MAX_OFFSET + 1):
            starts = _proposed_starts(class_strings[:mine_blocks], pattern, offset)
            firsts = Counter(s[0] for s in starts if s)
            if not firsts:
                continue
            bhs, agree = firsts.most_common(1)[0]
            if agree < 0.8 * sum(firsts.values()):
                continue                                  # no consistent block header
            records = []
            for blk, s in zip(blocks[:mine_blocks], starts):
                area = blk[bhs:]
                content_end = len(area.rstrip(bytes([fill])))
                bounds = sorted({x - bhs for x in s if x >= bhs} | {content_end})
                records.extend(area[a:b] for a, b in zip(bounds, bounds[1:]) if b > a)
            if len(records) < MIN_RECORDS:
                continue
            learned = _learn_size_table(records)
            if not learned:
                continue
            rule = SizeTableRule(bhs, *learned)
            result = _evaluate_table_rule(blocks, rule, fill, allowed_failures)
            if result and result["records"] >= MIN_RECORDS:
                rule = _prune_table(rule, blocks, result["spans"])
                signature = tuple((i, bhs + a, n) for i, s in enumerate(result["spans"]) for a, n in s)
                if signature in seen:
                    continue                              # same absolute boundaries already found
                seen.add(signature)
                result["rule"] = rule
                result["anchor"] = {"shape": pattern, "offset_in_record": offset}
                result["structure"], result["structured_prefix"], result["neighbour_penalty"] = \
                    _structure_score(blocks, bhs, result["spans"])
                result["edge_split_penalty"] = _edge_split_penalty(rule, blocks, result["spans"])
                passing.append(result)
    passing.sort(key=lambda r: (len(r["unexplained_blocks"]), r["overshoot"], r["edge_split_penalty"],
                                r["neighbour_penalty"], -r["structure"], r["rule"].leaves(), r["rule"].key1))
    return passing


def _prune_table(rule: SizeTableRule, blocks: list[bytes], spans: list[list[tuple[int, int]]]) -> SizeTableRule:
    """Drop table entries the confirmed walk never used (learned from false proposals)."""
    used: dict[int, set] = defaultdict(set)
    for blk, s in zip(blocks, spans):
        area = blk[rule.block_header_size:]
        for a, _ in s:
            used[area[a + rule.key1]].add(area[a + rule.key2] if rule.key2 is not None else None)
    entries = []
    for v1, e in rule.table:
        if v1 not in used:
            continue
        if isinstance(e, tuple):
            kept = tuple((v2, n) for v2, n in e if v2 in used[v1])
            entries.append((v1, kept))
        else:
            entries.append((v1, e))
    return SizeTableRule(rule.block_header_size, rule.key1, rule.key2, tuple(entries))


TABLE_LEARN_SAMPLE = 400


def search_spanning_table_rules(data: bytes, block_size: Optional[int], *, max_block_header: int = 64,
                                mine_blocks: int = 100, fill: int = 0) -> list[dict]:
    """Size-table rules for records that may cross blocks, best first.

    The table is learned from the gaps between consecutive shape hits INSIDE each raw block, so
    it needs neither the block-header size nor where each block's first record starts (a block
    that begins mid-record simply contributes no gap before its first hit). It is then confirmed
    exactly like a spanning length rule: strict walk over the joined stream plus a consistent
    header, for every block-header size and proposed start.
    """
    chunk = block_size or DEFAULT_BLOCK_SIZE
    blocks = [data[i:i + chunk] for i in range(0, len(data), chunk)][:mine_blocks]
    strings = [_class_string(b) for b in blocks]
    proposals, seen = [], set()
    learned_starts: dict[tuple, set] = {}
    reach = SHAPE_MAX_OFFSET
    for pattern in _mine_anchors(strings, MIN_RECORDS, fill):
        hits = []
        for hs in _proposed_starts(strings, pattern, 0):
            kept: list[int] = []               # a run like ZZZZZZ matches ZZZZ three times; count it once
            for h in hs:
                if not kept or h >= kept[-1] + len(pattern):
                    kept.append(h)
            hits.append(kept)
        # Nested patterns (LHZZZZZZ, LHZZZZZ, ...) hit the same places or the same places shifted by a
        # constant, giving identical proposed starts; learn each distinct set of starts once.
        base = next((hs[0] for hs in hits if hs), None)
        if base is None:
            continue
        signature = tuple(tuple(h - base for h in hs) for hs in hits)
        done = learned_starts.setdefault(signature, set())
        for o in range(reach + 1):
            if base - o in done:
                continue
            done.add(base - o)
            records = []
            for blk, hs in zip(blocks, hits):
                starts = [h - o for h in hs if h >= o]
                records.extend(blk[a:b] for a, b in zip(starts, starts[1:]))
            # Learning cost grows with the sample; the walk confirms against the whole file anyway.
            records = records[:TABLE_LEARN_SAMPLE]
            if len(records) < MIN_RECORDS or not (learned := _learn_size_table(records)):
                continue
            proto = SizeTableRule(0, *learned)
            if proto in seen:
                continue
            seen.add(proto)
            proposals.append((proto, sorted({h - o for h in hits[0] if h >= o})[:32]))
    return _confirm_spanning(data, block_size, max_block_header, proposals, fill)


# ── Per-position behaviour ────────────────────────────────────────────────────

def _column(records: list[bytes], offset: int, width: int, order: str = "big") -> list[int]:
    return [int.from_bytes(r[offset:offset + width], order) for r in records]


def _monotonic_stats(values: list[int]) -> dict:
    pairs = list(zip(values, values[1:]))
    if not pairs:
        return {"nondecreasing": 0.0, "increasing": 0.0, "plus_one": 0.0}
    n = len(pairs)
    return {
        "nondecreasing": sum(b >= a for a, b in pairs) / n,
        "increasing": sum(b > a for a, b in pairs) / n,
        "plus_one": sum(b - a == 1 for a, b in pairs) / n,
    }


def _decodings(records: list[bytes], offset: int, width: int) -> dict[str, dict]:
    """How the field behaves under each plausible decoding (only sequence behaviour)."""
    out = {}
    for order in ("big", "little"):
        out[f"{order}_uint"] = _monotonic_stats(_column(records, offset, width, order))
    if width == 6:
        reals = [decode_burroughs_real(r[offset:offset + 6]) for r in records]
        pairs = list(zip(reals, reals[1:]))
        if pairs:
            out["burroughs_real"] = {
                "nondecreasing": sum(b >= a for a, b in pairs) / len(pairs),
                "increasing": sum(b > a for a, b in pairs) / len(pairs),
                "plus_one": sum(abs((b - a) - 1.0) < 1e-9 for a, b in pairs) / len(pairs),
            }
    return out


def _is_monotonic(records: list[bytes], offset: int, width: int) -> Optional[dict]:
    """A field is monotonic if, under some decoding, it is non-decreasing across the stream,
    actually changes, and its last byte varies (so it is not padded with constants)."""
    if len({r[offset + width - 1] for r in records}) < 2:
        return None
    decs = _decodings(records, offset, width)
    good = {k: v for k, v in decs.items() if v["nondecreasing"] >= MONOTONIC_MIN and v["increasing"] > 0}
    if not good:
        return None
    counter = {k: v for k, v in good.items() if v["plus_one"] >= COUNTER_MIN}
    return {"decodings": good, "counter_under": sorted(counter)}


STRICT_PREFIX = 0.99


def _monotonic_extent(records: list[bytes], offset: int, prefix: int, taken: dict[int, str]) -> Optional[dict]:
    """Widest monotonic span at `offset`, then its definite width.

    A strictly increasing quantity stays monotonic when any bytes at all are appended to it,
    so the widest monotonic span can over-reach into unrelated payload. The definite width is
    found by dropping trailing bytes while the remaining prefix is already strictly increasing
    on its own (those bytes were not needed to explain the order). The dropped span is kept as
    `may_extend_right_to`: it could be the quantity's low-order part at a finer resolution, or
    unrelated bytes — the two are indistinguishable from order alone.
    """
    widest = None
    for width in (8, 6, 4, 3, 2, 1):
        if offset + width > prefix or any(p in taken for p in range(offset, offset + width)):
            continue
        if _is_monotonic(records, offset, width):
            widest = width
            break
    if widest is None:
        return None
    width = widest
    while width > 1:
        stats = _monotonic_stats(_column(records, offset, width - 1, "big"))
        if stats["increasing"] >= STRICT_PREFIX:
            width -= 1
        else:
            break
    mono = _is_monotonic(records, offset, width)
    if mono is None:            # shrinking only ever keeps a strictly increasing prefix; be safe
        width, mono = widest, _is_monotonic(records, offset, widest)
    out = {"width": width, **mono}
    if widest > width:
        out["may_extend_right_to"] = offset + widest
    return out


def _absorb_constants_as_counter(records: list[bytes], offset: int, width: int,
                                 taken: dict[int, str], limit: int,
                                 already: list[str]) -> Optional[tuple[int, dict]]:
    """Try widening a monotonic field over the constant bytes that follow it.

    Low-order bytes of an encoded number can be zero in every record (e.g. a 48-bit float
    holding small integers), so they get claimed as constants before the field is seen.

    Widening is accepted only when it is *justified*: some decoding of the wider field steps
    by exactly +1 although the narrower field did not under that decoding. A constant can
    always be tacked onto a counter without breaking +1 under the same decoding, so that
    alone proves nothing; a new decoding becoming exactly consistent does.
    """
    for ext in range(width + 1, 9):
        if offset + ext > limit or any(taken.get(p) != "constant" for p in range(offset + width, offset + ext)):
            break
        decs = _decodings(records, offset, ext)
        counters = sorted(k for k, v in decs.items()
                          if v["plus_one"] >= COUNTER_MIN and v["nondecreasing"] >= MONOTONIC_MIN)
        if set(counters) - set(already):
            good = {k: v for k, v in decs.items() if v["nondecreasing"] >= MONOTONIC_MIN}
            return ext, {"decodings": good, "counter_under": counters}
    return None


def _profile_prefix(records: list[bytes], prefix: int, *, claimed: dict[int, str],
                    extra_checks=None) -> list[dict]:
    """Explain positions [0, prefix) of aligned records as behavioural fields.

    `claimed` maps positions already explained (e.g. by the length rule) to a kind.
    `extra_checks(offset, width) -> Optional[dict]` lets the block-header pass add checks
    that only make sense there. Returns fields sorted by offset.
    """
    fields: list[dict] = []
    taken = dict(claimed)

    def claim(offset: int, width: int, kind: str, **info) -> None:
        for p in range(offset, offset + width):
            taken[p] = kind
        f = {"offset": offset, "width": width, "kind": kind}
        f.update(info)
        fields.append(f)

    # 1. block-specific self-validating checks (record count, bytes used)
    if extra_checks:
        for offset in range(prefix):
            if offset in taken:
                continue
            for width in (4, 2, 1):
                if offset + width > prefix or any(p in taken for p in range(offset, offset + width)):
                    continue
                hit = extra_checks(offset, width)
                if hit:
                    claim(offset, width, hit.pop("kind"), **hit)
                    break

    # 2. constants
    for offset in range(prefix):
        if offset in taken:
            continue
        col = {r[offset] for r in records}
        if len(col) == 1:
            claim(offset, 1, "constant", value_hex=f"{next(iter(col)):02X}")
    _merge_adjacent_constants(fields, records)   # positions stay claimed; only the field list changes

    # 3. monotonic / counter fields (widest first at each start, then refined)
    offset = 0
    while offset < prefix:
        if offset in taken:
            offset += 1
            continue
        mono = _monotonic_extent(records, offset, prefix, taken)
        if mono:
            width = mono.pop("width")
            # Trailing constant bytes may be the zero low-order part of this number; accept
            # them only if the wider field then steps by exactly +1 under some decoding.
            wider = _absorb_constants_as_counter(records, offset, width, taken, prefix, mono["counter_under"])
            if wider:
                width, mono = wider[0], {**mono, **wider[1]}
                mono.pop("may_extend_right_to", None)
                _unclaim_constants(fields, offset, offset + width)
            kind = "counter" if mono["counter_under"] else "monotonic"
            info = {"decodings": mono["decodings"]}
            if mono["counter_under"]:
                info["counter_under"] = mono["counter_under"]
            if "may_extend_right_to" in mono:
                info["may_extend_right_to"] = mono["may_extend_right_to"]
            # Preceding constant bytes may be the high-order part of this same field.
            left = offset
            while left - 1 >= 0 and taken.get(left - 1) == "constant":
                left -= 1
            if left < offset:
                info["may_extend_left_to"] = left
            claim(offset, width, kind, **info)
            offset += width
        else:
            offset += 1

    # 4. enumerations: few distinct values that keep changing between records
    for offset in range(prefix):
        if offset in taken:
            continue
        col = [r[offset] for r in records]
        distinct = Counter(col)
        if not (2 <= len(distinct) <= ENUM_MAX_VALUES):
            continue
        transitions = sum(a != b for a, b in zip(col, col[1:])) / max(1, len(col) - 1)
        if transitions < ENUM_MIN_TRANSITIONS:
            continue
        info = {"values": {f"{v:02X}": c for v, c in sorted(distinct.items())},
                "transitions": round(transitions, 3)}
        if all(v in _TEXT["bytes"] for v in distinct):
            info["ebcdic_text"] = {f"{v:02X}": bytes([v]).decode(_TEXT["encoding"]) for v in distinct}
        claim(offset, 1, "enum", **info)

    # 5. everything else in the prefix
    for offset in range(prefix):
        if offset not in taken:
            col = [r[offset] for r in records]
            claim(offset, 1, "varies", distinct=len(set(col)))
    fields.sort(key=lambda f: f["offset"])
    return fields


def _unclaim_constants(fields: list[dict], start: int, stop: int) -> None:
    """Remove or trim constant fields overlapping [start, stop) — they are being absorbed."""
    for f in [f for f in fields if f["kind"] == "constant"]:
        a, b = f["offset"], f["offset"] + f["width"]
        if b <= start or a >= stop:
            continue
        fields.remove(f)
        if a < start:
            fields.append({**f, "width": start - a, "value_hex": f["value_hex"][:2 * (start - a)]})
        if b > stop:
            fields.append({**f, "offset": stop, "width": b - stop, "value_hex": f["value_hex"][2 * (stop - a):]})


def _merge_adjacent_constants(fields: list[dict], records: list[bytes]) -> None:
    """Collapse runs of 1-byte constants into one constant field."""
    consts = sorted((f for f in fields if f["kind"] == "constant"), key=lambda f: f["offset"])
    for f in consts:
        fields.remove(f)
    run: list[dict] = []

    def flush():
        if run:
            start = run[0]["offset"]
            width = len(run)
            fields.append({"offset": start, "width": width, "kind": "constant",
                           "value_hex": records[0][start:start + width].hex().upper()})
            run.clear()

    for f in consts:
        if run and f["offset"] != run[-1]["offset"] + 1:
            flush()
        run.append(f)
    flush()


# ── Header extent and discriminator ───────────────────────────────────────────

_DEFINITE_KINDS = {"length", "monotonic", "counter", "enum"}
_AMBIGUOUS_KINDS = {"constant", "group_dependent"}
GROUP_MODE_MIN = 0.80


def _group_modes(groups: list[list[bytes]], p: int) -> Optional[list[tuple[int, float]]]:
    """(mode value, mode fraction) per group at byte p, or None if a group is too short."""
    out = []
    for g in groups:
        if p >= min(len(r) for r in g):
            return None
        value, count = Counter(r[p] for r in g).most_common(1)[0]
        out.append((value, count / len(g)))
    return out


def _is_group_determined(groups: list[list[bytes]], p: int) -> bool:
    """Near-constant within every group but not the same across groups: the byte's value is
    decided by which group the record is in, which is how group-specific payload behaves —
    and also how a header sub-type flag would behave. Hence 'ambiguous', not 'payload'."""
    modes = _group_modes(groups, p)
    return bool(modes) and all(frac >= GROUP_MODE_MIN for _, frac in modes) and len({v for v, _ in modes}) > 1


def _big_groups(records: list[bytes], disc_offset: int) -> list[list[bytes]]:
    groups: dict[int, list[bytes]] = defaultdict(list)
    for r in records:
        groups[r[disc_offset]].append(r)
    return [g for g in groups.values() if len(g) >= MIN_RECORDS]


def _reclassify_group_dependent(fields: list[dict], records: list[bytes], disc: Optional[dict]) -> None:
    """Enumerations other than the discriminator whose value is decided by the discriminator."""
    if disc is None:
        return
    groups = _big_groups(records, disc["offset"])
    if len(groups) < 2:
        return
    for f in fields:
        if f["kind"] == "enum" and f["offset"] != disc["offset"] and _is_group_determined(groups, f["offset"]):
            f["kind"] = "group_dependent"
            f["modes_by_group"] = {f"{v:02X}": round(frac, 3) for v, frac in _group_modes(groups, f["offset"])}


def _trim_right_extensions(fields: list[dict], records: list[bytes], disc_offset: Optional[int]) -> None:
    """Cut a monotonic field's possible right-extension at the first byte whose value is
    decided by the discriminator: such a byte is group-specific, not a stream-wide quantity."""
    if disc_offset is None:
        return
    groups = _big_groups(records, disc_offset)
    if len(groups) < 2:
        return
    for f in fields:
        ext = f.get("may_extend_right_to")
        if not ext:
            continue
        end = f["offset"] + f["width"]
        for p in range(end, ext):
            if _is_group_determined(groups, p):
                ext = p
                break
        if ext > end:
            f["may_extend_right_to"] = ext
        else:
            f.pop("may_extend_right_to", None)


def _header_extent(fields: list[dict]) -> dict:
    """The header is the contiguous prefix explained by header-like fields.

    definite_end: end of the last field in that prefix with stream-wide, non-constant
                  evidence (length, monotonic, counter, enumeration).
    upper_end:    furthest the header could reach — the prefix including trailing constants
                  (header padding, or payload that never varied in this sample), bytes whose
                  value is decided by the discriminator (a header sub-type flag, or
                  group-specific payload), and any possible right-extension of a monotonic
                  field.
    """
    end = 0
    definite = 0
    upper = 0
    for f in sorted(fields, key=lambda f: f["offset"]):
        if f["offset"] != end or f["kind"] not in _DEFINITE_KINDS | _AMBIGUOUS_KINDS:
            break
        end = f["offset"] + f["width"]
        upper = max(upper, end, f.get("may_extend_right_to", 0))
        if f["kind"] in _DEFINITE_KINDS:
            definite = end
    upper = max(upper, end)
    return {"definite_end": definite, "upper_end": upper,
            "ambiguous_range": [definite, upper] if upper > definite else None}


def _pick_discriminator(fields: list[dict], header_end: int) -> Optional[dict]:
    enums = [f for f in fields if f["kind"] == "enum" and f["offset"] < header_end]
    if not enums:
        return None
    return max(enums, key=lambda f: (f["transitions"], -f["offset"]))


def _transitions(values: list[int]) -> dict:
    table: dict[str, Counter] = defaultdict(Counter)
    for a, b in zip(values, values[1:]):
        table[f"{a:02X}"][f"{b:02X}"] += 1
    return {k: dict(v.most_common()) for k, v in table.items()}


# ── Group (per enum value) observations ───────────────────────────────────────

def _pairings(groups: dict[int, list[tuple[int, bytes]]], start: int, stop: int, window: int = 64) -> list[dict]:
    """Positions where values in one group match values in another group one-to-one.

    Each (offset, width) is reported once, for the widest width that pairs. Values must be
    distinct per record (not a few-valued code) and each partner must be within `window`
    records in stream order.
    """
    out = []
    keys = sorted(k for k, v in groups.items() if len(v) >= MIN_RECORDS)
    for i, a in enumerate(keys):
        for b in keys[i + 1:]:
            ra, rb = groups[a], groups[b]
            limit = min(min(len(r) for _, r in ra), min(len(r) for _, r in rb), stop)
            offset = start
            while offset < limit:
                hit = None
                for width in (8, 6, 4, 2):
                    if offset + width > limit:
                        continue
                    va = {int.from_bytes(r[offset:offset + width], "big"): idx for idx, r in ra}
                    vb = {int.from_bytes(r[offset:offset + width], "big"): idx for idx, r in rb}
                    if len(va) < 0.9 * len(ra) or len(vb) < 0.9 * len(rb):
                        continue
                    matched = sum(1 for v, idx in va.items() if v in vb and abs(vb[v] - idx) <= window)
                    frac = matched / max(len(ra), len(rb))
                    if frac >= PAIRING_MIN and matched >= MIN_RECORDS:
                        hit = {"offset": offset, "width": width, "groups": [f"{a:02X}", f"{b:02X}"],
                               "pairs": matched, "fraction": round(frac, 3)}
                        break
                if hit:
                    out.append(hit)
                    offset += hit["width"]
                else:
                    offset += 1
    return out


def _length_determinants(group: list[tuple[int, bytes]], start: int, stop: int) -> list[dict]:
    """Payload positions whose (few) values each imply exactly one record length."""
    lengths = {len(r) for _, r in group}
    if len(lengths) < 2:
        return []
    limit = min(min(len(r) for _, r in group), stop)
    out = []
    for offset in range(start, limit):
        by_value: dict[int, set[int]] = defaultdict(set)
        counts: Counter = Counter()
        for _, r in group:
            by_value[r[offset]].add(len(r))
            counts[r[offset]] += 1
        if not (2 <= len(by_value) <= ENUM_MAX_VALUES):
            continue
        if min(counts.values()) < 2 or any(len(s) != 1 for s in by_value.values()):
            continue
        out.append({"offset": offset, "value_to_length": {f"{v:02X}": next(iter(s)) for v, s in sorted(by_value.items())}})
    return out


def _text_runs(records: list[bytes], start: int) -> list[dict]:
    """Runs of positions (>= 4 long) that are EBCDIC text bytes in nearly every record."""
    limit = min(len(r) for r in records)
    runs, run_start = [], None
    for offset in range(start, limit + 1):
        is_text = offset < limit and sum(r[offset] in _TEXT["bytes"] for r in records) / len(records) >= TEXT_MIN
        if is_text and run_start is None:
            run_start = offset
        elif not is_text and run_start is not None:
            if offset - run_start >= 4:
                sample = records[0][run_start:offset].decode(_TEXT["encoding"], errors="replace").rstrip()
                runs.append({"offset": run_start, "length": offset - run_start, "sample": sample[:40]})
            run_start = None
    return runs


def _known_text_hits(records: list[bytes], known_text: list[str]) -> list[dict]:
    out = []
    for text in known_text:
        needle = text.encode(_TEXT["encoding"])
        offsets: Counter = Counter()
        for r in records:
            i = r.find(needle)
            if i >= 0:
                offsets[i] += 1
        if offsets:
            out.append({"text": text, "records": sum(offsets.values()),
                        "offsets": {str(k): v for k, v in offsets.most_common(5)}})
    return out


# ── Block header ──────────────────────────────────────────────────────────────

def _profile_block_header(blocks: list[bytes], size: int, spans: list[list[tuple[int, int]]]) -> list[dict]:
    if size == 0:
        return []
    headers = [b[:size] for b in blocks]
    counts = [len(s) for s in spans]
    used = [sum(length for _, length in s) for s in spans]

    def checks(offset: int, width: int) -> Optional[dict]:
        for order in ("big", "little"):
            col = _column(headers, offset, width, order)
            if col == counts and len(set(col)) > 1:
                return {"kind": "equals_records_in_block", "decoding": f"{order}_uint"}
            if col == used and len(set(col)) > 1:
                return {"kind": "equals_bytes_used", "decoding": f"{order}_uint"}
        return None

    return _profile_prefix(headers, size, claimed={}, extra_checks=checks)


# ── Small samples ─────────────────────────────────────────────────────────────

SMALL_SAMPLE_MIN_RECORDS = 3
SMALL_SAMPLE_LAYOUTS = 5
SMALL_SAMPLE_PREVIEW = 6


def _small_sample_layouts(blocks: list[bytes], block_size: int, *, max_block_header: int,
                          max_len_offset: int, fill: int = 0) -> list[dict]:
    """Possible per-block length layouts for a sample too small to confirm any, best first.

    Same walk, checks and ranking as the full search, but with a lower record minimum, and the
    result is a short list, not an answer: with data in one or two blocks, several layouts tile the
    bytes exactly and only ranking separates them. Distinct segmentations are listed once, with how
    many rule descriptions produce them. Size tables and records across blocks need repetition and
    are not attempted.
    """
    cands = [c for c in search_boundary_rules(blocks, max_block_header=max_block_header, max_len_offset=max_len_offset,
                                              min_records=SMALL_SAMPLE_MIN_RECORDS,
                                              edge_min_records=SMALL_SAMPLE_MIN_RECORDS, fill=fill)
             if c.get("structured", True)]
    layouts: dict[tuple, dict] = {}
    for c in cands:
        rule, bhs = c["rule"], c["rule"].block_header_size
        recs, non_first = _block_records(blocks, bhs, c["spans"])
        if not _header_consistent(recs, rule, non_first, fill) or _swallows_padding(blocks, bhs, c["spans"], fill):
            continue
        spans = [[i * block_size + bhs + a, n] for i, s in enumerate(c["spans"]) for a, n in s]
        key = tuple(map(tuple, spans))
        if key in layouts:
            layouts[key]["equivalent_rules"] += 1
            continue
        layouts[key] = {
            "rule": asdict(rule), "records": len(spans), "equivalent_rules": 1,
            "rank_key": {"edge_penalty": c["edge_penalty"], "overshoot": c["overshoot"]},
            "record_spans": spans,
            "preview": [{"start": a, "length": n, "first_bytes": blocks[a // block_size][a % block_size:a % block_size + 16].hex(" ").upper()}
                        for a, n in spans[:SMALL_SAMPLE_PREVIEW]],
        }
    out = list(layouts.values())[:SMALL_SAMPLE_LAYOUTS]      # search order is already the ranking
    if out:
        best = out[0]["rank_key"]
        for layout in out:
            layout["tied_with_best_on_fit"] = layout["rank_key"] == best
    return out


# ── Fill byte ─────────────────────────────────────────────────────────────────

FILL_RUN_MIN = 16                  # a block's trailing run of one byte must be this long to count as padding
FILL_SHARE_MIN = 0.80              # the fill byte must account for this share of such runs


def _detect_fill_byte(blocks: list[bytes]) -> tuple[Optional[int], dict]:
    """The padding byte, from the bytes: the value that ends the data area in long runs.

    For each block, the trailing run of repeated bytes before any possible block trailer; runs of at
    least FILL_RUN_MIN bytes count. The fill byte is the most common value among those runs if it
    accounts for at least FILL_SHARE_MIN of them. (None, evidence) when no block ends in such a run
    (blocks are full) or no value dominates.
    """
    runs = []
    for blk in blocks:
        if not blk:
            continue
        # Try each possible trailer size to find the longest trailing run before any trailer
        best_run_len = 0
        best_run_byte = None
        for trailer_size in BLOCK_TRAILER_SIZES:
            if len(blk) <= trailer_size:
                continue
            data_end = len(blk) - trailer_size
            data_area = blk[:data_end]
            if data_area:
                run_len = len(data_area) - len(data_area.rstrip(data_area[-1:]))
                if run_len > best_run_len:
                    best_run_len = run_len
                    best_run_byte = data_area[-1]
        if best_run_len >= FILL_RUN_MIN:
            runs.append(best_run_byte)

    evidence: dict = {"blocks": len(blocks), "blocks_with_run": len(runs), "share": 0.0, "runner_up": None}
    if not runs:
        return None, evidence
    ranked = Counter(runs).most_common(2)
    value, count = ranked[0]
    evidence["share"] = round(count / len(runs), 3)
    if len(ranked) > 1:
        evidence["runner_up"] = {"byte": f"0x{ranked[1][0]:02X}", "share": round(ranked[1][1] / len(runs), 3)}
    return (value if count / len(runs) >= FILL_SHARE_MIN else None), evidence


# ── Block size ────────────────────────────────────────────────────────────────

BLOCK_SIZE_SAMPLE = 4 * 1024 * 1024    # bytes of the file scored when inferring the block size
BLOCK_SIZE_MIN_BLOCKS = 8              # a candidate size must cut the sample into this many blocks (fewer: shares are luck)
BLOCK_SIZE_HEADER_SPAN = 16            # leading block positions searched for a byte shared by every block
BLOCK_SIZE_MIN_SCORE = 0.60            # the best candidate's score must reach this
BLOCK_SIZE_MARGIN = 1.5                # and beat the best unrelated candidate (not a multiple/divisor) by this factor
BLOCK_SIZE_NEAR = 0.05                 # candidates within this fraction of the best score count as tied


def _block_size_candidates() -> list[int]:
    words = range(100 * WORD_SIZE, 65_520 + 1, WORD_SIZE)
    powers = [2 ** k for k in range(9, 17)]
    return sorted(set(words) | set(powers))


def _score_block_size(sample: bytes, size: int, fill: Optional[int]) -> Optional[dict]:
    """Padding periodicity x header periodicity, each a share of the blocks `size` implies.

    Padding: share of blocks ending in fill before any possible trailer. Header: for each of the first
    BLOCK_SIZE_HEADER_SPAN positions of a block, the share of blocks holding the same non-fill byte
    there; the best position counts. (Comparing byte-class shapes instead fails: in padding-heavy files
    most "blocks" at a wrong size start inside padding and share the all-fill shape, and a real block
    header's classes vary with its counters. Excluding fill makes padding unable to imitate a header.)"""
    n = len(sample) // size
    if n < BLOCK_SIZE_MIN_BLOCKS:
        return None
    shape_share = 0.0
    for p in range(min(BLOCK_SIZE_HEADER_SPAN, size)):
        for value, count in Counter(sample[p:n * size:size]).most_common(2):
            if value != fill:
                shape_share = max(shape_share, count / n)
                break
    padding_share = None
    if fill is not None:
        # Padding may end just before a block trailer, so the byte before each candidate trailer counts.
        ends = [sample[size - 1 - t:n * size:size] for t in BLOCK_TRAILER_SIZES if t < size]
        padding_share = sum(1 for col in zip(*ends) if fill in col) / n
    score = shape_share * (padding_share if padding_share is not None else 1.0)
    return {"size": size, "score": round(score, 4), "padding_share": padding_share and round(padding_share, 4),
            "header_shape_share": round(shape_share, 4), "blocks": n}


def _detect_fill_stream(data: bytes) -> Optional[int]:
    """Fill byte before blocks are known: the byte with the most bytes in runs of at least FILL_RUN_MIN,
    anywhere in the sample. None when there are no such runs."""
    totals: Counter = Counter()
    for m in re.finditer(rb"(.)\1{%d,}" % (FILL_RUN_MIN - 1), data[:BLOCK_SIZE_SAMPLE], re.S):
        totals[m.group(1)[0]] += m.end() - m.start()
    return totals.most_common(1)[0][0] if totals else None


def infer_block_size(data: bytes, *, fill: Optional[int]) -> tuple[Optional[int], dict]:
    """The block size, from the bytes: the period at which blocks end in fill and start with a header.

    Every multiple of WORD_SIZE from 600 to 65,520 and every power of two from 512 to 65,536 is scored
    on the first BLOCK_SIZE_SAMPLE bytes (`_score_block_size`). Multiples of the true size score as
    high as it does (their blocks start and end where real blocks do), and divisors score lower (only
    some of their blocks start at a real header), so among sizes within BLOCK_SIZE_NEAR of the best
    score that divide or are divided by it, the smallest is chosen. It is accepted if its score reaches
    BLOCK_SIZE_MIN_SCORE and is BLOCK_SIZE_MARGIN times the best candidate unrelated to it.
    (None, evidence) otherwise.
    """
    sample = data[:BLOCK_SIZE_SAMPLE]
    scored = [s for s in (_score_block_size(sample, size, fill) for size in _block_size_candidates()) if s]
    evidence: dict = {"candidates_scored": len(scored), "score": None, "padding_share": None,
                      "header_shape_share": None, "runner_up": None}
    if not scored:
        return None, evidence
    related = lambda a, b: a % b == 0 or b % a == 0
    best = max(scored, key=lambda s: (s["score"], -s["size"]))
    tied = [s for s in scored if s["score"] >= best["score"] * (1 - BLOCK_SIZE_NEAR) and related(s["size"], best["size"])]
    chosen = min(tied, key=lambda s: s["size"])
    unrelated = [s for s in scored if not related(s["size"], chosen["size"])]
    runner = max(unrelated, key=lambda s: s["score"]) if unrelated else None
    evidence.update({"size": chosen["size"], "score": chosen["score"], "padding_share": chosen["padding_share"],
                     "header_shape_share": chosen["header_shape_share"],
                     "runner_up": {"size": runner["size"], "score": runner["score"]} if runner else None})
    if chosen["score"] < BLOCK_SIZE_MIN_SCORE:
        evidence["rejected"] = "score below threshold"
        return None, evidence
    if runner and chosen["score"] < BLOCK_SIZE_MARGIN * runner["score"]:
        evidence["rejected"] = "not clearly better than an unrelated size"
        return None, evidence
    return chosen["size"], evidence


def _search_bounds(block_size: int, block_size_source: str, fill: int, max_block_header: int,
                   max_len_offset: int) -> str:
    """What was tried, stated as bounds, for the 'nothing found' caveat."""
    return (
        "Searched: "
        f"blocks of {block_size} bytes ({block_size_source}), each starting with a block header of "
        f"0-{max_block_header} bytes and optionally ending with a block trailer of "
        f"{'/'.join(map(str, BLOCK_TRAILER_SIZES))} bytes, padded with 0x{fill:02X}; "
        "a record header at the start of every record; "
        f"a length field at record offset 0-{max_len_offset}, 1/2/4 bytes, big- or little-endian, counting "
        f"bytes or {WORD_SIZE}-byte words, the whole record or only the bytes after the field; records "
        f"contiguous or aligned to {WORD_SIZE} bytes; "
        f"or a size table keyed on at most 2 bytes within the first 32 of the record, with record starts "
        f"proposed by a recurring byte-class pattern of {min(SHAPE_K)}-{max(SHAPE_K)} bytes within "
        f"{SHAPE_MAX_OFFSET} bytes of the record start; header behaviour judged on the first 16 bytes; "
        "records crossing blocks walked strictly (no unexplained blocks). A format outside these bounds "
        "is not found.")


# ── Entry point ───────────────────────────────────────────────────────────────

def _infer_once(data: bytes, *, block_size: Optional[int], block_trailer_size: Optional[int],
                assumed_block_size: Optional[int], known_text: Optional[list[str]], max_block_header: int,
                max_len_offset: int, max_prefix: int) -> dict:
    """One inference attempt. `block_trailer_size` forces the trailer instead of inferring it;
    `assumed_block_size` (a retry) replaces the inferred or default block size when none was given."""
    caveats: list[str] = [
        "Field kinds describe observed behaviour, not meaning. Confirm any interpretation "
        "(e.g. 'this enum is the record type') against a DBA or a format specification.",
    ]
    # Fill byte from the raw stream first (blocks are not known yet), then the block size from the
    # bytes, then the per-block fill detection below for the reported evidence.
    inferred, size_evidence = infer_block_size(data, fill=_detect_fill_stream(data))
    if block_size is None and assumed_block_size:
        block_size, size_source = assumed_block_size, "assumed: retry"
        caveats.append(f"Block size {assumed_block_size} assumed on retry, because the first attempt found no "
                       "record boundaries" + (f" (the bytes suggested {inferred})." if inferred else "."))
    elif block_size is None:
        if inferred:
            block_size, size_source = inferred, "inferred: period of block-header shape and padding"
        else:
            # A fallback larger than the sample leaves too few blocks to analyse anything.
            fits = len(data) >= MIN_DATA_BLOCKS * DEFAULT_BLOCK_SIZE
            block_size = DEFAULT_BLOCK_SIZE if fits else SMALL_FILE_BLOCK_SIZE
            size_source = "default: could not be inferred"
            why = (f"best candidate {size_evidence.get('size')} scored {size_evidence.get('score')}, "
                   + ("below threshold" if size_evidence.get("rejected") != "not clearly better than an unrelated size"
                      else f"not {BLOCK_SIZE_MARGIN}x better than unrelated size {size_evidence['runner_up']}")
                   if size_evidence.get("size") else f"no candidate size gave {BLOCK_SIZE_MIN_BLOCKS} or more blocks")
            caveats.append(f"Block size could not be inferred ({why}); "
                           + (f"DASDL audit default {DEFAULT_BLOCK_SIZE} assumed. " if fits else
                              f"{SMALL_FILE_BLOCK_SIZE} assumed, because the file is too short for {MIN_DATA_BLOCKS} "
                              f"blocks of the {DEFAULT_BLOCK_SIZE}-byte DASDL default. ")
                           + "Pass --block-size to override.")
    else:
        size_source = "given"
        if inferred and inferred != block_size:
            caveats.append(f"Block size {block_size} was given, but the bytes suggest {inferred} "
                           f"(score {size_evidence['score']}); the given size was used.")
    n_blocks, trailing = divmod(len(data), block_size)
    blocks = [data[i * block_size:(i + 1) * block_size] for i in range(n_blocks)]
    result: dict = {"block_size": block_size, "block_size_source": size_source, "block_size_evidence": size_evidence,
                    "blocks": n_blocks, "trailing_bytes_ignored": trailing, "caveats": caveats}
    if trailing:
        caveats.append(f"{trailing} trailing bytes do not form a whole block and were ignored.")
    if not blocks:
        caveats.append("No complete block present; nothing inferred.")
        return result
    fill, fill_evidence = _detect_fill_byte(blocks)
    result["fill_byte_evidence"] = fill_evidence
    if fill is None:
        fill = 0
        result["fill_byte_source"] = "assumed: no padding run detected"
        caveats.append("No block ends in a run of a repeated byte, so no padding byte could be detected; "
                       "0x00 assumed.")
    else:
        result["fill_byte_source"] = "detected: mode of trailing runs"
    result["fill_byte"] = f"0x{fill:02X}"
    # A trailer is stripped once, before any search, so every strategy sees plain data areas; positions
    # are mapped back to file offsets when reported.
    file_block_size = block_size
    trailer, result["block_trailer_evidence"] = infer_block_trailer(blocks, fill)
    if block_trailer_size is not None:
        trailer = block_trailer_size
        result["block_trailer_evidence"]["assumed"] = trailer
    result["block_trailer_size"] = trailer
    if trailer and block_trailer_size is None:
        caveats.append(f"Every padded block ends with {trailer} non-fill bytes after its padding; read as a "
                       f"{trailer}-byte block trailer (e.g. a checksum word) and removed before the search. "
                       "Its contents are not interpreted.")
    if trailer:
        blocks = [b[:-trailer] for b in blocks]
        data = b"".join(blocks) + data[n_blocks * file_block_size:]
        block_size -= trailer
    # Every check here gets its strength from repetition: each block must be walked exactly, and
    # header behaviour is judged across many records. With data in only one or two blocks a
    # coincidental rule can pass (a 5-record sample was cut into 10 plausible-looking fake records),
    # so refuse rather than answer.
    data_blocks = sum(1 for b in blocks if _not_fill(b, fill))
    if data_blocks < MIN_DATA_BLOCKS:
        caveats.append(
            f"Sample too small: only {data_blocks} block(s) contain any bytes other than the fill byte "
            f"0x{fill:02X} (block headers included); at least {MIN_DATA_BLOCKS} are needed, preferably many, "
            "with hundreds of records of several kinds. No layout is confirmed.")
        layouts = _small_sample_layouts(blocks, block_size, max_block_header=max_block_header,
                                        max_len_offset=max_len_offset, fill=fill)
        result["small_sample"] = True
        result["possible_layouts"] = layouts
        if layouts:
            caveats.append(
                f"possible_layouts lists {len(layouts)} length-field layout(s) that tile the sample exactly and pass "
                "the header checks, best first. They are POSSIBLE, NOT CONFIRMED: with so little data several "
                "layouts fit and only ranking separates them. Check them against the record previews or a "
                "transaction whose values you know. Size tables and records crossing blocks are not attempted "
                "on small samples.")
        else:
            caveats.append(_search_bounds(file_block_size, size_source, fill, max_block_header, max_len_offset))
        return result

    # A label block, a short final block or one corrupt block would otherwise defeat every rule; with
    # enough blocks, a rule may leave a few unexplained, and they are reported.
    allowed = (max(1, math.floor((1 - MIN_BLOCK_COVERAGE) * data_blocks))
               if data_blocks >= MIN_BLOCKS_FOR_TOLERANCE else 0)
    candidates = search_boundary_rules(blocks, max_block_header=max_block_header, max_len_offset=max_len_offset,
                                       fill=fill, allowed_failures=allowed)
    # A length rule that never splits a block has found a block-level "bytes used" field, not
    # record boundaries. It is reported, but cannot segment records on its own.
    weak = [c for c in candidates if not c.get("structured", True)]
    candidates = [c for c in candidates if c.get("structured", True)]
    # Tiling every block is weak evidence when blocks hold few records; require the same consistent
    # record header as a spanning walk. A rule that cuts records at arbitrary points fails it.
    headerless = []
    for c in candidates:
        recs, non_first = _block_records(blocks, c["rule"].block_header_size, c["spans"])
        if not _header_consistent(recs, c["rule"], non_first, fill):
            headerless.append(c)
    candidates = [c for c in candidates if c not in headerless]
    swallowers = [c for c in candidates if _swallows_padding(blocks, c["rule"].block_header_size, c["spans"], fill)]
    candidates = [c for c in candidates if c not in swallowers]
    result["boundary_candidates"] = [
        {**asdict(c["rule"]), "records": c["records"], "bytes_explained": c["consumed"]} for c in candidates[:10]
    ]
    if weak:
        w = weak[0]["rule"]
        result["block_level_length_field"] = {"offset_in_block": w.block_header_size + w.len_offset,
                                              "width": w.len_width, "byte_order": w.byte_order,
                                              "scale": w.scale, "delta": w.delta}
    table_candidates = search_size_table_rules(blocks, fill=fill, allowed_failures=allowed)
    # A table under which most blocks hold a single record has found the blocks, not records (e.g.
    # {'00': 2048}: "every record is the whole block"). Same treatment as a length rule that never
    # splits a block. No exception for header-looking bytes: such a "record" starts inside the block
    # header, so it always looks structured.
    is_whole = lambda c: _one_record_per_block(c["spans"], block_size - c["rule"].block_header_size)
    whole_block_tables = [c for c in table_candidates if is_whole(c)]
    table_candidates = [c for c in table_candidates if not is_whole(c)]
    result["size_table_candidates"] = [
        {**c["rule"].as_json(), "records": c["records"], "anchor": c["anchor"],
         "structured_positions": c["structured_prefix"], "neighbour_penalty": c["neighbour_penalty"]}
        for c in table_candidates[:5]
    ]

    # When a length rule and a size table both tile every block but disagree, neither is preferred by
    # kind: the one explaining more repeated header structure (records x structured positions) wins,
    # and the disagreement is reported. A coincidental length rule (e.g. a block header's "bytes used"
    # read as a record length) explains a few records and little structure.
    prefer_table = False
    if candidates and table_candidates:
        lb, tb = candidates[0], table_candidates[0]
        if not (tb["rule"].block_header_size == lb["rule"].block_header_size and tb["spans"] == lb["spans"]):
            length_structure = _structure_score(blocks, lb["rule"].block_header_size, lb["spans"])[0]
            prefer_table = tb["structure"] > length_structure

    spanning: list[dict] = []
    if candidates and not prefer_table:
        best = candidates[0]
        tie_key = lambda c: (len(c["unexplained_blocks"]), c["edge_penalty"], c["overshoot"], c["records"])
        ties = [c for c in candidates if tie_key(c) == tie_key(best)]
        shifted = [c for c in candidates if c["edge_penalty"] == best["edge_penalty"]
                   and _fill_shift(blocks, c["spans"], c["rule"].block_header_size,
                                   best["spans"], best["rule"].block_header_size, fill)]
        if shifted:
            alts, seen_alt = [], set()
            for c in shifted:                  # one per distinct segmentation; equivalent descriptions once
                key = (c["rule"].block_header_size, tuple(tuple(s) for s in c["spans"]))
                if key not in seen_alt:
                    seen_alt.add(key)
                    alts.append({**asdict(c["rule"]), "records": c["records"]})
            result["shifted_alternatives"] = alts[:SHIFTED_ALTERNATIVES_MAX]
            caveats.append(
                f"{len(alts)} other length rule(s) (see shifted_alternatives) give the same records with every "
                "boundary moved by a constant number of bytes, and the data cannot tell them apart: the bytes that move are "
                f"fill bytes (0x{fill:02X}) at every boundary (filler at record ends, a header that starts with "
                f"0x{fill:02X} bytes such as a big-endian length, or a block header ending in them). The rule shown "
                f"leaves the most fill bytes (0x{fill:02X}) as end-of-block padding; that is a convention, not "
                "evidence. Confirm with a record whose values you know.")
        same_spans = all(c["spans"] == best["spans"] for c in ties)
        result["boundary_strategy"] = "length_field"
        result["boundary_rule"] = asdict(best["rule"])
        result["boundary_ambiguous"] = len(ties) > 1 or bool(shifted)
        if len(ties) > 1:
            caveats.append(
                f"{len(ties)} length rules explain the data equally well"
                + (" and yield identical record boundaries (they are different descriptions of the same "
                   "length field)." if same_spans else " but yield different boundaries; more varied data is needed."))
        # A longer block header can hide each block's first record inside it when every block starts
        # with the same kind of record and records end in fill bytes: such a rule ends nearer the
        # padding (less overshoot) and wins the ranking with fewer records. The data alone cannot
        # always decide, so it is reported, not silently chosen.
        def starts(c):
            return {(i, c["rule"].block_header_size + s) for i, sp in enumerate(c["spans"]) for s, _ in sp}
        # The signature: exactly one more record per block (the hidden first one), and boundaries that
        # differ from the shown rule's (a fuller rule keeping all of them only splits the block header).
        # Rules that find many more records are coincidental cuttings, which ranking already rejects.
        data_blocks = sum(1 for sp in best["spans"] if sp)
        fuller = [c for c in candidates if c["rule"].block_header_size < best["rule"].block_header_size
                  and c["records"] == best["records"] + data_blocks and not c["unexplained_blocks"]
                  and not starts(best) <= starts(c)]
        if fuller:
            alt = fuller[0]
            result["boundary_ambiguous"] = True
            result["smaller_header_alternative"] = {**asdict(alt["rule"]), "records": alt["records"]}
            caveats.append(
                f"Another length rule, with a {alt['rule'].block_header_size}-byte block header, walks every "
                f"block too and finds {alt['records']} records instead of {best['records']} (see "
                "smaller_header_alternative). The rule shown may be hiding each block's first record in the "
                "block header. Check both with a known transaction (inspect): the right one shows that "
                "transaction's first record.")
        bhs, spans = best["rule"].block_header_size, best["spans"]
        if table_candidates:
            agree = table_candidates[0]["rule"].block_header_size == bhs and table_candidates[0]["spans"] == spans
            result["size_table_agrees"] = agree
            caveats.append(
                "Independent cross-check: a size table learned from the header's recurring byte-class "
                "shape (no length field used) " + ("reproduces exactly the same record boundaries."
                                                   if agree else
                                                   "yields DIFFERENT boundaries; treat the segmentation as unconfirmed."))
            if not agree:
                result["boundary_ambiguous"] = True
        else:
            result["size_table_agrees"] = None
    elif not prefer_table and (spanning := (search_spanning_rules(data, block_size, max_block_header=max_block_header,
                                            max_len_offset=max_len_offset, fill=fill)
                      or _better_spanning_table(data, block_size, max_block_header, table_candidates, fill))):
        best = spanning[0]
        is_table = isinstance(best["rule"], SizeTableRule)
        rank = lambda c: (c["header_start"], c["overshoot"], c["records"])
        ties = [c for c in spanning if rank(c) == rank(best) and c["spans"] != best["spans"]
                and c["prefix_entropy"] - best["prefix_entropy"] < ENTROPY_TIE_BITS]
        as_json = (lambda r: r.as_json()) if is_table else asdict
        result["boundary_strategy"] = "size_table" if is_table else "length_field"
        result["boundary_rule"] = as_json(best["rule"])
        result["boundary_ambiguous"] = bool(ties)
        if (cycle := _block_cycle(best["spans"])) and cycle != block_size:
            result["block_cycles"] = [cycle]
            result["boundary_ambiguous"] = True
            caveats.append(
                f"The records found start every {cycle} bytes in a short repeating pattern of lengths. That is "
                f"what {cycle}-byte blocks read with the wrong block size look like (a uniform workload can look "
                "the same). Treat these boundaries as unconfirmed.")
        result["spanning_candidates"] = [
            {**as_json(c["rule"]), "records": c["records"], "leading_fragment_bytes": c["lead"],
             "structured_positions": c["structured_positions"]} for c in spanning[:10]]
        bhs = best["rule"].block_header_size
        caveats.append(
            ("No length field found. A size table (record length decided by the byte(s) at offset "
             f"{best['rule'].as_json()['key_offsets']})" if is_table else "No length rule tiles each block on "
             "its own, but one") + f" walks the whole file once block headers ({bhs} bytes) are removed: "
            "records cross block boundaries. Accepted because the walk is exact AND the records share a "
            "consistent header." + (" The table only covers key values seen in this sample." if is_table else ""))
        if ties:
            caveats.append(f"{len(ties) + 1} spanning rules explain the data equally well but give different "
                           "boundaries; the one shown is not confirmed. More varied data is needed.")
    elif table_candidates:
        best = table_candidates[0]
        table_key = lambda c: (len(c["unexplained_blocks"]), c["overshoot"], c["structure"])
        ties = [c for c in table_candidates if table_key(c) == table_key(best)]
        result["boundary_strategy"] = "size_table"
        result["boundary_rule"] = best["rule"].as_json()
        result["boundary_rule"]["anchor"] = best["anchor"]
        result["boundary_ambiguous"] = len(ties) > 1 or prefer_table
        if prefer_table:
            lb = candidates[0]
            result["length_rule_alternative"] = {**asdict(lb["rule"]), "records": lb["records"]}
            caveats.append(
                f"A length rule also tiles every block ({asdict(lb['rule'])}, {lb['records']} records) but gives "
                "DIFFERENT boundaries and explains less repeated header structure, so the size table is shown. "
                "Treat the segmentation as unconfirmed; the length rule may be a coincidence such as a block "
                "header's bytes-used field read as a record length.")
        caveats.append(
            ("No length field confirmed. " if prefer_table else "No length field found. ")
            + "Record boundaries come from a size table (record length decided by "
            f"the byte(s) at offset {best['rule'].as_json()['key_offsets']}), proposed by the header's "
            f"recurring byte-class shape {best['anchor']['shape']!r} and confirmed by walking every block. "
            "The table only covers key values seen in this sample; an unseen record kind would break it.")
        if len(ties) > 1:
            caveats.append(f"{len(ties)} size tables fit equally well; the one asserting the fewest facts is shown.")
        bhs, spans = best["rule"].block_header_size, best["spans"]
    else:
        caveats.append(
            "No record-boundary rule found: no length field walks every block (offset<=%d, width 1/2/4, "
            "scale 1 or 6), and no size table keyed on header bytes does either. Records may use a "
            "length encoding outside the search space, or the sample may be too small or uniform."
            % max_len_offset
            + (" A block-level field equal to the bytes used in each block was found (see "
               "block_level_length_field), but it does not separate records." if weak else "")
            + (" A size table under which most blocks hold one record was rejected: it describes the "
               "blocks, not records." if whole_block_tables else "")
            + (f" {len(headerless)} length rule(s) tiled every block but were rejected because the records "
               "they cut show no consistent header." if headerless else "")
            + (f" {len(swallowers)} length rule(s) tiled every block only by running the last record of "
               f"each block into its padding (fill bytes 0x{fill:02X}), and were rejected." if swallowers else ""))
        caveats.append(_search_bounds(file_block_size, result["block_size_source"], fill, max_block_header, max_len_offset))
        return result

    # Records in stream order, with absolute file positions
    if spanning:
        stream = _join(data, block_size, bhs)
        frame_size = block_size if bhs or trailer else None
        records = [stream[a:a + n] for a, n in best["spans"]]
        abs_spans = [[_to_abs(a, block_size, bhs), n] for a, n in best["spans"]]
        result["leading_fragment_bytes"] = best["lead"]
        result["trailing_fragment_bytes"] = best["trailing"]
        spans = [[] for _ in blocks]               # records starting in each block, for the block header
        for a, n in abs_spans:
            if frame_size and a // block_size < len(spans):
                spans[a // block_size].append((a % block_size - bhs, n))
        result["records_crossing_blocks"] = sum(
            1 for a, n in best["spans"] if frame_size and a // (block_size - bhs) != (a + n - 1) // (block_size - bhs))
    else:
        frame_size = block_size
        records, abs_spans = [], []
        for i, (blk, blk_spans) in enumerate(zip(blocks, spans)):
            area = blk[bhs:]
            records.extend(area[s:s + length] for s, length in blk_spans)
            abs_spans.extend([i * block_size + bhs + s, length] for s, length in blk_spans)
        result["leading_fragment_bytes"] = result["trailing_fragment_bytes"] = 0
        result["records_crossing_blocks"] = 0
    unexplained = [] if spanning else best.get("unexplained_blocks", [])
    if unexplained:
        result["unexplained_blocks"] = unexplained
        result["unexplained_block_previews"] = {str(i): blocks[i][:UNEXPLAINED_PREVIEW_BYTES].hex(" ").upper()
                                                for i in unexplained}
        caveats.append(
            f"Blocks {unexplained} do not walk under the chosen rule and are excluded from record alignment and "
            "header profiling. Inspect them: a block that fits no rule at the start of a file is often a "
            "label/header block; elsewhere it may be corrupt or a different record family.")
    if trailer:
        abs_spans = [[_from_trimmed(a, file_block_size, trailer), n] for a, n in abs_spans]
        frame_size = file_block_size
    result["framing"] = {"block_size": frame_size, "block_header_size": bhs, "block_trailer_size": trailer}
    result["record_spans"] = abs_spans
    result["records"] = len(records)
    result["record_lengths"] = {str(k): v for k, v in sorted(Counter(len(r) for r in records).items())}

    # Record header
    prefix = min(min(len(r) for r in records), max_prefix)
    if result["boundary_strategy"] == "length_field":
        rule = best["rule"]
        claimed = {p: "length" for p in range(rule.len_offset, rule.len_offset + rule.len_width)}
        fields = _profile_prefix(records, prefix, claimed=claimed)
        fields.append({"offset": rule.len_offset, "width": rule.len_width, "kind": "length",
                       "decoding": f"{rule.byte_order}_uint" + (f" x{rule.scale}" if rule.scale != 1 else "")
                       + (f" +{rule.delta}" if rule.delta else ""),
                       "self_validating": True})
        length_field = {"offset": rule.len_offset, "width": rule.len_width, "byte_order": rule.byte_order,
                        "scale": rule.scale, "delta": rule.delta, "align": rule.align}
    else:
        fields = _profile_prefix(records, prefix, claimed={})
        length_field = None
        for f in fields:                       # the size-table keys are header facts too
            if f["kind"] == "enum" and f["offset"] in best["rule"].as_json()["key_offsets"]:
                f["decides_record_length"] = True
    fields.sort(key=lambda f: f["offset"])
    disc = _pick_discriminator(fields, _header_extent(fields)["upper_end"])
    _reclassify_group_dependent(fields, records, disc)
    _trim_right_extensions(fields, records, disc["offset"] if disc else None)
    extent = _header_extent(fields)
    result["record_header"] = {"analyzed_prefix": prefix, **extent, "fields": fields}
    if extent["ambiguous_range"]:
        a, b = extent["ambiguous_range"]
        caveats.append(
            f"Header end is between {a} and {b}. Positions {a}-{b - 1} are constant in every record, or "
            "take a value decided by the discriminator, or would keep a preceding monotonic quantity "
            "monotonic. Each of those is consistent with both a header field (padding, a sub-type flag, "
            "a finer low-order part) and group-specific payload; the data alone cannot decide.")
    if prefix < 20:
        caveats.append(f"Shortest record is {prefix} bytes, which caps how far the header can be analysed.")

    # Groups by discriminator value
    header_end = extent["definite_end"]
    if disc:
        col = [r[disc["offset"]] for r in records]
        result["discriminator"] = {"offset": disc["offset"], "width": 1, "values": disc["values"],
                                   "transitions": _transitions(col)}
        groups: dict[int, list[tuple[int, bytes]]] = defaultdict(list)
        for idx, r in enumerate(records):
            groups[r[disc["offset"]]].append((idx, r))
        gout = {}
        for value, members in sorted(groups.items()):
            recs = [r for _, r in members]
            shape: dict[str, dict] = {}
            for length, shape_recs in sorted(_by_length(recs).items()):
                entry = {"records": len(shape_recs), "text_runs": _text_runs(shape_recs, header_end)}
                if known_text:
                    entry["known_text"] = _known_text_hits(shape_recs, known_text)
                shape[str(length)] = entry
            gout[f"{value:02X}"] = {"records": len(recs), "shapes": shape,
                                     "length_determinants": _length_determinants(members, header_end, header_end + 32)}
        result["groups"] = gout
        result["pairings"] = _pairings(groups, header_end, header_end + 32)
    else:
        caveats.append("No enumeration-like position found in the header; records could not be grouped.")
        result["discriminator"] = None
        result["groups"] = {}
        result["pairings"] = []

    # Block header
    kept = [i for i in range(len(blocks)) if i not in set(unexplained)]
    result["block_header"] = {"size": bhs, "fields": _profile_block_header([blocks[i] for i in kept], bhs,
                                                                           [spans[i] for i in kept])}

    result["suggested_reader_config"] = {
        "block_size": frame_size,
        "block_trailer_size": trailer,
        "block_header_size": bhs,
        "record_header_size": header_end,
        "boundary_strategy": result["boundary_strategy"],
        "length_field": length_field,
        "size_table": best["rule"].as_json()["table"] if length_field is None else None,
        "size_table_keys": best["rule"].as_json()["key_offsets"] if length_field is None else None,
        "discriminator_offset": disc["offset"] if disc else None,
        "discriminator_values_observed": sorted(int(v, 16) for v in disc["values"]) if disc else [],
        "note": "Values are observed codes only; their names (BTR/ETR/...) must be assigned by a human.",
    }
    return result


def infer_envelope(data: bytes, *, block_size: Optional[int] = None, block_trailer_size: Optional[int] = None,
                   known_text: Optional[list[str]] = None, max_block_header: int = 64,
                   max_len_offset: int = 16, max_prefix: int = 64, text_encoding: str = "cp037") -> dict:
    """See _infer_envelope. `text_encoding` is the code page text is read in (EBCDIC 037 by default)."""
    previous = dict(_TEXT)
    _TEXT.update(encoding=text_encoding, bytes=text_bytes(text_encoding))
    try:
        return _infer_envelope(data, block_size=block_size, block_trailer_size=block_trailer_size,
                               known_text=known_text, max_block_header=max_block_header,
                               max_len_offset=max_len_offset, max_prefix=max_prefix)
    finally:
        _TEXT.update(previous)


def _infer_envelope(data: bytes, *, block_size: Optional[int], block_trailer_size: Optional[int],
                    known_text: Optional[list[str]], max_block_header: int, max_len_offset: int,
                    max_prefix: int) -> dict:
    """Infer the envelope of raw audit bytes. See module docstring for what is and isn't claimed.

    Block size and trailer are inferred unless given. Values the bytes could not show are retried when
    the first attempt finds no record boundaries, or finds "records" that look like pieces of blocks
    (`block_cycles`). Block sizes are retried first: such a cycle length, then the other fallback size
    when the size could not be inferred. Then a 6/12/18-byte trailer, when no block showed padding
    evidence for one and nothing was found. With no answer, the first retry that finds boundaries is
    returned. With a cyclic answer, a retry replaces it only if it explains more records, so a correct
    answer is never lost. `retries` lists every attempt."""
    kw = dict(block_size=block_size, known_text=known_text, max_block_header=max_block_header,
              max_len_offset=max_len_offset, max_prefix=max_prefix)
    first = _infer_once(data, block_trailer_size=block_trailer_size, assumed_block_size=None, **kw)
    found_first = "boundary_rule" in first
    cycles = first.get("block_cycles", []) if block_size is None else []
    if found_first and not cycles:
        return first
    sizes: list[Optional[int]] = [None]
    candidates = list(cycles)
    if block_size is None and not found_first and first["block_size_source"].startswith("default"):
        candidates.append(SMALL_FILE_BLOCK_SIZE if first["block_size"] == DEFAULT_BLOCK_SIZE else DEFAULT_BLOCK_SIZE)
    sizes += [s for s in dict.fromkeys(candidates) if s != first["block_size"] and len(data) >= s]
    trailers: list[Optional[int]] = [block_trailer_size]
    evidence = first.get("block_trailer_evidence", {})
    if (not found_first and block_trailer_size is None and not first.get("small_sample")
            and evidence.get("padded_blocks", 0) < MIN_DATA_BLOCKS):
        trailers += [t for t in BLOCK_TRAILER_SIZES if t]
    attempts = []
    for trailer in trailers:                                 # other block sizes first, then trailers
        for size in sizes:
            if size is None and trailer == block_trailer_size:
                continue                                     # that was the first attempt
            r = _infer_once(data, block_trailer_size=trailer, assumed_block_size=size, **kw)
            found = "boundary_rule" in r
            attempts.append({"block_size": r["block_size"],
                             "block_trailer_size": trailer if trailer is not None else "inferred", "found": found,
                             "records": r.get("records", 0)})
            better = found and not r.get("block_cycles") and r["records"] > first.get("records", 0)
            if better or (found and not found_first):
                r["retries"] = attempts
                r["caveats"].append(
                    f"The first attempt ({first['block_size']}-byte blocks, {first.get('block_trailer_size', 0)}-byte "
                    "trailer) " + (f"found only {first['records']} block-shaped records. " if found_first else
                                   "found no record boundaries. ")
                    + f"Retried with {r['block_size']}-byte blocks and a {r['block_trailer_size']}-byte trailer, "
                    f"which give {r['records']} records; the bytes could not show these values directly, and the "
                    "exact walk and the consistent record header confirm them.")
                return r
    first["retries"] = attempts
    if attempts:
        first["caveats"].append(
            f"Also tried {len(attempts)} other block size / trailer combination(s) (see retries); "
            + ("none explained more records, so the answer above stands, unconfirmed." if found_first else
               "none found record boundaries."))
    return first


def extract_records(data: bytes, result: dict) -> list[bytes]:
    """Each record's bytes, with any block headers it crosses removed."""
    frame = result["framing"]
    bs, bhs, bts = frame["block_size"], frame["block_header_size"], frame.get("block_trailer_size", 0)
    if bts:
        data, spans = _strip_trailers(data, bs, bts), [(_to_trimmed(a, bs, bts), n) for a, n in result["record_spans"]]
        bs -= bts
    else:
        spans = result["record_spans"]
    stream = _join(data, bs, bhs)
    return [stream[p:p + n] for p, n in ((_to_stream(a, bs, bhs), n) for a, n in spans)]


def _by_length(records: list[bytes]) -> dict[int, list[bytes]]:
    out: dict[int, list[bytes]] = defaultdict(list)
    for r in records:
        out[len(r)].append(r)
    return out


# ── Report ────────────────────────────────────────────────────────────────────

REDACTED = "[redacted]"


def redact(result: dict) -> dict:
    """A copy of `result` safe to take out of the client's environment: the structure (sizes, offsets,
    lengths, counts, rules, kinds, header codes) stays; values that can come from record payloads go.

    Removed: text samples, raw hex previews, the known-text search terms, and values reported for
    positions at or past the record header's upper end (payload). Header-position values (record-type
    codes, constants) are kept: they describe the format, not a member."""
    out = json.loads(json.dumps(result, default=str))
    header_end = (out.get("record_header") or {}).get("upper_end", 0)
    for f in (out.get("record_header") or {}).get("fields", []):
        if f["offset"] + f.get("width", 1) > header_end:
            if "value_hex" in f:
                f["value_hex"] = REDACTED
            if isinstance(f.get("values"), dict):      # keep how many values and how often, not which
                f["values"] = {f"#{i}": n for i, n in enumerate(f["values"].values())}
            if isinstance(f.get("ebcdic_text"), dict):
                f["ebcdic_text"] = {f"#{i}": REDACTED for i in range(len(f["ebcdic_text"]))}
            if isinstance(f.get("modes_by_group"), dict):     # keyed by the payload value itself
                f["modes_by_group"] = {f"#{i}": n for i, n in enumerate(f["modes_by_group"].values())}
    if "unexplained_block_previews" in out:
        out["unexplained_block_previews"] = {k: REDACTED for k in out["unexplained_block_previews"]}
    for layout in out.get("possible_layouts", []):
        for p in layout.get("preview", []):
            p["first_bytes"] = REDACTED
    for group in (out.get("groups") or {}).values():
        for shape in group.get("shapes", {}).values():
            for run in shape.get("text_runs", []):
                run["sample"] = REDACTED
            for hit in shape.get("known_text", []):
                hit["text"] = REDACTED
        for det in group.get("length_determinants", []):
            det["value_to_length"] = {"values": len(det["value_to_length"]),
                                      "lengths": sorted(set(det["value_to_length"].values()))}
    out["redacted"] = True
    out["caveats"] = out.get("caveats", []) + [
        "Redacted for sharing: text samples, hex previews, search terms and payload values are removed; "
        "sizes, offsets, rules and header codes are kept."]
    return out


def format_report(result: dict) -> str:
    lines = [f"blocks: {result['blocks']}  (block size {result['block_size']}, {result['block_size_source']})"]
    if "boundary_rule" not in result:
        lines.append("no boundary rule found")
        for i, lay in enumerate(result.get("possible_layouts", []), 1):
            r = lay["rule"]
            tie = "  (tied with #1 on fit)" if lay["tied_with_best_on_fit"] and i > 1 else ""
            lines.append(f"possible layout #{i} (UNCONFIRMED): block header {r['block_header_size']} bytes; length at "
                         f"[{r['len_offset']}:{r['len_offset'] + r['len_width']}] {r['byte_order']}-endian x{r['scale']} "
                         f"+{r['delta']}; {lay['records']} records{tie}")
            for p in lay["preview"]:
                lines.append(f"    record at {p['start']:>6}, {p['length']:>5} bytes: {p['first_bytes']}")
        lines += [f"  ! {c}" for c in result["caveats"]]
        return "\n".join(lines)
    r = result["boundary_rule"]
    lines.append(f"records: {result['records']}  lengths: {result['record_lengths']}")
    amb = "  (AMBIGUOUS — see caveats)" if result["boundary_ambiguous"] else ""
    if result["boundary_strategy"] == "length_field":
        aligned = f"; records start on {r['align']}-byte boundaries (fill between)" if r.get("align", 1) > 1 else ""
        lines.append(f"boundary rule: block header {r['block_header_size']} bytes; length at [{r['len_offset']}:"
                     f"{r['len_offset'] + r['len_width']}] {r['byte_order']}-endian x{r['scale']} +{r['delta']}"
                     f"{aligned}{amb}")
        agrees = result.get("size_table_agrees")
        if agrees is not None:
            lines.append("cross-check (size table from header shape, no length used): "
                         + ("same boundaries" if agrees else "DIFFERENT boundaries"))
    else:
        anchor = r.get("anchor")
        shape = f" (shape {anchor['shape']!r} @{anchor['offset_in_record']})" if anchor else ""
        lines.append(f"boundary rule: block header {r['block_header_size']} bytes; NO length field — record length "
                     f"decided by byte(s) at {r['key_offsets']}{shape}{amb}")
        lines.append(f"  size table: {r['table']}")
    frame = result["framing"]
    lines.append(f"framing: {frame['block_size']}-byte blocks, {frame['block_header_size']}-byte block header"
                 + (f", {frame['block_trailer_size']}-byte block trailer" if frame.get("block_trailer_size") else "")
                 if frame["block_size"] else "framing: no block structure needed (records back to back)")
    if result.get("fill_byte"):
        lines.append(f"fill byte: {result['fill_byte']} ({result['fill_byte_source']})")
    if result.get("spanning_candidates"):
        lines.append(f"records cross block boundaries: {result['records_crossing_blocks']} of {result['records']} "
                     "(found by walking the whole file with block headers removed)")
    if result.get("leading_fragment_bytes") or result.get("trailing_fragment_bytes"):
        lines.append(f"fragments of records in other files: {result['leading_fragment_bytes']} bytes at the start, "
                     f"{result['trailing_fragment_bytes']} bytes at the end")
    if result.get("length_rule_alternative"):
        lines.append(f"alternative length rule (not used): {result['length_rule_alternative']}")
    for alt in result.get("shifted_alternatives", []):
        lines.append(f"equally consistent shifted rule (not used): {alt}")
    h = result["record_header"]
    lines.append(f"record header: definite end {h['definite_end']}, upper end {h['upper_end']} "
                 f"(analysed first {h['analyzed_prefix']} bytes)")
    lines.append("  off  w  kind        evidence")
    for f in h["fields"]:
        lines.append(f"  {f['offset']:>3}  {f['width']}  {f['kind']:<10}  {_evidence(f)}")
    if result.get("discriminator"):
        d = result["discriminator"]
        lines.append(f"discriminator at {d['offset']}: values {d['values']}")
        for v, g in result["groups"].items():
            shapes = ", ".join(f"len {k}: {s['records']}" for k, s in g["shapes"].items())
            lines.append(f"  group {v}: {g['records']} records ({shapes})")
            for det in g["length_determinants"]:
                lines.append(f"    byte {det['offset']} determines length: {det['value_to_length']}")
            for k, s in g["shapes"].items():
                for run in s["text_runs"]:
                    lines.append(f"    len {k}: EBCDIC text at [{run['offset']}:{run['offset'] + run['length']}] "
                                 f"e.g. {run['sample']!r}")
                for hit in s.get("known_text", []):
                    lines.append(f"    len {k}: known text {hit['text']!r} in {hit['records']} records at offsets {hit['offsets']}")
        for p in result["pairings"]:
            lines.append(f"pairing: [{p['offset']}:{p['offset'] + p['width']}] matches groups {p['groups'][0]}<->{p['groups'][1]} "
                         f"one-to-one ({p['pairs']} pairs, {p['fraction']:.0%})")
    b = result["block_header"]
    lines.append(f"block header: {b['size']} bytes")
    for f in b["fields"]:
        lines.append(f"  {f['offset']:>3}  {f['width']}  {f['kind']:<24}  {_evidence(f)}")
    lines += [f"! {c}" for c in result["caveats"]]
    return "\n".join(lines)


def _evidence(f: dict) -> str:
    k = f["kind"]
    if k == "constant":
        return f"always {f['value_hex']}"
    if k == "length":
        return f"self-validating, decodes as {f['decoding']}"
    if k in ("monotonic", "counter"):
        best = max(f["decodings"].items(), key=lambda kv: kv[1]["nondecreasing"])
        s = f"non-decreasing {best[1]['nondecreasing']:.1%} as {best[0]}"
        if f.get("counter_under"):
            s += f"; steps by +1 under {', '.join(f['counter_under'])}"
        if "may_extend_left_to" in f:
            s += f"; may extend left to {f['may_extend_left_to']}"
        if "may_extend_right_to" in f:
            s += f"; may extend right to {f['may_extend_right_to']}"
        return s
    if k == "enum":
        s = f"{len(f['values'])} values {list(f['values'])}, changes between {f['transitions']:.0%} of records"
        if "ebcdic_text" in f:
            s += f" (all EBCDIC text: {list(f['ebcdic_text'].values())})"
        return s
    if k == "group_dependent":
        return f"value decided by the discriminator: mode per group {f['modes_by_group']}"
    if k in ("equals_records_in_block", "equals_bytes_used"):
        return f"as {f['decoding']}"
    if k == "varies":
        return f"{f['distinct']} distinct values; no header-like behaviour"
    return ""


# ── CLI ───────────────────────────────────────────────────────────────────────

def _audit_files_in(folder: Path) -> list[Path]:
    """The audit files in a folder: the largest group of files named <same prefix><number>, in number
    order (any naming scheme, e.g. MISER_AUDIT_0001 or DBAUDIT4721; other files are ignored)."""
    groups: dict[str, list[tuple[int, Path]]] = defaultdict(list)
    for f in folder.iterdir():
        m = re.fullmatch(r"(.*?)(\d+)", f.name)
        if m and f.is_file():
            groups[m.group(1)].append((int(m.group(2)), f))
    if not groups:
        return []
    best = max(groups.values(), key=len)
    return [f for _, f in sorted(best)]


def _load(paths: list[str]) -> tuple[list[str], bytes]:
    files = []
    for p in paths:
        path = Path(p)
        files += _audit_files_in(path) if path.is_dir() else [path] if path.is_file() else []
    return [f.name for f in files], b"".join(f.read_bytes() for f in files)


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Blindly infer an audit file's envelope from raw bytes.")
    ap.add_argument("paths", nargs="+", help="audit file(s), or a folder of audit files (<prefix><number>)")
    ap.add_argument("--block-size", type=int, default=None,
                    help="block size in bytes (default: inferred from the bytes; if that fails, the DASDL "
                         "default 54000, or 5400 for a file under 3 x 54000 bytes)")
    ap.add_argument("--known-text", action="append", default=[], help="text expected in some records (repeatable)")
    ap.add_argument("--encoding", default="cp037", help="code page of text in the records (default cp037, EBCDIC US)")
    ap.add_argument("--json", action="store_true", help="emit the full result as JSON")
    ap.add_argument("--redact", action="store_true",
                    help="remove record values (text samples, hex previews, search terms, payload values) "
                         "so the output can leave the client's environment; structure is kept")
    ap.add_argument("--write-settings", metavar="PATH",
                    help="also write a datastream settings file: measured values filled in, the rest marked "
                         "'TO FILL IN' with the evidence (datastream will not start until they are filled)")
    args = ap.parse_args(argv)
    names, data = _load(args.paths)
    if not data:
        print("no data read", file=sys.stderr)
        return 2
    result = infer_envelope(data, block_size=args.block_size, known_text=args.known_text or None,
                            text_encoding=args.encoding)
    if args.write_settings:
        from .audit_format import settings_file
        Path(args.write_settings).write_text(json.dumps(settings_file(result, names), indent=2) + "\n",
                                             encoding="utf-8")
        print(f"settings written to {args.write_settings}; fill in each 'TO FILL IN' before starting datastream",
              file=sys.stderr)
    if args.redact:
        result = redact(result)
    print(json.dumps(result, indent=2) if args.json else format_report(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
