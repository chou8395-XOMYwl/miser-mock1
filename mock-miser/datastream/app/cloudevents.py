"""CloudEvents 1.0 formatting for change events (structured mode).

Maps the native change event onto the CloudEvents envelope so downstream
consumers (Kafka, Kinesis, EventBridge, etc.) receive standards-based events.
The full native event — including integrity checksums — is preserved under `data`.

Spec: https://github.com/cloudevents/spec (v1.0)
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping

# CREATE/MODIFY/DELETE → past-tense verbs for the CloudEvents `type` attribute.
_OPERATION_VERB = {"CREATE": "created", "MODIFY": "modified", "DELETE": "deleted"}


def _rfc3339(ts: float) -> str:
    """Format a Unix timestamp as an RFC-3339 / ISO-8601 UTC string (CloudEvents `time`)."""
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


def to_cloudevent(
    event: Mapping[str, Any],
    *,
    source_base: str = "/miser-core/dmsii",
    type_prefix: str = "com.miser.core",
) -> dict[str, Any]:
    """Wrap a native change event in a CloudEvents 1.0 structured-mode envelope."""
    dataset = str(event.get("dataset", "unknown"))
    operation = str(event.get("operation", "")).upper()
    verb = _OPERATION_VERB.get(operation, operation.lower() or "changed")

    return {
        "specversion": "1.0",
        "id": str(event.get("event_id")),
        "source": f"{source_base}/{dataset}",
        "type": f"{type_prefix}.{dataset.lower()}.{verb}",
        "subject": f"{dataset}/{event.get('record_addr')}",
        "time": _rfc3339(float(event.get("txn_timestamp_unix", 0.0))),
        "datacontenttype": "application/json",
        "data": dict(event),
    }


# Required CloudEvents 1.0 context attributes (for validation/tests).
REQUIRED_ATTRIBUTES = ("specversion", "id", "source", "type")


def is_valid_cloudevent(payload: Mapping[str, Any]) -> bool:
    """True if the payload carries the required CloudEvents 1.0 context attributes."""
    return all(payload.get(attr) not in (None, "") for attr in REQUIRED_ATTRIBUTES)
