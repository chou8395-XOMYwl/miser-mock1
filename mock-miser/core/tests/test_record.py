"""Tests for app/dmsii/record.py — pack/unpack round-trips and binary layout."""
import struct
from datetime import date

import pytest

from shared.dmsii.constants import (
    MEMBER_RECORD_SIZE, SHARE_RECORD_SIZE, LOAN_RECORD_SIZE, TRANSACTION_RECORD_SIZE,
    RECORD_STATUS_NORMAL, WORD_SIZE, NULL_PTR,
    MEMBER_SHARES_HEAD_OFFSET, MEMBER_LOANS_HEAD_OFFSET,
    SHARE_OWNER_PTR_OFFSET, SHARE_NEXT_PTR_OFFSET, SHARE_PREV_PTR_OFFSET,
    SHARE_TRANS_HEAD_OFFSET,
    LOAN_OWNER_PTR_OFFSET, LOAN_NEXT_PTR_OFFSET, LOAN_PREV_PTR_OFFSET,
    LOAN_TRANS_HEAD_OFFSET,
    TXN_OWNER_PTR_OFFSET, TXN_NEXT_PTR_OFFSET, TXN_PREV_PTR_OFFSET,
)
from shared.dmsii.encoding import encode_aa
from app.dmsii.record import (
    pack_member, unpack_member,
    pack_share, unpack_share,
    pack_loan, unpack_loan,
    pack_transaction, unpack_transaction,
    get_rsn, get_ptr_bytes,
)
from app.models.member import Member, MemberStatus
from app.models.share import Share, ShareType, ShareStatus
from app.models.loan import Loan, LoanType, LoanStatus, PaymentFreq
from app.models.transaction import Transaction, TransCode, AccountType
from datastream.app.decoder import decode_image
from datastream.app.schema import AuditSchemaConfig


# ── Sample model builders ──────────────────────────────────────────────────────

def _member(**kw) -> Member:
    defaults = dict(
        member_nbr=1, last_name="SMITH", first_name="JOHN", middle_name="Q",
        tax_id_nbr="123456789", tax_id_type="S", birth_date=date(1980, 5, 15),
        addr_line_1="123 MAIN ST", addr_line_2="APT 4B",
        city="SPRINGFIELD", state="IL", zip="62701",
        phone_home="5551234567", bus_phone="",
        email="JSMITH@EXAMPLE.COM",
        dt_opened=date(2020, 1, 15),
        status=MemberStatus.ACTIVE, cust_type="RE",
    )
    defaults.update(kw)
    return Member(**defaults)


def _share(**kw) -> Share:
    defaults = dict(
        member_nbr=1, acct_nbr=1, share_type=ShareType.SAVINGS,
        opening_dt=date(2020, 1, 15), status=ShareStatus.ACTIVE,
        balance=50000, avail_balance=50000, interest_rate=0, dividend_rate=50,
        maturity_date=None, minimum_balance=0, ytd_int=0,
        dt_last_act=date(2024, 6, 1),
    )
    defaults.update(kw)
    return Share(**defaults)


def _loan(**kw) -> Loan:
    defaults = dict(
        member_nbr=1, acct_nbr=1, loan_type=LoanType.AUTO,
        opening_dt=date(2022, 3, 1), maturity_date=date(2027, 3, 1),
        status=LoanStatus.ACTIVE, orig_amt=1000000, cur_bal=900000,
        interest_rate=699, pmt_amt=19700, pmt_freq=PaymentFreq.MONTHLY,
        next_due_dt=date(2024, 7, 1), days_past_due=0, ytd_int=3500,
    )
    defaults.update(kw)
    return Loan(**defaults)


def _transaction(**kw) -> Transaction:
    defaults = dict(
        trans_seq=1, member_nbr=1, acct_nbr=1, account_type=AccountType.SHARE,
        trn_code=TransCode.DEPOSIT, trn_dt=date(2024, 6, 1),
        trn_tm=143000, amt=10000, bal_after=60000,
        desc="PAYROLL DEP", tel_nbr="SYS",
        trace_nbr="TRC123", rev_flag="N",
    )
    defaults.update(kw)
    return Transaction(**defaults)


# ── Helper: check header bytes ─────────────────────────────────────────────────

def _header_status(record: bytes) -> int:
    return (record[0] >> 4) & 0xF


def _header_word_count(record: bytes) -> int:
    hdr = struct.unpack(">H", record[0:2])[0]
    return hdr & 0x0FFF


# ── MEMBER ─────────────────────────────────────────────────────────────────────

