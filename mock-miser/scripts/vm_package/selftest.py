"""Self-test for the packaged tools: proves they run on this machine, with no client data.

Builds, in a temporary folder, a small synthetic audit trail whose envelope and bookkeeping are
deliberately NOT the mock's (other file names, block size, header, trailer, length position and byte
order, payload layout), plus a tiny DASDL. Then runs every tool the way a person would on day 1:
scan -> settings file (filled in as a person would) -> DASDL -> layout -> inspect -> datastream, and
checks each result. Everything here is test data, labelled as such; nothing is reused elsewhere.
"""
from __future__ import annotations

import json
import os
import struct
import sys
import tempfile
from pathlib import Path

# ── Synthetic test data (selftest only) ──────────────────────────────────────
BLOCK, HEADER, TRAILER = 1020, 16, 6
TYPES = {"BTR": 0x11, "ETR": 0x12, "BIO": 0x13, "DSM": 0x14}
DASDL = """
% selftest data set
CUST DATA SET
(
CUST-NBR NUMBER(6);
CUST-BAL NUMBER(S9,2);
CUST-NAME ALPHA(16);
);
"""
PAYLOAD = {"transaction_marker": {"txn_id": {"offset": 2, "width": 4, "encoding": "uint_le"}},
           "image": {"dataset_id": {"offset": 0, "width": 2, "encoding": "uint"},
                     "record_addr": {"offset": 2, "width": 4, "encoding": "uint"},
                     "txn_id": {"offset": 6, "width": 4, "encoding": "uint_le"}, "image_offset": 10},
           "quiet_point": {}}


def _record(kind: str, payload: bytes) -> bytes:
    return struct.pack("<H", 4 + len(payload)) + bytes([TYPES[kind], 0]) + payload


TXNS = 240
FLUSH_EVERY = 7                                        # transactions between early block write-outs


def _audit_bytes(layout, encode_record) -> bytes:
    records = []                                       # None marks an early write-out (as at a commit)
    for n in range(1, TXNS + 1):                      # creates (odd n) and updates (even n)
        txn = (0x5B000000 + 100 + n).to_bytes(4, "little")      # real ids rarely end in zero bytes
        new = encode_record({"CUST-NBR": n, "CUST-NAME": f"SELFTEST{n:03d}", "CUST-BAL": n * 10.5}, layout)
        image = lambda img: (7).to_bytes(2, "big") + (n * 40).to_bytes(4, "big") + txn + img
        records.append(_record("BTR", b"\x5A\x5A" + txn))
        if n % 2 == 0:
            old = encode_record({"CUST-NBR": n, "CUST-NAME": f"OLDNAME{n:03d}", "CUST-BAL": 1}, layout)
            records.append(_record("BIO", image(old)))
        records += [_record("DSM", image(new)), _record("ETR", b"\x5A\x5A" + txn)]
        if n % FLUSH_EVERY == 0:
            records.append(None)
    # Records are packed into blocks as they come, so blocks begin at arbitrary points in a transaction,
    # as in real files; a block is also written out early now and then, leaving padding. A block header
    # ending in fill bytes (00) would make its end undecidable (a documented scanner limit), so the
    # synthetic header ends in non-fill bytes, as real ones carry values.
    area = BLOCK - HEADER - TRAILER
    blocks, current = [], b""
    for rec in records + [None]:
        if rec is None and not current:
            continue
        if rec is None or len(current) + len(rec) > area:
            b = len(blocks) + 1
            header = struct.pack(">I", b) + b"\xAB\xCD" + b"\x5A" * (HEADER - 6)
            blocks.append(header + current + bytes(area - len(current)) + struct.pack(">Q", b)[-TRAILER:])
            current = b""
        if rec is not None:
            current += rec
    return b"".join(blocks)


# ── The checks ───────────────────────────────────────────────────────────────

