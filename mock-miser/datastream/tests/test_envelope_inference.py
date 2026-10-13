"""Blind envelope inference: the scanner is never told the layout.

Ground truth for the mock comes from the AuditWriter that produced the bytes and from the
AuditReader parsing them with the known schema; the scanner itself sees only raw bytes.
"""
import random
import struct
import sys
from datetime import date
from pathlib import Path

import pytest

from datastream.app.envelope_inference import (
    DEFAULT_BLOCK_SIZE, SMALL_FILE_BLOCK_SIZE, BoundaryRule, extract_records, format_report, infer_block_trailer, infer_envelope, main,
    search_boundary_rules,
)
from datastream.app.cursor import Cursor
from datastream.app.reader import AuditReader
from shared.dmsii.audit import AuditWriter
from shared.dmsii.constants import AUDIT_BLOCK_BYTES, AuditRecordType, DatasetID

_REPO = Path(__file__).resolve().parents[2]
if str(_REPO / "core") not in sys.path:
    sys.path.insert(0, str(_REPO / "core"))   # core record packers, as datastream/main.py does

from app.dmsii.record import pack_loan, pack_member, pack_share, pack_transaction  # noqa: E402
from app.models.loan import Loan  # noqa: E402
from app.models.member import Member  # noqa: E402
from app.models.share import Share  # noqa: E402
from app.models.transaction import AccountType, TransCode, Transaction  # noqa: E402

KNOWN_LAST_NAME = "ZEBRAFISH"


def _steady_clock(monkeypatch, step: float = 0.05):
    """Make every audit timestamp strictly later than the previous one, so the test does not
    depend on wall-clock resolution. The scanner never sees this; it only sees the bytes."""
    import shared.dmsii.audit as audit_module
    state = {"t": 1_760_000_000.0}

    def fake_time():
        state["t"] += step
        return state["t"]

    monkeypatch.setattr(audit_module.time, "time", fake_time)


def _write_mock_audit(out: Path, txns: int = 120, seed: int = 7, checksum_trailers: bool = False) -> None:
    rng = random.Random(seed)
    w = AuditWriter(out, checksum_trailers=checksum_trailers)
    names = ["SMITH", "JOHNSON", "GARCIA", "NGUYEN", "OKAFOR", "PATEL", "MUELLER"]
    for i in range(1, txns + 1):
        last = KNOWN_LAST_NAME if i % 17 == 0 else rng.choice(names)
        member = Member(member_nbr=i, last_name=last, first_name="ALEX", middle_name="J",
                        tax_id_nbr=f"{rng.randrange(10**8, 10**9):09d}", birth_date=date(1980, 1, 1 + i % 28),
                        addr_line_1=f"{i} MAIN ST", city="SPRINGFIELD", state="VA", zip="22150",
                        phone_home="7035551212", email=f"user{i}@example.com", dt_opened=date(2024, 1, 1))
        share = Share(member_nbr=i, acct_nbr=1, balance=rng.randrange(0, 10_000_00))
        loan = Loan(member_nbr=i, acct_nbr=1, orig_amt=1_000_00, cur_bal=900_00, interest_rate=699, pmt_amt=50_00)
        hist = Transaction(trans_seq=i, member_nbr=i, acct_nbr=1, account_type=AccountType.SHARE,
                           trn_code=TransCode.DEPOSIT, trn_dt=date(2024, 2, 1), amt=100_00, bal_after=share.balance)

        t = w.begin_txn()
        w.write_create(DatasetID.CFM, 258 * i, pack_member(member, rsn=i))
        w.write_create(DatasetID.SAVINGS, 96 * i, pack_share(share, rsn=i))
        if i % 3 == 0:
            w.write_create(DatasetID.LOAN, 96 * i, pack_loan(loan, rsn=i))
        w.write_create(DatasetID.SAVINGS_HIST, 126 * i, pack_transaction(hist, rsn=i))
        w.commit_txn(t)

        if i % 4 == 0:   # a MODIFY: before + after image
            t = w.begin_txn()
            before = pack_member(member, rsn=i)
            member.city = "RICHMOND"
            w.write_modify(DatasetID.CFM, 258 * i, before, pack_member(member, rsn=i))
            w.commit_txn(t)
        if i % 5 == 0:   # a DELETE: before image only
            t = w.begin_txn()
            w.write_delete(DatasetID.SAVINGS, 96 * i, pack_share(share, rsn=i))
            w.commit_txn(t)
    w.close()


def _ground_truth_records(out: Path) -> list:
    reader = AuditReader(out, Cursor())
    return [rec for _, _, rec in reader.read_records()]


def _concat(out: Path) -> bytes:
    return b"".join(p.read_bytes() for p in sorted(out.glob("MISER_AUDIT_*")))


