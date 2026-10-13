"""Synthetic core generator for producing realistic member/share/loan data.

This sits at the start of the CDC-style pipeline. It writes records into the
same Store/DMSII files that the rest of the system already understands, so the
normal datastream audit parser continues to work unchanged.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
import threading
import time
import urllib.request
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import OUTPUT_DIR
from app.dmsii.store import Store
from app.dmsii.record import pack_member
from app.models.loan import LoanCreate, LoanType, PaymentFreq
from app.models.member import Member, MemberCreate
from app.models.share import ShareCreate, ShareType, ShareStatus
from app.models.transaction import TransactionCreate, AccountType, TransCode
from shared.dmsii.audit import AuditWriter
from shared.dmsii.constants import DatasetID, MEMBER_RECORD_SIZE


class SyntheticCoreGenerator:
    """Create realistic member, share, and loan activity in the core store."""

    def __init__(self, store: Store):
        self.store = store

    def _event(self, dataset: str, dataset_id: DatasetID, operation: str, payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "event_id": f"synthetic-{dataset.lower()}-{payload.get('member_nbr', 0)}-{payload.get('acct_nbr', 0)}-{operation.lower()}",
            "schema_version": "1.0",
            "operation": operation,
            "dataset": dataset,
            "dataset_id": dataset_id.value,
            "after": payload,
            "before": None,
        }

    def generate_customer(
        self,
        *,
        first_name: str = "ALICE",
        last_name: str = "JONES",
        email: str = "alice@example.com",
        tax_id_nbr: str = "123456789",
        city: str = "LISLE",
        state: str = "IL",
        share_amount: int = 25000,
        loan_amount: int = 100000,
    ) -> dict[str, Any]:
        member = self.store.add_member(
            MemberCreate(
                last_name=last_name,
                first_name=first_name,
                email=email,
                tax_id_nbr=tax_id_nbr,
                city=city,
                state=state,
                dt_opened=date.today(),
            )
        )

        member_payload = member.model_dump(mode="json")
        events = [self._event("CFM", DatasetID.CFM, "CREATE", member_payload)]

        share = None
        if share_amount > 0:
            share = self.store.add_share(
                ShareCreate(
                    member_nbr=member.member_nbr,
                    share_type=ShareType.SAVINGS,
                    opening_dt=date.today(),
                    initial_deposit=share_amount,
                )
            )
            share_payload = share.model_dump(mode="json")
            events.append(self._event("SAVINGS", DatasetID.SAVINGS, "CREATE", share_payload))

        loan = None
        if loan_amount > 0:
            loan = self.store.add_loan(
                LoanCreate(
                    member_nbr=member.member_nbr,
                    loan_type=LoanType.CONSUMER,
                    opening_dt=date.today(),
                    maturity_date=date.today(),
                    orig_amt=loan_amount,
                    interest_rate=699,
                    pmt_amt=max(loan_amount // 12, 2500),
                    pmt_freq=PaymentFreq.MONTHLY,
                    next_due_dt=date.today(),
                )
            )
            loan_payload = loan.model_dump(mode="json")
            events.append(self._event("LOAN", DatasetID.LOAN, "CREATE", loan_payload))

        return {
            "member": member_payload,
            "share": share.model_dump(mode="json") if share else None,
            "loan": loan.model_dump(mode="json") if loan else None,
            "events": events,
        }

    def generate_batch(self, count: int = 3) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for i in range(count):
            results.append(self.batch_step(i))
        return results

    def batch_step(self, i: int) -> dict[str, Any]:
        """Create the i-th batch customer (one iteration of generate_batch)."""
        return self.generate_customer(
            first_name=f"CUSTOMER{i + 1}",
            last_name="SYNTHETIC",
            email=f"customer{i + 1}@example.com",
            share_amount=10000 + i * 5000,
            loan_amount=50000 + i * 15000,
        )

    def generate_stream(
        self,
        *,
        iterations: int = 3,
        interval: float = 1.0,
        include_share: bool = True,
        include_loan: bool = True,
    ) -> list[dict[str, Any]]:
        """Generate a realistic burst of customer activity over time.

        Each iteration produces a new member and, depending on the mix, a new
        share and/or loan.  This keeps the same DMSII audit trail flow as the
        regular generator, which is what allows the datastream to convert them
        into near-real-time CDC-style events.
        """
        results: list[dict[str, Any]] = []
        for i in range(iterations):
            results.append(self.stream_step(i, include_share=include_share, include_loan=include_loan))

            if interval > 0:
                time.sleep(interval)

        return results

    def stream_step(self, i: int, *, include_share: bool = True, include_loan: bool = True) -> dict[str, Any]:
        """Create the i-th stream customer (one iteration of generate_stream)."""
        first_name = ["ALICE", "BRIAN", "CARLA", "DANIEL", "ELENA"][i % 5]
        last_name = ["SMITH", "JONES", "MARTINEZ", "CHEN", "PATEL"][i % 5]
        city = ["LISLE", "CHICAGO", "AURORA", "DUPAGE", "NAPERVILLE"][i % 5]
        share_amount = 15000 + (i * 7000)
        loan_amount = 60000 + (i * 15000)

        if i % 3 == 0:
            share_amount = 0
        if i % 4 == 0:
            loan_amount = 0

        return self.generate_customer(
            first_name=first_name,
            last_name=last_name,
            email=f"{first_name.lower()}.{last_name.lower()}@example.com",
            city=city,
            state="IL",
            share_amount=share_amount if include_share else 0,
            loan_amount=loan_amount if include_loan else 0,
        )

    def run_live(
        self,
        *,
        iterations: int = 3,
        interval: float = 1.0,
        include_share: bool = True,
        include_loan: bool = True,
    ) -> list[dict[str, Any]]:
        """Backward-compatible alias for a continuous-style live generator."""
        return self.generate_stream(
            iterations=iterations,
            interval=interval,
            include_share=include_share,
            include_loan=include_loan,
        )

    def _active_shares(self) -> list[tuple[int, Any]]:
        """All (member_nbr, Share) pairs whose share is not closed."""
        result: list[tuple[int, Any]] = []
        for member in self.store.all_members():
            for share in self.store.shares_for_member(member.member_nbr):
                if share.status != ShareStatus.CLOSED:
                    result.append((member.member_nbr, share))
        return result

    def generate_realistic_activity(
        self,
        *,
        iterations: int = 20,
        interval: float = 0.0,
        seed: int | None = None,
    ) -> list[dict[str, Any]]:
        """Generate a realistic weighted mix of core banking activity.

        Unlike generate_stream (which only creates new customers), this exercises
        the change types a live core actually produces: deposits/withdrawals
        (which post history and MODIFY the account balance), address changes
        (MODIFY), and account closures (MODIFY status) — reusing existing
        customers. Pass a seed for reproducible runs.
        """
        rng = random.Random(seed)
        summary: list[dict[str, Any]] = []

        self.ensure_seed_customer()

        for _ in range(iterations):
            summary.append(self.realistic_step(rng))

            if interval > 0:
                time.sleep(interval)

        return summary

    def ensure_seed_customer(self) -> None:
        """Bootstrap an empty store so realistic activity has something to act on."""
        if not self.store.all_members():
            self.generate_customer(
                first_name="SEED", last_name="CUSTOMER",
                email="seed@example.com", share_amount=50000, loan_amount=0,
            )

    def realistic_step(self, rng: random.Random) -> dict[str, Any]:
        """Perform one weighted-random operation (one iteration of generate_realistic_activity)."""
        cities = ["LISLE", "CHICAGO", "AURORA", "NAPERVILLE", "DUPAGE"]
        op_names = ["new_customer", "deposit", "withdrawal", "address_change", "close_share"]
        op_weights = [20, 35, 20, 15, 10]

        op = rng.choices(op_names, weights=op_weights, k=1)[0]
        active_shares = self._active_shares()

        # Ops that need an existing active share fall back to new_customer.
        if op in {"deposit", "withdrawal", "close_share"} and not active_shares:
            op = "new_customer"

        if op == "new_customer":
            n = rng.randint(1, 9999)
            report = self.generate_customer(
                first_name=f"CUST{n}", last_name="SYNTH",
                email=f"cust{n}@example.com",
                city=rng.choice(cities), state="IL",
                share_amount=rng.randint(1000, 50000),
                loan_amount=rng.choice([0, rng.randint(50000, 200000)]),
            )
            return {"op": "new_customer", "member_nbr": report["member"]["member_nbr"]}

        elif op in {"deposit", "withdrawal"}:
            member_nbr, share = rng.choice(active_shares)
            amt = rng.randint(500, 25000)
            if op == "withdrawal":
                amt = min(amt, share.balance)
            if amt <= 0:  # nothing to withdraw — make it a deposit instead
                op = "deposit"
                amt = rng.randint(500, 25000)
            if op == "withdrawal":
                new_balance = share.balance - amt
                code = TransCode.WITHDRAWAL
            else:
                new_balance = share.balance + amt
                code = TransCode.DEPOSIT
            self.store.post_transaction(
                TransactionCreate(
                    member_nbr=member_nbr, acct_nbr=share.acct_nbr,
                    account_type=AccountType.SHARE, trn_code=code,
                    amt=amt, desc=code.name,
                ),
                balance_after=new_balance,
            )
            return {"op": op, "member_nbr": member_nbr, "acct_nbr": share.acct_nbr, "amt": amt}

        elif op == "address_change":
            member = rng.choice(self.store.all_members())
            new_city = rng.choice(cities)
            self.store.update_member(member.member_nbr, city=new_city)
            return {"op": "address_change", "member_nbr": member.member_nbr, "city": new_city}

        else:  # close_share
            member_nbr, share = rng.choice(active_shares)
            self.store.close_share(member_nbr, share.acct_nbr)
            return {"op": "close_share", "member_nbr": member_nbr, "acct_nbr": share.acct_nbr}


def generate_concurrent_activity(
    output_dir: Path,
    *,
    iterations: int = 30,
    seed: int | None = None,
    max_open: int = 3,
    writer: AuditWriter | None = None,
) -> dict[str, Any]:
    """Write a realistic INTERLEAVED, txn-tagged audit workload.

    Several transactions are open at once and their records interleave in the
    audit trail — the concurrency case the single-threaded Store cannot produce.
    Each record carries its txn_id so a reader can correlate it exactly; run the
    datastream with AUDIT_TXN_TAGGED_IMAGES=true to reconstruct these events.

    This writes the audit trail directly (what the datastream consumes), so it
    focuses on concurrent event generation rather than full Store/UI state.

    Pass `writer` to reuse an existing AuditWriter (the running core's) instead
    of opening a second one on the same files; tagging is enabled only for the
    duration of this call and the writer is left open.
    """
    if writer is None:
        writer = AuditWriter(output_dir, tag_transactions=True)
        try:
            return _write_concurrent(writer, iterations=iterations, seed=seed, max_open=max_open)
        finally:
            writer.close()

    previous = writer.tag_transactions
    writer.tag_transactions = True
    try:
        return _write_concurrent(writer, iterations=iterations, seed=seed, max_open=max_open)
    finally:
        writer.tag_transactions = previous


def _write_concurrent(writer: AuditWriter, *, iterations: int, seed: int | None, max_open: int) -> dict[str, Any]:
    rng = random.Random(seed)
    cities = ["LISLE", "CHICAGO", "AURORA", "NAPERVILLE", "DUPAGE"]

    open_txns: list[int] = []
    customers: dict[int, Member] = {}   # record_addr -> current Member
    next_addr = 0
    counts = {"create": 0, "modify": 0, "transactions": 0}

    def member_at(addr: int, city: str) -> Member:
        return Member(
            member_nbr=addr // MEMBER_RECORD_SIZE + 1,
            last_name="DOE", first_name="JANE",
            city=city, state="IL", dt_opened=date.today(),
        )

    for _ in range(iterations):
        # Open a new transaction fairly often (and always if none are open).
        if not open_txns or (len(open_txns) < max_open and rng.random() < 0.5):
            open_txns.append(writer.begin_txn())
            counts["transactions"] += 1

        txn = rng.choice(open_txns)

        if not customers or rng.random() < 0.5:
            # CREATE a new customer under this open transaction.
            addr = next_addr
            next_addr += MEMBER_RECORD_SIZE
            m = member_at(addr, rng.choice(cities))
            writer.write_create(DatasetID.CFM, addr, pack_member(m, rsn=1), txn_id=txn)
            customers[addr] = m
            counts["create"] += 1
        else:
            # MODIFY an existing customer (city change) under this open transaction.
            addr = rng.choice(list(customers))
            old = customers[addr]
            new = old.model_copy(update={"city": rng.choice(cities)})
            writer.write_modify(
                DatasetID.CFM, addr,
                pack_member(old, rsn=1), pack_member(new, rsn=1), txn_id=txn,
            )
            customers[addr] = new
            counts["modify"] += 1

        # Sometimes commit a random open transaction, interleaving with the rest.
        if len(open_txns) > 1 and rng.random() < 0.35:
            writer.commit_txn(open_txns.pop(rng.randrange(len(open_txns))))

    # Commit anything still open.
    for txn in list(open_txns):
        writer.commit_txn(txn)
    return counts


def report(mode: str, result: Any) -> dict[str, Any]:
    """Summarize a generator run as the JSON the CLI prints (local or via the core)."""
    if mode == "concurrent":
        return {"mode": "concurrent", **result,
                "note": "run datastream with AUDIT_TXN_TAGGED_IMAGES=true"}
    if mode == "realistic":
        counts: dict[str, int] = {}
        for entry in result:
            counts[entry["op"]] = counts.get(entry["op"], 0) + 1
        return {"mode": "realistic", "operations": len(result), "by_op": counts}
    return {"generated": len(result), "last_member": result[-1]["member"] if result else None}


# The core is local; never send these requests through a corporate HTTP proxy.
_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _core_url() -> str:
    from app.config import HOST, PORT
    return os.getenv("CORE_URL", f"http://{HOST}:{PORT}")


def _running_core_output_dir(core_url: str) -> Path | None:
    """Return the data folder of a core running at core_url, or None if none is reachable."""
    try:
        with _NO_PROXY.open(f"{core_url}/api/synthetic/info", timeout=2) as resp:
            return Path(json.load(resp)["output_dir"])
    except (OSError, ValueError, KeyError):
        return None


def _run_via_core(core_url: str, params: dict[str, Any]) -> dict[str, Any]:
    """Ask the running core to execute the run with its own Store and audit writer."""
    req = urllib.request.Request(
        f"{core_url}/api/synthetic/run",
        data=json.dumps(params).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    # Make the call on a daemon thread: a blocking socket read in the main thread
    # can't be interrupted by Ctrl-C on Windows. Exiting closes the connection,
    # and the core stops the run when it sees the disconnect.
    outcome: dict[str, Any] = {}

    def call() -> None:
        try:
            with _NO_PROXY.open(req, timeout=None) as resp:
                outcome["result"] = json.load(resp)
        except BaseException as exc:  # re-raised in the main thread
            outcome["error"] = exc

    worker = threading.Thread(target=call, daemon=True)
    worker.start()
    while worker.is_alive():
        worker.join(timeout=0.2)
    if "error" in outcome:
        raise outcome["error"]
    return outcome["result"]


def _run_local(params: dict[str, Any], output_dir: Path) -> dict[str, Any]:
    mode = params["mode"]
    if mode == "concurrent":
        # Drives a tagging-enabled AuditWriter directly; no Store needed.
        counts = generate_concurrent_activity(output_dir, iterations=params["iterations"] or 30, seed=params["seed"])
        return report(mode, counts)

    store = Store(output_dir)
    store.load()
    try:
        generator = SyntheticCoreGenerator(store)
        if mode == "realistic":
            result = generator.generate_realistic_activity(
                iterations=params["iterations"] or 20, interval=params["interval"], seed=params["seed"],
            )
        elif mode == "stream":
            result = generator.generate_stream(iterations=params["iterations"] or 3, interval=params["interval"])
        else:
            result = generator.generate_batch(count=params["count"])
        return report(mode, result)
    finally:
        store.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Generate synthetic customer activity in the DMSII-style core store.")
    parser.add_argument("--mode", choices=["batch", "stream", "realistic", "concurrent"], default=None,
                        help="batch (default): create N customers; stream: repeated creates; realistic: weighted mix of creates, deposits, withdrawals, address changes, and closures; concurrent: interleaved txn-tagged workload (read with AUDIT_TXN_TAGGED_IMAGES=true).")
    parser.add_argument("--count", type=int, default=3, help="Number of synthetic customers to create (batch mode).")
    parser.add_argument("--iterations", type=int, default=None, help="Number of iterations for stream/realistic mode.")
    parser.add_argument("--interval", type=float, default=0.0, help="Seconds to wait between generated cycles.")
    parser.add_argument("--seed", type=int, default=None, help="Seed for reproducible realistic-mode runs.")
    parser.add_argument("--output-dir", type=Path, default=OUTPUT_DIR, help="Directory that holds the DMSII output files.")
    parser.add_argument("--local", action="store_true",
                        help="Always write the files directly, even if a core is running (unsafe while it is).")
    args = parser.parse_args()

    # Back-compat: --iterations without --mode implies stream mode.
    mode = args.mode or ("stream" if args.iterations is not None else "batch")
    params = {"mode": mode, "count": args.count, "iterations": args.iterations,
              "interval": args.interval, "seed": args.seed}

    # A running core keeps its own in-memory counters and audit writer for these
    # files; writing them from a second process would duplicate member numbers
    # and audit block serials. Route the run through the core when it owns them.
    core_url = _core_url()
    core_dir = None if args.local else _running_core_output_dir(core_url)
    try:
        if core_dir is not None and core_dir.resolve() == args.output_dir.resolve():
            print(f"Core is running at {core_url}; generating through it. Ctrl-C to stop.", file=sys.stderr)
            output = _run_via_core(core_url, params)
        else:
            if core_dir is not None:
                print(f"Core at {core_url} uses {core_dir}, not {args.output_dir}; writing files directly.", file=sys.stderr)
            output = _run_local(params, args.output_dir)
    except KeyboardInterrupt:
        print("Stopped. Everything generated so far was written.", file=sys.stderr)
        sys.exit(130)
    print(json.dumps(output, indent=2))
