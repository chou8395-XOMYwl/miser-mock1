"""Simulate a day of CFM activity against one layout, recording the truth for scoring.

Transactions and the CFM fields each one sets come from docs/fis_reference/transaction_fields.csv.
Modelling rules (from the FIS descriptions where possible):
  - inquiries are skipped; CFM-ACCT-NBR identifies the customer, it is not changed
  - screens that only display CFM-LINE (AIM, BSV) change other datasets and are skipped
  - every maintenance transaction stamps CFM-DT-LAST-FM; address changes stamp CFM-DT-LAST-ADDR
  - name/address changes rebuild the mailing lines (CFM-LINE{1-4}, CFM-CITY-STATE, CFM-ZIP)
  - CCU consolidates a customer (CFM-STATUS = 3); a later purge deletes the record
Each transaction is its own BTR .. ETR: create = DSM, modify = BIO + DSM, delete = BIO.
"""
import csv
import random
import re
from dataclasses import dataclass, field as dc_field
from datetime import date, timedelta
from pathlib import Path

from app.fuzz.cfm_fields import FieldSpec
from app.fuzz.layout import Layout, encode_record
from app.fuzz.values import mailing_lines, new_person, value_for
from shared.dmsii.constants import DatasetID

KB = Path(__file__).resolve().parents[3] / "docs" / "fis_reference"
CREATES = {"NC0", "NC1", "NC2", "NC3", "NC4"}
NOT_CHANGED = {"CFM-ACCT-NBR"}
# Dates the system stamps as side effects; never picked as a transaction's own inputs.
SYSTEM_STAMPS = {"CFM-DT-LAST-FM", "CFM-DT-LAST-ADDR"}
# Built from the name/address (Nonchangeable in fields.csv); rebuilt, never typed in.
DERIVED = {"CFM-DISPLAY-NAME", "CFM-CITY-STATE", "CFM-ZIP"} | {f"CFM-LINE{{{i}}}" for i in range(1, 5)}
WEIGHTS = {"MAM": 6, "CM1": 4, "CM2": 3, "CCM": 3, "SEA": 2, "PIN": 2}
_ADDRESS = re.compile(r"CITY|STATE|ZIP|COUNTRY|DELIVERY|ADDITION|INFO-ATTN|LINE-CD")
_NAME = re.compile(r"FIRST-NAME|LAST-NAME|MIDDLE-NAME")