class TestPackMember:
    def test_size(self):
        assert len(pack_member(_member(), rsn=1)) == MEMBER_RECORD_SIZE

    def test_word_aligned(self):
        assert MEMBER_RECORD_SIZE % WORD_SIZE == 0

    def test_header_status_normal(self):
        rec = pack_member(_member(), rsn=1)
        assert _header_status(rec) == RECORD_STATUS_NORMAL

    def test_header_word_count(self):
        rec = pack_member(_member(), rsn=1)
        assert _header_word_count(rec) == MEMBER_RECORD_SIZE // WORD_SIZE

    def test_rsn_stored(self):
        rec = pack_member(_member(), rsn=42)
        assert get_rsn(rec) == 42

    def test_null_pointers_by_default(self):
        rec = pack_member(_member(), rsn=1)
        assert rec[MEMBER_SHARES_HEAD_OFFSET:MEMBER_SHARES_HEAD_OFFSET+6] == NULL_PTR
        assert rec[MEMBER_LOANS_HEAD_OFFSET:MEMBER_LOANS_HEAD_OFFSET+6] == NULL_PTR

    def test_explicit_pointers(self):
        sh_ptr = encode_aa(258)
        ln_ptr = encode_aa(512)
        rec = pack_member(_member(), rsn=1, shares_head=sh_ptr, loans_head=ln_ptr)
        assert rec[MEMBER_SHARES_HEAD_OFFSET:MEMBER_SHARES_HEAD_OFFSET+6] == sh_ptr
        assert rec[MEMBER_LOANS_HEAD_OFFSET:MEMBER_LOANS_HEAD_OFFSET+6] == ln_ptr

    def test_round_trip_basic_fields(self):
        m = _member()
        rec = pack_member(m, rsn=1)
        m2 = unpack_member(rec)
        assert m2 is not None
        assert m2.member_nbr  == m.member_nbr
        assert m2.last_name   == m.last_name
        assert m2.first_name  == m.first_name
        assert m2.middle_name == m.middle_name
        assert m2.birth_date  == m.birth_date
        assert m2.dt_opened   == m.dt_opened
        assert m2.status      == m.status
        assert m2.cust_type   == m.cust_type

    def test_round_trip_address(self):
        m = _member()
        m2 = unpack_member(pack_member(m, rsn=1))
        assert m2.addr_line_1 == m.addr_line_1
        assert m2.city        == m.city
        assert m2.state       == m.state
        assert m2.zip         == m.zip

    def test_round_trip_tax_id(self):
        m = _member(tax_id_nbr="123456789")
        m2 = unpack_member(pack_member(m, rsn=1))
        assert m2.tax_id_nbr == "123456789"

    def test_round_trip_empty_tax_id(self):
        m = _member(tax_id_nbr="")
        m2 = unpack_member(pack_member(m, rsn=1))
        assert m2.tax_id_nbr == ""

    def test_round_trip_phone(self):
        m = _member(phone_home="5551234567")
        m2 = unpack_member(pack_member(m, rsn=1))
        assert m2.phone_home == "5551234567"

    def test_round_trip_email(self):
        m = _member(email="TEST@EXAMPLE.COM")
        m2 = unpack_member(pack_member(m, rsn=1))
        assert m2.email == "TEST@EXAMPLE.COM"

    def test_unpack_returns_none_for_zeroed_record(self):
        assert unpack_member(bytes(MEMBER_RECORD_SIZE)) is None

    def test_different_member_nbrs(self):
        for nbr in [1, 100, 999999]:
            rec = pack_member(_member(member_nbr=nbr), rsn=1)
            m2 = unpack_member(rec)
            assert m2.member_nbr == nbr


# ── SHARE ──────────────────────────────────────────────────────────────────────

