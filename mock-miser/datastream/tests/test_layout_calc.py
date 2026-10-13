"""Layout calculator (shared/dmsii/layout_calc.py) against the DASDL manual's own examples."""
import pytest

from shared.dmsii.layout_calc import compute_layout


def _pos(lay):
    return {f.name: (f.offset, f.size) for f in lay.fields}


def test_manual_example_3_matches_the_store_printout():
    """Appendix C, Example 3, compiler STORE printout: RT (0,0) 2 | N (0,2) 3 | F (0,5) 1 |
    variant 1: N1 (0,6) 8, B1 (1,2) 1. Links L, L1 are on disk only."""
    lay = compute_layout("D", [
        {"name": "N", "kind": "NUMBER", "digits": 3},
        {"name": "F", "kind": "FIELD", "bits": 1},
        {"name": "RT", "kind": "RECORD_TYPE", "max": 17},
        {"name": "L", "kind": "LINK"},
    ], variants={1: [{"name": "L1", "kind": "LINK"}, {"name": "N1", "kind": "NUMBER", "digits": 8},
                     {"name": "B1", "kind": "BOOLEAN"}]})
    assert _pos(lay) == {"RT": (0, 2), "N": (2, 3), "F": (5, 1), "N1": (6, 8), "B1": (14, 1)}
    assert lay.record_type_field == "RT"


def test_manual_example_1_matches_figure_c3():
    """Appendix C, Example 1 (Figure C-3): M ends mid-byte, so the REAL R is padded to the next byte;
    in variant 1 A1 (ALPHA) is padded to a byte after B1."""
    lay = compute_layout("D", [
        {"name": "N", "kind": "NUMBER", "digits": 3}, {"name": "F", "kind": "FIELD", "bits": 1},
        {"name": "RT", "kind": "RECORD_TYPE", "max": 17}, {"name": "LC", "kind": "LINK"},
        {"name": "M", "kind": "NUMBER", "digits": 7}, {"name": "R", "kind": "REAL"},
    ], variants={1: [{"name": "LC1", "kind": "LINK"}, {"name": "N1", "kind": "NUMBER", "digits": 8},
                     {"name": "B1", "kind": "BOOLEAN"}, {"name": "A1", "kind": "ALPHA", "length": 2}],
                 7: [{"name": "A7", "kind": "ALPHA", "length": 3}, {"name": "LV7", "kind": "LINK"}]})
    p = _pos(lay)
    assert (p["M"], p["R"]) == ((6, 7), (14, 12))
    assert (p["N1"], p["B1"], p["A1"], p["A7"]) == ((26, 8), (34, 1), (36, 4), (26, 6))


def test_signed_scaled_numbers_pack_digit_by_digit_and_group_is_byte_aligned():
    lay = compute_layout("X", [
        {"name": "A", "kind": "NUMBER", "digits": 6, "signed": True},          # 7 digits: ends mid-byte
        {"name": "B", "kind": "NUMBER", "digits": 7, "signed": True, "scale": 2},
        {"name": "G", "kind": "GROUP", "items": [{"name": "G1", "kind": "NUMBER", "digits": 3},
                                                 {"name": "G2", "kind": "ALPHA", "length": 1}]},
    ], extended=True)
    p = _pos(lay)
    assert p["TRANSTAMP"] == (0, 12) and p["RSN"] == (12, 12)
    assert (p["A"], p["B"]) == ((24, 7), (31, 8))                             # B starts mid-byte
    assert (p["G1"], p["G2"]) == ((40, 3), (44, 2))                           # group on a byte; G2 too
    assert lay.field("B").scale == 2 and lay.record_size % 12 == 0


@pytest.mark.parametrize("item", [{"name": "C", "kind": "COUNT"}, {"name": "P", "kind": "POPULATION"},
                                  {"name": "O", "kind": "NUMBER", "digits": 2, "occurs": 5}])
def test_unconfirmed_kinds_are_refused(item):
    with pytest.raises(ValueError, match="not supported yet"):
        compute_layout("X", [item])