def maintenance_model(specs: list[FieldSpec]) -> dict[str, list[str]]:
    """Maintenance transaction code -> CFM spec names it can change."""
    names = [s.name for s in specs]
    with open(KB / "transactions.csv", encoding="utf-8") as fh:
        kinds = {r["code"]: r["txn_type"].lower() for r in csv.DictReader(fh)}
    model: dict[str, set[str]] = {}
    with open(KB / "transaction_fields.csv", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            code = r["code"]
            if "maint" not in kinds.get(code, "") or code in CREATES:
                continue
            for ref in re.findall(r"CFM-[A-Z0-9-]+", r["db_fields"]):
                hits = [n for n in names if n == ref or n.startswith(ref + "{") or (ref.endswith("-") and n.startswith(ref))]
                # Mailing lines are derived (rebuilt from name/address), never set directly.
                model.setdefault(code, set()).update(
                    h for h in hits if h not in NOT_CHANGED and not h.startswith("CFM-LINE{"))
    return {c: sorted(f) for c, f in model.items() if f}


@dataclass
class Event:
    code: str
    op: str                    # CREATE | MODIFY | DELETE
    customer: int
    changed: set = dc_field(default_factory=set)
    before: dict | None = None
    after: dict | None = None
    before_bytes: bytes | None = None
    after_bytes: bytes | None = None
    txn_id: int | None = None  # audit transaction number when written to an AuditWriter


@dataclass
class Customer:
    cid: int
    addr: int
    person: dict
    values: dict
    pointers: tuple = ()
    updates: int = 1


def transaction_codes(specs) -> list[str]:
    """Codes simulate() can run: NC0, every CFM maintenance transaction, CCU and PURGE."""
    return ["NC0"] + sorted(maintenance_model(specs)) + ["CCU", "PURGE"]


def simulate(specs, lay: Layout, rng: random.Random, customers: int, transactions: int, writer=None,
             only: list[str] | None = None) -> list[Event]:
    """customers creates first, then transactions more. only: restrict the transactions to these
    codes (picked evenly); otherwise a weighted mix with occasional new customers."""
    model = maintenance_model(specs)
    if only:
        unknown = set(only) - set(transaction_codes(specs))
        if unknown:
            raise ValueError(f"unknown transaction codes {sorted(unknown)}; choose from {transaction_codes(specs)}")
        codes, weights = list(only), [1] * len(only)
    else:
        codes = sorted(model) + ["CCU", "PURGE"]
        weights = [WEIGHTS.get(c, 1) for c in sorted(model)] + [1, 1]
    by_name = {s.name: s for s in specs}
    live: dict[int, Customer] = {}
    events: list[Event] = []
    today = date(2026, 1, 2)
    status = "CFM-STATUS"
    next_cid = [100001]

    def new_pointers() -> tuple:
        return tuple(rng.randint(1, 200000) * 6 if rng.random() < 0.6 else 0 for _ in range(lay.pointers))

    def image(c: Customer) -> bytes:
        return encode_record(lay, c.values, header=(c.updates, c.cid), pointers=c.pointers)

    def emit(ev: Event, c: Customer | None) -> None:
        events.append(ev)
        if writer is None:
            return
        txn = writer.begin_txn()
        ev.txn_id = txn
        if ev.op == "CREATE":
            writer.write_create(DatasetID.CFM, c.addr, ev.after_bytes, txn_id=txn)
        elif ev.op == "MODIFY":
            writer.write_modify(DatasetID.CFM, c.addr, ev.before_bytes, ev.after_bytes, txn_id=txn)
        else:
            writer.write_delete(DatasetID.CFM, c.addr, ev.before_bytes, txn_id=txn)
        writer.commit_txn(txn)

    def create() -> None:
        cid = next_cid[0]
        next_cid[0] += 1
        person = new_person(rng)
        values = {s.name: value_for(s, rng, person) for s in specs}
        mailing_lines(values, person)
        values.update({"CFM-ACCT-NBR": cid, "CFM-DT-OPENED": today, "CFM-DT-LAST-FM": today, status: 1})
        c = Customer(cid, (cid - 100000) * lay.length, person, values, new_pointers())
        live[cid] = c
        after = image(c)
        emit(Event("NC0", "CREATE", cid, set(values), None, dict(values), None, after), c)

    def modify(code: str, c: Customer) -> None:
        old = dict(c.values)
        before = image(c)
        if code == "CCU":
            c.values[status] = 3
        else:
            inputs = [f for f in model[code] if f not in SYSTEM_STAMPS and f not in DERIVED] or model[code]
            fields = rng.sample(inputs, rng.randint(1, min(4, len(inputs))))
            for name in fields:
                for _ in range(20):  # make sure the requested field really changes
                    if _NAME.search(name):
                        c.person["first" if "FIRST" in name else "last"] = value_for(by_name[name], rng, new_person(rng))
                    if re.search(r"CITY|CFM-STATE|ZIP-CODE", name):
                        c.person.update({k: v for k, v in new_person(rng).items() if k in ("city", "state", "zip")})
                    c.values[name] = value_for(by_name[name], rng, c.person)
                    if c.values[name] != old.get(name):
                        break
            if any(_ADDRESS.search(n) for n in fields):
                c.values["CFM-DT-LAST-ADDR"] = today
            if any(_ADDRESS.search(n) or _NAME.search(n) for n in fields):
                for k in ("CFM-CITY", "CFM-STATE", "CFM-ZIP-CODE", "CFM-FIRST-NAME", "CFM-LAST-NAME",
                          "CFM-DISPLAY-NAME"):
                    c.values[k] = value_for(by_name[k], rng, c.person)
                mailing_lines(c.values, c.person)
        c.values["CFM-DT-LAST-FM"] = today
        c.updates += 1
        after = image(c)
        changed = {k for k in c.values if c.values[k] != old.get(k)}
        emit(Event(code, "MODIFY", c.cid, changed, old, dict(c.values), before, after), c)

    def purge() -> None:
        gone = [c for c in live.values() if c.values.get(status) == 3]
        if not gone:  # a purge only removes consolidated customers, so consolidate one first
            c = rng.choice(list(live.values()))
            modify("CCU", c)
            gone = [c]
        c = rng.choice(gone)
        before = image(c)
        del live[c.cid]
        emit(Event("PURGE", "DELETE", c.cid, set(), dict(c.values), None, before, None), c)

    for _ in range(customers):
        create()
    for _ in range(transactions):
        if rng.random() < 0.02:
            today += timedelta(days=1)
        if not live or (not only and rng.random() < 0.05):
            create()
            continue
        code = rng.choices(codes, weights)[0]
        if code == "NC0":
            create()
        elif code == "PURGE":
            purge()
        else:
            modify(code, rng.choice(list(live.values())))
    return events
