"""Pydantic model for CFM (Customer Master File) dataset.

Field names mirror the real FIS AffinityEdge RCIF Customer Master (CFM-) dataset.
Known simplifications vs. the real specs (see docs/DMSII_SPEC.md §5.1):
tax id is 10 digits (not 9), address is CFM-LINE{1-4} (not 2), and email lives in
the separate CFMEM- dataset rather than inline.
"""
from datetime import date
from enum import Enum
from typing import Optional
from pydantic import BaseModel, field_validator


class MemberStatus(str, Enum):
    ACTIVE    = "A"
    CLOSED    = "C"
    SUSPENDED = "S"


class Member(BaseModel):
    member_nbr:  int                    # NUMERIC(6) primary key (CFM-ACCT-NBR / CIF)
    last_name:   str                    # ALPHA(25) CFM-LAST-NAME
    first_name:  str                    # ALPHA(15) CFM-FIRST-NAME
    middle_name: str  = ""             # ALPHA(15) CFM-MIDDLE-NAME
    tax_id_nbr:  str  = ""             # NUMERIC(9) CFM-TAX-ID-NBR (SSN/EIN/ITIN)
    tax_id_type: str  = "S"            # ALPHA(1)  CFM-TAX-ID-TYPE: S=SSN, E=EIN, I=ITIN
    birth_date:  Optional[date] = None  # CFM-BIRTH-DATE
    addr_line_1: str  = ""             # ALPHA(30) CFM-LINE1
    addr_line_2: str  = ""             # ALPHA(30) CFM-LINE2
    city:        str  = ""             # ALPHA(20) CFM-CITY
    state:       str  = ""             # ALPHA(2)  CFM-STATE
    zip:         str  = ""             # ALPHA(10) CFM-ZIP
    phone_home:  str  = ""             # NUMERIC(10) CFM-HOME-PHONE
    bus_phone:   str  = ""             # NUMERIC(10) CFM-BUS-PHONE
    email:       str  = ""             # ALPHA(50) (real system: CFMEM- dataset)
    dt_opened:   date = date.today()   # CFM-DT-OPENED
    status:      MemberStatus = MemberStatus.ACTIVE
    cust_type:   str  = "RE"           # ALPHA(2) CFM-CUST-TYPE

    @field_validator("last_name", "first_name")
    @classmethod
    def not_empty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("must not be empty")
        return v

    @field_validator("last_name")
    @classmethod
    def last_name_len(cls, v: str) -> str:
        return v[:25]

    @field_validator("first_name")
    @classmethod
    def first_name_len(cls, v: str) -> str:
        return v[:15]

    @field_validator("tax_id_nbr")
    @classmethod
    def tax_id_digits(cls, v: str) -> str:
        digits = "".join(c for c in v if c.isdigit())
        if digits and len(digits) != 9:
            raise ValueError("Tax ID must be exactly 9 digits")
        return digits


class MemberCreate(BaseModel):
    """Input model for creating a member (member_nbr auto-assigned)."""
    last_name:   str
    first_name:  str
    middle_name: str  = ""
    tax_id_nbr:  str  = ""
    tax_id_type: str  = "S"
    birth_date:  Optional[date] = None
    addr_line_1: str  = ""
    addr_line_2: str  = ""
    city:        str  = ""
    state:       str  = ""
    zip:         str  = ""
    phone_home:  str  = ""
    bus_phone:   str  = ""
    email:       str  = ""
    dt_opened:   date = date.today()
    status:      MemberStatus = MemberStatus.ACTIVE
    cust_type:   str  = "RE"
