"""Tests for app/dmsii/store.py — full write→read round-trip through DMSII files."""
from datetime import date

import pytest

from app.dmsii.store import Store
from app.models.member import MemberCreate, MemberStatus
from app.models.share import ShareCreate, ShareType, ShareStatus
from app.models.loan import LoanCreate, LoanType, LoanStatus, PaymentFreq
from app.models.transaction import TransactionCreate, TransCode, AccountType


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path)
    s.load()
    yield s
    s.close()


def _member_data(**kwargs) -> MemberCreate:
    defaults = dict(
        last_name="SMITH",
        first_name="JOHN",
        dt_opened=date(2020, 1, 15),
        status=MemberStatus.ACTIVE,
    )
    defaults.update(kwargs)
    return MemberCreate(**defaults)


def _share_data(member_nbr: int, **kwargs) -> ShareCreate:
    defaults = dict(
        member_nbr=member_nbr,
        share_type=ShareType.SAVINGS,
        opening_dt=date(2020, 1, 15),
        initial_deposit=50000,  # $500.00
    )
    defaults.update(kwargs)
    return ShareCreate(**defaults)


def _loan_data(member_nbr: int, **kwargs) -> LoanCreate:
    defaults = dict(
        member_nbr=member_nbr,
        loan_type=LoanType.CONSUMER,
        opening_dt=date(2022, 3, 1),
        maturity_date=date(2027, 3, 1),
        orig_amt=1000000,    # $10,000.00
        interest_rate=699,   # 6.99%
        pmt_amt=19700,       # $197.00
        pmt_freq=PaymentFreq.MONTHLY,
        next_due_dt=date(2022, 4, 1),
    )
    defaults.update(kwargs)
    return LoanCreate(**defaults)


def _txn_data(member_nbr: int, acct_nbr: int, **kwargs) -> TransactionCreate:
    defaults = dict(
        member_nbr=member_nbr,
        acct_nbr=acct_nbr,
        account_type=AccountType.SHARE,
        trn_code=TransCode.DEPOSIT,
        trn_dt=date(2024, 6, 1),
        amt=10000,  # $100.00
    )
    defaults.update(kwargs)
    return TransactionCreate(**defaults)


# ── Basic CRUD ────────────────────────────────────────────────────────────────

class TestMember:
    def test_add_member_returns_member(self, store):
        m = store.add_member(_member_data())
        assert m.member_nbr == 1
        assert m.last_name == "SMITH"
        assert m.first_name == "JOHN"

    def test_add_member_auto_increments(self, store):
        m1 = store.add_member(_member_data(last_name="JONES", first_name="BOB"))
        m2 = store.add_member(_member_data(last_name="DAVIS", first_name="ANN"))
        assert m1.member_nbr == 1
        assert m2.member_nbr == 2

    def test_get_member(self, store):
        store.add_member(_member_data())
        m = store.get_member(1)
        assert m is not None
        assert m.last_name == "SMITH"

    def test_get_member_missing(self, store):
        assert store.get_member(999) is None

    def test_all_members(self, store):
        store.add_member(_member_data(last_name="JONES", first_name="BOB"))
        store.add_member(_member_data(last_name="DAVIS", first_name="ANN"))
        members = store.all_members()
        assert len(members) == 2
        assert [m.member_nbr for m in members] == [1, 2]

    def test_search_members_by_last_name(self, store):
        store.add_member(_member_data(last_name="SMITH", first_name="JOHN"))
        store.add_member(_member_data(last_name="SMITHSON", first_name="ANN"))
        store.add_member(_member_data(last_name="JONES", first_name="BOB"))
        results = store.search_members("SMIT")
        assert len(results) == 2

    def test_search_members_by_member_nbr(self, store):
        store.add_member(_member_data())
        results = store.search_members("1")
        assert any(m.member_nbr == 1 for m in results)

    def test_update_member(self, store):
        store.add_member(_member_data())
        updated = store.update_member(1, city="SPRINGFIELD", state="IL")
        assert updated.city == "SPRINGFIELD"
        assert updated.state == "IL"
        assert store.get_member(1).city == "SPRINGFIELD"

    def test_counts(self, store):
        store.add_member(_member_data())
        store.add_member(_member_data(last_name="JONES", first_name="ANN"))
        assert store.counts()["member_count"] == 2


