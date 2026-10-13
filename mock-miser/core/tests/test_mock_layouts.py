"""The mock's layout files must decode its records exactly as its hard-coded unpackers + the current
event conversion (cents -> dollars) do, and the committed JSON files must match the code."""
from datetime import date

import pytest

from app.dmsii.mock_layouts import LAYOUT_DIR, mock_layouts
from app.dmsii.record import (pack_loan, pack_member, pack_share, pack_transaction, unpack_loan, unpack_member,
                              unpack_share, unpack_transaction)
from app.models.loan import Loan
from app.models.member import Member
from app.models.share import Share
from app.models.transaction import AccountType, TransCode, Transaction
from shared.dmsii.layout import load_layout
from shared.dmsii.record_decode import decode_record, json_values

CENTS = {"SAVINGS": {"balance", "avail_balance", "minimum_balance", "ytd_int"},
         "LOAN": {"orig_amt", "cur_bal", "pmt_amt", "ytd_int"},
         "SAVINGS_HIST": {"amt", "bal_after"}, "LOAN_HIST": {"amt", "bal_after"}}

CASES = [
    ("CFM", pack_member, unpack_member,
     Member(member_nbr=4021, last_name="OKAFOR", first_name="ADA", tax_id_nbr="012345678",
            birth_date=date(1979, 3, 4), city="LISLE", phone_home="6305550142", dt_opened=date(2024, 5, 6))),
    ("CFM", pack_member, unpack_member, Member(member_nbr=7, last_name="LEE", first_name="JO", dt_opened=date(2020, 1, 2))),
    ("SAVINGS", pack_share, unpack_share,
     Share(member_nbr=4021, acct_nbr=1, balance=123456, avail_balance=-500, interest_rate=125,
           opening_dt=date(2024, 5, 6), dt_last_act=date(2024, 6, 1))),
    ("LOAN", pack_loan, unpack_loan,
     Loan(member_nbr=4021, acct_nbr=2, orig_amt=1_000_00, cur_bal=900_00, interest_rate=699, pmt_amt=50_00,
          opening_dt=date(2024, 5, 6), next_due_dt=date(2024, 7, 1), days_past_due=12)),
    ("SAVINGS_HIST", pack_transaction, unpack_transaction,
     Transaction(trans_seq=99, member_nbr=4021, acct_nbr=1, account_type=AccountType.SHARE,
                 trn_code=TransCode.DEPOSIT, trn_dt=date(2024, 2, 1), trn_tm=134501, amt=100_00,
                 bal_after=223_456, desc="BRANCH DEPOSIT", trace_nbr="T-1")),
]


@pytest.mark.parametrize("dataset,pack,unpack,model", CASES, ids=[c[0] for c in CASES])
def test_layout_decodes_like_the_hard_coded_unpacker(dataset, pack, unpack, model):
    image = pack(model, rsn=3)
    expected = unpack(image).model_dump(mode="json")
    for k in CENTS.get(dataset, ()):
        expected[k] = round(expected[k] / 100, 2)

    rec = decode_record(image, mock_layouts()[dataset])

    assert rec.problems == []
    assert json_values(rec.values) == expected


def test_committed_layout_files_match_the_code():
    for name, lay in mock_layouts().items():
        assert load_layout(LAYOUT_DIR / f"{name}.json") == lay, f"regenerate: python -m app.dmsii.mock_layouts"
