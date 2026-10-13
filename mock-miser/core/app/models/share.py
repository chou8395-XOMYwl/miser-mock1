"""Pydantic model for SAVINGS (S-) dataset."""
from datetime import date
from enum import Enum
from typing import Optional
from pydantic import BaseModel


class ShareType(str, Enum):
    SAVINGS      = "S"
    DRAFT        = "D"   # Share Draft (checking)
    CERT         = "C"   # Certificate of Deposit
    MONEY_MARKET = "M"


class ShareStatus(str, Enum):
    ACTIVE = "A"
    CLOSED = "C"
    FROZEN = "F"


class Share(BaseModel):
    member_nbr:      int                      # NUMERIC(6) FK to CFM (S-CIF-NBR)
    acct_nbr:        int                      # NUMERIC(4) account suffix (S-ACCT-NBR)
    share_type:      ShareType = ShareType.SAVINGS  # S-ACCT-TYPE
    opening_dt:      date = date.today()      # S-OPENING-DT
    status:          ShareStatus = ShareStatus.ACTIVE
    balance:         int = 0                  # cents (S-ACCT-BAL)
    avail_balance:   int = 0                  # cents
    interest_rate:   int = 0                  # basis points (S-INT-RATE)
    dividend_rate:   int = 0                  # basis points
    maturity_date:   Optional[date] = None    # S-FIRST-MAT-DT (certificates)
    minimum_balance: int = 0                  # cents
    ytd_int:         int = 0                  # cents (S-YTD-INT)
    dt_last_act:     Optional[date] = None    # S-DT-LAST-ACT


class ShareCreate(BaseModel):
    """Input model for opening a new savings account."""
    member_nbr:      int
    share_type:      ShareType = ShareType.SAVINGS
    opening_dt:      date = date.today()
    interest_rate:   int = 0
    dividend_rate:   int = 0
    maturity_date:   Optional[date] = None
    minimum_balance: int = 0
    initial_deposit: int = 0                  # cents — creates a DP transaction
