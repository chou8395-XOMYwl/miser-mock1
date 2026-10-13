"""Pydantic model for LOAN (L-) dataset."""
from datetime import date
from enum import Enum
from typing import Optional
from pydantic import BaseModel


class LoanType(str, Enum):
    CONSUMER = "CO"
    AUTO     = "AU"
    MORTGAGE = "MT"
    PERSONAL = "PL"
    VISA     = "VS"


class LoanStatus(str, Enum):
    ACTIVE  = "A"
    PAID    = "P"
    DEFAULT = "D"


class PaymentFreq(str, Enum):
    MONTHLY  = "M"
    BIWEEKLY = "B"
    WEEKLY   = "W"


class Loan(BaseModel):
    member_nbr:    int                       # NUMERIC(6) FK to CFM
    acct_nbr:      int                       # NUMERIC(4) loan suffix
    loan_type:     LoanType = LoanType.CONSUMER
    opening_dt:    date = date.today()
    maturity_date: Optional[date] = None
    status:        LoanStatus = LoanStatus.ACTIVE
    orig_amt:      int = 0                   # cents (original principal)
    cur_bal:       int = 0                   # cents (remaining principal)
    interest_rate: int = 0                   # basis points (e.g. 699 = 6.99%)
    pmt_amt:       int = 0                   # cents (scheduled payment amount)
    pmt_freq:      PaymentFreq = PaymentFreq.MONTHLY
    next_due_dt:   Optional[date] = None
    days_past_due: int = 0
    ytd_int:       int = 0                   # cents (YTD interest paid)


class LoanCreate(BaseModel):
    """Input model for originating a new loan."""
    member_nbr:    int
    loan_type:     LoanType = LoanType.CONSUMER
    opening_dt:    date = date.today()
    maturity_date: Optional[date] = None
    orig_amt:      int                       # cents
    interest_rate: int                       # basis points
    pmt_amt:       int                       # cents
    pmt_freq:      PaymentFreq = PaymentFreq.MONTHLY
    next_due_dt:   Optional[date] = None
