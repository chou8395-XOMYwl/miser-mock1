"""Decoder: turns the image bytes of BIO/DSM records into event payloads, using record layout files.

The layout for a dataset is `{layout_dir}/{DATASET}.json` (docs/LAYOUT_FORMAT.md); no record format
is built in. For the mock, the layouts in core/data/layouts describe core/app/dmsii/record.py; for real
data, AUDIT_LAYOUT_DIR points at layouts built from the client's DASDL.

An image that cannot be decoded cleanly (no layout, a problem in any field) becomes
{"_raw_hex": ..., "_problems": [...]}, so data is never lost and validation quarantines it.
"""
import logging
from functools import lru_cache
from pathlib import Path
from typing import Optional

from shared.dmsii.layout import LayoutError, RecordLayout, load_layout
from shared.dmsii.record_decode import decode_record, json_values
from .schema import AuditSchemaConfig, default_dmsii_schema

logger = logging.getLogger(__name__)

# Used only when no layout_dir is set (local development against the mock); the packaged tools require
# layout_dir, so this folder is never consulted for real data (and is not in the package).
MOCK_LAYOUT_DIR = Path(__file__).resolve().parents[2] / "core" / "data" / "layouts"


@lru_cache(maxsize=None)
def _load(layout_dir: str, dataset: str) -> Optional[RecordLayout]:
    path = Path(layout_dir) / f"{dataset}.json"
    if not path.is_file():
        return None
    try:
        return load_layout(path)
    except (LayoutError, ValueError) as exc:
        logger.error("Layout %s is invalid: %s", path, exc)
        return None


def _dataset_name(dataset_id: int, schema: Optional[AuditSchemaConfig]) -> Optional[str]:
    """The data set name from the settings' dataset_ids; nothing is built in."""
    return (schema or default_dmsii_schema()).dataset_name(dataset_id)


def _raw(image_bytes: bytes, problems: list[str]) -> dict:
    return {"_raw_hex": image_bytes.hex(), "_problems": problems}


def decode_image(dataset_id: int, image_bytes: bytes, schema: AuditSchemaConfig | None = None) -> Optional[dict]:
    """Decode image bytes for the given dataset_id into a JSON-serialisable dict."""
    if not image_bytes:
        return None
    layout_dir = str((schema.layout_dir if schema and schema.layout_dir else "") or MOCK_LAYOUT_DIR)
    name = _dataset_name(dataset_id, schema)
    layout = _load(layout_dir, name) if name else None
    if layout is None:
        logger.warning("No layout for dataset_id=%s (%s) in %s; returning raw hex", dataset_id, name, layout_dir)
        return _raw(image_bytes, [f"no layout for dataset {name}" if name else
                                  f"dataset id {dataset_id} is not in the dataset_ids setting"])
    rec = decode_record(image_bytes, layout)
    if rec.problems:
        logger.warning("decode_image problems for dataset %s len=%s hex_prefix=%s: %s",
                       name, len(image_bytes), image_bytes[:16].hex(), rec.problems)
        return _raw(image_bytes, rec.problems)
    return json_values(rec.values)
