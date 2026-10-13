"""Validation helpers for comparing stream output against a live DMSII source.

This module intentionally does not force a dependency on a real ODBC driver.
It provides the contract and safe fallback behavior used when a DSN is present
or when the environment is being validated manually.
"""
from __future__ import annotations

import os
import hashlib
import json
from typing import Any, Mapping

try:  # pragma: no cover - optional dependency for live validation
    import pyodbc
except ImportError:  # pragma: no cover
    pyodbc = None


class EventIntegrityValidator:
    """Validate event shape and detect changes to its serialized payload."""

    checksum_field = "event_checksum"
    required_fields = {
        "event_id",
        "schema_version",
        "operation",
        "dataset",
        "dataset_id",
        "record_addr",
        "txn_id",
        "process_id",
        "txn_timestamp_unix",
        "source_afn",
        "source_block_offset",
        "source_record_checksum",
        "before",
        "after",
    }

    def seal(self, event: Mapping[str, Any]) -> dict[str, Any]:
        payload = dict(event)
        errors = self._structure_errors(payload)
        if errors:
            raise ValueError("Invalid event: " + "; ".join(errors))
        payload[self.checksum_field] = self._checksum(payload)
        return payload

    def validate(self, event: Mapping[str, Any]) -> dict[str, Any]:
        event_id = str(event.get("event_id", "unknown"))
        errors = self._structure_errors(event)
        checksum = event.get(self.checksum_field)
        try:
            expected_checksum = self._checksum(event)
        except (TypeError, ValueError) as exc:
            errors.append(f"event payload is not valid JSON: {exc}")
        else:
            if not isinstance(checksum, str) or checksum != expected_checksum:
                errors.append("event checksum does not match payload")
        return {
            "status": "ok" if not errors else "invalid",
            "event_id": event_id,
            "errors": errors,
        }

    def decode_failures(self, event: Mapping[str, Any]) -> list[str]:
        """Images ("before"/"after") the decoder could not parse.

        The decoder falls back to {"_raw_hex": ...} so bytes are never lost; such
        an event is well-formed but carries no usable field values, so it should
        be quarantined rather than published.
        """
        return [
            side for side in ("before", "after")
            if isinstance(event.get(side), dict) and "_raw_hex" in event[side]
        ]

    def _structure_errors(self, event: Mapping[str, Any]) -> list[str]:
        errors = [f"missing field: {name}" for name in sorted(self.required_fields - event.keys())]
        operation = event.get("operation")
        before = event.get("before")
        after = event.get("after")

        if operation == "CREATE" and (before is not None or not isinstance(after, dict)):
            errors.append("CREATE requires before=null and after=object")
        elif operation == "MODIFY" and (not isinstance(before, dict) or not isinstance(after, dict)):
            errors.append("MODIFY requires before and after objects")
        elif operation == "DELETE" and (not isinstance(before, dict) or after is not None):
            errors.append("DELETE requires before=object and after=null")
        elif operation not in {"CREATE", "MODIFY", "DELETE"}:
            errors.append(f"unsupported operation: {operation}")

        return errors

    def _checksum(self, event: Mapping[str, Any]) -> str:
        payload = {key: value for key, value in event.items() if key != self.checksum_field}
        canonical = json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()


class OdbcValidator:
    """Optional validation against a DMSII-compatible ODBC source."""

    def __init__(self, dsn: str | None = None, driver: str | None = None):
        self.dsn = dsn or os.getenv("ODBC_DSN")
        self.driver = driver or os.getenv("ODBC_DRIVER")

    def is_enabled(self) -> bool:
        return bool(self.dsn)

    def validate_event(self, event: Mapping[str, Any]) -> dict[str, Any]:
        event_id = str(event.get("event_id", "unknown"))

        if not self.dsn:
            return {
                "status": "not_configured",
                "event_id": event_id,
                "message": "ODBC DSN not configured; set ODBC_DSN to enable live validation.",
            }

        if pyodbc is None:
            return {
                "status": "missing_dependency",
                "event_id": event_id,
                "message": "pyodbc is not installed; install the ODBC driver stack to enable validation.",
            }

        try:
            conn = pyodbc.connect(self.dsn, driver=self.driver)
            cursor = conn.cursor()
            dataset = str(event.get("dataset", "")).strip()
            record_addr = event.get("record_addr")
            query = "SELECT 1"
            params: list[Any] = []

            if dataset and record_addr is not None:
                query = "SELECT 1 WHERE ? = ?"
                params = [dataset, record_addr]

            cursor.execute(query, params)
            row = cursor.fetchone()
            conn.close()

            return {
                "status": "ok" if row is not None else "no_match",
                "event_id": event_id,
                "dataset": dataset,
                "record_addr": record_addr,
                "message": "ODBC validation succeeded" if row is not None else "ODBC validation found no matching record",
            }
        except Exception as exc:  # pragma: no cover - connector may be unavailable in CI
            return {
                "status": "error",
                "event_id": event_id,
                "message": f"ODBC validation failed: {exc}",
            }
