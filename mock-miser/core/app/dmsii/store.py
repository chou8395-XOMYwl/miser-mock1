"""In-memory Store backed by DMSII binary files.

The Store is the single runtime interface to all data. It is initialized
once at app startup (Store.load()) and attached to app.state.store.

Architecture:
  - DMSII files are the source of truth.
  - In-memory dicts are a fast read-cache rebuilt from files on startup.
  - Every write goes to the DMSII file immediately, then updates memory.
  - The audit trail is written on every create/modify operation.

Dataset files (aligned with Affinity Edge naming):
  MISER_CFM_DATA       — Customer Master (CFM-)
  MISER_SAVINGS_DATA   — Savings accounts (S-)
  MISER_LOAN_DATA      — Loan accounts (L-)
  MISER_SAVINGS_HIST   — Savings transaction history (SH-)
  MISER_LOAN_HIST      — Loan transaction history (LH-)

Set pointer chains:
  - CFM has SAVINGS-HEAD-PTR and LOANS-HEAD-PTR (first item in each chain).
  - SAVINGS has OWNER-PTR (→ CFM), NEXT-PTR, PREV-PTR (siblings), HIST-HEAD-PTR.
  - LOAN same structure as SAVINGS.
  - SAVINGS_HIST / LOAN_HIST have OWNER-PTR (→ SAVINGS or LOAN), NEXT-PTR, PREV-PTR.
  - Chains are singly-linked in insertion order.
"""
from datetime import date, datetime
from pathlib import Path
from typing import Optional

from shared.dmsii.constants import (
    DatasetID, NULL_PTR, WORD_SIZE,
    MEMBER_RECORD_SIZE, SHARE_RECORD_SIZE, LOAN_RECORD_SIZE, TRANSACTION_RECORD_SIZE,
    MEMBER_SHARES_HEAD_OFFSET, MEMBER_LOANS_HEAD_OFFSET,
    SHARE_OWNER_PTR_OFFSET, SHARE_NEXT_PTR_OFFSET, SHARE_PREV_PTR_OFFSET,
    SHARE_TRANS_HEAD_OFFSET,
    LOAN_OWNER_PTR_OFFSET, LOAN_NEXT_PTR_OFFSET, LOAN_PREV_PTR_OFFSET,
    LOAN_TRANS_HEAD_OFFSET,
    TXN_OWNER_PTR_OFFSET, TXN_NEXT_PTR_OFFSET, TXN_PREV_PTR_OFFSET,
)
from shared.dmsii.encoding import encode_aa, decode_aa
from app.dmsii.record import (
    pack_member, unpack_member, get_rsn, get_ptr_bytes,
    pack_share, unpack_share,
    pack_loan, unpack_loan,
    pack_transaction, unpack_transaction,
)
from shared.dmsii.dataset import DatasetFile
from shared.dmsii.audit import AuditWriter
from app.models.member import Member, MemberCreate, MemberStatus
from app.models.share import Share, ShareCreate, ShareType, ShareStatus
from app.models.loan import Loan, LoanCreate, LoanType, LoanStatus, PaymentFreq
from app.models.transaction import Transaction, TransactionCreate, TransCode, AccountType


def _time_now() -> int:
    now = datetime.now()
    return now.hour * 10000 + now.minute * 100 + now.second


