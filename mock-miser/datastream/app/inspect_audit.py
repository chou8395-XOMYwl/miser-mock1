"""Show audit records one by one, decoded as far as the settings allow: the day-1 tool for finding and
checking settings and layouts against known changes (docs/SETTINGS_GUIDE.md).

    python -m datastream.app.inspect_audit AUDIT_FOLDER --settings audit_settings.json
        [--layout-dir DIR] [--find TEXT] [--type DSM] [--limit 50] [--encoding cp037] [--redact] [--json]

Works before the settings file is complete (discovery): it needs only the envelope the scanner measured.
Anything not filled in yet is treated as unknown, never defaulted: unnamed type codes show as "?", an
unknown payload layout means the bookkeeping is not read (hex only), no layout folder means images are
not decoded. Every record is shown, including ones of unnamed types.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Optional

from .audit_format import audit_file_name, audit_file_numbers, parse_record, records_in_block
from .decoder import decode_image
from .schema import REQUIRED_SETTINGS, AuditSchemaConfig, load_settings_file

REDACTED = "[redacted]"
ENVELOPE = ("block_size", "block_header_size", "block_trailer_size", "record_length_offset", "record_length_width",
            "record_length_byte_order", "record_type_offset", "file_pattern")


def discovery_schema(settings_path: str, layout_dir: Optional[str] = None) -> tuple[AuditSchemaConfig, bool, list[str]]:
    """(schema, payload layout known, settings still unfilled) from a possibly incomplete settings file.
    No mock default fills a gap: codes and data set ids start empty, the timestamp absent."""
    values = load_settings_file(settings_path, allow_unfilled=True)
    missing = [k for k in ENVELOPE if k not in values]
    if missing:
        raise ValueError(f"the envelope settings measured by the scan are needed first: {missing}")
    if layout_dir:
        values["layout_dir"] = layout_dir
    unfilled = [k for k in REQUIRED_SETTINGS if k not in values or values[k] in ({}, "")]
    values.setdefault("record_type_codes", {})
    values.setdefault("dataset_ids", {})
    values.setdefault("timestamp_offset", None)
    payload_known = "payload" in values and "record_header_size" in values
    if "record_header_size" not in values:                # payload start unknown: header covers type + length
        values["record_header_size"] = max(values["record_type_offset"] + 1,
                                           values["record_length_offset"] + values["record_length_width"])
    return AuditSchemaConfig(**values), payload_known, unfilled


def inspect(folder: Path, schema: AuditSchemaConfig, find: Optional[str] = None, rtype: Optional[str] = None,
            limit: int = 50, redact: bool = False, text_encoding: str = "cp037", payload_known: bool = True):
    """Yield one dict per audit record (up to `limit` matching ones)."""
    needle = find.encode(text_encoding) if find else None
    shown = 0
    for afn in audit_file_numbers(folder, schema):
        data = (folder / audit_file_name(afn, schema)).read_bytes()
        for start in range(0, len(data) - schema.block_size + 1, schema.block_size):
            for raw in records_in_block(data[start:start + schema.block_size], schema):
                code = raw[schema.record_type_offset]
                name = schema.parse_record_type(code) or "?"
                if (needle and needle not in raw) or (rtype and name != rtype):
                    continue
                out = {"afn": afn, "block_start": start, "type_code": f"0x{code:02X}", "type": name,
                       "length": len(raw)}
                rec = parse_record(raw, schema) if payload_known and name != "?" else None
                if rec is not None:
                    for k in ("txn_id", "dataset_id", "record_addr", "absn"):
                        if getattr(rec, k) is not None:
                            out[k] = getattr(rec, k)
                    if rec.image_bytes and schema.layout_dir:
                        fields = decode_image(rec.dataset_id, rec.image_bytes, schema=schema)
                        out["fields"] = ({k: REDACTED for k in fields if not k.startswith("_")} | (
                            {"_problems": fields["_problems"]} if "_problems" in fields else {})
                            if redact else fields)
                elif name != "?" and payload_known:
                    out["note"] = "payload too short for its type, or a value not valid in its encoding"
                elif name != "?":
                    out["note"] = "payload layout not set yet: bookkeeping not read"
                if not redact:
                    out["hex"] = raw[:64].hex(" ").upper()
                yield out
                shown += 1
                if shown >= limit:
                    return


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Show audit records decoded as far as the settings allow.")
    ap.add_argument("folder")
    ap.add_argument("--settings", default=os.getenv("AUDIT_SETTINGS_FILE"),
                    help="audit_settings.json written by the scan (complete or not)")
    ap.add_argument("--layout-dir", help="layout folder (overrides the settings file's layout_dir)")
    ap.add_argument("--find", help="only records containing this text")
    ap.add_argument("--type", help="only records of this type name, e.g. DSM")
    ap.add_argument("--limit", type=int, default=50)
    ap.add_argument("--encoding", default="cp037", help="code page for --find (default cp037, EBCDIC US)")
    ap.add_argument("--redact", action="store_true", help="hide values and raw bytes; show structure only")
    ap.add_argument("--json", action="store_true", help="one JSON object per line")
    args = ap.parse_args(argv)
    if not args.settings:
        print("--settings is needed: the audit_settings.json written by 'scan --write-settings'", file=sys.stderr)
        return 2
    try:
        schema, payload_known, unfilled = discovery_schema(args.settings, args.layout_dir)
    except (ValueError, OSError) as exc:
        print(f"settings not usable: {exc}", file=sys.stderr)
        return 2
    if unfilled:
        print(f"not filled in yet (treated as unknown): {unfilled}", file=sys.stderr)
    count = 0
    for rec in inspect(Path(args.folder), schema, args.find, args.type, args.limit, args.redact, args.encoding,
                       payload_known):
        count += 1
        if args.json:
            print(json.dumps(rec, default=str))
            continue
        ids = " ".join(f"{k}={rec[k]}" for k in ("txn_id", "dataset_id", "record_addr", "absn") if k in rec)
        print(f"[{rec['afn']}@{rec['block_start']}] {rec['type']:<5} {rec['type_code']} len {rec['length']} {ids}"
              + (f"  ({rec['note']})" if "note" in rec else ""))
        for k, v in (rec.get("fields") or {}).items():
            print(f"      {k}: {v}")
        if "hex" in rec:
            print(f"      hex: {rec['hex']}")
    print(f"{count} record(s) shown", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