class TestPackShare:
    def test_size(self):
        assert len(pack_share(_share(), rsn=1)) == SHARE_RECORD_SIZE

    def test_word_aligned(self):
        assert SHARE_RECORD_SIZE % WORD_SIZE == 0

    def test_header_status_normal(self):
        rec = pack_share(_share(), rsn=1)
        assert _header_status(rec) == RECORD_STATUS_NORMAL

    def test_rsn_stored(self):
        rec = pack_share(_share(), rsn=7)
        assert get_rsn(rec) == 7

    def test_null_pointers_by_default(self):
        rec = pack_share(_share(), rsn=1)
        assert get_ptr_bytes(rec, SHARE_OWNER_PTR_OFFSET) == NULL_PTR
        assert get_ptr_bytes(rec, SHARE_NEXT_PTR_OFFSET) == NULL_PTR
        assert get_ptr_bytes(rec, SHARE_PREV_PTR_OFFSET) == NULL_PTR
        assert get_ptr_bytes(rec, SHARE_TRANS_HEAD_OFFSET) == NULL_PTR

    def test_explicit_pointers(self):
        own = encode_aa(100); nxt = encode_aa(200); prv = encode_aa(300); txh = encode_aa(400)
        rec = pack_share(_share(), rsn=1, owner_ptr=own, next_ptr=nxt, prev_ptr=prv, trans_head=txh)
        assert get_ptr_bytes(rec, SHARE_OWNER_PTR_OFFSET)  == own
        assert get_ptr_bytes(rec, SHARE_NEXT_PTR_OFFSET)   == nxt
        assert get_ptr_bytes(rec, SHARE_PREV_PTR_OFFSET)   == prv
        assert get_ptr_bytes(rec, SHARE_TRANS_HEAD_OFFSET) == txh

    def test_round_trip(self):
        s = _share()
        s2 = unpack_share(pack_share(s, rsn=1))
        assert s2 is not None
        assert s2.member_nbr    == s.member_nbr
        assert s2.acct_nbr      == s.acct_nbr
        assert s2.share_type    == s.share_type
        assert s2.status        == s.status
        assert s2.balance       == s.balance
        assert s2.avail_balance == s.avail_balance
        assert s2.interest_rate == s.interest_rate
        assert s2.dividend_rate == s.dividend_rate
        assert s2.ytd_int       == s.ytd_int
        assert s2.opening_dt    == s.opening_dt
        assert s2.dt_last_act   == s.dt_last_act

    def test_round_trip_zero_balance(self):
        s = _share(balance=0, avail_balance=0)
        s2 = unpack_share(pack_share(s, rsn=1))
        assert s2.balance == 0

    def test_round_trip_large_balance(self):
        s = _share(balance=99999999, avail_balance=99999999)
        s2 = unpack_share(pack_share(s, rsn=1))
        assert s2.balance == 99999999

    def test_unpack_returns_none_for_zeroed(self):
        assert unpack_share(bytes(SHARE_RECORD_SIZE)) is None


# ── LOAN ───────────────────────────────────────────────────────────────────────

class TestPackLoan:
    def test_size(self):
        assert len(pack_loan(_loan(), rsn=1)) == LOAN_RECORD_SIZE

    def test_word_aligned(self):
        assert LOAN_RECORD_SIZE % WORD_SIZE == 0

    def test_header_status_normal(self):
        rec = pack_loan(_loan(), rsn=1)
        assert _header_status(rec) == RECORD_STATUS_NORMAL

    def test_rsn_stored(self):
        rec = pack_loan(_loan(), rsn=5)
        assert get_rsn(rec) == 5

    def test_null_pointers_by_default(self):
        rec = pack_loan(_loan(), rsn=1)
        assert get_ptr_bytes(rec, LOAN_OWNER_PTR_OFFSET)  == NULL_PTR
        assert get_ptr_bytes(rec, LOAN_NEXT_PTR_OFFSET)   == NULL_PTR
        assert get_ptr_bytes(rec, LOAN_PREV_PTR_OFFSET)   == NULL_PTR
        assert get_ptr_bytes(rec, LOAN_TRANS_HEAD_OFFSET) == NULL_PTR

    def test_round_trip(self):
        l = _loan()
        l2 = unpack_loan(pack_loan(l, rsn=1))
        assert l2 is not None
        assert l2.member_nbr    == l.member_nbr
        assert l2.acct_nbr      == l.acct_nbr
        assert l2.loan_type     == l.loan_type
        assert l2.status        == l.status
        assert l2.orig_amt      == l.orig_amt
        assert l2.cur_bal       == l.cur_bal
        assert l2.interest_rate == l.interest_rate
        assert l2.pmt_amt       == l.pmt_amt
        assert l2.pmt_freq      == l.pmt_freq
        assert l2.days_past_due == l.days_past_due
        assert l2.ytd_int       == l.ytd_int
        assert l2.opening_dt    == l.opening_dt
        assert l2.maturity_date == l.maturity_date
        assert l2.next_due_dt   == l.next_due_dt

    def test_round_trip_none_dates(self):
        l = _loan(maturity_date=None, next_due_dt=None)
        l2 = unpack_loan(pack_loan(l, rsn=1))
        assert l2.maturity_date is None
        assert l2.next_due_dt is None

    def test_unpack_returns_none_for_zeroed(self):
        assert unpack_loan(bytes(LOAN_RECORD_SIZE)) is None