class Store:
    """Runtime data store backed by DMSII binary files."""

    def __init__(self, output_dir: Path, checksum_trailers: bool = False):
        self.output_dir = output_dir
        self._checksum_trailers = checksum_trailers

        # ── In-memory data ────────────────────────────────────────────────────
        self.members:      dict[int, Member]              = {}
        self.shares:       dict[tuple[int, int], Share]   = {}
        self.loans:        dict[tuple[int, int], Loan]    = {}
        self.transactions: list[Transaction]              = []  # all history, sorted by trans_seq

        # ── File offset maps ──────────────────────────────────────────────────
        self._member_offsets: dict[int, int]              = {}
        self._share_offsets:  dict[tuple[int, int], int]  = {}
        self._loan_offsets:   dict[tuple[int, int], int]  = {}
        self._hist_offsets:   dict[int, int]              = {}  # trans_seq → file offset

        # ── Set chain tails (for O(1) append) ────────────────────────────────
        self._share_tails:     dict[int, int] = {}             # member_nbr → last SAVINGS offset
        self._loan_tails:      dict[int, int] = {}             # member_nbr → last LOAN offset
        self._sav_hist_tails:  dict[tuple[int, int], int] = {} # (member_nbr, acct_nbr) → last SH offset
        self._loan_hist_tails: dict[tuple[int, int], int] = {} # (member_nbr, acct_nbr) → last LH offset

        # ── RSN counters (per dataset) ────────────────────────────────────────
        self._member_rsn   = 0
        self._share_rsn    = 0
        self._loan_rsn     = 0
        self._sav_hist_rsn = 0
        self._loan_hist_rsn = 0

        # ── Auto-increment keys ───────────────────────────────────────────────
        self._next_member_nbr   = 1
        self._next_trans_seq    = 1
        self._share_id_counters: dict[int, int] = {}  # member_nbr → next acct_nbr
        self._loan_id_counters:  dict[int, int] = {}  # member_nbr → next acct_nbr

        # ── I/O handles (opened in load()) ───────────────────────────────────
        self._member_ds:       Optional[DatasetFile] = None
        self._share_ds:        Optional[DatasetFile] = None
        self._loan_ds:         Optional[DatasetFile] = None
        self._savings_hist_ds: Optional[DatasetFile] = None
        self._loan_hist_ds:    Optional[DatasetFile] = None
        self._audit:           Optional[AuditWriter] = None

    # ── Startup ───────────────────────────────────────────────────────────────

    def load(self) -> None:
        self.output_dir.mkdir(parents=True, exist_ok=True)

        self._member_ds = DatasetFile(
            self.output_dir / "MISER_CFM_DATA", MEMBER_RECORD_SIZE
        )
        self._share_ds = DatasetFile(
            self.output_dir / "MISER_SAVINGS_DATA", SHARE_RECORD_SIZE
        )
        self._loan_ds = DatasetFile(
            self.output_dir / "MISER_LOAN_DATA", LOAN_RECORD_SIZE
        )
        self._savings_hist_ds = DatasetFile(
            self.output_dir / "MISER_SAVINGS_HIST", TRANSACTION_RECORD_SIZE
        )
        self._loan_hist_ds = DatasetFile(
            self.output_dir / "MISER_LOAN_HIST", TRANSACTION_RECORD_SIZE
        )

        # Load CFM (members)
        for offset, rb in self._member_ds.read_all():
            m = unpack_member(rb)
            if m:
                self.members[m.member_nbr] = m
                self._member_offsets[m.member_nbr] = offset
                self._member_rsn = max(self._member_rsn, get_rsn(rb))
                self._next_member_nbr = max(self._next_member_nbr, m.member_nbr + 1)

        # Load SAVINGS
        for offset, rb in self._share_ds.read_all():
            s = unpack_share(rb)
            if s:
                key = (s.member_nbr, s.acct_nbr)
                self.shares[key] = s
                self._share_offsets[key] = offset
                self._share_rsn = max(self._share_rsn, get_rsn(rb))
                cur = self._share_id_counters.get(s.member_nbr, 0)
                if s.acct_nbr >= cur:
                    self._share_id_counters[s.member_nbr] = s.acct_nbr + 1
                    self._share_tails[s.member_nbr] = offset

        # Load LOAN
        for offset, rb in self._loan_ds.read_all():
            l = unpack_loan(rb)
            if l:
                key = (l.member_nbr, l.acct_nbr)
                self.loans[key] = l
                self._loan_offsets[key] = offset
                self._loan_rsn = max(self._loan_rsn, get_rsn(rb))
                cur = self._loan_id_counters.get(l.member_nbr, 0)
                if l.acct_nbr >= cur:
                    self._loan_id_counters[l.member_nbr] = l.acct_nbr + 1
                    self._loan_tails[l.member_nbr] = offset

        # Load SAVINGS_HIST
        for offset, rb in self._savings_hist_ds.read_all():
            t = unpack_transaction(rb)
            if t:
                self.transactions.append(t)
                self._hist_offsets[t.trans_seq] = offset
                self._sav_hist_rsn = max(self._sav_hist_rsn, get_rsn(rb))
                self._next_trans_seq = max(self._next_trans_seq, t.trans_seq + 1)
                self._sav_hist_tails[(t.member_nbr, t.acct_nbr)] = offset

        # Load LOAN_HIST
        for offset, rb in self._loan_hist_ds.read_all():
            t = unpack_transaction(rb)
            if t:
                self.transactions.append(t)
                self._hist_offsets[t.trans_seq] = offset
                self._loan_hist_rsn = max(self._loan_hist_rsn, get_rsn(rb))
                self._next_trans_seq = max(self._next_trans_seq, t.trans_seq + 1)
                self._loan_hist_tails[(t.member_nbr, t.acct_nbr)] = offset

        self.transactions.sort(key=lambda t: t.trans_seq)

        self._audit = AuditWriter(self.output_dir, checksum_trailers=self._checksum_trailers)

    @property
    def audit_writer(self) -> Optional[AuditWriter]:
        """The Store's AuditWriter (set by load()); share it rather than opening a second one."""
        return self._audit

    def close(self) -> None:
        if self._audit:
            self._audit.close()
        for ds in (self._member_ds, self._share_ds, self._loan_ds,
                   self._savings_hist_ds, self._loan_hist_ds):
            if ds:
                ds.close()

    # ── Internal helpers ──────────────────────────────────────────────────────

    def _next_rsn(self, dataset: str) -> int:
        if dataset == "member":
            self._member_rsn += 1
            return self._member_rsn
        elif dataset == "share":
            self._share_rsn += 1
            return self._share_rsn
        elif dataset == "loan":
            self._loan_rsn += 1
            return self._loan_rsn
        elif dataset == "savings_hist":
            self._sav_hist_rsn += 1
            return self._sav_hist_rsn
        else:
            self._loan_hist_rsn += 1
            return self._loan_hist_rsn

    def _patch_ptr(self, ds: DatasetFile, record_offset: int, field_offset: int, ptr: bytes) -> None:
        ds.patch_at(record_offset, field_offset, ptr)

    # ── CFM (member) operations ───────────────────────────────────────────────

    def add_member(self, data: MemberCreate) -> Member:
        member_nbr = self._next_member_nbr
        self._next_member_nbr += 1

        m = Member(
            member_nbr  = member_nbr,
            last_name   = data.last_name,
            first_name  = data.first_name,
            middle_name = data.middle_name,
            tax_id_nbr  = data.tax_id_nbr,
            tax_id_type = data.tax_id_type,
            birth_date  = data.birth_date,
            addr_line_1 = data.addr_line_1,
            addr_line_2 = data.addr_line_2,
            city        = data.city,
            state       = data.state,
            zip         = data.zip,
            phone_home  = data.phone_home,
            bus_phone   = data.bus_phone,
            email       = data.email,
            dt_opened   = data.dt_opened,
            status      = data.status,
            cust_type   = data.cust_type,
        )

        rsn = self._next_rsn("member")
        record_bytes = pack_member(m, rsn)

        txn_id = self._audit.begin_txn()
        offset = self._member_ds.append(record_bytes)
        self._audit.write_create(DatasetID.CFM, offset, record_bytes)
        self._audit.commit_txn(txn_id)

        self.members[member_nbr] = m
        self._member_offsets[member_nbr] = offset
        return m

    def update_member(self, member_nbr: int, **fields) -> Optional[Member]:
        m = self.members.get(member_nbr)
        if not m:
            return None
        offset = self._member_offsets[member_nbr]
        old_bytes = self._member_ds.read_at(offset)

        shares_head = get_ptr_bytes(old_bytes, MEMBER_SHARES_HEAD_OFFSET)
        loans_head  = get_ptr_bytes(old_bytes, MEMBER_LOANS_HEAD_OFFSET)

        updated = m.model_copy(update={
            k: v for k, v in fields.items() if hasattr(m, k)
        })
        rsn = get_rsn(old_bytes)
        new_bytes = pack_member(updated, rsn, shares_head, loans_head)

        txn_id = self._audit.begin_txn()
        self._audit.write_modify(DatasetID.CFM, offset, old_bytes, new_bytes)
        self._member_ds.overwrite_at(offset, new_bytes)
        self._audit.commit_txn(txn_id)

        self.members[member_nbr] = updated
        return updated

    def get_member(self, member_nbr: int) -> Optional[Member]:
        return self.members.get(member_nbr)

    def all_members(self) -> list[Member]:
        return sorted(self.members.values(), key=lambda m: m.member_nbr)

    def search_members(self, query: str) -> list[Member]:
        q = query.lower()
        return [
            m for m in self.members.values()
            if q in m.last_name.lower()
            or q in m.first_name.lower()
            or q in str(m.member_nbr)
        ]

    # ── SAVINGS (share) operations ────────────────────────────────────────────

    def add_share(self, data: ShareCreate) -> Share:
        member_nbr = data.member_nbr
        acct_nbr   = self._share_id_counters.get(member_nbr, 1)
        self._share_id_counters[member_nbr] = acct_nbr + 1

        balance = data.initial_deposit
        s = Share(
            member_nbr      = member_nbr,
            acct_nbr        = acct_nbr,
            share_type      = data.share_type,
            opening_dt      = data.opening_dt,
            status          = ShareStatus.ACTIVE,
            balance         = balance,
            avail_balance   = balance,
            interest_rate   = data.interest_rate,
            dividend_rate   = data.dividend_rate,
            maturity_date   = data.maturity_date,
            minimum_balance = data.minimum_balance,
            ytd_int         = 0,
            dt_last_act     = data.opening_dt if balance > 0 else None,
        )

        rsn = self._next_rsn("share")
        member_offset = self._member_offsets[member_nbr]
        owner_ptr = encode_aa(member_offset)

        tail_offset = self._share_tails.get(member_nbr)
        prev_ptr = encode_aa(tail_offset) if tail_offset is not None else NULL_PTR

        record_bytes = pack_share(s, rsn, owner_ptr=owner_ptr, prev_ptr=prev_ptr)

        txn_id = self._audit.begin_txn()
        share_offset = self._share_ds.append(record_bytes)
        self._audit.write_create(DatasetID.SAVINGS, share_offset, record_bytes)

        if tail_offset is not None:
            self._patch_ptr(self._share_ds, tail_offset, SHARE_NEXT_PTR_OFFSET,
                            encode_aa(share_offset))

        member_shares_head = get_ptr_bytes(
            self._member_ds.read_at(member_offset), MEMBER_SHARES_HEAD_OFFSET
        )
        if decode_aa(member_shares_head) == 0:
            self._patch_ptr(self._member_ds, member_offset, MEMBER_SHARES_HEAD_OFFSET,
                            encode_aa(share_offset))

        self._audit.commit_txn(txn_id)

        key = (member_nbr, acct_nbr)
        self.shares[key] = s
        self._share_offsets[key] = share_offset
        self._share_tails[member_nbr] = share_offset
        return s

    def _update_share_record(self, s: Share) -> None:
        key = (s.member_nbr, s.acct_nbr)
        offset = self._share_offsets[key]
        old_bytes = self._share_ds.read_at(offset)
        rsn = get_rsn(old_bytes)
        new_bytes = pack_share(
            s, rsn,
            owner_ptr  = get_ptr_bytes(old_bytes, SHARE_OWNER_PTR_OFFSET),
            next_ptr   = get_ptr_bytes(old_bytes, SHARE_NEXT_PTR_OFFSET),
            prev_ptr   = get_ptr_bytes(old_bytes, SHARE_PREV_PTR_OFFSET),
            trans_head = get_ptr_bytes(old_bytes, SHARE_TRANS_HEAD_OFFSET),
        )
        txn_id = self._audit.begin_txn()
        self._audit.write_modify(DatasetID.SAVINGS, offset, old_bytes, new_bytes)
        self._share_ds.overwrite_at(offset, new_bytes)
        self._audit.commit_txn(txn_id)
        self.shares[key] = s

    def update_share_balance(
        self,
        member_nbr: int,
        acct_nbr: int,
        new_balance: int,
        activity_date: date,
    ) -> Optional[Share]:
        key = (member_nbr, acct_nbr)
        s = self.shares.get(key)
        if not s:
            return None
        updated = s.model_copy(update={
            "balance":      new_balance,
            "avail_balance": new_balance,
            "dt_last_act":  activity_date,
        })
        self._update_share_record(updated)
        return updated

    def close_share(self, member_nbr: int, acct_nbr: int) -> Optional[Share]:
        key = (member_nbr, acct_nbr)
        s = self.shares.get(key)
        if not s:
            return None
        updated = s.model_copy(update={"status": ShareStatus.CLOSED})
        self._update_share_record(updated)
        return updated

    def get_share(self, member_nbr: int, acct_nbr: int) -> Optional[Share]:
        return self.shares.get((member_nbr, acct_nbr))

    def shares_for_member(self, member_nbr: int) -> list[Share]:
        return sorted(
            [s for (mnbr, _), s in self.shares.items() if mnbr == member_nbr],
            key=lambda s: s.acct_nbr,
        )

    # ── LOAN operations ───────────────────────────────────────────────────────

    def add_loan(self, data: LoanCreate) -> Loan:
        member_nbr = data.member_nbr
        acct_nbr   = self._loan_id_counters.get(member_nbr, 1)
        self._loan_id_counters[member_nbr] = acct_nbr + 1

        l = Loan(
            member_nbr    = member_nbr,
            acct_nbr      = acct_nbr,
            loan_type     = data.loan_type,
            opening_dt    = data.opening_dt,
            maturity_date = data.maturity_date,
            status        = LoanStatus.ACTIVE,
            orig_amt      = data.orig_amt,
            cur_bal       = data.orig_amt,
            interest_rate = data.interest_rate,
            pmt_amt       = data.pmt_amt,
            pmt_freq      = data.pmt_freq,
            next_due_dt   = data.next_due_dt,
            days_past_due = 0,
            ytd_int       = 0,
        )

        rsn = self._next_rsn("loan")
        member_offset = self._member_offsets[member_nbr]
        owner_ptr = encode_aa(member_offset)

        tail_offset = self._loan_tails.get(member_nbr)
        prev_ptr = encode_aa(tail_offset) if tail_offset is not None else NULL_PTR

        record_bytes = pack_loan(l, rsn, owner_ptr=owner_ptr, prev_ptr=prev_ptr)

        txn_id = self._audit.begin_txn()
        loan_offset = self._loan_ds.append(record_bytes)
        self._audit.write_create(DatasetID.LOAN, loan_offset, record_bytes)

        if tail_offset is not None:
            self._patch_ptr(self._loan_ds, tail_offset, LOAN_NEXT_PTR_OFFSET,
                            encode_aa(loan_offset))

        member_loans_head = get_ptr_bytes(
            self._member_ds.read_at(member_offset), MEMBER_LOANS_HEAD_OFFSET
        )
        if decode_aa(member_loans_head) == 0:
            self._patch_ptr(self._member_ds, member_offset, MEMBER_LOANS_HEAD_OFFSET,
                            encode_aa(loan_offset))

        self._audit.commit_txn(txn_id)

        key = (member_nbr, acct_nbr)
        self.loans[key] = l
        self._loan_offsets[key] = loan_offset
        self._loan_tails[member_nbr] = loan_offset
        return l

    def _update_loan_record(self, l: Loan) -> None:
        key = (l.member_nbr, l.acct_nbr)
        offset = self._loan_offsets[key]
        old_bytes = self._loan_ds.read_at(offset)
        rsn = get_rsn(old_bytes)
        new_bytes = pack_loan(
            l, rsn,
            owner_ptr  = get_ptr_bytes(old_bytes, LOAN_OWNER_PTR_OFFSET),
            next_ptr   = get_ptr_bytes(old_bytes, LOAN_NEXT_PTR_OFFSET),
            prev_ptr   = get_ptr_bytes(old_bytes, LOAN_PREV_PTR_OFFSET),
            trans_head = get_ptr_bytes(old_bytes, LOAN_TRANS_HEAD_OFFSET),
        )
        txn_id = self._audit.begin_txn()
        self._audit.write_modify(DatasetID.LOAN, offset, old_bytes, new_bytes)
        self._loan_ds.overwrite_at(offset, new_bytes)
        self._audit.commit_txn(txn_id)
        self.loans[key] = l

    def update_loan_balance(
        self,
        member_nbr: int,
        acct_nbr: int,
        new_balance: int,
        ytd_interest_delta: int = 0,
    ) -> Optional[Loan]:
        key = (member_nbr, acct_nbr)
        l = self.loans.get(key)
        if not l:
            return None
        updated = l.model_copy(update={
            "cur_bal": new_balance,
            "ytd_int": l.ytd_int + ytd_interest_delta,
        })
        self._update_loan_record(updated)
        return updated

    def close_loan(self, member_nbr: int, acct_nbr: int) -> Optional[Loan]:
        key = (member_nbr, acct_nbr)
        l = self.loans.get(key)
        if not l:
            return None
        updated = l.model_copy(update={"status": LoanStatus.PAID, "cur_bal": 0})
        self._update_loan_record(updated)
        return updated

    def get_loan(self, member_nbr: int, acct_nbr: int) -> Optional[Loan]:
        return self.loans.get((member_nbr, acct_nbr))

    def loans_for_member(self, member_nbr: int) -> list[Loan]:
        return sorted(
            [l for (mnbr, _), l in self.loans.items() if mnbr == member_nbr],
            key=lambda l: l.acct_nbr,
        )

    # ── Transaction history operations (append-only) ──────────────────────────

    def post_transaction(
        self,
        data: TransactionCreate,
        balance_after: int,
    ) -> Transaction:
        """Append a history record and update the owning account's balance.

        Routes to MISER_SAVINGS_HIST (AccountType.SHARE) or MISER_LOAN_HIST
        (AccountType.LOAN).  Both operations are wrapped in one audit transaction.
        """
        trans_seq = self._next_trans_seq
        self._next_trans_seq += 1

        t = Transaction(
            trans_seq    = trans_seq,
            member_nbr   = data.member_nbr,
            acct_nbr     = data.acct_nbr,
            account_type = data.account_type,
            trn_code     = data.trn_code,
            trn_dt       = data.trn_dt,
            trn_tm       = _time_now(),
            amt          = data.amt,
            bal_after    = balance_after,
            desc         = data.desc,
            tel_nbr      = data.tel_nbr,
            trace_nbr    = data.trace_nbr,
            rev_flag     = data.rev_flag,
        )

        # Dispatch to the correct history dataset
        if data.account_type == AccountType.SHARE:
            hist_ds    = self._savings_hist_ds
            hist_dsid  = DatasetID.SAVINGS_HIST
            rsn        = self._next_rsn("savings_hist")
            tail_key   = (data.member_nbr, data.acct_nbr)
            tail_offset = self._sav_hist_tails.get(tail_key)
            acct_offset = self._share_offsets.get((data.member_nbr, data.acct_nbr))
        else:
            hist_ds    = self._loan_hist_ds
            hist_dsid  = DatasetID.LOAN_HIST
            rsn        = self._next_rsn("loan_hist")
            tail_key   = (data.member_nbr, data.acct_nbr)
            tail_offset = self._loan_hist_tails.get(tail_key)
            acct_offset = self._loan_offsets.get((data.member_nbr, data.acct_nbr))

        owner_ptr = encode_aa(acct_offset) if acct_offset is not None else NULL_PTR
        prev_ptr  = encode_aa(tail_offset) if tail_offset is not None else NULL_PTR

        txn_bytes = pack_transaction(t, rsn, owner_ptr=owner_ptr, prev_ptr=prev_ptr)

        txn_id = self._audit.begin_txn()

        txn_offset = hist_ds.append(txn_bytes)
        self._audit.write_create(hist_dsid, txn_offset, txn_bytes)

        # Link previous tail → new history record
        if tail_offset is not None:
            self._patch_ptr(hist_ds, tail_offset, TXN_NEXT_PTR_OFFSET,
                            encode_aa(txn_offset))

        # Update owning account's HIST-HEAD-PTR on first transaction
        if data.account_type == AccountType.SHARE and acct_offset is not None:
            old_head = get_ptr_bytes(
                self._share_ds.read_at(acct_offset), SHARE_TRANS_HEAD_OFFSET
            )
            if decode_aa(old_head) == 0:
                self._patch_ptr(self._share_ds, acct_offset, SHARE_TRANS_HEAD_OFFSET,
                                encode_aa(txn_offset))
        elif data.account_type == AccountType.LOAN and acct_offset is not None:
            old_head = get_ptr_bytes(
                self._loan_ds.read_at(acct_offset), LOAN_TRANS_HEAD_OFFSET
            )
            if decode_aa(old_head) == 0:
                self._patch_ptr(self._loan_ds, acct_offset, LOAN_TRANS_HEAD_OFFSET,
                                encode_aa(txn_offset))

        # Update account balance within the same audit transaction
        if data.account_type == AccountType.SHARE:
            key = (data.member_nbr, data.acct_nbr)
            s = self.shares.get(key)
            if s and acct_offset is not None:
                old_share_bytes = self._share_ds.read_at(acct_offset)
                updated_share = s.model_copy(update={
                    "balance":      balance_after,
                    "avail_balance": balance_after,
                    "dt_last_act":  data.trn_dt,
                })
                new_share_bytes = pack_share(
                    updated_share, get_rsn(old_share_bytes),
                    owner_ptr  = get_ptr_bytes(old_share_bytes, SHARE_OWNER_PTR_OFFSET),
                    next_ptr   = get_ptr_bytes(old_share_bytes, SHARE_NEXT_PTR_OFFSET),
                    prev_ptr   = get_ptr_bytes(old_share_bytes, SHARE_PREV_PTR_OFFSET),
                    trans_head = get_ptr_bytes(old_share_bytes, SHARE_TRANS_HEAD_OFFSET),
                )
                self._audit.write_modify(DatasetID.SAVINGS, acct_offset,
                                         old_share_bytes, new_share_bytes)
                self._share_ds.overwrite_at(acct_offset, new_share_bytes)
                self.shares[key] = updated_share
        else:
            key = (data.member_nbr, data.acct_nbr)
            l = self.loans.get(key)
            if l and acct_offset is not None:
                old_loan_bytes = self._loan_ds.read_at(acct_offset)
                updated_loan = l.model_copy(update={"cur_bal": balance_after})
                new_loan_bytes = pack_loan(
                    updated_loan, get_rsn(old_loan_bytes),
                    owner_ptr  = get_ptr_bytes(old_loan_bytes, LOAN_OWNER_PTR_OFFSET),
                    next_ptr   = get_ptr_bytes(old_loan_bytes, LOAN_NEXT_PTR_OFFSET),
                    prev_ptr   = get_ptr_bytes(old_loan_bytes, LOAN_PREV_PTR_OFFSET),
                    trans_head = get_ptr_bytes(old_loan_bytes, LOAN_TRANS_HEAD_OFFSET),
                )
                self._audit.write_modify(DatasetID.LOAN, acct_offset,
                                         old_loan_bytes, new_loan_bytes)
                self._loan_ds.overwrite_at(acct_offset, new_loan_bytes)
                self.loans[key] = updated_loan

        self._audit.commit_txn(txn_id)

        self.transactions.append(t)
        self._hist_offsets[trans_seq] = txn_offset
        if data.account_type == AccountType.SHARE:
            self._sav_hist_tails[tail_key] = txn_offset
        else:
            self._loan_hist_tails[tail_key] = txn_offset
        return t

    def txns_for_account(
        self,
        member_nbr: int,
        account_id: int,
        account_type: AccountType,
    ) -> list[Transaction]:
        return [
            t for t in self.transactions
            if t.member_nbr == member_nbr
            and t.acct_nbr == account_id
            and t.account_type == account_type
        ]

    def txns_for_member(self, member_nbr: int) -> list[Transaction]:
        return [t for t in self.transactions if t.member_nbr == member_nbr]

    def recent_txns(self, limit: int = 20) -> list[Transaction]:
        return list(reversed(self.transactions[-limit:]))

    # ── Aggregate stats ───────────────────────────────────────────────────────

    def counts(self) -> dict:
        return {
            "member_count":      len(self.members),
            "share_count":       len(self.shares),
            "loan_count":        len(self.loans),
            "transaction_count": len(self.transactions),
        }