class TestShare:
    def test_add_share(self, store):
        store.add_member(_member_data())
        s = store.add_share(_share_data(1))
        assert s.member_nbr == 1
        assert s.acct_nbr == 1
        assert s.balance == 50000

    def test_add_multiple_shares_same_member(self, store):
        store.add_member(_member_data())
        s1 = store.add_share(_share_data(1, share_type=ShareType.SAVINGS))
        s2 = store.add_share(_share_data(1, share_type=ShareType.DRAFT))
        assert s1.acct_nbr == 1
        assert s2.acct_nbr == 2

    def test_get_share(self, store):
        store.add_member(_member_data())
        store.add_share(_share_data(1))
        s = store.get_share(1, 1)
        assert s is not None
        assert s.balance == 50000

    def test_shares_for_member(self, store):
        store.add_member(_member_data())
        store.add_share(_share_data(1, share_type=ShareType.SAVINGS))
        store.add_share(_share_data(1, share_type=ShareType.DRAFT))
        shares = store.shares_for_member(1)
        assert len(shares) == 2
        assert shares[0].acct_nbr < shares[1].acct_nbr

    def test_update_share_balance(self, store):
        store.add_member(_member_data())
        store.add_share(_share_data(1))
        updated = store.update_share_balance(1, 1, 75000, date(2024, 6, 1))
        assert updated.balance == 75000
        assert store.get_share(1, 1).balance == 75000

    def test_close_share(self, store):
        store.add_member(_member_data())
        store.add_share(_share_data(1))
        closed = store.close_share(1, 1)
        assert closed.status == ShareStatus.CLOSED

    def test_counts_shares(self, store):
        store.add_member(_member_data())
        store.add_share(_share_data(1))
        store.add_share(_share_data(1, share_type=ShareType.DRAFT))
        assert store.counts()["share_count"] == 2


class TestLoan:
    def test_add_loan(self, store):
        store.add_member(_member_data())
        l = store.add_loan(_loan_data(1))
        assert l.member_nbr == 1
        assert l.acct_nbr == 1
        assert l.cur_bal == 1000000

    def test_add_multiple_loans(self, store):
        store.add_member(_member_data())
        l1 = store.add_loan(_loan_data(1, loan_type=LoanType.CONSUMER))
        l2 = store.add_loan(_loan_data(1, loan_type=LoanType.AUTO))
        assert l1.acct_nbr == 1
        assert l2.acct_nbr == 2

    def test_get_loan(self, store):
        store.add_member(_member_data())
        store.add_loan(_loan_data(1))
        l = store.get_loan(1, 1)
        assert l is not None
        assert l.orig_amt == 1000000

    def test_loans_for_member(self, store):
        store.add_member(_member_data())
        store.add_loan(_loan_data(1, loan_type=LoanType.CONSUMER))
        store.add_loan(_loan_data(1, loan_type=LoanType.AUTO))
        loans = store.loans_for_member(1)
        assert len(loans) == 2

    def test_update_loan_balance(self, store):
        store.add_member(_member_data())
        store.add_loan(_loan_data(1))
        updated = store.update_loan_balance(1, 1, 800000, ytd_interest_delta=500)
        assert updated.cur_bal == 800000
        assert updated.ytd_int == 500

    def test_close_loan(self, store):
        store.add_member(_member_data())
        store.add_loan(_loan_data(1))
        closed = store.close_loan(1, 1)
        assert closed.status == LoanStatus.PAID
        assert closed.cur_bal == 0


class TestTransaction:
    def test_post_transaction(self, store):
        store.add_member(_member_data())
        store.add_share(_share_data(1, initial_deposit=0))
        t = store.post_transaction(_txn_data(1, 1), balance_after=10000)
        assert t.trans_seq == 1
        assert t.amt == 10000
        assert t.bal_after == 10000

    def test_post_transaction_updates_share_balance(self, store):
        store.add_member(_member_data())
        store.add_share(_share_data(1, initial_deposit=0))
        store.post_transaction(_txn_data(1, 1, amt=10000), balance_after=10000)
        assert store.get_share(1, 1).balance == 10000

    def test_post_multiple_transactions(self, store):
        store.add_member(_member_data())
        store.add_share(_share_data(1, initial_deposit=0))
        store.post_transaction(_txn_data(1, 1, amt=10000), balance_after=10000)
        store.post_transaction(_txn_data(1, 1, amt=5000), balance_after=15000)
        assert store.counts()["transaction_count"] == 2

    def test_txns_for_account(self, store):
        store.add_member(_member_data())
        store.add_share(_share_data(1, initial_deposit=0))
        store.post_transaction(_txn_data(1, 1, amt=10000), balance_after=10000)
        store.post_transaction(_txn_data(1, 1, amt=5000), balance_after=15000)
        txns = store.txns_for_account(1, 1, AccountType.SHARE)
        assert len(txns) == 2

    def test_txns_for_member(self, store):
        store.add_member(_member_data())
        store.add_share(_share_data(1, initial_deposit=0))
        store.post_transaction(_txn_data(1, 1, amt=10000), balance_after=10000)
        txns = store.txns_for_member(1)
        assert len(txns) == 1

    def test_recent_txns(self, store):
        store.add_member(_member_data())
        store.add_share(_share_data(1, initial_deposit=0))
        for i in range(5):
            store.post_transaction(
                _txn_data(1, 1, amt=1000), balance_after=(i + 1) * 1000
            )
        recent = store.recent_txns(limit=3)
        assert len(recent) == 3
        assert recent[0].trans_seq > recent[1].trans_seq


