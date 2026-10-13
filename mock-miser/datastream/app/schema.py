"""Configurable audit-log schema definitions.

The default profile preserves the current DMSII behavior exactly.  The project can
be switched to another audit layout by setting environment variables or passing an
AuditSchemaConfig instance into the reader.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from typing import Optional

from shared.dmsii.platform_facts import AuditRecordType


PAYLOAD_ENCODINGS = {"real", "uint", "uint_le", "packed"}
# record kind -> fields it may carry (True = required)
_PAYLOAD_FIELDS = {
    "transaction_marker": {"txn_id": True, "process_id": False},
    "image": {"dataset_id": True, "record_addr": True, "txn_id": False},
    "quiet_point": {"absn": False, "pending_txns": False},
}


def mock_payload_layout(txn_tagged_images: bool = False) -> dict:
    """The mock's audit bookkeeping (DMSII_SPEC 4.5-4.6, [DECISION]): where each value sits in a record's
    payload (offset/width in bytes from the payload start) and how it is encoded. Real files will differ;
    the settings file states their layout instead."""
    def f(offset, width, encoding):
        return {"offset": offset, "width": width, "encoding": encoding}
    image = {"dataset_id": f(0, 6, "uint"), "record_addr": f(6, 6, "uint"), "image_offset": 12}
    if txn_tagged_images:
        image = {"txn_id": f(0, 6, "real"), "dataset_id": f(6, 6, "uint"), "record_addr": f(12, 6, "uint"),
                 "image_offset": 18}
    return {"transaction_marker": {"txn_id": f(0, 6, "real"), "process_id": f(6, 4, "uint")},
            "image": image,
            "quiet_point": {"absn": f(0, 6, "real"), "pending_txns": f(6, 4, "uint")}}


def _payload_problems(layout) -> list[str]:
    if not isinstance(layout, dict):
        return ["payload must be an object of record kinds"]
    out = [f"payload: unknown record kind {k!r}" for k in layout if k not in _PAYLOAD_FIELDS]
    for kind, allowed in _PAYLOAD_FIELDS.items():
        spec = layout.get(kind)
        if not isinstance(spec, dict):
            out.append(f"payload.{kind} is required")
            continue
        for name, required in allowed.items():
            if required and name not in spec:
                out.append(f"payload.{kind}.{name} is required")
        if kind == "image" and not (isinstance(spec.get("image_offset"), int) and spec["image_offset"] >= 0):
            out.append("payload.image.image_offset (bytes from the payload start) is required")
        for name, field_spec in spec.items():
            if name == "image_offset":
                continue
            if name not in allowed:
                out.append(f"payload.{kind}: unknown value {name!r} (allowed: {sorted(allowed)})")
                continue
            if not isinstance(field_spec, dict) or not all(isinstance(field_spec.get(k), int) for k in ("offset", "width")):
                out.append(f"payload.{kind}.{name} needs integer offset and width")
                continue
            if field_spec["offset"] < 0 or field_spec["width"] <= 0:
                out.append(f"payload.{kind}.{name}: offset must be >= 0 and width > 0")
            if field_spec.get("encoding") not in PAYLOAD_ENCODINGS:
                out.append(f"payload.{kind}.{name}.encoding must be one of {sorted(PAYLOAD_ENCODINGS)}")
            elif field_spec["encoding"] == "real" and field_spec["width"] != 6:
                out.append(f"payload.{kind}.{name}: a REAL is 6 bytes")
    return out


@dataclass
class AuditSchemaConfig:
    """Schema metadata used by the audit parser and event assembly.

    The `link_field` is the field that ties multiple audit records together for a
    logical change set.  For the current DMSII model this is txn_id.
    """

    name: str = "dmsii"
    block_header_size: int = 20
    record_header_size: int = 10
    block_size: int = 5400
    word_size: int = 6
    # Envelope of each audit record and file (defaults: the mock). The envelope scanner reports these
    # for a real file; datastream.app.audit_format.settings_from_envelope turns its result into them.
    block_trailer_size: int = 0
    record_type_offset: int = 0
    record_length_offset: int = 1
    record_length_width: int = 2
    record_length_byte_order: str = "big"
    timestamp_offset: Optional[int] = 4          # 6-byte Burroughs REAL in the record header; None if absent
    file_pattern: str = "MISER_AUDIT_{afn:04d}"
    # Where the audit bookkeeping sits in each record kind's payload; None = the mock's layout
    # (mock_payload_layout). Real data states it in the settings file.
    payload: Optional[dict] = None
    # Folder of record layout files, one per dataset ({DATASET}.json, docs/LAYOUT_FORMAT.md). Empty means
    # the mock's layouts in core/data/layouts; for real data, point it at layouts built from the DASDL.
    layout_dir: str = ""
    link_field: str = "txn_id"
    # When True, BIO/DSM records carry a leading txn_id so interleaved
    # transactions can be correlated exactly. Default False preserves the
    # current on-disk format (dataset_id + record_addr + image).
    txn_tagged_images: bool = False
    record_type_codes: dict[int, str] = field(
        default_factory=lambda: {
            0x01: "BTR",
            0x02: "ETR",
            0x03: "BIO",
            0x04: "DSM",
            0x05: "DSD",
            0x06: "DSC",
            0x07: "CCD",
            0x08: "LGRR",
            0x09: "STRDC",
            0x0A: "QP",
        }
    )
    dataset_ids: dict[int, str] = field(
        default_factory=lambda: {
            1: "CFM",
            2: "SAVINGS",
            3: "LOAN",
            4: "SAVINGS_HIST",
            5: "LOAN_HIST",
        }
    )

    def __post_init__(self) -> None:
        if self.block_header_size < 0:
            raise ValueError("block_header_size must not be negative")
        header_needs = max(self.record_type_offset + 1, self.record_length_offset + self.record_length_width,
                           (self.timestamp_offset + 6) if self.timestamp_offset is not None else 0)
        if self.record_header_size < header_needs:
            raise ValueError(f"record_header_size must cover the type, length and timestamp ({header_needs} bytes)")
        if self.record_length_width not in (1, 2, 4) or self.record_length_byte_order not in ("big", "little"):
            raise ValueError("record length must be 1, 2 or 4 bytes, big or little endian")
        if self.block_trailer_size < 0 or self.block_size <= self.block_header_size + self.block_trailer_size:
            raise ValueError("block_size must be larger than block_header_size + block_trailer_size")
        if "{afn" not in self.file_pattern:
            raise ValueError("file_pattern must contain {afn}, e.g. MISER_AUDIT_{afn:04d}")
        if self.payload is not None:
            problems = _payload_problems(self.payload)
            if problems:
                raise ValueError("; ".join(problems))
        if self.word_size <= 0 or self.block_size % self.word_size:
            raise ValueError("block_size must be a positive multiple of word_size")
        for code, record_type in self.record_type_codes.items():
            if not 0 <= code <= 255:
                raise ValueError(f"record type code out of byte range: {code}")
            if record_type not in AuditRecordType.__members__:
                raise ValueError(f"unsupported audit record type name: {record_type}")

    def parse_record_type(self, value: int) -> str | None:
        return self.record_type_codes.get(value)

    def dataset_name(self, value: int) -> str | None:
        return self.dataset_ids.get(value)

    @property
    def payload_layout(self) -> dict:
        return self.payload if self.payload is not None else mock_payload_layout(self.txn_tagged_images)


def default_dmsii_schema() -> AuditSchemaConfig:
    return AuditSchemaConfig()


PLACEHOLDER = "TO FILL IN"


def _mapping(raw, name: str = "") -> dict[int, str]:
    try:
        values = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(values, dict):
            raise ValueError("must be a JSON object")
        return {int(key, 0) if isinstance(key, str) else int(key): str(value) for key, value in values.items()}
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a JSON object of numeric IDs to names") from exc


def _optional_int(raw):
    return None if raw is None or str(raw).lower() in ("", "none", "null") else int(raw)


def _flag(raw) -> bool:
    return raw if isinstance(raw, bool) else str(raw).lower() in {"1", "true", "yes", "on"}


# setting -> (environment variable, converter). Environment variables override the settings file.
_SETTINGS = {
    "name": ("AUDIT_SCHEMA_NAME", str), "block_header_size": ("AUDIT_BLOCK_HEADER_SIZE", int),
    "record_header_size": ("AUDIT_RECORD_HEADER_SIZE", int), "block_size": ("AUDIT_BLOCK_SIZE", int),
    "word_size": ("AUDIT_WORD_SIZE", int), "layout_dir": ("AUDIT_LAYOUT_DIR", str),
    "block_trailer_size": ("AUDIT_BLOCK_TRAILER_SIZE", int), "record_type_offset": ("AUDIT_RECORD_TYPE_OFFSET", int),
    "record_length_offset": ("AUDIT_RECORD_LENGTH_OFFSET", int),
    "record_length_width": ("AUDIT_RECORD_LENGTH_WIDTH", int),
    "record_length_byte_order": ("AUDIT_RECORD_LENGTH_BYTE_ORDER", str),
    "timestamp_offset": ("AUDIT_TIMESTAMP_OFFSET", _optional_int), "file_pattern": ("AUDIT_FILE_PATTERN", str),
    "link_field": ("AUDIT_LINK_FIELD", str), "txn_tagged_images": ("AUDIT_TXN_TAGGED_IMAGES", _flag),
    "record_type_codes": ("AUDIT_RECORD_TYPE_CODES", _mapping), "dataset_ids": ("AUDIT_DATASET_IDS", _mapping),
    "payload": ("AUDIT_PAYLOAD_LAYOUT", lambda raw: json.loads(raw) if isinstance(raw, str) else raw),
}


def _unfilled(value, path: str) -> list[str]:
    if isinstance(value, str) and value.startswith(PLACEHOLDER):
        return [path]
    if isinstance(value, dict):
        return [p for k, v in value.items() for p in _unfilled(v, f"{path}.{k}")]
    return []


def load_settings_file(path: str | os.PathLike, allow_unfilled: bool = False) -> dict:
    """Settings from a file written by the envelope scanner (`--write-settings`) and reviewed by a
    person. Refuses to load while any value still starts with "TO FILL IN", naming each one.

    allow_unfilled (discovery, e.g. the inspection tool): unfilled values are left out instead (unfilled
    entries of record_type_codes / dataset_ids are dropped, filled ones kept); nothing is defaulted."""
    doc = json.loads(open(path, encoding="utf-8").read())
    settings = doc.get("settings", {})
    unknown = sorted(set(settings) - set(_SETTINGS))
    if unknown:
        raise ValueError(f"{path}: unknown settings {unknown}")
    todo = [p for k, v in settings.items() for p in _unfilled(v, k)]
    if todo and not allow_unfilled:
        raise ValueError(f"{path}: fill in these settings before starting: {todo}")
    if allow_unfilled:
        kept = {}
        for k, v in settings.items():
            if isinstance(v, dict) and k in ("record_type_codes", "dataset_ids"):
                kept[k] = {code: name for code, name in v.items() if not _unfilled(name, k)}
            elif not _unfilled(v, k):
                kept[k] = v
        settings = kept
    return {k: _SETTINGS[k][1](v, k) if _SETTINGS[k][1] is _mapping else _SETTINGS[k][1](v)
            for k, v in settings.items()}


# Everything specific to one site's audit format. With require_complete (the packaged tools always
# ask for it), each must come from the settings file or the environment: no mock default is used.
# Only platform facts keep defaults: word_size (6), link_field (txn_id), name.
REQUIRED_SETTINGS = ("block_size", "block_header_size", "block_trailer_size", "record_header_size",
                     "record_type_offset", "record_length_offset", "record_length_width",
                     "record_length_byte_order", "timestamp_offset", "file_pattern", "record_type_codes",
                     "dataset_ids", "layout_dir", "payload")


def schema_from_env(require_complete: bool | None = None) -> AuditSchemaConfig:
    """Schema from AUDIT_SETTINGS_FILE (if set), then environment variables over it. Anything still
    unset takes the mock's default, unless require_complete (or AUDIT_REQUIRE_COMPLETE_SETTINGS=true),
    which refuses to start and lists what is missing. Example variables: AUDIT_BLOCK_SIZE=5400,
    AUDIT_RECORD_TYPE_CODES='{"1": "BTR"}'."""
    values = load_settings_file(os.environ["AUDIT_SETTINGS_FILE"]) if os.getenv("AUDIT_SETTINGS_FILE") else {}
    for setting, (env, convert) in _SETTINGS.items():
        if env in os.environ:
            raw = os.environ[env]
            values[setting] = convert(raw, env) if convert is _mapping else convert(raw)
    if require_complete is None:
        require_complete = _flag(os.getenv("AUDIT_REQUIRE_COMPLETE_SETTINGS", "false"))
    if require_complete:
        missing = [k for k in REQUIRED_SETTINGS if k not in values]
        if missing:
            raise ValueError(f"settings missing (no defaults are used for real data): {missing}. "
                             "Add them to the settings file; see docs/SETTINGS_GUIDE.md.")
    return AuditSchemaConfig(**values)
