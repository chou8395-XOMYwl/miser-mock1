"""Layout files describing the mock's own records (core/app/dmsii/record.py), so datastream can decode
them the same way it will decode the client's (layouts from their DASDL). Field names match the
mock's models, so published events keep their shape.

The mock pads every NUMERIC to whole bytes (signed, one pad digit) and stores dates as 4-byte
YYYYMMDD integers; both are described here, not assumed by the decoder. The record header, prefix
and set pointers are left out: they are not part of the published events.

Write the files:  cd core && python -m app.dmsii.mock_layouts      (-> core/data/layouts/*.json)
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shared.dmsii.constants import LOAN_RECORD_SIZE, MEMBER_RECORD_SIZE, SHARE_RECORD_SIZE, TRANSACTION_RECORD_SIZE
from shared.dmsii.layout import RecordLayout, layout_from_dict, save_layout

LAYOUT_DIR = Path(__file__).resolve().parents[2] / "data" / "layouts"


def _num(name, byte, digits, scale=0, interpret=None):
    f = {"name": name, "type": "NUMBER", "offset": byte * 2, "size": digits + 1, "signed": True, "scale": scale}
    return {**f, "interpret": interpret} if interpret else f


def _alpha(name, byte, n):
    return {"name": name, "type": "ALPHA", "offset": byte * 2, "size": n * 2}


def _date(name, byte):
    return {"name": name, "type": "BINARY", "offset": byte * 2, "size": 8, "interpret": "date:YYYYMMDD"}


def _layout(dataset, record_bytes, fields) -> RecordLayout:
    return layout_from_dict({"format": "dmsii-record-layout", "version": 1, "dataset": dataset,
                             "source": "mock: core/app/dmsii/record.py", "record_size": record_bytes * 2,
                             "fields": fields})


def _history(dataset):
    return _layout(dataset, TRANSACTION_RECORD_SIZE, [
        _num("trans_seq", 14, 12), _num("member_nbr", 21, 6), _num("acct_nbr", 25, 4),
        _alpha("account_type", 28, 1), _alpha("trn_code", 29, 2), _date("trn_dt", 31), _num("trn_tm", 35, 6),
        _num("amt", 39, 12, scale=2), _num("bal_after", 46, 12, scale=2), _alpha("desc", 53, 30),
        _alpha("tel_nbr", 83, 6), _alpha("trace_nbr", 89, 15), _alpha("rev_flag", 104, 1)])


def mock_layouts() -> dict[str, RecordLayout]:
    return {
        "CFM": _layout("CFM", MEMBER_RECORD_SIZE, [
            _num("member_nbr", 14, 6), _alpha("last_name", 18, 25), _alpha("first_name", 43, 15),
            _alpha("middle_name", 58, 15), _num("tax_id_nbr", 73, 9, interpret="text:digits"),
            _alpha("tax_id_type", 78, 1), _date("birth_date", 79), _alpha("addr_line_1", 83, 30),
            _alpha("addr_line_2", 113, 30), _alpha("city", 143, 20), _alpha("state", 163, 2),
            _alpha("zip", 165, 10), _num("phone_home", 175, 10, interpret="text:digits"),
            _num("bus_phone", 181, 10, interpret="text:digits"), _alpha("email", 187, 50),
            _date("dt_opened", 237), _alpha("status", 241, 1), _alpha("cust_type", 242, 2)]),
        "SAVINGS": _layout("SAVINGS", SHARE_RECORD_SIZE, [
            _num("member_nbr", 14, 6), _num("acct_nbr", 18, 4), _alpha("share_type", 21, 2),
            _date("opening_dt", 23), _alpha("status", 27, 1), _num("balance", 28, 12, scale=2),
            _num("avail_balance", 35, 12, scale=2), _num("interest_rate", 42, 7), _num("dividend_rate", 46, 7),
            _date("maturity_date", 50), _num("minimum_balance", 54, 12, scale=2), _num("ytd_int", 61, 12, scale=2),
            _date("dt_last_act", 68)]),
        "LOAN": _layout("LOAN", LOAN_RECORD_SIZE, [
            _num("member_nbr", 14, 6), _num("acct_nbr", 18, 4), _alpha("loan_type", 21, 2),
            _date("opening_dt", 23), _date("maturity_date", 27), _alpha("status", 31, 1),
            _num("orig_amt", 32, 12, scale=2), _num("cur_bal", 39, 12, scale=2), _num("interest_rate", 46, 7),
            _num("pmt_amt", 50, 12, scale=2), _alpha("pmt_freq", 57, 1), _date("next_due_dt", 58),
            _num("days_past_due", 62, 3), _num("ytd_int", 64, 12, scale=2)]),
        "SAVINGS_HIST": _history("SAVINGS_HIST"),
        "LOAN_HIST": _history("LOAN_HIST"),
    }


def write_mock_layouts(out: Path = LAYOUT_DIR) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for name, lay in mock_layouts().items():
        save_layout(lay, out / f"{name}.json")
        paths.append(out / f"{name}.json")
    return paths


if __name__ == "__main__":
    for p in write_mock_layouts(Path(sys.argv[1]) if len(sys.argv) > 1 else LAYOUT_DIR):
        print("wrote", p)
