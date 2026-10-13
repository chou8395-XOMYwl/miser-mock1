"""Pydantic models for savings history (SH-) and loan history (LH-) datasets."""
from datetime import date
from enum import Enum
from pydantic import BaseModel


class TransCode(str, Enum):
    """2-character transaction codes matching real Affinity Edge / Miser conventions."""
    DEPOSIT       = "DP"   # Deposit
    WITHDRAWAL    = "WD"   # Withdrawal
    TRANSFER      = "TR"   # Transfer
    LOAN_PAYMENT  = "LP"   # Loan Payment
    INT_DEPOSIT   = "ID"   # Interest / Dividend Deposit
    INT_WITHDRAW  = "IW"   # Interest Withdrawal
    FEE           = "FE"   # Service Fee
    ADJUSTMENT    = "AJ"   # Adjustment
    NSF_CHARGE    = "NG"   # NSF / Non-Sufficient Funds Charge
    REVERSAL      = "RV"   # Reversal
    NEW_ACCOUNT   = "NA"   # New Account Opening
    CLOSEOUT      = "CO"   # Account Closeout
    CERT_ROLLOVER = "RO"   # Certificate Rollover
    RETURN_ITEM   = "RB"   # Return Item (bounced check)
    RETURN_CHARGE = "RG"   # Return Item Fee


class AccountType(str, Enum):
    SHARE = "S"
    LOAN  = "L"


class Transaction(BaseModel):
    trans_seq:    int                    # NUMERIC(12) global sequence number
    member_nbr:   int                    # NUMERIC(6) FK to CFM dataset
    acct_nbr:     int                    # NUMERIC(4) share or loan suffix
    account_type: AccountType
    trn_code:     TransCode              # ALPHA(2) — SH-TRCD / LH-TRCD
    trn_dt:       date                   # SH-DT / LH-DT
    trn_tm:       int  = 0               # HHMMSS as integer
    amt:          int                    # cents (always positive) — SH-AMT
    bal_after:    int                    # cents — running balance after transaction
    desc:         str  = ""             # ALPHA(30) — SH-DESC
    tel_nbr:      str  = "SYS"          # ALPHA(6) teller identifier — SH-TEL-NBR
    trace_nbr:    str  = ""             # ALPHA(15) — SH-TRACE-NBR
    rev_flag:     str  = "N"            # Y=Reversal, N=Original


class TransactionCreate(BaseModel):
    """Input model for posting a transaction."""
    member_nbr:   int
    acct_nbr:     int
    account_type: AccountType
    trn_code:     TransCode
    trn_dt:       date = date.today()
    amt:          int                    # cents
    desc:         str  = ""
    tel_nbr:      str  = "SYS"
    trace_nbr:    str  = ""
    rev_flag:     str  = "N"
