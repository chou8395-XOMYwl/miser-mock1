"""Transaction posting route."""
from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from datetime import date

from app.models.transaction import TransactionCreate, TransCode, AccountType
from app.models.share import ShareStatus
from app.models.loan import LoanStatus

router = APIRouter()
templates = Jinja2Templates(directory="templates")

# ── Auto-populate data generator ─────────────────────────────────────────────

_AUTO_DEPOSITS = [10000, 25000, 50000, 75000, 100000]   # cents


@router.post("/members/{member_nbr}/transactions/auto")
async def auto_populate_transaction(request: Request, member_nbr: int):
    """Post a sensible mock transaction — prefers a deposit to the first active share,
    falls back to a loan payment on the first active loan."""
    store  = request.app.state.store
    redirect = RedirectResponse(url=f"/members/{member_nbr}", status_code=303)

    shares = [s for s in store.shares_for_member(member_nbr) if s.status.value == "A"]
    loans  = [l for l in store.loans_for_member(member_nbr)  if l.status.value == "A"]

    if shares:
        share     = shares[0]
        amount    = _AUTO_DEPOSITS[len(store.txns_for_member(member_nbr)) % len(_AUTO_DEPOSITS)]
        bal_after = share.balance + amount
        data = TransactionCreate(
            member_nbr   = member_nbr,
            acct_nbr     = share.acct_nbr,
            account_type = AccountType.SHARE,
            trn_code     = TransCode.DEPOSIT,
            trn_dt       = date.today(),
            amt          = amount,
            desc         = "AUTO DEPOSIT",
            tel_nbr      = "SYS",
        )
        store.post_transaction(data, bal_after)
    elif loans:
        loan      = loans[0]
        amount    = loan.pmt_amt or 10000
        bal_after = max(0, loan.cur_bal - amount)
        data = TransactionCreate(
            member_nbr   = member_nbr,
            acct_nbr     = loan.acct_nbr,
            account_type = AccountType.LOAN,
            trn_code     = TransCode.LOAN_PAYMENT,
            trn_dt       = date.today(),
            amt          = amount,
            desc         = "AUTO PAYMENT",
            tel_nbr      = "SYS",
        )
        store.post_transaction(data, bal_after)

    return redirect


# Trans codes that reduce a share balance (debits)
_SHARE_DEBIT_CODES = {
    TransCode.WITHDRAWAL, TransCode.FEE, TransCode.NSF_CHARGE, TransCode.REVERSAL,
}
# Trans codes that reduce a loan balance (payments)
_LOAN_CREDIT_CODES = {TransCode.LOAN_PAYMENT, TransCode.ADJUSTMENT}


@router.post("/members/{member_nbr}/transactions")
async def post_transaction(
    request:      Request,
    member_nbr:   int,
    account_key:  str = Form(...),   # "S:1" or "L:1"
    trn_code:     str = Form(...),
    amount:       str = Form(...),   # dollars
    trn_dt:       str = Form(""),
    desc:         str = Form(""),
    tel_nbr:      str = Form("SYS"),
):
    store = request.app.state.store
    redirect = RedirectResponse(url=f"/members/{member_nbr}", status_code=303)

    # Parse account selection
    try:
        acct_type_str, acct_id_str = account_key.split(":")
        account_type = AccountType.SHARE if acct_type_str == "S" else AccountType.LOAN
        acct_nbr     = int(acct_id_str)
        code         = TransCode(trn_code)
        amount_cents = round(float(amount) * 100)
        txn_date     = date.fromisoformat(trn_dt) if trn_dt else date.today()
    except Exception:
        return redirect

    # Validate account and compute balance_after
    if account_type == AccountType.SHARE:
        acct = store.get_share(member_nbr, acct_nbr)
        if not acct or acct.status != ShareStatus.ACTIVE:
            return redirect
        if code in _SHARE_DEBIT_CODES:
            if amount_cents > acct.balance:
                return redirect  # NSF — reject (no overdraft in this sim)
            balance_after = acct.balance - amount_cents
        else:
            balance_after = acct.balance + amount_cents
    else:
        acct = store.get_loan(member_nbr, acct_nbr)
        if not acct or acct.status != LoanStatus.ACTIVE:
            return redirect
        if code in _LOAN_CREDIT_CODES:
            balance_after = max(0, acct.cur_bal - amount_cents)
        else:
            balance_after = acct.cur_bal + amount_cents

    data = TransactionCreate(
        member_nbr   = member_nbr,
        acct_nbr     = acct_nbr,
        account_type = account_type,
        trn_code     = code,
        trn_dt       = txn_date,
        amt          = amount_cents,
        desc         = desc,
        tel_nbr      = tel_nbr or "SYS",
    )
    store.post_transaction(data, balance_after)
    return redirect