@pytest.fixture(scope="module")
def mock_audit(tmp_path_factory):
    with pytest.MonkeyPatch.context() as mp:
        _steady_clock(mp)
        # BTR/ETR carry the process id. With some ids two length rules fit this small sample equally well
        # (the scanner then rightly reports ambiguity), which made this fixture's results depend on the
        # test run's PID. Fixed so the bytes, and the answer, are repeatable.
        import shared.dmsii.audit as audit_module
        mp.setattr(audit_module.os, "getpid", lambda: 1)
        out = tmp_path_factory.mktemp("audit")
        _write_mock_audit(out)
    return out


@pytest.fixture(scope="module")
def mock_result(mock_audit):
    """One blind inference over the fixture, shared by the assertions below."""
    return infer_envelope(_concat(mock_audit), known_text=[KNOWN_LAST_NAME])


# ── 1. Blind recovery of the mock envelope ────────────────────────────────────

def test_blind_scan_recovers_mock_record_boundaries(mock_audit, mock_result):
    data = _concat(mock_audit)
    assert len(data) % AUDIT_BLOCK_BYTES == 0 and len(data) // AUDIT_BLOCK_BYTES >= 5

    result = mock_result

    assert result["boundary_rule"] == {"block_header_size": 20, "len_offset": 1, "len_width": 2,
                                       "byte_order": "big", "scale": 1, "delta": 0, "align": 1}
    assert result["boundary_ambiguous"] is False
    assert result["records"] == len(_ground_truth_records(mock_audit))


def test_blind_scan_finds_header_extent_and_field_behaviour(mock_result):
    result = mock_result
    h = result["record_header"]

    # The mock header is 10 bytes. Byte 10 is the first payload byte; in this sample its
    # value is decided by the record kind, which the scanner must flag as undecidable
    # (a header sub-type flag would look the same) rather than call it header or payload.
    assert h["definite_end"] == 10
    assert h["upper_end"] in (10, 11)

    by_offset = {f["offset"]: f for f in h["fields"]}
    assert by_offset[0]["kind"] == "enum"
    assert by_offset[1]["kind"] == "length" and by_offset[1]["width"] == 2
    assert by_offset[3]["kind"] == "constant" and by_offset[3]["value_hex"].startswith("00")
    if h["upper_end"] == 11:
        assert by_offset[10]["kind"] == "group_dependent"
        assert h["ambiguous_range"] == [10, 11]

    # A monotonic quantity ends the header at 10. Only its low-order bytes move in this
    # sample, so the scanner reports the moving part and notes the constant bytes before it
    # may belong to the same field.
    mono = [f for f in h["fields"] if f["kind"] in ("monotonic", "counter") and f["offset"] + f["width"] == 10]
    assert mono, h["fields"]
    assert mono[0]["offset"] <= 8
    if mono[0]["offset"] > 4:
        assert mono[0]["may_extend_left_to"] <= 4


def test_blind_scan_discriminator_values_are_exactly_the_codes_written(mock_result):
    result = mock_result
    disc = result["discriminator"]
    assert disc["offset"] == 0
    written = {int(AuditRecordType.BTR), int(AuditRecordType.ETR), int(AuditRecordType.BIO),
               int(AuditRecordType.DSM), int(AuditRecordType.QP)}
    assert {int(v, 16) for v in disc["values"]} == written
    # The output never names them.
    assert "BTR" not in str(disc) and "QP" not in str(disc)
    assert result["suggested_reader_config"]["discriminator_values_observed"] == sorted(written)


def test_blind_scan_observes_pairing_between_two_groups(mock_result):
    result = mock_result
    # The begin/end records carry the same 48-bit value; the scanner must find that they pair
    # one-to-one without being told what the value is.
    pairs = [p for p in result["pairings"] if set(p["groups"]) == {"01", "02"}]
    assert pairs, result["pairings"]
    assert pairs[0]["offset"] == 10 and pairs[0]["width"] >= 6
    assert pairs[0]["fraction"] >= 0.95


def test_blind_scan_finds_length_determinant_and_text_in_image_groups(mock_result):
    result = mock_result
    after_images = result["groups"]["04"]

    # One payload byte decides how long an image record is (it is the dataset id, but the
    # scanner only reports the functional dependency).
    dets = {d["offset"]: d["value_to_length"] for d in after_images["length_determinants"]}
    assert 15 in dets
    assert dets[15]["01"] == 10 + 12 + 258 and dets[15]["02"] == 10 + 12 + 96

    # EBCDIC text is visible inside the largest image shape without any field layout:
    # header 10 + dataset/addr 12 + record prefix 18 = 40 is where the name fields start.
    shape = after_images["shapes"][str(10 + 12 + 258)]
    assert any(r["offset"] == 40 and r["length"] >= 55 for r in shape["text_runs"]), shape["text_runs"]
    hits = {h["text"]: h for h in shape["known_text"]}
    assert KNOWN_LAST_NAME in hits and hits[KNOWN_LAST_NAME]["offsets"] == {"40": hits[KNOWN_LAST_NAME]["records"]}