def run_selftest() -> int:
    from datastream.app.audit_format import settings_file
    from datastream.app.envelope_inference import infer_envelope
    from datastream.app.inspect_audit import inspect
    from datastream.app.schema import load_settings_file
    from shared.dmsii.dasdl import layout_from_dasdl, parse_dasdl
    from shared.dmsii.layout import save_layout
    from shared.dmsii.record_encode import encode_record

    results: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> bool:
        results.append((name, ok, detail))
        print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))
        return ok

    print(f"selftest: Python {sys.version.split()[0]}")
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        audit, layouts, data = tmp / "audit", tmp / "layouts", tmp / "data"
        audit.mkdir()
        try:
            lay = layout_from_dasdl(parse_dasdl(DASDL), "CUST")
            save_layout(lay, (layouts.mkdir() or layouts) / "CUST.json")
            check("DASDL parsed into a layout", [f.name for f in lay.fields] == ["CUST-NBR", "CUST-BAL", "CUST-NAME"])
            raw = _audit_bytes(lay, encode_record)
            (audit / "TESTAUDIT0007").write_bytes(raw)

            scan = infer_envelope(raw)
            frame = scan.get("framing", {})
            check("scanner found the envelope", frame == {"block_size": BLOCK, "block_header_size": HEADER,
                                                          "block_trailer_size": TRAILER}, str(frame))
            # Equivalent descriptions of one length field (identical boundaries) are fine; competing
            # boundaries are not. (The size-table cross-check, a weaker method, may disagree on synthetic
            # data; the decoded events below prove the boundaries.)
            check("record boundaries unambiguous", "shifted_alternatives" not in scan
                  and "smaller_header_alternative" not in scan, str(scan.get("caveats"))[:300])

            doc = settings_file(scan, ["TESTAUDIT0007"])
            s = doc["settings"]
            check("settings measured", (s.get("record_length_offset"), s.get("record_length_byte_order"),
                                        s.get("record_type_offset"), s.get("file_pattern"))
                  == (0, "little", 2, "TESTAUDIT{afn:04d}"), json.dumps({k: s.get(k) for k in s})[:300])
            refused = False
            path = tmp / "audit_settings.json"
            path.write_text(json.dumps(doc), encoding="utf-8")
            try:
                load_settings_file(path)
            except ValueError:
                refused = True
            check("unfilled settings are refused", refused)

            s.update(record_type_codes={f"0x{v:02X}": k for k, v in TYPES.items()}, timestamp_offset=None,
                     record_header_size=4, dataset_ids={"7": "CUST"}, layout_dir=str(layouts), payload=PAYLOAD)
            path.write_text(json.dumps(doc), encoding="utf-8")
            os.environ.update(AUDIT_SETTINGS_FILE=str(path), AUDIT_REQUIRE_COMPLETE_SETTINGS="true",
                              AUDIT_SOURCE_ROOT=str(audit), AUDIT_TOOLS_DATA=str(data))
            from datastream.app.schema import schema_from_env
            schema = schema_from_env(require_complete=True)
            check("filled settings load", schema.block_size == BLOCK)

            found = list(inspect(audit, schema, find="SELFTEST005"))
            check("inspect finds and decodes a known record",
                  len(found) == 1 and found[0]["fields"].get("CUST-NAME") == "SELFTEST005", str(found)[:300])

            events = _run_datastream(data)
            ops = [e["operation"] for e in events]
            check("datastream published every change", len(events) == TXNS and ops.count("MODIFY") == TXNS // 2,
                  f"{len(events)} events")
            first = next((e for e in events if e["after"]["CUST-NBR"] == 2), {})
            check("event values correct", first.get("before", {}).get("CUST-NAME") == "OLDNAME002"
                  and first.get("after", {}).get("CUST-NAME") == "SELFTEST002"
                  and first.get("after", {}).get("CUST-BAL") == 21.0, str(first)[:300])
            check("nothing quarantined or stale",
                  not (data / "events_quarantine.jsonl").exists() and not (data / "stale_transactions.jsonl").exists())
        except Exception as exc:                               # report, never crash the selftest
            check("selftest ran to the end", False, f"{type(exc).__name__}: {exc}")
    failed = [n for n, ok, _ in results if not ok]
    print("selftest " + ("PASSED" if not failed else f"FAILED: {failed}"))
    return 0 if not failed else 1


def _run_datastream(data: Path) -> list[dict]:
    """Run the real datastream service until it has caught up, then stop it."""
    from datastream.app import service

    class _CaughtUp(Exception):
        pass

    def stop(_seconds):
        raise _CaughtUp

    for name, value in (("CURSOR_PATH", data / "cursor.json"), ("EVENTS_FILE", data / "events.jsonl"),
                        ("DEDUPE_PATH", data / "published.log"), ("QUARANTINE_FILE", data / "events_quarantine.jsonl"),
                        ("STALE_TXN_FILE", data / "stale_transactions.jsonl"),
                        ("AUDIT_SOURCE_ROOT", Path(os.environ["AUDIT_SOURCE_ROOT"]))):
        setattr(service, name, value)
    real_sleep = service.time.sleep
    service.time.sleep = stop
    out = sys.stdout
    try:
        sys.stdout = open(os.devnull, "w")                     # events are also printed; keep the report readable
        service.DatastreamService().run()
    except _CaughtUp:
        pass
    finally:
        sys.stdout.close()
        sys.stdout = out
        service.time.sleep = real_sleep
    path = data / "events.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