# ── TRANSACTION ────────────────────────────────────────────────────────────────

class TestPackTransaction:
    def test_size(self):
        assert len(pack_transaction(_transaction(), rsn=1)) == TRANSACTION_RECORD_SIZE

    def test_word_aligned(self):
        assert TRANSACTION_RECORD_SIZE % WORD_SIZE == 0

    def test_header_status_normal(self):
        rec = pack_transaction(_transaction(), rsn=1)
        assert _header_status(rec) == RECORD_STATUS_NORMAL

    def test_rsn_stored(self):
        rec = pack_transaction(_transaction(), rsn=99)
        assert get_rsn(rec) == 99

    def test_null_pointers_by_default(self):
        rec = pack_transaction(_transaction(), rsn=1)
        assert get_ptr_bytes(rec, TXN_OWNER_PTR_OFFSET) == NULL_PTR
        assert get_ptr_bytes(rec, TXN_NEXT_PTR_OFFSET)  == NULL_PTR
        assert get_ptr_bytes(rec, TXN_PREV_PTR_OFFSET)  == NULL_PTR

    def test_explicit_pointers(self):
        own = encode_aa(500); nxt = encode_aa(626); prv = encode_aa(374)
        rec = pack_transaction(_transaction(), rsn=1, owner_ptr=own, next_ptr=nxt, prev_ptr=prv)
        assert get_ptr_bytes(rec, TXN_OWNER_PTR_OFFSET) == own
        assert get_ptr_bytes(rec, TXN_NEXT_PTR_OFFSET)  == nxt
        assert get_ptr_bytes(rec, TXN_PREV_PTR_OFFSET)  == prv

    def test_round_trip(self):
        t = _transaction()
        t2 = unpack_transaction(pack_transaction(t, rsn=1))
        assert t2 is not None
        assert t2.trans_seq    == t.trans_seq
        assert t2.member_nbr   == t.member_nbr
        assert t2.acct_nbr     == t.acct_nbr
        assert t2.account_type == t.account_type
        assert t2.trn_code     == t.trn_code
        assert t2.trn_dt       == t.trn_dt
        assert t2.trn_tm       == t.trn_tm
        assert t2.amt          == t.amt
        assert t2.bal_after    == t.bal_after
        assert t2.desc         == t.desc
        assert t2.tel_nbr      == t.tel_nbr
        assert t2.trace_nbr    == t.trace_nbr
        assert t2.rev_flag     == t.rev_flag

    def test_round_trip_all_trans_codes(self):
        for code in TransCode:
            t = _transaction(trn_code=code)
            t2 = unpack_transaction(pack_transaction(t, rsn=1))
            assert t2.trn_code == code

    def test_round_trip_both_account_types(self):
        for atype in AccountType:
            t = _transaction(account_type=atype)
            t2 = unpack_transaction(pack_transaction(t, rsn=1))
            assert t2.account_type == atype

    def test_unpack_returns_none_for_zeroed(self):
        assert unpack_transaction(bytes(TRANSACTION_RECORD_SIZE)) is None

    def test_large_trans_seq(self):
        t = _transaction(trans_seq=999999999999)
        t2 = unpack_transaction(pack_transaction(t, rsn=1))
        assert t2.trans_seq == 999999999999


def test_decode_image_logs_problems_and_keeps_raw_hex(caplog):
    image = bytearray(pack_member(_member(), rsn=1))
    image[14] = 0xCA                                  # a non-decimal digit in member_nbr

    with caplog.at_level("WARNING"):
        result = decode_image(1, bytes(image))

    assert result["_raw_hex"] == bytes(image).hex()
    assert result["_problems"][0].startswith("member_nbr: non-decimal digit")
    assert "decode_image problems" in caplog.text


def test_decode_image_without_a_layout_keeps_raw_hex(tmp_path):
    result = decode_image(1, b"\x00\x01", schema=AuditSchemaConfig(layout_dir=str(tmp_path)))
    assert result == {"_raw_hex": "0001", "_problems": ["no layout for dataset CFM"]}


def test_decode_image_uses_configured_dataset_id():
    schema = AuditSchemaConfig(dataset_ids={99: "CFM"})

    result = decode_image(99, pack_member(_member(), rsn=1), schema=schema)

    assert result["member_nbr"] == 1
    assert result["first_name"] == "JOHN"
