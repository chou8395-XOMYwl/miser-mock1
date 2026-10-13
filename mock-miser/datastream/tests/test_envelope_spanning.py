"""Envelope inference on layouts where records cross block boundaries or blocks have no header.

Every generator records the true (absolute file offset, record length) of each record as it
writes the bytes. The scanner sees only the bytes. Tests compare exact spans, not just counts.

Contract under test (new result keys):
  result["framing"]      = {"block_size": int | None, "block_header_size": int, "block_trailer_size": int}
                           block_size is None when no block structure is needed to explain the data
  result["record_spans"] = [[absolute_start, record_length], ...] in file order; record_length is
                           the record's own length, excluding any block headers it crosses
  result["leading_fragment_bytes"] / result["trailing_fragment_bytes"]
                         = record bytes at the file's start/end belonging to a record in another file
  extract_records(data, result) -> list[bytes], each record with crossed block headers removed
"""
import random
import struct

import datastream.app.envelope_inference as ei
from datastream.app.envelope_inference import infer_envelope


def _frame(stream: bytes, block_size: int, header: callable) -> tuple[bytes, list[int]]:
    """Cut a continuous record stream into blocks, each prefixed with header(block_no).

    Returns the framed bytes and [header length, data area size].
    """
    hdr_len = len(header(0))
    area = block_size - hdr_len
    out = bytearray()
    for b, i in enumerate(range(0, len(stream), area)):
        chunk = stream[i:i + area]
        out += header(b) + chunk + b"\x00" * (area - len(chunk))
    return bytes(out), [hdr_len, area]


