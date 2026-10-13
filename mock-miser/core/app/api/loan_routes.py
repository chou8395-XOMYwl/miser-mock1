"""Loan routes."""
from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from datetime import date
from typing import Optional

from app.models.loan import LoanCreate, LoanType, PaymentFreq

# ── Auto-populate data generator ─────────────────────────────────────────────

_LOAN_TYPES = list(LoanType)

# Original amounts (cents) and term (months) by loan type
_LOAN_PARAMS = {
    LoanType.CONSUMER: (500000,  60, 699),   # $5 000,  5yr,  6.99%
    LoanType.AUTO:     (1500000, 72, 599),   # $15 000, 6yr,  5.99%
    LoanType.MORTGAGE: (15000000, 360, 699), # $150 000, 30yr, 6.99%
    LoanType.PERSONAL: (300000,  36, 999),   # $3 000,  3yr,  9.99%
    LoanType.VISA:     (200000,   0, 1799),  # $2 000 limit, revolving
}


def _generate_loan(member_nbr: int, n: int) -> LoanCreate:
    """Generate deterministic loan data from a sequence number."""
    loan_type = _LOAN_TYPES[n % len(_LOAN_TYPES)]
    original, months, rate = _LOAN_PARAMS[loan_type]
    original += n * 10000   # vary amount slightly per loan

    maturity = None
    next_due = None
    if months:
        today = date.today()
        yrs, mo_rem = divmod(today.month - 1 + months, 12)
        maturity  = date(today.year + yrs, mo_rem + 1, today.day)
        nxt_month = today.month % 12 + 1
        nxt_year  = today.year + (1 if today.month == 12 else 0)
        next_due  = date(nxt_year, nxt_month, 1)

    payment = original // (months if months else 100)

    return LoanCreate(
        member_nbr    = member_nbr,
        loan_type     = loan_type,
        opening_dt    = date.today(),
        maturity_date = maturity,
        orig_amt      = original,
        interest_rate = rate + n * 25,
        pmt_amt       = payment,
        pmt_freq      = PaymentFreq.MONTHLY,
        next_due_dt   = next_due,
    )


router = APIRouter()
templates = Jinja2Templates(directory="templates")


@router.post("/members/{member_nbr}/loans")
async def create_loan(
    request:      Request,
    member_nbr:   int,
    loan_type:    str           = Form("CO"),
    opening_dt:   str           = Form(""),
    maturity_date: Optional[str] = Form(None),
    orig_amt:      str          = Form(...),
    interest_rate: str          = Form("0"),
    pmt_amt:       str          = Form("0"),
    pmt_freq:      str          = Form("M"),
    next_due_dt:   Optional[str] = Form(None),
):
    store = request.app.state.store
    if not store.get_member(member_nbr):
        return RedirectResponse(url="/members", status_code=303)
    try:
        data = LoanCreate(
            member_nbr    = member_nbr,
            loan_type     = LoanType(loan_type),
            opening_dt    = date.fromisoformat(opening_dt) if opening_dt else date.today(),
            maturity_date = date.fromisoformat(maturity_date) if maturity_date else None,
            orig_amt      = _dollars_to_cents(orig_amt),
            interest_rate = int(interest_rate or 0),
            pmt_amt       = _dollars_to_cents(pmt_amt),
            pmt_freq      = PaymentFreq(pmt_freq),
            next_due_dt   = date.fromisoformat(next_due_dt) if next_due_dt else None,
        )
        store.add_loan(data)
    except Exception:
        pass  # TODO: surface error in UI
    return RedirectResponse(url=f"/members/{member_nbr}", status_code=303)


@router.post("/members/{member_nbr}/loans/auto")
async def auto_populate_loan(request: Request, member_nbr: int):
    """Originate a loan with generated mock data — no form required."""
    store = request.app.state.store
    if not store.get_member(member_nbr):
        return RedirectResponse(url="/members", status_code=303)
    n = len(store.loans_for_member(member_nbr))
    store.add_loan(_generate_loan(member_nbr, n))
    return RedirectResponse(url=f"/members/{member_nbr}", status_code=303)


def _dollars_to_cents(s: str) -> int:
    try:
        return round(float(s or 0) * 100)
    except ValueError:
        return 0
