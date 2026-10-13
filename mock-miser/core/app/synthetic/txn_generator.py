"""Generate audit logs for chosen RCIF transactions, in one of two record formats.

    cd core
    python -m app.synthetic.txn_generator --mode record  --transactions MAM,CCM --count 50
    python -m app.synthetic.txn_generator --mode payload --transactions NC0,MAM,CM1 --count 50

--mode record   Whole CFM records (DMSII audit-trail style). Customers are created first
                (BTR -> DSM -> ETR), then each transaction changes only fields it sets in
                transaction_fields.csv, plus documented side effects:
                BTR -> BIO (full record before) -> DSM (full record after) -> ETR.
                The CFM layout is fixed (fields.csv in field-number order) and saved to layout.json.
--mode payload  Screen-shaped records (transaction/message-journal style). Each record's payload
                is the transaction's screen inputs in index order, sized from the CSV:
                BTR -> DSM (payload) -> ETR.

Both write audit files with the fixed mock header, plus answer_key.jsonl: one line per
transaction with the true code and every record's hex, ready for the /api/audit endpoints.
Payload mode also writes batch_request.json ({"items": [...]}), ready to POST as-is to
/api/audit/identify-transactions.
Output goes to core/data/generated/<mode> unless --out is given, never to the live core's folder.
"""
import argparse
import json
import random
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.fuzz.cfm_fields import load_cfm_fields
from app.fuzz.layout import random_layout
from app.fuzz.simulation import simulate, transaction_codes
from app.txn_templates import load_templates, sample_payload
from datastream.app.audit_format import parse_record
from datastream.app.schema import AuditSchemaConfig
from shared.dmsii.audit import AuditWriter
from shared.dmsii.constants import AuditRecordType, DatasetID

CORE = Path(__file__).resolve().parents[2]
OUR_FILES = ("answer_key.jsonl", "layout.json", "batch_request.json")


def prepare(out: Path, overwrite: bool) -> None:
    out.mkdir(parents=True, exist_ok=True)
    existing = [p for p in out.glob("MISER_AUDIT_*")] + [out / n for n in OUR_FILES if (out / n).exists()]
    if existing and not overwrite:
        raise SystemExit(f"{out} already has generated files; pass --overwrite to replace them")
    for p in existing:
        p.unlink()


def records_by_txn(out: Path) -> dict[int, list[str]]:
    """Read the written audit files back: txn_id -> hex of each record from BTR to ETR."""
    schema = AuditSchemaConfig()
    by_txn: dict[int, list[str]] = {}
    current: int | None = None
    for f in sorted(out.glob("MISER_AUDIT_*")):
        data = f.read_bytes()
        for start in range(0, len(data) - schema.block_size + 1, schema.block_size):
            area = data[start + schema.block_header_size:start + schema.block_size]
            pos = 0
            while pos + 3 <= len(area) and area[pos]:
                n = struct.unpack(">H", area[pos + 1:pos + 3])[0]
                if n < schema.record_header_size or pos + n > len(area):
                    break
                raw = area[pos:pos + n]
                rec = parse_record(raw, schema=schema)
                if rec and rec.rtype == AuditRecordType.BTR:
                    current = int(rec.txn_id)
                    by_txn[current] = []
                if current is not None and rec and rec.rtype != AuditRecordType.QP:
                    by_txn[current].append(raw.hex().upper())
                if rec and rec.rtype == AuditRecordType.ETR:
                    current = None
                pos += n
    return by_txn


