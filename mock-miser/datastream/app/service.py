"""DatastreamService: polling loop that reads audit files and emits JSONL events."""
import json
import sys
import time

from shared.dmsii.platform_facts import AuditRecordType
from .config import (
    AUDIT_SOURCE_ROOT,
    CURSOR_PATH,
    POLL_MS,
    EVENTS_FILE,
    ENABLE_ODBC_VALIDATION,
    ODBC_DSN,
    EVENT_FORMAT,
    EVENT_SOURCE,
    EVENT_TYPE_PREFIX,
    DEDUPE_PATH,
    QUARANTINE_FILE,
    STALE_TXN_BLOCKS,
    STALE_TXN_FILE,
)
from .cursor import Cursor, load_cursor, save_cursor
from .reader import AuditReader
from .assembler import TransactionAssembler
from .validation import EventIntegrityValidator, OdbcValidator
from .schema import schema_from_env
from .cloudevents import to_cloudevent
from .idempotency import DedupeStore


def _log_stale(txn: dict) -> None:
    """Record a transaction dropped for never ending (no events are made from it), and warn."""
    STALE_TXN_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(STALE_TXN_FILE, "a") as fh:
        fh.write(json.dumps(txn) + "\n")
    print(f"STALE TRANSACTION {txn['txn_id']} dropped: open for {txn['open_for_blocks']} blocks without an ETR "
          f"(cancelled, or record-type settings wrong?); see {STALE_TXN_FILE}", file=sys.stderr, flush=True)


def _quarantine(payload: dict, failed_sides: list[str]) -> None:
    """Append an undecodable event to QUARANTINE_FILE and warn on stderr."""
    QUARANTINE_FILE.parent.mkdir(parents=True, exist_ok=True)
    record = {"reason": "undecodable image", "sides": failed_sides, "event": payload}
    with open(QUARANTINE_FILE, "a") as fh:
        fh.write(json.dumps(record, allow_nan=False) + "\n")
    print(
        f"QUARANTINED {payload['event_id']} ({payload['dataset']}): could not decode "
        f"{' and '.join(failed_sides)} image; see {QUARANTINE_FILE}",
        file=sys.stderr, flush=True,
    )


class DatastreamService:
    """Tails DMSII audit files and emits CDC events as JSONL to stdout."""

    def run(self) -> None:
        cursor = load_cursor(CURSOR_PATH)

        EVENTS_FILE.parent.mkdir(parents=True, exist_ok=True)
        events_fh = open(EVENTS_FILE, "a", buffering=1)  # line-buffered

        schema = schema_from_env()
        reader = AuditReader(AUDIT_SOURCE_ROOT, cursor, schema=schema)
        assembler = TransactionAssembler(schema=schema)
        integrity_validator = EventIntegrityValidator()
        validator = OdbcValidator(dsn=ODBC_DSN) if ENABLE_ODBC_VALIDATION else None
        dedupe = DedupeStore(DEDUPE_PATH)

        # Events are published as soon as their transaction ends (ETR), not only at quiet points, which
        # a busy system may write rarely. The cursor is saved only at a block boundary, at the block
        # where the oldest still-open transaction began (or the next unread block when none is open),
        # so a restart never skips the start of a transaction; replayed events are skipped by id.
        last_saved = (cursor.afn, cursor.byte_offset)
        current_block = None

        def save_safe_point(next_unread: tuple[int, int]) -> None:
            nonlocal last_saved
            point = assembler.safe_resume_point(next_unread)
            if point != last_saved:
                save_cursor(CURSOR_PATH, Cursor(afn=point[0], byte_offset=point[1]))
                last_saved = point

        def publish_ready() -> None:
            for event in assembler.drain_pending():
                payload = integrity_validator.seal(event.to_dict())
                validation = integrity_validator.validate(payload)
                if validation["status"] != "ok":
                    raise ValueError(f"Event integrity validation failed: {validation}")

                # Idempotency: skip anything already published (safe on restart).
                event_id = str(payload["event_id"])
                if dedupe.seen(event_id):
                    continue

                # A decode failure yields a well-formed event with no usable
                # fields; quarantine it instead of publishing it silently.
                failed = integrity_validator.decode_failures(payload)
                if failed:
                    _quarantine(payload, failed)
                    continue

                if EVENT_FORMAT == "cloudevents":
                    out = to_cloudevent(payload, source_base=EVENT_SOURCE, type_prefix=EVENT_TYPE_PREFIX)
                else:
                    out = payload

                line = json.dumps(out, allow_nan=False)
                print(line, flush=True)
                events_fh.write(line + "\n")
                events_fh.flush()
                # Record as published BEFORE the cursor can move past it, so a crash in
                # between cannot cause a duplicate.
                dedupe.add(event_id)

                if validator is not None and validator.is_enabled():
                    validation = validator.validate_event(payload)
                    if validation["status"] not in {"ok", "not_configured"}:
                        print(json.dumps({"event_validation": validation}), flush=True)

        try:
            while True:
                had_data = False
                for afn, block_start, record in reader.read_records():
                    had_data = True
                    if current_block is not None and (afn, block_start) != current_block:
                        for txn in assembler.expire_stale(STALE_TXN_BLOCKS):
                            _log_stale(txn)
                        save_safe_point((afn, block_start))     # the previous block is fully processed
                    current_block = (afn, block_start)
                    assembler.process(record, afn, block_start)
                    if record.rtype in (AuditRecordType.ETR, AuditRecordType.QP):
                        publish_ready()

                if not had_data:
                    save_safe_point(reader.position)            # every block read so far is processed
                    time.sleep(POLL_MS / 1000.0)
        finally:
            events_fh.close()