# ── Persistence round-trip ────────────────────────────────────────────────────

class TestPersistence:
    def test_reload_members(self, tmp_path):
        """Data written to DMSII files should be readable by a new Store."""
        s1 = Store(tmp_path)
        s1.load()
        s1.add_member(_member_data(last_name="JONES", first_name="ALICE"))
        s1.add_member(_member_data(last_name="BROWN", first_name="BOB"))
        s1.close()

        s2 = Store(tmp_path)
        s2.load()
        assert len(s2.members) == 2
        m = s2.get_member(1)
        assert m.last_name == "JONES"
        assert m.first_name == "ALICE"
        s2.close()

    def test_txn_id_continues_after_restart(self, tmp_path):
        """A restarted Store must not reuse transaction numbers from earlier runs."""
        s1 = Store(tmp_path)
        s1.load()
        s1.add_member(_member_data())
        s1.add_member(_member_data())
        s1.close()

        s2 = Store(tmp_path)
        s2.load()
        assert s2.audit_writer.begin_txn() == 3
        s2.close()

    def test_reload_shares(self, tmp_path):
        s1 = Store(tmp_path)
        s1.load()
        s1.add_member(_member_data())
        s1.add_share(_share_data(1, initial_deposit=25000))
        s1.close()

        s2 = Store(tmp_path)
        s2.load()
        assert len(s2.shares) == 1
        s = s2.get_share(1, 1)
        assert s.balance == 25000
        s2.close()

    def test_reload_loans(self, tmp_path):
        s1 = Store(tmp_path)
        s1.load()
        s1.add_member(_member_data())
        s1.add_loan(_loan_data(1))
        s1.close()

        s2 = Store(tmp_path)
        s2.load()
        assert len(s2.loans) == 1
        l = s2.get_loan(1, 1)
        assert l.orig_amt == 1000000
        s2.close()

    def test_reload_transactions(self, tmp_path):
        s1 = Store(tmp_path)
        s1.load()
        s1.add_member(_member_data())
        s1.add_share(_share_data(1, initial_deposit=0))
        s1.post_transaction(_txn_data(1, 1, amt=9999), balance_after=9999)
        s1.close()

        s2 = Store(tmp_path)
        s2.load()
        assert len(s2.transactions) == 1
        t = s2.transactions[0]
        assert t.amt == 9999
        assert t.bal_after == 9999
        s2.close()

    def test_reload_member_nbr_continues(self, tmp_path):
        """After reload, next member_nbr should continue from where we left off."""
        s1 = Store(tmp_path)
        s1.load()
        s1.add_member(_member_data())
        s1.add_member(_member_data(last_name="JONES", first_name="ANN"))
        s1.close()

        s2 = Store(tmp_path)
        s2.load()
        m3 = s2.add_member(_member_data(last_name="DAVIS", first_name="BOB"))
        assert m3.member_nbr == 3
        s2.close()

    def test_reload_full_scenario(self, tmp_path):
        """Full round-trip: member + share + loan + transaction → reload → verify."""
        s1 = Store(tmp_path)
        s1.load()

        s1.add_member(_member_data(last_name="TAYLOR", first_name="SAM"))
        s1.add_share(_share_data(1, initial_deposit=100000))  # $1000.00
        s1.add_loan(_loan_data(1))
        s1.post_transaction(
            _txn_data(1, 1, amt=5000, trn_dt=date(2024, 7, 4)),
            balance_after=105000,
        )
        s1.close()

        s2 = Store(tmp_path)
        s2.load()

        assert s2.counts() == {
            "member_count": 1,
            "share_count": 1,
            "loan_count": 1,
            "transaction_count": 1,
        }

        m = s2.get_member(1)
        assert m.last_name == "TAYLOR"

        share = s2.get_share(1, 1)
        assert share.balance == 105000  # updated by post_transaction

        loan = s2.get_loan(1, 1)
        assert loan.orig_amt == 1000000

        txns = s2.txns_for_account(1, 1, AccountType.SHARE)
        assert len(txns) == 1
        assert txns[0].amt == 5000

        s2.close()


# ── Edge cases ────────────────────────────────────────────────────────────────

class TestEdgeCases:
    def test_empty_store(self, store):
        assert store.counts() == {
            "member_count": 0,
            "share_count": 0,
            "loan_count": 0,
            "transaction_count": 0,
        }
        assert store.all_members() == []

    def test_update_nonexistent_member(self, store):
        result = store.update_member(999, city="NOWHERE")
        assert result is None

    def test_close_nonexistent_share(self, store):
        result = store.close_share(999, 1)
        assert result is None

    def test_close_nonexistent_loan(self, store):
        result = store.close_loan(999, 1)
        assert result is None
