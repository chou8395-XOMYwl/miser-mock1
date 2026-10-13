"""Member CRUD routes."""
from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from datetime import date
from typing import Optional

from app.models.member import MemberCreate, MemberStatus

# ── Auto-populate data generator ─────────────────────────────────────────────

def _generate_member(n: int) -> MemberCreate:
    """Generate deterministic member data from a sequence number."""
    return MemberCreate(
        last_name     = f"LASTNAME_{n}",
        first_name    = f"FIRSTNAME_{n}",
        tax_id_nbr    = f"{n:09d}",
        birth_date    = date(1950 + (n % 50), (n % 12) + 1, (n % 28) + 1),
        addr_line_1   = f"{n} MAIN ST",
        city          = "SPRINGFIELD",
        state         = "IL",
        zip           = "62701",
        phone_home    = f"{5550000000 + n}",
        email         = f"MEMBER_{n}@EXAMPLE.COM",
        dt_opened     = date.today(),
        cust_type     = "RE",
    )

router = APIRouter()
templates = Jinja2Templates(directory="templates")


@router.get("/members", response_class=HTMLResponse)
async def list_members(request: Request, q: str = ""):
    store = request.app.state.store
    members = store.search_members(q) if q else store.all_members()
    return templates.TemplateResponse(
        request, "members.html",
        {"members": members, "q": q},
    )


@router.post("/members")
async def create_member(
    request: Request,
    last_name:   str           = Form(...),
    first_name:  str           = Form(...),
    middle_name: str           = Form(""),
    tax_id_nbr:  str           = Form(""),
    birth_date:  Optional[str] = Form(None),
    addr_line_1: str           = Form(""),
    addr_line_2: str           = Form(""),
    city:        str           = Form(""),
    state:       str           = Form(""),
    zip:         str           = Form(""),
    phone_home:  str           = Form(""),
    bus_phone:   str           = Form(""),
    email:       str           = Form(""),
    dt_opened:   str           = Form(""),
    cust_type:   str           = Form("RE"),
):
    store = request.app.state.store
    try:
        data = MemberCreate(
            last_name   = last_name.upper(),
            first_name  = first_name.upper(),
            middle_name = middle_name.upper(),
            tax_id_nbr  = tax_id_nbr,
            birth_date  = date.fromisoformat(birth_date) if birth_date else None,
            addr_line_1 = addr_line_1.upper(),
            addr_line_2 = addr_line_2.upper(),
            city        = city.upper(),
            state       = state.upper(),
            zip         = zip,
            phone_home  = phone_home,
            bus_phone   = bus_phone,
            email       = email,
            dt_opened   = date.fromisoformat(dt_opened) if dt_opened else date.today(),
            cust_type   = cust_type.upper(),
        )
        m = store.add_member(data)
        return RedirectResponse(url=f"/members/{m.member_nbr}", status_code=303)
    except Exception as exc:
        members = store.all_members()
        return templates.TemplateResponse(
            request, "members.html",
            {"members": members, "q": "", "error": str(exc)},
            status_code=422,
        )


@router.post("/members/auto")
async def auto_populate_member(request: Request):
    """Create a member with randomly generated data — no form required."""
    store = request.app.state.store
    m = store.add_member(_generate_member(store._next_member_nbr))
    return RedirectResponse(url=f"/members/{m.member_nbr}", status_code=303)


@router.get("/members/{member_nbr}", response_class=HTMLResponse)
async def member_detail(request: Request, member_nbr: int):
    store = request.app.state.store
    m = store.get_member(member_nbr)
    if not m:
        return HTMLResponse("Member not found", status_code=404)
    shares = store.shares_for_member(member_nbr)
    loans  = store.loans_for_member(member_nbr)
    txns   = store.txns_for_member(member_nbr)
    return templates.TemplateResponse(
        request, "member_detail.html",
        {
            "member": m,
            "shares": shares,
            "loans":  loans,
            "transactions": list(reversed(txns)),
        },
    )
