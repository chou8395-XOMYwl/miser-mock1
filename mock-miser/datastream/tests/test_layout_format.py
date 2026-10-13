"""Record layout file format (shared/dmsii/layout.py): what is accepted, what is refused and why."""
import pytest

from shared.dmsii.layout import LayoutError, layout_from_dict, load_layout, save_layout


def _layout(fields, record_size=48, **extra):
    return {"format": "dmsii-record-layout", "version": 1, "dataset": "D", "record_size": record_size,
            "fields": fields, **extra}


# DASDL manual 8600 0213-423, Appendix C, Example 3 (STORE printout, offsets in digits):
#   RT 0=(0,0) 2 | N 2=(0,2) 3 | F 5=(0,5) 1 | L 12=(1,0) 12 | 1: N1 6=(0,6) 8, B1 14=(1,2) 1, L1 36=(3,0) 12
# Data items are given in the record area; link items (L, L1) at their place on disk, where they are
# not part of the record area. One layout describes one of those spaces, so the record-area layout
# leaves the links out, and mixing the two is refused as an overlap.
_EXAMPLE_3_DATA = [
    {"name": "RT", "type": "NUMBER", "offset": 0, "size": 2},
    {"name": "N", "type": "NUMBER", "offset": 2, "size": 3},
    {"name": "F", "type": "FIELD", "offset": 5, "size": 1},
    {"name": "N1", "type": "NUMBER", "offset": 6, "size": 8, "variant": 1},
    {"name": "B1", "type": "BOOLEAN", "offset": 14, "size": 1, "variant": 1},
]
MANUAL_EXAMPLE_3 = _layout(_EXAMPLE_3_DATA, record_size=24, record_type_field="RT",
                           source="DASDL manual Appendix C, Example 3 (record area)")


def test_manual_store_printout_is_a_valid_layout():
    lay = layout_from_dict(MANUAL_EXAMPLE_3)
    assert lay.record_type_field == "RT"
    assert [f.name for f in lay.fields_for(None)] == ["RT", "N", "F"]
    assert [f.name for f in lay.fields_for(1)] == ["RT", "N", "F", "N1", "B1"]
    assert lay.field("N").offset == 2 and lay.field("N").size == 3    # starts mid-byte (digit 2 = byte 1)


def test_mixing_disk_link_offsets_into_the_record_area_is_refused():
    mixed = _layout(_EXAMPLE_3_DATA + [{"name": "L", "type": "BYTES", "offset": 12, "size": 12}], record_size=48)
    with pytest.raises(LayoutError, match="N1 and L overlap"):
        layout_from_dict(mixed)


def test_round_trip(tmp_path):
    lay = layout_from_dict(MANUAL_EXAMPLE_3)
    save_layout(lay, tmp_path / "d.json")
    assert load_layout(tmp_path / "d.json") == lay


def test_every_problem_is_reported_at_once():
    bad = _layout([
        {"name": "A", "type": "ALPHA", "offset": 1, "size": 4},              # mid-byte ALPHA
        {"name": "B", "type": "NUMBER", "offset": 2, "size": 5},             # overlaps A
        {"name": "C", "type": "REAL", "offset": 20, "size": 6},              # REAL must be 12 digits
        {"name": "D", "type": "PACKED", "offset": 40, "size": 4},            # unknown type
        {"name": "E", "type": "NUMBER", "offset": 46, "size": 4},            # runs past the record
        {"name": "A", "type": "NUMBER", "offset": 30, "size": 2, "interpret": "date:DDMM"},
    ], record_type_field="Z")
    with pytest.raises(LayoutError) as err:
        layout_from_dict(bad)
    text = " | ".join(err.value.problems)
    for expected in ("byte boundaries", "A and B overlap", "REAL is one 48-bit word", "type must be one of",
                     "past record_size", "duplicate name", "interpret must be one of",
                     "record_type_field 'Z' is not a field"):
        assert expected in text, expected


def test_header_problems():
    with pytest.raises(LayoutError) as err:
        layout_from_dict({"format": "other", "version": 2, "fields": []})
    assert len(err.value.problems) >= 4