def _abs(stream_pos: int, block_size: int, hdr_len: int) -> int:
    area = block_size - hdr_len
    return (stream_pos // area) * block_size + hdr_len + stream_pos % area


def _length_records(rng: random.Random, n: int) -> tuple[bytes, list[tuple[int, int]]]:
    """Records: [kind][len BE 2][seq BE 4][0x00][payload]. Payload sizes vary widely."""
    stream, spans = bytearray(), []
    for seq in range(1, n + 1):
        payload = bytearray(rng.randbytes(rng.randrange(10, 400)))
        payload[0] |= 0x80
        rec_len = 8 + len(payload)
        kind = rng.choice((0x11, 0x22, 0x33))
        spans.append((len(stream), rec_len))
        stream += bytes([kind]) + struct.pack(">H", rec_len) + struct.pack(">I", seq) + b"\x00" + payload
    return bytes(stream), spans


def _block_header_16(b: int) -> bytes:
    return struct.pack(">I", b + 1) + b"\xAB\xCD" + bytes(10)


def _crossing(spans, block_size, hdr_len) -> int:
    area = block_size - hdr_len
    return sum(1 for s, n in spans if s // area != (s + n - 1) // area)


def _spans(result) -> list[tuple[int, int]]:
    return [tuple(s) for s in result["record_spans"]]


# ── 1. Block headers present, records cross block boundaries, length field ───

def test_records_crossing_blocks_with_length_field():
    rng = random.Random(11)
    stream, stream_spans = _length_records(rng, 400)
    data, (hdr, _) = _frame(stream, 2048, _block_header_16)
    truth = [(_abs(s, 2048, hdr), n) for s, n in stream_spans]
    assert _crossing(stream_spans, 2048, hdr) >= 20          # the generator really crosses blocks

    result = infer_envelope(data, block_size=2048)

    assert result["framing"] == {"block_size": 2048, "block_header_size": 16, "block_trailer_size": 0}
    r = result["boundary_rule"]
    assert r == {"block_header_size": 16, "len_offset": 1, "len_width": 2,
                 "byte_order": "big", "scale": 1, "delta": 0, "align": 1}
    assert _spans(result) == truth
    assert ei.extract_records(data, result) == [stream[s:s + n] for s, n in stream_spans]
    by_offset = {f["offset"]: f for f in result["record_header"]["fields"]}
    assert by_offset[0]["kind"] == "enum" and set(by_offset[0]["values"]) == {"11", "22", "33"}


# ── 2. No block headers at all: records packed back to back ───────────────────

def test_no_block_headers_records_back_to_back():
    rng = random.Random(12)
    data, truth = _length_records(rng, 400)

    result = infer_envelope(data)                           # default block size; data ignores it

    assert result["framing"] == {"block_size": None, "block_header_size": 0, "block_trailer_size": 0}
    r = result["boundary_rule"]
    assert r == {"block_header_size": 0, "len_offset": 1, "len_width": 2,
                 "byte_order": "big", "scale": 1, "delta": 0, "align": 1}
    assert _spans(result) == truth
    assert ei.extract_records(data, result) == [data[s:s + n] for s, n in truth]


# ── 3. Block headers, records cross blocks, NO length field ───────────────────

def _sized_records(rng: random.Random, n: int) -> tuple[bytes, list[tuple[int, int]]]:
    """Header [kind][sub][0][0][seq BE 4]; length decided by kind (and sub for kind 0x33)."""
    sizes = {0x11: 24, 0x22: 72}
    sub_sizes = {0xA0: 136, 0xB0: 200}
    stream, spans = bytearray(), []
    for seq in range(1, n + 1):
        kind = rng.choice((0x11, 0x22, 0x33))
        sub = rng.choice((0xA0, 0xB0)) if kind == 0x33 else rng.choice((0x01, 0x02))
        rec_len = sub_sizes[sub] if kind == 0x33 else sizes[kind]
        payload = bytearray(rng.randbytes(rec_len - 8))
        payload[0] |= 0x80
        spans.append((len(stream), rec_len))
        stream += bytes([kind, sub, 0, 0]) + struct.pack(">I", seq) + bytes(payload)
    return bytes(stream), spans


def test_records_crossing_blocks_without_length_field():
    rng = random.Random(13)
    stream, stream_spans = _sized_records(rng, 600)
    data, (hdr, _) = _frame(stream, 2048, _block_header_16)
    truth = [(_abs(s, 2048, hdr), n) for s, n in stream_spans]
    assert _crossing(stream_spans, 2048, hdr) >= 20

    result = infer_envelope(data, block_size=2048)

    assert result["framing"] == {"block_size": 2048, "block_header_size": 16, "block_trailer_size": 0}
    assert result["boundary_strategy"] == "size_table"
    assert result["boundary_rule"]["block_header_size"] == 16
    assert result["boundary_rule"]["table"] == {"11": 24, "22": 72, "33": {"A0": 136, "B0": 200}}
    assert _spans(result) == truth
    assert ei.extract_records(data, result) == [stream[s:s + n] for s, n in stream_spans]


# ── 4. File starts mid-record (tail of a record from the previous file) ───────

def test_file_that_starts_mid_record():
    rng = random.Random(14)
    stream, stream_spans = _length_records(rng, 400)
    tail = rng.randbytes(37)                                # last 37 bytes of an earlier record
    stream = tail + stream
    stream_spans = [(s + len(tail), n) for s, n in stream_spans]
    data, (hdr, _) = _frame(stream, 2048, _block_header_16)
    truth = [(_abs(s, 2048, hdr), n) for s, n in stream_spans]

    result = infer_envelope(data, block_size=2048)

    assert result["framing"] == {"block_size": 2048, "block_header_size": 16, "block_trailer_size": 0}
    assert result["leading_fragment_bytes"] == 37
    assert _spans(result) == truth
    assert ei.extract_records(data, result) == [stream[s:s + n] for s, n in stream_spans]


# ── 4b. File ends mid-record (the last record continues in the next file) ─────

def test_file_that_ends_mid_record():
    rng = random.Random(16)
    stream, stream_spans = _length_records(rng, 420)
    area = 2048 - 16
    cut = (len(stream) // area) * area                     # file ends exactly at a block end
    whole = [(s, n) for s, n in stream_spans if s + n <= cut]
    fragment = cut - (whole[-1][0] + whole[-1][1])
    assert 8 <= fragment < stream_spans[len(whole)][1]     # a real partial record, header included
    data, (hdr, _) = _frame(stream[:cut], 2048, _block_header_16)
    truth = [(_abs(s, 2048, hdr), n) for s, n in whole]

    result = infer_envelope(data, block_size=2048)

    assert result["framing"] == {"block_size": 2048, "block_header_size": 16, "block_trailer_size": 0}
    assert result["trailing_fragment_bytes"] == fragment
    assert _spans(result) == truth
    assert ei.extract_records(data, result) == [stream[s:s + n] for s, n in whole]


# ── 4c. Starts AND ends mid-record ────────────────────────────────────────────
# A segmentation shifted a few bytes earlier then tiles with the same record count and a
# smaller leading fragment; only header consistency tells the true alignment apart.

def test_file_that_starts_and_ends_mid_record():
    rng = random.Random(18)
    stream, stream_spans = _length_records(rng, 420)
    head = rng.randbytes(53)
    stream = head + stream
    stream_spans = [(s + len(head), n) for s, n in stream_spans]
    area = 2048 - 16
    cut = (len(stream) // area) * area
    whole = [(s, n) for s, n in stream_spans if s + n <= cut]
    fragment = cut - (whole[-1][0] + whole[-1][1])
    assert 8 <= fragment < stream_spans[len(whole)][1]
    data, (hdr, _) = _frame(stream[:cut], 2048, _block_header_16)

    result = infer_envelope(data, block_size=2048)

    assert result["framing"] == {"block_size": 2048, "block_header_size": 16, "block_trailer_size": 0}
    assert (result["leading_fragment_bytes"], result["trailing_fragment_bytes"]) == (53, fragment)
    assert _spans(result) == [(_abs(s, 2048, hdr), n) for s, n in whole]
    assert ei.extract_records(data, result) == [stream[s:s + n] for s, n in whole]


# ── 5. Records stay in blocks, no length field, very regular payload ──────────
# Reproduces TEST_NO_LENGTH_AUDIT: the block header's "bytes used" field let a bogus length
# rule walk every block, and it was reported over a size table that explained 30x more records.

def _write_regular_no_length(blocks: int = 20) -> tuple[bytes, list[tuple[int, int]]]:
    sizes = {(0x01, 0x10): 28, (0x01, 0x20): 56, (0x02, 0x10): 32, (0x02, 0x20): 64,
             (0x02, 0x30): 96, (0x03, 0x40): 128, (0x03, 0x50): 200}
    rng = random.Random(777)
    out, truth = bytearray(), []
    for b in range(blocks):
        blk = bytearray(20)
        blk[0:6] = struct.pack(">HI", 0x4000 | b, b << 16)
        blk[6:10] = b"\x00\x01\x00\x00"
        blk[12:14] = b"\x05\x9A"
        count = 0
        while len(blk) < 5400 - 250:
            (kind, sub), size = rng.choice(list(sizes.items()))
            rec = bytearray([kind, sub, 0x00, 0xAA]) + struct.pack(">I", b * 100 + count + 10000)
            rec += bytes((0xDE, 0xAD, 0xBE, 0xEF)[i % 4] for i in range(size - 8))
            truth.append((len(out) + len(blk), size))
            blk += rec
            count += 1
        used = len(blk)
        blk += b"\x00" * (5400 - used)
        blk[10:12] = struct.pack(">H", count)
        blk[18:20] = struct.pack(">H", used - 20)
        out += blk
    return bytes(out), truth


def test_size_table_wins_over_coincidental_length_rule():
    data, truth = _write_regular_no_length()

    result = infer_envelope(data)

    assert result["framing"] == {"block_size": 5400, "block_header_size": 20, "block_trailer_size": 0}
    assert result["boundary_strategy"] == "size_table"
    assert result["boundary_rule"]["key_offsets"] == [0, 1]
    assert result["boundary_rule"]["table"] == {"01": {"10": 28, "20": 56},
                                                "02": {"10": 32, "20": 64, "30": 96},
                                                "03": {"40": 128, "50": 200}}
    assert _spans(result) == truth
    assert ei.extract_records(data, result) == [data[s:s + n] for s, n in truth]


# ── 5b. Sparse blocks: one or two ordinary records per block, then padding ────
# Must not be mistaken for "each block is one record" (the records are small next to the block),
# and must never get a wrong answer. Learning a size table from so few records per block is a known
# limit of the per-block learner, so "no rule" is accepted; a wrong segmentation is not.

def test_sparse_blocks_are_not_mistaken_for_whole_block_records():
    rng = random.Random(19)
    sizes = {0x11: 24, 0x22: 72, 0x33: 136}
    out, truth = bytearray(), []
    for b in range(80):
        blk = bytearray(struct.pack(">I", b + 1) + b"\xAB\xCD" + bytes(6))
        for _ in range(rng.choice((1, 1, 2))):
            kind = rng.choice(list(sizes))
            payload = bytearray(rng.randbytes(sizes[kind] - 8))
            payload[0] |= 0x80
            truth.append((len(out) + len(blk), sizes[kind]))
            blk += bytes([kind, 0, 0, 0]) + struct.pack(">I", len(truth)) + bytes(payload)
        out += blk + bytes(2048 - len(blk))
    data = bytes(out)
    per_block = [[(s - b * 2048 - 12, n) for s, n in truth if s // 2048 == b] for b in range(80)]
    assert not ei._one_record_per_block(per_block, 2048 - 12)

    result = infer_envelope(data, block_size=2048)

    if "boundary_rule" in result:
        assert _spans(result) == truth


# ── 6. Negative control: random bytes must not produce a rule ─────────────────

def test_random_bytes_yield_no_rule():
    data = random.Random(15).randbytes(2048 * 30)

    result = infer_envelope(data, block_size=2048)

    assert "boundary_rule" not in result
    assert "record_spans" not in result


def test_block_headers_over_random_data_yield_no_rule():
    """Real block headers, but the data areas are noise. 'Each block is one record' is not an
    answer: the current tool reports exactly that, and it must not."""
    rng = random.Random(17)
    data = b"".join(_block_header_16(b) + rng.randbytes(2048 - 16) for b in range(30))

    result = infer_envelope(data, block_size=2048)

    assert "boundary_rule" not in result
    assert "record_spans" not in result
    assert {a["block_trailer_size"] for a in result["retries"]} == {6, 12, 18}   # tried, still refused


# ── 7. Retries for what the bytes cannot show: trailer and block size without padding ──

def _frame_with_trailer(stream: bytes, block_size: int, trailer: int) -> bytes:
    """Blocks of [16-byte header][data area][trailer], no padding: records run from block to block."""
    area = block_size - 16 - trailer
    out = bytearray()
    for b, i in enumerate(range(0, len(stream), area)):
        chunk = stream[i:i + area].ljust(area, b"\x00")
        body = _block_header_16(b) + chunk
        out += body + struct.pack(">Q", sum(body))[-trailer:]
    return bytes(out)


def test_trailer_found_by_retry_when_blocks_have_no_padding():
    rng = random.Random(23)
    stream, stream_spans = _length_records(rng, 400)
    data = _frame_with_trailer(stream, 2048, 6)
    area = 2048 - 16 - 6
    truth = [((s // area) * 2048 + 16 + s % area, n) for s, n in stream_spans]

    result = infer_envelope(data, block_size=2048)            # no trailer given

    assert result["framing"] == {"block_size": 2048, "block_header_size": 16, "block_trailer_size": 6}
    assert result["retries"][-1] == {"block_size": 2048, "block_trailer_size": 6, "found": True, "records": 400}
    assert _spans(result) == truth
    assert ei.extract_records(data, result) == [stream[s:s + n] for s, n in stream_spans]


def test_block_cycle_detects_block_pieces_but_not_varied_records():
    pieces = []
    for b in range(10):                               # 5 + 5395 = 5400-byte blocks read as "records"
        pieces += [(b * 5400, 5), (b * 5400 + 5, 5395)]
    assert ei._block_cycle(pieces) == 5400
    _, varied = _length_records(random.Random(5), 200)
    assert ei._block_cycle(varied) is None


def test_cycle_retry_never_replaces_an_answer_with_one_that_explains_no_more(monkeypatch):
    """A uniform workload (one transaction shape repeated) also has cyclic record starts. The retry with
    the cycle length as block size must replace the answer only if it explains MORE records."""
    calls = []

    def fake_once(data, *, assumed_block_size, **_):
        calls.append(assumed_block_size)
        if assumed_block_size is None:
            return {"boundary_rule": {"strategy": "first"}, "records": 400, "block_cycles": [740],
                    "block_size": 5400, "block_size_source": "default: could not be inferred",
                    "block_trailer_size": 0, "caveats": []}
        return {"boundary_rule": {"strategy": "retry"}, "records": 400, "block_size": assumed_block_size,
                "block_size_source": "assumed: retry", "block_trailer_size": 0, "caveats": []}

    monkeypatch.setattr(ei, "_infer_once", fake_once)
    result = infer_envelope(bytes(10_000))

    assert calls == [None, 740]
    assert result["boundary_rule"] == {"strategy": "first"}
    assert any("answer above stands" in c for c in result["caveats"])


def test_other_fallback_block_size_found_by_retry():
    """5,400-byte blocks, records crossing them, no padding: the size cannot be inferred and the file is
    long enough that 54,000 is tried first. That attempt cuts the file into 5- and 5,395-byte "records"
    (the real blocks); the retry with their 5,400-byte cycle finds the 1,200 real records."""
    rng = random.Random(29)
    stream, stream_spans = _length_records(rng, 1200)
    data, (hdr, _) = _frame(stream, 5400, _block_header_16)
    assert len(data) >= 3 * ei.DEFAULT_BLOCK_SIZE

    result = infer_envelope(data)

    assert result["block_size_source"] == "assumed: retry"
    assert result["framing"]["block_size"] == 5400
    assert result["retries"][0]["block_size"] == 5400 and result["retries"][0]["found"]
    assert _spans(result) == [(_abs(s, 5400, hdr), n) for s, n in stream_spans]