def test_blind_scan_classifies_block_header_by_behaviour(mock_result):
    result = mock_result
    bh = result["block_header"]
    assert bh["size"] == 20
    by_offset = {(f["offset"], f["width"]): f for f in bh["fields"]}

    assert by_offset[(10, 2)]["kind"] == "equals_records_in_block"
    assert by_offset[(18, 2)]["kind"] == "equals_bytes_used"
    # Block serial: steps by exactly one per block when decoded as a Burroughs REAL. Its
    # low-order bytes are zero for small integers, so the scanner has to widen over them.
    serial = [f for f in bh["fields"] if f["kind"] == "counter" and f["offset"] == 0 and f["width"] == 6]
    assert serial and "burroughs_real" in serial[0]["counter_under"]
    # Block sequence within the file: a plain big-endian counter ending at 10. Fewer than
    # 256 blocks were written, so only its low byte moves; the constant byte before it is
    # reported as possibly part of the same field.
    seq = [f for f in bh["fields"] if f["kind"] == "counter" and f["offset"] + f["width"] == 10]
    assert seq and "big_uint" in seq[0]["counter_under"]
    assert seq[0]["offset"] == 8 or seq[0]["may_extend_left_to"] <= 8


# ── 2. Negative control: a different envelope, so this is not memorised defaults ──

def _write_other_layout(block_size: int = 2048, blocks: int = 40, seed: int = 3) -> bytes:
    """8-byte block header; 8-byte record header with a LITTLE-endian length at [2:4]."""
    rng = random.Random(seed)
    out, seq = bytearray(), 1
    for b in range(blocks):
        area = bytearray()
        count = 0
        while True:
            payload_len = rng.randrange(1, 300)
            rec_len = 8 + payload_len
            if len(area) + rec_len > block_size - 8:
                break
            kind = rng.choice((0x11, 0x22, 0x33))
            area += bytes([kind, 0x00]) + struct.pack("<H", rec_len) + struct.pack(">I", seq) + rng.randbytes(payload_len)
            seq += 1
            count += 1
        header = struct.pack(">I", b + 1) + b"\xAB\xCD" + struct.pack(">H", count)
        out += header + area + b"\x00" * (block_size - 8 - len(area))
    return bytes(out)


def test_blind_scan_recovers_a_layout_that_is_not_the_mock_default():
    result = infer_envelope(_write_other_layout(), block_size=2048)

    assert result["boundary_rule"] == {"block_header_size": 8, "len_offset": 2, "len_width": 2,
                                       "byte_order": "little", "scale": 1, "delta": 0, "align": 1}
    h = result["record_header"]
    assert h["definite_end"] == 8
    by_offset = {f["offset"]: f for f in h["fields"]}
    assert by_offset[0]["kind"] == "enum" and set(by_offset[0]["values"]) == {"11", "22", "33"}
    assert by_offset[1]["kind"] == "constant"
    assert by_offset[2]["kind"] == "length"
    # The 4-byte counter stays small here, so its high bytes are constant and the data cannot
    # tell them from flag bytes: the scanner reports the moving bytes and notes the constants
    # before them may belong to the same field.
    counter = next(f for f in h["fields"] if f["kind"] == "counter" and f["offset"] + f["width"] == 8)
    assert "big_uint" in counter["counter_under"]
    assert counter["offset"] == 4 or counter["may_extend_left_to"] == 4
    # Random payload bytes after a strictly increasing counter keep it monotonic, so the
    # scanner cannot rule them out as a finer low-order part; it must say so rather than
    # silently absorb or drop them.
    if h["upper_end"] > 8:
        assert counter["may_extend_right_to"] == h["upper_end"]
        assert any("cannot decide" in c for c in result["caveats"])

    bh_fields = result["block_header"]["fields"]
    bh = {(f["offset"], f["width"]): f for f in bh_fields}
    # Only 40 blocks were written, so the 4-byte block counter's high bytes never move.
    block_counter = next(f for f in bh_fields if f["kind"] == "counter" and f["offset"] + f["width"] == 4)
    assert "big_uint" in block_counter["counter_under"]
    assert block_counter["offset"] == 0 or block_counter["may_extend_left_to"] == 0
    assert bh[(4, 2)]["kind"] == "constant" and bh[(4, 2)]["value_hex"] == "ABCD"
    assert bh[(6, 2)]["kind"] == "equals_records_in_block"


# ── 3. Honesty: ambiguity is reported, not hidden ─────────────────────────────

