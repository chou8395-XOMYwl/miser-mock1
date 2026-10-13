"""Everything that defines the audit file's own format, in one place.

Envelope (settings, `AuditSchemaConfig`): file names, block header/trailer, where each record's type,
length and timestamp sit. The envelope scanner measures these on a real file;
`settings_from_envelope` turns its result into settings.

Payload (settings, `payload`): where the audit bookkeeping sits after the record header, per record
kind: txn id and process id (BTR/ETR), dataset id, record address and image start (BIO/DSM), ABSN (QP);
each as offset, width and encoding (real, uint, uint_le, packed). Default: the mock's [DECISION]
layout (schema.mock_payload_layout). If the client's records arrange these values differently, it is
a settings change; only a different *structure* (e.g. images not after the bookkeeping) needs code
here.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional

from shared.dmsii.platform_facts import AuditRecordType
from shared.dmsii.encoding import decode_burroughs_real
from .schema import AuditSchemaConfig, default_dmsii_schema


@dataclass
class ParsedRecord:
    rtype: Optional[AuditRecordType]
    timestamp: float
    # BTR / ETR fields
    txn_id: Optional[float] = None
    process_id: Optional[int] = None
    # BIO / DSM fields
    dataset_id: Optional[int] = None
    record_addr: Optional[int] = None
    image_bytes: Optional[bytes] = None
    raw_bytes: Optional[bytes] = None
    # QP fields
    absn: Optional[float] = None
    pending_txns: Optional[int] = None
    # Configurable link key used to tie records together when the audit source is
    # not perfectly fixed to the current DMSII txn_id model.
    link_value: Optional[str] = None


# ── Envelope ──────────────────────────────────────────────────────────────────

def audit_file_name(afn: int, schema: AuditSchemaConfig | None = None) -> str:
    return (schema or default_dmsii_schema()).file_pattern.format(afn=afn)


def audit_file_numbers(folder: Path, schema: AuditSchemaConfig | None = None) -> list[int]:
    """AFNs of the audit files present in `folder`, ascending: names that match the file pattern and
    round-trip through it (so 'MISER_AUDIT_12' is not taken for 'MISER_AUDIT_0012')."""
    schema = schema or default_dmsii_schema()
    prefix, _, rest = schema.file_pattern.partition("{afn")
    suffix = rest.partition("}")[2]
    pattern = re.compile(re.escape(prefix) + r"(\d+)" + re.escape(suffix) + r"\Z")
    found = []
    for p in folder.iterdir() if folder.is_dir() else ():
        m = pattern.match(p.name)
        if m and p.is_file() and audit_file_name(int(m.group(1)), schema) == p.name:
            found.append(int(m.group(1)))
    return sorted(found)


def records_in_block(block: bytes, schema: AuditSchemaConfig) -> Iterator[bytes]:
    """Each record's bytes in one block: data area between header and trailer, walked by the length
    field, stopping at padding (a zero type byte) or at a length that cannot be right."""
    data = block[schema.block_header_size:len(block) - schema.block_trailer_size]
    lo, hi = schema.record_length_offset, schema.record_length_offset + schema.record_length_width
    pos = 0
    while pos + hi <= len(data):
        if data[pos + schema.record_type_offset] == 0:
            break                                        # padding after the last record
        total_len = int.from_bytes(data[pos + lo:pos + hi], schema.record_length_byte_order)
        if total_len < schema.record_header_size or pos + total_len > len(data):
            break                                        # corrupt or truncated record
        yield data[pos:pos + total_len]
        pos += total_len


def _widest_equivalent(result: dict, rule: dict) -> dict:
    """Among descriptions of the same length field that give identical boundaries (e.g. a 1-byte length
    and a 2-byte little-endian one when every record is under 256 bytes), the widest that contains the
    chosen bytes: a narrower field cannot describe a longer record that has not appeared yet."""
    best = rule
    chosen = next((c for c in result.get("boundary_candidates", [])
                   if all(c.get(k) == rule.get(k) for k in ("block_header_size", "len_offset", "len_width", "byte_order"))),
                  None)
    if chosen is None:
        return rule
    lo, hi = rule["len_offset"], rule["len_offset"] + rule["len_width"]
    for c in result.get("boundary_candidates", []):
        same = all(c.get(k) == chosen.get(k) for k in ("block_header_size", "records", "bytes_explained",
                                                       "scale", "delta", "align"))
        if same and c["len_offset"] <= lo and c["len_offset"] + c["len_width"] >= hi and c["len_width"] > best["len_width"]:
            best = {**rule, **{k: c[k] for k in ("len_offset", "len_width", "byte_order")}}
    return best


def settings_from_envelope(result: dict) -> dict:
    """AuditSchemaConfig keyword arguments measured by the envelope scanner (infer_envelope result).
    Only what the scanner established: a length-field rule, the framing and the type byte. Not derived:
    record-type codes, the timestamp, and record_header_size (where the payload starts): the scanner's
    header extent is behavioural, and payload bytes that happen to be constant look like header."""
    rule, frame = result.get("boundary_rule"), result.get("framing")
    if not rule or not frame or rule.get("strategy") == "size_table" or "len_offset" not in rule:
        raise ValueError("the scan found no length-field rule; these settings cannot be derived from it")
    if rule.get("scale", 1) != 1 or rule.get("delta", 0) != 0 or rule.get("align", 1) != 1:
        raise ValueError(f"rule {rule} needs a length transform the reader does not support yet")
    rule = _widest_equivalent(result, rule)
    settings = {"block_header_size": frame["block_header_size"],
                "block_trailer_size": frame.get("block_trailer_size", 0),
                "record_length_offset": rule["len_offset"], "record_length_width": rule["len_width"],
                "record_length_byte_order": rule["byte_order"]}
    if frame.get("block_size"):
        settings["block_size"] = frame["block_size"]
    disc = result.get("discriminator")
    if disc:
        settings["record_type_offset"] = disc["offset"]
    return {k: v for k, v in settings.items() if v is not None}


def _file_pattern(names: list[str]) -> Optional[str]:
    """'DBAUDIT4721' -> 'DBAUDIT{afn:04d}' when every scanned name is a common prefix + digits."""
    parts = [re.fullmatch(r"(.*?)(\d+)", n) for n in names]
    if not parts or not all(parts) or len({p.group(1) for p in parts}) != 1:
        return None
    width = min(len(p.group(2)) for p in parts)
    return f"{parts[0].group(1)}{{afn:0{width}d}}"


def settings_file(result: dict, file_names: list[str]) -> dict:
    """The settings file the scanner writes (`--write-settings`) for a person to review: measured values
    filled in, and a "TO FILL IN ..." placeholder, with the evidence, for each value a scan cannot
    establish. Datastream refuses to start while any placeholder is left (schema.load_settings_file)."""
    from .envelope_inference import redact
    from .schema import PLACEHOLDER

    try:
        settings: dict = settings_from_envelope(result)
    except ValueError as exc:
        settings = {k: f"{PLACEHOLDER}: {exc}" for k in
                    ("block_size", "block_header_size", "block_trailer_size", "record_length_offset",
                     "record_length_width", "record_length_byte_order")}
    if "record_type_offset" not in settings:
        settings["record_type_offset"] = f"{PLACEHOLDER}: offset of the record-type byte (no enum-like header byte found)"
    pattern = _file_pattern(file_names)
    settings["file_pattern"] = pattern or f"{PLACEHOLDER}: name pattern with {{afn}}, e.g. DBAUDIT{{afn:04d}}"
    disc = result.get("discriminator") or {}
    seen = disc.get("values") or {}
    names = ", ".join(t.name for t in AuditRecordType)
    settings["record_type_codes"] = (
        {f"0x{code}": f"{PLACEHOLDER}: one of {names} (seen {n} times)" for code, n in seen.items()}
        if isinstance(seen, dict) and seen else f"{PLACEHOLDER}: no record-type byte was found; map codes by hand")
    header = result.get("record_header") or {}
    clocks = [f"[{f['offset']}:{f['offset'] + f['width']}]" for f in header.get("fields", [])
              if f["kind"] in ("monotonic", "counter") and f["offset"] < header.get("upper_end", 0)]
    settings["timestamp_offset"] = (f"{PLACEHOLDER}: header offset of a 6-byte REAL timestamp, or null. "
                                    f"Monotonic header positions: {', '.join(clocks) or 'none'}")
    settings["record_header_size"] = (f"{PLACEHOLDER}: where each record's payload starts. The scan puts the "
                                      f"header end between {header.get('definite_end')} and {header.get('upper_end')}")
    settings["dataset_ids"] = f'{PLACEHOLDER}: JSON object of dataset id -> name, e.g. {{"1": "CFM"}}'
    settings["layout_dir"] = f"{PLACEHOLDER}: folder of record layout files built from the DASDL"
    settings["payload"] = (f"{PLACEHOLDER}: where the transaction id, data set id, record address and image "
                           "start sit in each record kind's payload (offset, width, encoding). Not visible to "
                           "the scanner: find them with known test changes (docs/SETTINGS_GUIDE.md, 'payload').")
    safe = redact(result)
    return {"format": "audit-settings", "version": 1,
            "how_to_use": "Review every value. Replace each 'TO FILL IN' (or remove the line to keep the default), "
                          "then start datastream with AUDIT_SETTINGS_FILE pointing at this file. Environment "
                          "variables override values here. Setting-by-setting guide: docs/SETTINGS_GUIDE.md.",
            "scanned_files": file_names,
            "settings": settings,
            "evidence": {k: safe.get(k) for k in ("block_size_source", "block_trailer_evidence", "boundary_rule",
                                                   "boundary_ambiguous", "discriminator", "caveats")}}


# ── Records ───────────────────────────────────────────────────────────────────

def _link(schema: AuditSchemaConfig, **values) -> Optional[str]:
    if schema.link_field == "dataset_id:record_addr" and values.get("dataset_id") is not None:
        return f"{values['dataset_id']}:{values['record_addr']}"
    v = values.get(schema.link_field)
    return None if v is None else str(int(v)) if isinstance(v, float) else str(v)



def _decode_value(raw: bytes, encoding: str):
    if encoding == "real":
        return decode_burroughs_real(raw)
    if encoding == "uint":
        return int.from_bytes(raw, "big")
    if encoding == "uint_le":
        return int.from_bytes(raw, "little")
    digits = raw.hex()                                   # "packed": unsigned, one decimal digit per half-byte
    if not digits.isdigit():
        raise ValueError(f"not packed decimal: {digits}")
    return int(digits)


def _extract(payload: bytes, spec: dict, names: tuple[str, ...]) -> Optional[dict]:
    """The named values of one record kind, read where the payload layout says. None if the payload is
    too short or a value is not valid in its encoding."""
    fields = {k: v for k, v in spec.items() if k != "image_offset"}
    need = max([f["offset"] + f["width"] for f in fields.values()] + [spec.get("image_offset", 0)])
    if len(payload) < need:
        return None
    try:
        out = {name: _decode_value(payload[f["offset"]:f["offset"] + f["width"]], f["encoding"]) if f else None
               for name, f in ((n, fields.get(n)) for n in names)}
    except ValueError:
        return None
    if "image_offset" in spec:
        out["image_bytes"] = payload[spec["image_offset"]:]
    return out


# record type -> (payload layout kind, values it yields, values that may form the link key)
_KINDS = {AuditRecordType.BTR: ("transaction_marker", ("txn_id", "process_id"), ("txn_id",)),
          AuditRecordType.ETR: ("transaction_marker", ("txn_id", "process_id"), ("txn_id",)),
          AuditRecordType.BIO: ("image", ("txn_id", "dataset_id", "record_addr"), ("dataset_id", "record_addr")),
          AuditRecordType.DSM: ("image", ("txn_id", "dataset_id", "record_addr"), ("dataset_id", "record_addr")),
          AuditRecordType.QP: ("quiet_point", ("absn", "pending_txns"), ("absn",))}


def parse_record(rec: bytes, schema: AuditSchemaConfig | None = None) -> Optional[ParsedRecord]:
    """Parse one raw audit record (header included). None for an unknown type or a short payload."""
    schema = schema or default_dmsii_schema()
    if len(rec) < schema.record_header_size:
        return None
    rtype_val = rec[schema.record_type_offset]
    rtype_name = schema.parse_record_type(rtype_val)
    if rtype_name is None:
        return None
    rtype = AuditRecordType[rtype_name]
    ts = schema.timestamp_offset
    timestamp = decode_burroughs_real(rec[ts:ts + 6]) if ts is not None else 0.0
    if rtype not in _KINDS:                              # DSD, DSC, CCD, LGRR, STRDC: header only
        return ParsedRecord(rtype=rtype, timestamp=timestamp, link_value=_link(schema, record_type=rtype_val))
    kind, names, link_keys = _KINDS[rtype]
    fields = _extract(rec[schema.record_header_size:], schema.payload_layout[kind], names)
    if fields is None:
        return None
    link = _link(schema, **{k: fields[k] for k in link_keys})
    if "image_bytes" in fields:
        fields["raw_bytes"] = rec
    return ParsedRecord(rtype=rtype, timestamp=timestamp, link_value=link, **fields)