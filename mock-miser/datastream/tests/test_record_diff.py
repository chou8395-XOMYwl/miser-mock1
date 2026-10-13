"""Field-by-field before/after differences (shared/dmsii/record_diff.py)."""
from datetime import date

import pytest

from shared.dmsii.layout import layout_from_dict
from shared.dmsii.record_diff import FieldChange, diff_records

from datastream.tests.test_layout_format import MANUAL_EXAMPLE_3
from datastream.tests.test_record_decode import MOCK_CFM, Member, pack_member

LAYOUT = layout_from_dict(MOCK_CFM)


def _member(**kw):
    base = dict(member_nbr=4021, last_name="OKAFOR", first_name="ADA", city="LISLE", state="IL",
                phone_home="6305550142", dt_opened=date(2024, 5, 6))
    return Member(**{**base, **kw})


def test_modify_reports_only_the_changed_field():
    d = diff_records(pack_member(_member(), rsn=7), pack_member(_member(city="AURORA"), rsn=7), LAYOUT)
    assert d.op == "modify"
    assert d.changes == [FieldChange("CITY", "LISLE", "AURORA")]
    assert d.unmapped == [] and d.problems == []


def test_several_changes_in_layout_order():
    d = diff_records(pack_member(_member(), rsn=7),
                     pack_member(_member(last_name="OKAFOR-BELL", phone_home="6305550199"), rsn=7), LAYOUT)
    assert [c.field for c in d.changes] == ["LAST-NAME", "PHONE-HOME"]
    assert d.changes[1] == FieldChange("PHONE-HOME", 6305550142, 6305550199)


def test_change_outside_every_field_is_unmapped():
    """The mock layout above leaves out the record prefix (bytes 2-13: transtamp, RSN). A change there
    is reported as unmapped digits: on real data, a sign the layout is missing a field."""
    d = diff_records(pack_member(_member(), rsn=7), pack_member(_member(), rsn=8), LAYOUT)
    assert d.changes == []
    assert d.unmapped and all(4 <= s and e <= 28 for s, e in d.unmapped)


def test_create_and_delete_list_every_field():
    image = pack_member(_member(), rsn=7)
    created = diff_records(None, image, LAYOUT)
    deleted = diff_records(image, None, LAYOUT)
    assert created.op == "create" and deleted.op == "delete"
    assert len(created.changes) == len(deleted.changes) == len(LAYOUT.fields)
    assert FieldChange("CITY", None, "LISLE") in created.changes
    assert FieldChange("CITY", "LISLE", None) in deleted.changes


def test_record_type_change_covers_fields_of_both_variants():
    lay = layout_from_dict(MANUAL_EXAMPLE_3)
    before = bytes.fromhex("01" "123" "1" "12345678" "1" + "0" * 9)    # type 1: has N1, B1
    after = bytes.fromhex("02" "123" "1" + "0" * 18)                   # type 2: no variant fields
    d = diff_records(before, after, lay)
    assert [c.field for c in d.changes] == ["RT", "N1", "B1"]
    assert FieldChange("N1", 12345678, None) in d.changes


def test_needs_at_least_one_image():
    with pytest.raises(ValueError):
        diff_records(None, None, LAYOUT)