def test_blind_scan_reports_ambiguity_when_records_are_all_the_same_size(tmp_path):
    with pytest.MonkeyPatch.context() as mp:
        _steady_clock(mp)
        import shared.dmsii.audit as audit_module
        mp.setattr(audit_module.os, "getpid", lambda: 1)   # BTR/ETR carry the PID; fix it so the bytes are repeatable
        out = tmp_path / "audit"
        w = AuditWriter(out)
        for _ in range(12):
            w.commit_txn(w.begin_txn())   # only 20-byte control records; no images
        w.close()

    result = infer_envelope(_concat(out))

    # Every record is 20 bytes (0x0014), so a 2-byte big-endian length at [1:3] and a 1-byte
    # length at [2] describe the same boundaries. The scanner must say so.
    assert result["boundary_ambiguous"] is True
    assert any("identical record boundaries" in c for c in result["caveats"])
    rules = {(c["len_offset"], c["len_width"]) for c in result["boundary_candidates"]
             if c["bytes_explained"] == result["boundary_candidates"][0]["bytes_explained"]}
    assert {(1, 2), (2, 1)} <= rules


def test_a_sample_of_one_transaction_is_refused_not_guessed(tmp_path):
    """BTR, BIO, DSM, ETR, QP in one block: too little evidence. A coincidental rule used to cut it
    into 10 plausible-looking fake records; the scanner must say the sample is too small instead."""
    with pytest.MonkeyPatch.context() as mp:
        _steady_clock(mp)
        out = tmp_path / "audit"
        w = AuditWriter(out)
        member = Member(member_nbr=501, last_name="SAMPLE", first_name="PAT", middle_name="Q",
                        tax_id_nbr="987654321", birth_date=date(1985, 6, 15), addr_line_1="5 RECORD LN",
                        city="RICHMOND", state="VA", zip="23219", phone_home="8045550100",
                        email="pat.sample@example.com", dt_opened=date(2026, 10, 7))
        before = pack_member(member, rsn=501)
        member.city = "NORFOLK"
        t = w.begin_txn()
        w.write_modify(DatasetID.CFM, 258 * 501, before, pack_member(member, rsn=501))
        w.commit_txn(t)
        w.close()

    result = infer_envelope(_concat(out))

    assert "boundary_rule" not in result
    assert any("Sample too small" in c for c in result["caveats"])
    # It still lists possible layouts, unconfirmed; the true one is first and finds all 5 records.
    best = result["possible_layouts"][0]
    assert best["rule"] == {"block_header_size": 20, "len_offset": 1, "len_width": 2,
                            "byte_order": "big", "scale": 1, "delta": 0, "align": 1}
    assert [n for _, n in best["record_spans"]] == [20, 280, 280, 20, 20]
    assert "UNCONFIRMED" in format_report(result)


def test_small_noise_lists_no_possible_layouts():
    rng = random.Random(8)
    data = b"".join(struct.pack(">I", b + 1) + b"\xAB\xCD\x00\x07" + rng.randbytes(2040) for b in range(2))
    result = infer_envelope(data, block_size=2048)
    assert "boundary_rule" not in result
    assert result["possible_layouts"] == []


def _be_length_at_zero_layout(pad: int = 0x00) -> tuple[bytes, list]:
    """8-byte block header; records [len BE 4][kind][00 00 00][counter BE 4][EBCDIC text, last byte
    never 0x40]; blocks padded with `pad`."""
    rng = random.Random(21)
    out, truth = bytearray(), []
    for b in range(30):
        blk = bytearray(struct.pack(">I", b + 1) + b"\xAB\xCD\x00\x07")
        while True:
            n = 12 + rng.randrange(12, 120)
            if len(blk) + n > 2048:
                break
            payload = bytearray(rng.choice(b"\x40\x40\xC1\xC2\xD4\xE2\xF1") for _ in range(n - 12))
            payload[-1] |= 1
            truth.append([len(out) + len(blk), n])
            blk += struct.pack(">I", n) + bytes([rng.choice((0x11, 0x22, 0x33)), 0, 0, 0]) + struct.pack(">I", len(truth)) + payload
        out += blk + bytes([pad]) * (2048 - len(blk))
    return bytes(out), truth


def test_big_endian_length_at_offset_zero_is_not_shifted():
    """A 4-byte big-endian length starts every record with 00 00 00. Ranking must not prefer a rule
    that starts records at their first non-zero byte (shifted 3 bytes into the length)."""
    data, truth = _be_length_at_zero_layout()
    result = infer_envelope(data, block_size=2048)
    assert result["framing"] == {"block_size": 2048, "block_header_size": 8, "block_trailer_size": 0}
    assert result["record_spans"] == truth


