"""Run the CFM layout fuzzer.

    cd core
    python -m app.fuzz.run --rounds 40 --customers 200 --transactions 1500 --seed 1
    python -m app.fuzz.run --rounds 1 --number packed_left --write-audit ../tmp/fuzz_audit

Each round draws one layout, simulates customers and transactions on it, runs the layout
inference on the record images only, and scores the result against the true layout.
--write-audit also writes the round's audit trail (BTR .. BIO/DSM .. ETR per transaction)
so it can be sent to /api/audit/profile and /api/audit/decode.
"""
import argparse
import json
import random
import statistics
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.audit_inference import infer_layout
from app.fuzz.cfm_fields import load_cfm_fields
from app.fuzz.layout import random_layout
from app.fuzz.score import score
from app.fuzz.simulation import simulate
from shared.dmsii.audit import AuditWriter

METRICS = ("boundary_recall", "learnable_recall", "boundary_precision", "exact_fields",
           "kind_accuracy", "value_accuracy", "decoded_fields")
DIMENSIONS = ("number", "date5", "date8", "order", "prefix", "pointers")


def samples_from(events) -> list[tuple[bytes, dict]]:
    seen, out = set(), []
    for e in events:
        for raw, vals in ((e.before_bytes, e.before), (e.after_bytes, e.after)):
            if raw is not None and raw not in seen:
                seen.add(raw)
                out.append((raw, vals))
    return out


def run_round(seed: int, customers: int, transactions: int, write_audit: Path | None = None, **force) -> dict:
    rng = random.Random(seed)
    specs = load_cfm_fields()
    lay = random_layout(specs, rng, **force)
    writer = AuditWriter(write_audit) if write_audit else None
    try:
        events = simulate(specs, lay, rng, customers, transactions, writer=writer)
    finally:
        if writer:
            writer.close()
    samples = samples_from(events)
    result = score(lay, infer_layout([b for b, _ in samples]), samples)
    result["seed"] = seed
    return result


def summarize(results: list[dict]) -> dict:
    def avg(rs):
        return {m: round(statistics.mean(r[m] for r in rs), 3) for m in METRICS}
    out = {"rounds": len(results), "overall": avg(results), "by_dimension": {}}
    for dim in DIMENSIONS:
        groups = defaultdict(list)
        for r in results:
            groups[str(r[dim])].append(r)
        out["by_dimension"][dim] = {k: {"rounds": len(v), **avg(v)} for k, v in sorted(groups.items())}
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--rounds", type=int, default=20)
    ap.add_argument("--customers", type=int, default=200)
    ap.add_argument("--transactions", type=int, default=1500)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--number", choices=("packed_left", "packed_right", "zoned"))
    ap.add_argument("--date5", choices=("julian_yyddd", "days_since_1900"))
    ap.add_argument("--write-audit", type=Path, help="write the audit trail of round 1 here")
    ap.add_argument("--json", action="store_true", help="print full results as JSON")
    args = ap.parse_args()
    force = {k: v for k, v in (("number", args.number), ("date5", args.date5)) if v}
    results = []
    for i in range(args.rounds):
        audit = args.write_audit if (args.write_audit and i == 0) else None
        if audit:
            audit.mkdir(parents=True, exist_ok=True)
        results.append(run_round(args.seed + i, args.customers, args.transactions, audit, **force))
        r = results[-1]
        print(f"round {i + 1:>3}: {r['number']:<12} {r['date5']:<15} {r['order']:<12} "
              f"recall {r['boundary_recall']:.2f} learnable {r['learnable_recall']:.2f} "
              f"decoded {r['decoded_fields']:.2f}", flush=True)
    summary = summarize(results)
    print(json.dumps(summary if not args.json else {"summary": summary, "results": results}, indent=2))


if __name__ == "__main__":
    main()
