"""Datastream configuration — all values overridable via environment variables."""
import os
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_CORE_DATA = _REPO_ROOT / "core" / "data"

# Folder for everything datastream writes (cursor, published-ID log, events, quarantine, stale log).
# Development default: core/data, beside the mock. The packaged tools set it to their own data/ folder.
_DATA = Path(os.getenv("AUDIT_TOOLS_DATA", str(_CORE_DATA)))

# Directory containing the mock's MISER_AUDIT_NNNN files (development default for AUDIT_SOURCE_ROOT)
OUTPUT_DIR = Path(os.getenv("OUTPUT_DIR", str(_CORE_DATA / "output")))

# Cursor file persists (afn, byte_offset) across restarts
CURSOR_PATH = Path(os.getenv("CURSOR_PATH", str(_DATA / "datastream_cursor.json")))

# Polling interval in milliseconds when at live tail
POLL_MS = int(os.getenv("POLL_MS", "500"))

# Events log file — read by the core web UI for the Events console tab
EVENTS_FILE = Path(os.getenv("EVENTS_FILE", str(_DATA / "events.jsonl")))

# Audit source configuration: use a mounted NFS path as the root when the
# audit files are not local to the service host.
AUDIT_SOURCE_TYPE = os.getenv("AUDIT_SOURCE_TYPE", "local")
AUDIT_SOURCE_ROOT = Path(os.getenv("AUDIT_SOURCE_ROOT", str(OUTPUT_DIR)))

# Optional ODBC validation against a DMSII-compatible datasource.
ODBC_DSN = os.getenv("ODBC_DSN")
ODBC_DRIVER = os.getenv("ODBC_DRIVER")
ENABLE_ODBC_VALIDATION = os.getenv("ENABLE_ODBC_VALIDATION", "false").lower() in {"1", "true", "yes", "on"}

# The audit format itself (block size, record header, codes, payload layout, ...) is configured in
# schema.py (settings file + AUDIT_* environment variables), not here.

# Event output format: "native" (default, the project's flat schema) or
# "cloudevents" (CloudEvents 1.0 structured mode for standards-based consumers).
EVENT_FORMAT = os.getenv("EVENT_FORMAT", "native").lower()
EVENT_SOURCE = os.getenv("EVENT_SOURCE", "/miser-core/dmsii")
EVENT_TYPE_PREFIX = os.getenv("EVENT_TYPE_PREFIX", "com.miser.core")

# Idempotency: file recording already-published event ids so restarts don't
# re-emit duplicates (effective exactly-once keyed on the stable event id).
DEDUPE_PATH = Path(os.getenv("DEDUPE_PATH", str(_DATA / "datastream_published.log")))

# Events whose before/after image could not be decoded are written here instead
# of being published, so a decode problem is visible rather than silent.
QUARANTINE_FILE = Path(os.getenv("QUARANTINE_FILE", str(_DATA / "events_quarantine.jsonl")))

# A transaction still open after this many audit blocks have gone past (no ETR: cancelled, rolled
# back, or record-type codes set wrongly) is dropped and logged to STALE_TXN_FILE, so the cursor can
# move on. 0 disables the limit.
STALE_TXN_BLOCKS = int(os.getenv("STALE_TXN_BLOCKS", "10000"))
STALE_TXN_FILE = Path(os.getenv("STALE_TXN_FILE", str(_DATA / "stale_transactions.jsonl")))