def generate_record(out: Path, codes: list[str] | None, count: int, customers: int, rng: random.Random,
                    number_encoding: str) -> list[dict]:
    specs = load_cfm_fields()
    lay = random_layout(specs, rng, number=number_encoding, date5="julian_yyddd", date8="yyyymmdd",
                        order="field_number", prefix=14, pointers=2, filler_rate=0.0)
    writer = AuditWriter(out)
    try:
        events = simulate(specs, lay, rng, customers, count, writer=writer, only=codes)
    finally:
        writer.close()
    spans = {f.name: (f.offset, f.length) for f in lay.fields}
    (out / "layout.json").write_text(json.dumps({**lay.describe(), "fields": [
        {"name": f.name, "offset": f.offset, "length": f.length, "kind": f.kind,
         "fis_number": f.spec.number if f.spec else ""} for f in lay.fields]}, indent=2), encoding="utf-8")
    return [{"txn_id": e.txn_id, "code": e.code, "op": e.op, "customer": e.customer,
             "changed_fields": [] if e.op != "MODIFY" else sorted(
                 ({"name": n, "offset": spans[n][0], "length": spans[n][1]} for n in e.changed if n in spans),
                 key=lambda x: x["offset"])} for e in events]


def generate_payload(out: Path, codes: list[str] | None, count: int, rng: random.Random,
                     number_encoding: str) -> list[dict]:
    templates = list(load_templates(number_encoding))
    if codes:
        chosen = [t for t in templates if t.code in codes or t.key in codes]
        unknown = set(codes) - {t.code for t in chosen} - {t.key for t in chosen}
        if unknown:
            raise SystemExit(f"no screen template for {sorted(unknown)}; see /api/audit/transaction-templates")
        templates = chosen
    writer = AuditWriter(out)
    key = []
    try:
        for i in range(count):
            tpl = rng.choice(templates)
            txn = writer.begin_txn()
            writer.write_create(DatasetID.CFM, (i + 1) * 0x40, sample_payload(tpl, rng, number_encoding), txn_id=txn)
            writer.commit_txn(txn)
            key.append({"txn_id": txn, "code": tpl.code, "template_key": tpl.key, "name": tpl.name,
                        "payload_length": tpl.length})
    finally:
        writer.close()
    return key


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--mode", choices=("record", "payload"), required=True)
    ap.add_argument("--transactions", help="comma-separated codes, e.g. MAM,CCM (default: a mix of all)")
    ap.add_argument("--count", type=int, default=50, help="transactions to generate")
    ap.add_argument("--customers", type=int, default=20, help="record mode: customers created first")
    ap.add_argument("--number-encoding", choices=("packed_left", "packed_right", "zoned"),
                    help="default: packed_left for record, zoned for payload")
    ap.add_argument("--out", type=Path, help="output folder (default core/data/generated/<mode>)")
    ap.add_argument("--seed", type=int)
    ap.add_argument("--overwrite", action="store_true", help="replace files generated earlier in --out")
    args = ap.parse_args()

    codes = [c.strip().upper() for c in args.transactions.split(",")] if args.transactions else None
    enc = args.number_encoding or ("packed_left" if args.mode == "record" else "zoned")
    out = args.out or CORE / "data" / "generated" / args.mode
    rng = random.Random(args.seed)
    if args.mode == "record" and codes:
        unknown = set(codes) - set(transaction_codes(load_cfm_fields()))
        if unknown:
            raise SystemExit(f"record mode can't run {sorted(unknown)}; choose from "
                             f"{', '.join(transaction_codes(load_cfm_fields()))}")
    prepare(out, args.overwrite)
    key = (generate_record(out, codes, args.count, args.customers, rng, enc) if args.mode == "record"
           else generate_payload(out, codes, args.count, rng, enc))
    hexes = records_by_txn(out)
    rows = [{**row, "number_encoding": enc, "records_hex": hexes.get(row["txn_id"], [])} for row in key]
    with open(out / "answer_key.jsonl", "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row) + "\n")
    if args.mode == "payload":
        # Ready to POST as-is to /api/audit/identify-transactions.
        (out / "batch_request.json").write_text(json.dumps({"items": rows}), encoding="utf-8")

    from collections import Counter
    print(f"wrote {len(key)} transactions to {out}  ({enc} numbers)")
    print("  by code:", dict(Counter(r["code"] for r in key)))
    print(f"  answer key: {out / 'answer_key.jsonl'}" + (f"   layout: {out / 'layout.json'}" if args.mode == "record" else ""))
    if args.mode == "payload":
        print(f"  batch request: {out / 'batch_request.json'}  (POST to /api/audit/identify-transactions)")


if __name__ == "__main__":
    main()
