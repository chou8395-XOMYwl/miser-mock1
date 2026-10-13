"""Tests for the CFM layout fuzzer itself: encodings, layouts, simulation, and the scorer."""
import random
from collections import Counter
from datetime import date

import pytest

from app.fuzz.cfm_fields import ADDRESS_BLOCK, load_cfm_fields
from app.fuzz.encodings import (DATE5_FORMATS, DATE8_FORMATS, NUMBER_ENCODINGS, date_to_number,
                                decode_number, encode_number, number_to_date, number_width)
from app.fuzz.layout import random_layout
from app.fuzz.run import run_round, samples_from
from app.fuzz.score import score
from app.fuzz.simulation import simulate
from shared.dmsii.encoding import encode_numeric


@pytest.fixture(scope="module")
def specs():
    return load_cfm_fields()


def test_cfm_fields_drop_group_items_and_expand_repeats(specs):
    names = [s.name for s in specs]
    assert len(names) == len(set(names)) == 208
    assert "CFM-LINES" not in names and "CFM-CSZ" not in names
    assert all(n in names for n in ADDRESS_BLOCK)
    assert sum(n.startswith("CFM-EXP-DT{") for n in names) == 6


def test_number_encodings_round_trip_and_match_the_mock():
    rng = random.Random(1)
    for _ in range(3000):
        d = rng.randint(1, 16)
        v = rng.randint(-(10 ** d - 1), 10 ** d - 1)
        for enc in NUMBER_ENCODINGS:
            raw = encode_number(v, d, enc)
            assert len(raw) == number_width(d, enc)
            assert decode_number(raw, d, enc) == v
        if v >= 0:
            assert encode_number(v, d, "packed_left") == encode_numeric(v, d)


def test_date_formats_round_trip():
    for fmt in DATE5_FORMATS + DATE8_FORMATS:
        for d in (date(1999, 12, 31), date(2026, 10, 2), date(1960, 2, 29)):
            assert number_to_date(date_to_number(d, fmt), fmt) == d


def test_layouts_are_contiguous_and_keep_the_address_block(specs):
    for seed in range(10):
        lay = random_layout(specs, random.Random(seed))
        pos = 0
        for f in lay.fields:
            assert f.offset == pos
            pos += f.length
        assert pos == lay.length and lay.length % 6 == 0
        names = [f.name for f in lay.fields if f.spec]
        i = names.index(ADDRESS_BLOCK[0])
        assert names[i:i + len(ADDRESS_BLOCK)] == ADDRESS_BLOCK


def test_simulation_history_is_consistent(specs, tmp_path):
    rng = random.Random(4)
    lay = random_layout(specs, rng)
    events = simulate(specs, lay, rng, customers=60, transactions=400)
    ops = Counter(e.op for e in events)
    assert ops["CREATE"] >= 60 and ops["MODIFY"] > 300
    last = {}
    for e in events:
        if e.before_bytes is not None:
            assert last[e.customer] == e.before_bytes  # before image = previous after image
        last[e.customer] = e.after_bytes
        if e.op == "MODIFY" and e.code == "MAM":
            assert e.changed <= set(e.after)


def test_each_transaction_is_its_own_btr_to_etr(specs, tmp_path):
    from shared.dmsii.audit import AuditWriter
    from datastream.app.reader import AuditReader
    from datastream.app.cursor import Cursor
    rng = random.Random(8)
    lay = random_layout(specs, rng)
    writer = AuditWriter(tmp_path)
    events = simulate(specs, lay, rng, customers=20, transactions=80, writer=writer)
    writer.close()
    kinds = [r.rtype.name for _, _, r in AuditReader(tmp_path, Cursor(1, 0)).read_records()]
    shapes, cur = [], None
    for k in kinds:
        if k == "BTR":
            cur = []
        elif k == "ETR":
            shapes.append(tuple(cur))
            cur = None
        elif k in ("BIO", "DSM"):
            cur.append(k)
    expected = {"CREATE": ("DSM",), "MODIFY": ("BIO", "DSM"), "DELETE": ("BIO",)}
    assert shapes == [expected[e.op] for e in events]
    assert kinds.count("BTR") == kinds.count("ETR") == kinds.count("QP") == len(events)


def test_scorer_gives_a_perfect_score_to_the_true_layout(specs):
    rng = random.Random(5)
    lay = random_layout(specs, rng, number="packed_left", filler_rate=0.05, pointers=4)
    samples = samples_from(simulate(specs, lay, rng, 80, 300))
    kind = {"text": "text", "number": "packed", "pointer": "pointer_6", "padding": "padding",
            "date5": "packed", "date8": "packed", "header": "binary", "filler": "binary"}
    oracle = [{"name": f.name, "offset": f.offset, "length": f.length, "kind": kind[f.kind],
               **({"pad_last_nibble": f.spec.digits % 2 == 0} if f.spec and f.spec.type == "N" else {})}
              for f in lay.fields]
    r = score(lay, oracle, samples)
    assert r["boundary_recall"] == r["boundary_precision"] == r["exact_fields"] == 1.0
    assert r["value_text"] == r["value_number"] == 1.0


def test_a_fuzz_round_runs_and_scores(specs):
    r = run_round(seed=2, customers=60, transactions=300, number="packed_left")
    assert 0.0 <= r["boundary_recall"] <= 1.0 and r["samples"] > 100
