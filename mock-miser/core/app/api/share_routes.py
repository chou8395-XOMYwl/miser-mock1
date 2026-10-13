"""Share account routes."""
from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from datetime import date
from typing import Optional

from app.models.share import ShareCreate, ShareType

# ── Auto-populate data generator ─────────────────────────────────────────────

_SHARE_TYPES = list(ShareType)
_DEPOSITS    = [25000, 50000, 100000, 150000, 200000, 500000]   # cents
_DIV_RATES   = [25, 50, 75, 100, 150]                            # basis points


def _generate_share(member_nbr: int, n: int) -> ShareCreate:
    """Generate deterministic share data from a sequence number."""
    share_type = _SHARE_TYPES[n % len(_SHARE_TYPES)]
    maturity = None
    if share_type == ShareType.CERT:
        today = date.today()
        maturity = date(today.year + 1, today.month, today.day)
    return ShareCreate(
        member_nbr      = member_nbr,
        share_type      = share_type,
        opening_dt      = date.today(),
        dividend_rate   = _DIV_RATES[n % len(_DIV_RATES)],
        minimum_balance = 0,
        initial_deposit = _DEPOSITS[n % len(_DEPOSITS)],
        maturity_date   = maturity,
    )


router = APIRouter()
templates = Jinja2Templates(directory="templates")


@router.post("/members/{member_nbr}/shares")
async def create_share(
    request:      Request,
    member_nbr:   int,
    share_type:   str           = Form("S"),
    opening_dt:   str           = Form(""),
    initial_deposit: str        = Form("0"),
    interest_rate:   str        = Form("0"),
    dividend_rate:   str        = Form("0"),
    minimum_balance: str        = Form("0"),
    maturity_date:   Optional[str] = Form(None),
):
    store = request.app.state.store
    if not store.get_member(member_nbr):
        return RedirectResponse(url="/members", status_code=303)
    try:
        data = ShareCreate(
            member_nbr      = member_nbr,
            share_type      = ShareType(share_type),
            opening_dt      = date.fromisoformat(opening_dt) if opening_dt else date.today(),
            initial_deposit = _dollars_to_cents(initial_deposit),
            interest_rate   = int(interest_rate or 0),
            dividend_rate   = int(dividend_rate or 0),
            minimum_balance = _dollars_to_cents(minimum_balance),
            maturity_date   = date.fromisoformat(maturity_date) if maturity_date else None,
        )
        store.add_share(data)
    except Exception:
        pass  # TODO: surface error in UI
    return RedirectResponse(url=f"/members/{member_nbr}", status_code=303)


@router.post("/members/{member_nbr}/shares/auto")
async def auto_populate_share(request: Request, member_nbr: int):
    """Open a share account with generated mock data — no form required."""
    store = request.app.state.store
    if not store.get_member(member_nbr):
        return RedirectResponse(url="/members", status_code=303)
    n = len(store.shares_for_member(member_nbr))
    store.add_share(_generate_share(member_nbr, n))
    return RedirectResponse(url=f"/members/{member_nbr}", status_code=303)


def _dollars_to_cents(s: str) -> int:
    """Convert a dollar string like '100.50' to integer cents (10050)."""
    try:
        return round(float(s or 0) * 100)
    except ValueError:
        return 0
