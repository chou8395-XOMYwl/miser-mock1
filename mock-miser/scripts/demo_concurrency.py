"""Demo: interleaved concurrent transactions, and why txn-tagging matters.

Simulates two transactions that are open at the same time and both change the
SAME customer record, then reconstructs the events twice:

  1. WITHOUT txn tagging -> before/after images are misattributed (data corrupted,
     and one transaction's change is lost).
  2. WITH txn tagging    -> each image is grouped to the correct transaction.

Run from the repo root:
    python scripts/demo_concurrency.py
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "core"))

from shared.dmsii.audit import AuditWriter
from shared.dmsii.constants import AuditRecordType, DatasetID
from app.dmsii.record import pack_member
from app.models.member import Member
from datastream.app.reader import AuditReader
from datastream.app.assembler import TransactionAssembler
from datastream.app.cursor import Cursor
from datastream.app.schema import AuditSchemaConfig


def _member(city: str) -> bytes:
    m = Member(member_nbr=1, last_name="DOE", first_name="JANE",
               city=city, state="IL", dt_opened=date.today())
    return pack_member(m, rsn=1)


def _write_interleaved(out: Path, tag: bool) -> None:
    """Two concurrent transactions both update customer 1 (same record)."""
    w = AuditWriter(out, tag_transactions=tag)
    a = w.begin_txn()   # txn A: LISLE -> AURORA
    b = w.begin_txn()   # txn B: AURORA -> CHICAGO  (open at the same time)
    w.write_modify(DatasetID.CFM, 0, _member("LISLE"), _member("AURORA"), txn_id=a)
    w.write_modify(DatasetID.CFM, 0, _member("AURORA"), _member("CHICAGO"), txn_id=b)
    w.commit_txn(a)
    w.commit_txn(b)
    w.close()


def _reconstruct(out: Path, tagged: bool) -> list[dict]:
    schema = AuditSchemaConfig(txn_tagged_images=tagged)
    reader = AuditReader(out, Cursor(), schema=schema)
    assembler = TransactionAssembler(schema=schema)
    events: list[dict] = []
    for afn, block_start, record in reader.read_records():
        assembler.process(record, afn, block_start)
        if record.rtype == AuditRecordType.QP:
            events.extend(e.to_dict() for e in assembler.drain_pending())
    return events


def _summarize(events: list[dict]) -> None:
    if not events:
        print("    (no events)")
    for e in sorted(events, key=lambda e: int(e["txn_id"])):
        before_city = (e["before"] or {}).get("city")
        after_city = (e["after"] or {}).get("city")
        print(f"    txn={int(e['txn_id'])} {e['operation']:6} "
              f"{e['dataset']}/{e['record_addr']}  before.city={before_city}  after.city={after_city}")
    print(f"    -> {len(events)} event(s)")


def main() -> None:
    base = Path(tempfile.mkdtemp(prefix="concurrency_demo_"))
    try:
        print("Scenario: two transactions are open at once and both change customer 1:")
        print("  txn A: city LISLE  -> AURORA")
        print("  txn B: city AURORA -> CHICAGO")
        print("Correct result = 2 MODIFY events (A: LISLE->AURORA, B: AURORA->CHICAGO).\n")

        untagged = base / "untagged"
        untagged.mkdir()
        _write_interleaved(untagged, tag=False)
        print("WITHOUT txn tagging (current default format):")
        _summarize(_reconstruct(untagged, tagged=False))

        tagged = base / "tagged"
        tagged.mkdir()
        _write_interleaved(tagged, tag=True)
        print("\nWITH txn tagging (opt-in):")
        _summarize(_reconstruct(tagged, tagged=True))
    finally:
        shutil.rmtree(base, ignore_errors=True)


if __name__ == "__main__":
    main()