def test_fill_byte_other_than_zero_is_detected_and_used(mock_result):
    """Blocks padded with EBCDIC space (0x40), not 0x00: the padding byte must be found from the
    bytes and every walk must use it."""
    data, truth = _be_length_at_zero_layout(pad=0x40)
    assert all(data[s + n - 1] != 0x40 for s, n in truth)

    result = infer_envelope(data, block_size=2048)

    assert result["fill_byte"] == "0x40"
    assert result["fill_byte_source"].startswith("detected")
    assert result["framing"] == {"block_size": 2048, "block_header_size": 8, "block_trailer_size": 0}
    assert result["record_spans"] == truth
    # The mock pads with zeros, and that too is now detected rather than assumed.
    assert mock_result["fill_byte"] == "0x00"
    assert mock_result["fill_byte_source"].startswith("detected")


def _sparse_payload_layout(blocks: int = 40, block_size: int = 2048, seed: int = 31) -> tuple[bytes, list]:
    """8-byte block header; records [kind][len BE 2][00][counter BE 4] then a payload that is >= 95%
    zero bytes, like dataset images whose fields are mostly empty. The handful of non-zero bytes sit
    in the last quarter (last byte always non-zero), so the middle of every payload is empty: that is
    what collapses the payload baseline to a single value."""
    rng = random.Random(seed)
    out, truth, seq = bytearray(), [], 1
    for b in range(blocks):
        blk = bytearray(struct.pack(">I", b + 1) + b"\xAB\xCD\x00\x07")
        while True:
            n = 8 + rng.randrange(20, 200)
            if len(blk) + n > block_size:
                break
            payload = bytearray(n - 8)
            tail = range(len(payload) * 3 // 4, len(payload) - 1)
            for p in rng.sample(tail, min(3, len(tail))):
                payload[p] = rng.randrange(1, 256)
            payload[-1] = rng.randrange(1, 256)
            truth.append([len(out) + len(blk), n])
            blk += bytes([rng.choice((0x11, 0x22, 0x33))]) + struct.pack(">H", n) + b"\x00" + struct.pack(">I", seq) + payload
            seq += 1
        out += blk + bytes(block_size - len(blk))
    return bytes(out), truth


def test_true_rule_survives_sparse_payload():
    """Mostly-empty payloads make the payload baseline nearly constant, so 'fewer distinct values than
    payload' can never hold. Header behaviours (enum, counter) must still let the true rule through."""
    data, truth = _sparse_payload_layout()

    result = infer_envelope(data, block_size=2048)

    assert result["boundary_rule"] == {"block_header_size": 8, "len_offset": 1, "len_width": 2,
                                       "byte_order": "big", "scale": 1, "delta": 0, "align": 1}
    assert result["record_spans"] == truth


def test_one_label_block_does_not_defeat_the_rule(mock_audit):
    """A block that fits no rule (here EBCDIC text at the start of the file, like a tape label) must not
    stop the scanner: the rule explains every other block and the odd block is reported."""
    data = bytearray(_concat(mock_audit))
    label = ("AUDIT LABEL ".encode("cp037") * (AUDIT_BLOCK_BYTES // 12 + 1))[:AUDIT_BLOCK_BYTES]
    data[:AUDIT_BLOCK_BYTES] = label

    result = infer_envelope(bytes(data))

    assert result["boundary_rule"] == {"block_header_size": 20, "len_offset": 1, "len_width": 2,
                                       "byte_order": "big", "scale": 1, "delta": 0, "align": 1}
    assert result["unexplained_blocks"] == [0]
    assert result["unexplained_block_previews"]["0"].startswith("C1 E4 C4 C9 E3")    # "AUDIT"
    assert all(start >= AUDIT_BLOCK_BYTES for start, _ in result["record_spans"])


def test_word_aligned_filler_between_records_is_recovered(mock_result):
    """Records padded with fill up to the next 6-byte word, so the next record does not start where the
    last one ended. The filler belongs to no record."""
    rng = random.Random(41)
    out, truth, seq = bytearray(), [], 1
    for b in range(40):
        blk = bytearray(struct.pack(">I", b + 1) + b"\xAB\xCD" + bytes(5) + b"\x07")      # 12 bytes
        while True:
            n = rng.randrange(30, 151)
            filler = (-n) % 6
            if len(blk) + n + filler > 2048:
                break
            payload = bytearray(rng.randbytes(n - 7))
            payload[-1] |= 1
            truth.append([len(out) + len(blk), n])
            blk += bytes([rng.choice((0x11, 0x22, 0x33))]) + struct.pack(">H", n) + struct.pack(">I", seq) + payload
            blk += bytes(filler)
            seq += 1
        out += blk + bytes(2048 - len(blk))

    result = infer_envelope(bytes(out), block_size=2048)

    assert result["boundary_rule"]["align"] == 6
    assert result["framing"] == {"block_size": 2048, "block_header_size": 12, "block_trailer_size": 0}
    assert result["record_spans"] == truth
    assert mock_result["boundary_rule"]["align"] == 1


def test_block_size_is_inferred_for_the_mock(mock_audit):
    result = infer_envelope(_concat(mock_audit), block_size=None)
    assert result["block_size"] == AUDIT_BLOCK_BYTES
    assert result["block_size_source"].startswith("inferred")
    assert result["block_size_evidence"]["score"] >= 0.6


def test_block_size_is_inferred_for_a_2048_byte_layout():
    data, truth = _sparse_payload_layout()
    result = infer_envelope(data)
    assert result["block_size"] == 2048
    assert result["block_size_source"].startswith("inferred")
    assert result["record_spans"] == truth


def test_block_size_falls_back_with_caveat_on_noise():
    data = random.Random(12).randbytes(5400 * 40)
    result = infer_envelope(data)
    assert result["block_size"] == DEFAULT_BLOCK_SIZE == 54000    # DASDL audit default, 9000 words
    assert result["block_size_source"].startswith("default")
    assert any("could not be inferred" in c and "DASDL audit default" in c for c in result["caveats"])


def test_block_size_fallback_shrinks_for_a_file_too_short_for_the_default():
    data = random.Random(12).randbytes(5400 * 20)                  # under 3 x 54,000 bytes
    result = infer_envelope(data)
    assert result["block_size"] == SMALL_FILE_BLOCK_SIZE == 5400
    assert any("too short" in c for c in result["caveats"])


def _blind_records(tmp_path: Path, monkeypatch, checksum_trailers: bool) -> tuple[dict, list[bytes], Path]:
    out = tmp_path / ("trailer" if checksum_trailers else "plain")
    with monkeypatch.context() as mp:
        _steady_clock(mp)
        mp.setattr("shared.dmsii.audit.os.getpid", lambda: 1)
        _write_mock_audit(out, txns=40, checksum_trailers=checksum_trailers)
    data = _concat(out)
    result = infer_envelope(data)
    return result, extract_records(data, result), out


def test_checksum_trailer_inferred_and_stripped(tmp_path, monkeypatch):
    """Blocks of padding + one checksum word: the trailer is found once for the file and removed before
    the search; the records recovered (offsets mapped back to the file) are exactly those of the same
    activity written without trailers."""
    result, records, out = _blind_records(tmp_path, monkeypatch, checksum_trailers=True)
    plain_result, plain_records, _ = _blind_records(tmp_path, monkeypatch, checksum_trailers=False)

    assert result["block_trailer_size"] == 6 and plain_result["block_trailer_size"] == 0
    assert result["framing"] == {"block_size": AUDIT_BLOCK_BYTES, "block_header_size": 20, "block_trailer_size": 6}
    assert result["boundary_rule"] == plain_result["boundary_rule"]
    assert records == plain_records
    assert len(records) == len(_ground_truth_records(out))
    assert all(a % AUDIT_BLOCK_BYTES + n <= AUDIT_BLOCK_BYTES - 6 for a, n in result["record_spans"])


def test_writer_with_trailers_fills_blocks_without_overflow(tmp_path):
    w = AuditWriter(tmp_path, checksum_trailers=True)
    t = w.begin_txn()
    for i in range(1, 61):                      # ~16 KB of images in one transaction: several full blocks
        w.write_create(DatasetID.CFM, 258 * i, bytes([0x04]) + bytes(257))
    w.commit_txn(t)
    w.close()

    data = _concat(tmp_path)
    assert len(data) % AUDIT_BLOCK_BYTES == 0 and len(data) // AUDIT_BLOCK_BYTES >= 3
    dsm = [r for r in _ground_truth_records(tmp_path) if r.rtype == AuditRecordType.DSM]
    assert len(dsm) == 60


def test_no_trailer_inferred_from_full_blocks_or_plain_padding():
    """A full block is no evidence (a zero byte just before its last word is data, not padding), and a
    block ending in plain padding votes for no trailer."""
    rng = random.Random(3)
    full = [b"\xAA\xBB" + bytes(rng.choice((0, rng.randrange(1, 256))) for _ in range(1015)) + b"\x00" + b"\x11" * 6
            for _ in range(15)]
    padded = [b"\xAA\xBB" + bytes(rng.randrange(1, 256) for _ in range(600)) + b"\x00" * 422 for _ in range(15)]

    size, evidence = infer_block_trailer(full + padded, 0)

    assert size == 0
    assert evidence["votes"] == {"0": 15}


def test_redacted_scan_keeps_structure_and_drops_member_data(mock_result):
    import json
    from datastream.app.envelope_inference import REDACTED, redact

    before = json.dumps(mock_result, default=str)
    out = redact(mock_result)
    text = json.dumps(out) + format_report(out)

    assert json.dumps(mock_result, default=str) == before                      # original untouched
    secrets = ("ZEBRAFISH", "GARCIA", "ALEX", "MAIN ST", "example.com")
    for secret in secrets:
        assert secret in before, secret                                         # the unredacted scan has them
    for secret in secrets:
        assert secret not in text, secret
        assert secret.encode("cp037").hex().upper() not in text.replace(" ", "").upper(), secret
    for key in ("boundary_rule", "framing", "record_lengths", "records", "block_size", "fill_byte"):
        assert out[key] == json.loads(json.dumps(mock_result[key], default=str)), key
    header_end = out["record_header"]["upper_end"]
    assert any(f["kind"] == "enum" and f["offset"] < header_end and "01" in f["values"]
               for f in out["record_header"]["fields"])                       # header codes kept
    payload_fields = [f for f in out["record_header"]["fields"] if f["offset"] + f.get("width", 1) > header_end]
    for f in payload_fields:                         # payload positions: counts kept, values gone
        assert all(k.startswith("#") for k in f.get("values", {})) and all(
            k.startswith("#") for k in f.get("modes_by_group", {})) and f.get("value_hex", REDACTED) == REDACTED
    assert out["redacted"] is True


def test_redact_previews_and_determinants():
    from datastream.app.envelope_inference import REDACTED, redact

    out = redact({"possible_layouts": [{"preview": [{"start": 0, "length": 9, "first_bytes": "C1 C2"}]}],
                  "unexplained_block_previews": {"3": "D1 D2"},
                  "groups": {"03": {"shapes": {}, "length_determinants": [
                      {"offset": 14, "value_to_length": {"01": 258, "02": 96, "03": 96}}]}}})
    assert out["possible_layouts"][0]["preview"][0]["first_bytes"] == REDACTED
    assert out["unexplained_block_previews"] == {"3": REDACTED}
    assert out["groups"]["03"]["length_determinants"][0]["value_to_length"] == {"values": 3, "lengths": [96, 258]}


def test_a_rule_hiding_each_blocks_first_record_is_reported():
    """Every block starts with the same 10-byte record and every record ends in zero bytes: a rule with
    a longer block header (the first record inside it, every boundary moved onto the zeros) ends nearer
    the padding and ranks first. The data alone cannot decide, so the fuller rule is reported."""
    def rec(kind, payload):
        return struct.pack("<H", 4 + len(payload)) + bytes([kind, 0]) + payload
    blocks = []
    for b in range(35):
        recs = b""
        for t in range(7):
            n = b * 7 + t
            recs += rec(0x11, b"\x00\x00" + (100 + n).to_bytes(4, "little"))
            recs += rec(0x14, (7).to_bytes(2, "big") + (n * 40).to_bytes(4, "big") + bytes([n % 200 + 1]) * 20 + bytes(8))
            recs += rec(0x12, b"\x00\x00" + (100 + n).to_bytes(4, "little"))
        header = struct.pack(">I", b + 1) + b"\xAB\xCD" + b"\x5A" * 10
        blocks.append(header + recs + bytes(1014 - 16 - len(recs)) + struct.pack(">Q", b + 1)[-6:])
    result = infer_envelope(b"".join(blocks))
    if result["boundary_rule"]["block_header_size"] != 16:                    # the trap was taken
        assert result["boundary_ambiguous"] is True
        assert result["smaller_header_alternative"]["block_header_size"] == 16
        assert any("hiding each block's first record" in c for c in result["caveats"])


def test_boundary_rule_jump_variants():
    rec = bytes([0x05, 0x00, 0x14]) + b"\x00" * 17
    assert BoundaryRule(0, 1, 2, "big").jump(rec) == 20
    assert BoundaryRule(0, 1, 2, "big", scale=6).jump(rec) == 120
    assert BoundaryRule(0, 1, 2, "big", delta=3).jump(rec) == 23
    assert BoundaryRule(0, 1, 2, "little").jump(rec) == 0x1400


def test_search_returns_nothing_for_noise():
    rng = random.Random(1)
    blocks = [rng.randbytes(512) for _ in range(6)]
    assert search_boundary_rules(blocks, max_block_header=8, max_len_offset=4) == []


# ── 3b. Backup strategy: a format with NO length field at all ─────────────────

def _write_no_length_layout(block_size: int = 2048, blocks: int = 60, seed: int = 5) -> tuple[bytes, dict]:
    """12-byte block header; 8-byte record header with NO length anywhere.

    Record length is implied by kind: 0x11 -> 24, 0x22 -> 72, 0x33 -> {sub 0xA0 -> 136, 0xB0 -> 200}.
    Header: [kind][sub-kind][0x00][0x00][seq BE uint32]. Payload is random, so the only way to
    find the boundaries is to learn kind -> size.
    """
    rng = random.Random(seed)
    sizes = {0x11: 24, 0x22: 72}
    sub_sizes = {0xA0: 136, 0xB0: 200}
    out, seq = bytearray(), 1
    for b in range(blocks):
        area = bytearray()
        count = 0
        while True:
            kind = rng.choice((0x11, 0x22, 0x33))
            sub = rng.choice((0xA0, 0xB0)) if kind == 0x33 else rng.choice((0x01, 0x02))
            rec_len = sub_sizes[sub] if kind == 0x33 else sizes[kind]
            if len(area) + rec_len > block_size - 12:
                break
            payload = bytearray(rng.randbytes(rec_len - 8))
            # Random payload could, by chance, be all zero in a short record; make it not.
            payload[0] = payload[0] | 0x80
            area += bytes([kind, sub, 0, 0]) + struct.pack(">I", seq) + bytes(payload)
            seq += 1
            count += 1
        header = struct.pack(">I", b + 1) + struct.pack(">H", count) + b"\xDE\xAD" + struct.pack(">I", 12 + len(area))
        out += header + area + b"\x00" * (block_size - 12 - len(area))
    return bytes(out), {"11": 24, "22": 72, "33": {"A0": 136, "B0": 200}}


def test_backup_strategy_recovers_boundaries_when_there_is_no_length_field():
    data, true_table = _write_no_length_layout()
    result = infer_envelope(data, block_size=2048)

    # Strategy A must fail (there is nothing to find) and Strategy B must take over.
    assert result["boundary_candidates"] == []
    assert result["boundary_strategy"] == "size_table"
    r = result["boundary_rule"]
    assert r["block_header_size"] == 12
    assert r["key_offsets"] == [0, 1]
    assert r["table"] == true_table
    assert any("No length field found" in c for c in result["caveats"])

    # With the boundaries right, the header analysis proceeds exactly as in the length case.
    h = result["record_header"]
    assert h["definite_end"] == 8
    by_offset = {f["offset"]: f for f in h["fields"]}
    assert by_offset[0]["kind"] == "enum" and by_offset[0].get("decides_record_length") is True
    counter = next(f for f in h["fields"] if f["kind"] == "counter" and f["offset"] + f["width"] == 8)
    assert "big_uint" in counter["counter_under"]
    assert result["suggested_reader_config"]["length_field"] is None
    assert result["suggested_reader_config"]["size_table"] == true_table

    bh_fields = result["block_header"]["fields"]
    bh = {(f["offset"], f["width"]): f for f in bh_fields}
    assert bh[(4, 2)]["kind"] == "equals_records_in_block"
    # The DEAD marker is followed by a 4-byte "bytes used" whose high bytes never move in a
    # 2 KB block, so the scanner merges them into one constant run; the marker is its prefix.
    marker = next(f for f in bh_fields if f["kind"] == "constant" and f["offset"] == 6)
    assert marker["value_hex"].startswith("DEAD")
    block_counter = next(f for f in bh_fields if f["kind"] == "counter" and f["offset"] + f["width"] == 4)
    assert "big_uint" in block_counter["counter_under"]


def test_backup_strategy_agrees_with_length_walk_on_mock(mock_result):
    assert mock_result["boundary_strategy"] == "length_field"
    assert mock_result["size_table_agrees"] is True
    top = mock_result["size_table_candidates"][0]
    assert top["block_header_size"] == 20 and top["records"] == mock_result["records"]
    assert top["key_offsets"] == [0, 2]      # kind byte, then the low length byte it needs for images


def test_both_strategies_fail_honestly_when_sizes_follow_no_header_rule():
    """Records whose length is random and recorded nowhere: there is nothing to learn."""
    rng = random.Random(9)
    out = bytearray()
    for b in range(30):
        area = bytearray()
        while True:
            rec_len = rng.randrange(16, 200)
            if len(area) + rec_len > 1024 - 8:
                break
            area += bytes([0x55, 0x00]) + struct.pack(">I", b) + b"\x00\x00" + rng.randbytes(rec_len - 8)
        out += struct.pack(">II", b, len(area)) + area + b"\x00" * (1024 - 8 - len(area))
    result = infer_envelope(bytes(out), block_size=1024)

    assert "boundary_rule" not in result
    assert any("No record-boundary rule found" in c for c in result["caveats"])


# ── 4. Report / CLI ───────────────────────────────────────────────────────────

def test_report_and_cli_smoke(mock_audit, mock_result, capsys, monkeypatch):
    text = format_report(mock_result)
    assert "boundary rule: block header 20 bytes" in text
    assert "cross-check (size table from header shape, no length used): same boundaries" in text
    assert "record header: definite end 10" in text
    assert "BTR" not in text   # behaviour only, never names

    # Exercise the CLI path (file loading, argument parsing, printing) without paying for a
    # second full inference on the same bytes.
    import datastream.app.envelope_inference as mod
    monkeypatch.setattr(mod, "infer_envelope", lambda data, **kw: mock_result)
    assert main([str(mock_audit), "--known-text", KNOWN_LAST_NAME]) == 0
    out = capsys.readouterr().out
    assert "known text 'ZEBRAFISH'" in out
