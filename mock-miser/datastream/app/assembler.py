"""TransactionAssembler: state machine that reconstructs CDC events from audit records.

Keyed on txn_id (int). Multiple transactions may be open at once. When BIO/DSM
records carry a txn_id (txn-tagged images), each image is grouped to its exact
transaction, so interleaved concurrent transactions reconstruct correctly. Without
tags, images are attributed to the single open transaction (the default
single-threaded writer case).

Record sequence → operation:
  BTR + DSM + ETR           → CREATE
  BTR + BIO + DSM + ETR     → MODIFY  (BIO = before, DSM = after, matched by key)
  BTR + BIO + ETR           → DELETE
"""
from dataclasses import dataclass, field
import hashlib
from typing import Optional

from shared.dmsii.platform_facts import AuditRecordType
from .reader import ParsedRecord
from .decoder import decode_image
from .schema import AuditSchemaConfig, default_dmsii_schema


@dataclass
class ChangeEvent:
    event_id: str            # "{afn}-{block_start}-{txn_id_int}-{dataset_id}-{record_addr}"
    schema_version: str
    operation: str           # CREATE | MODIFY | DELETE
    dataset: str             # data set name from the dataset_ids setting (or the id itself if unmapped)
    dataset_id: int
    record_addr: int
    txn_id: float
    process_id: int
    txn_timestamp_unix: float
    source_afn: int
    source_block_offset: int
    source_record_checksum: str
    before: Optional[dict]
    after: Optional[dict]

    def to_dict(self) -> dict:
        return {
            "event_id":            self.event_id,
            "schema_version":      self.schema_version,
            "operation":           self.operation,
            "dataset":             self.dataset,
            "dataset_id":          self.dataset_id,
            "record_addr":         self.record_addr,
            "txn_id":              self.txn_id,
            "process_id":          self.process_id,
            "txn_timestamp_unix":  self.txn_timestamp_unix,
            "source_afn":          self.source_afn,
            "source_block_offset": self.source_block_offset,
            "source_record_checksum": self.source_record_checksum,
            "before":              self.before,
            "after":               self.after,
        }


@dataclass
class _TxnState:
    txn_id: float
    process_id: int
    timestamp: float
    afn: int
    block_start: int
    # (dataset_id, record_addr) → image bytes
    bio_by_key: dict = field(default_factory=dict)
    dsm_by_key: dict = field(default_factory=dict)
    bio_raw_by_key: dict = field(default_factory=dict)
    dsm_raw_by_key: dict = field(default_factory=dict)
    order: dict = field(default_factory=dict)       # keys in the order first seen in the audit
    opened_at_block: int = 0                        # assembler's block count when the BTR was read


class TransactionAssembler:
    """Long-lived state machine.  Feed records via process(); collect events via drain_pending()."""

    def __init__(self, schema: AuditSchemaConfig | None = None):
        self.schema = schema or default_dmsii_schema()
        if self.schema.link_field != "txn_id":
            raise ValueError(
                "The current DMSII transaction assembler requires link_field='txn_id'"
            )
        self._open: dict[int, _TxnState] = {}
        self._pending: list[ChangeEvent] = []
        self._blocks = 0                      # blocks seen so far (a clock measured in audit, not time)
        self._last_block: Optional[tuple[int, int]] = None

    def process(self, record: ParsedRecord, afn: int, block_start: int) -> None:
        """Process a single parsed audit record, updating internal state."""
        rtype = record.rtype
        if (afn, block_start) != self._last_block:
            self._blocks += 1
            self._last_block = (afn, block_start)

        if rtype == AuditRecordType.BTR:
            txn_int = int(record.txn_id)
            self._open[txn_int] = _TxnState(
                txn_id=record.txn_id,
                process_id=record.process_id,
                timestamp=record.timestamp,
                afn=afn,
                block_start=block_start,
                opened_at_block=self._blocks,
            )

        elif rtype == AuditRecordType.BIO:
            key = (record.dataset_id, record.record_addr)
            state = self._state_for(record)
            if state is not None:
                state.order.setdefault(key, None)
                state.bio_by_key[key] = record.image_bytes
                state.bio_raw_by_key[key] = record.raw_bytes

        elif rtype == AuditRecordType.DSM:
            key = (record.dataset_id, record.record_addr)
            state = self._state_for(record)
            if state is not None:
                state.order.setdefault(key, None)
                state.dsm_by_key[key] = record.image_bytes
                state.dsm_raw_by_key[key] = record.raw_bytes

        elif rtype == AuditRecordType.ETR:
            txn_int = int(record.txn_id)
            state = self._open.pop(txn_int, None)
            if state is not None:
                self._assemble_events(state)

        # QP and other record types require no assembler action

    def safe_resume_point(self, current: tuple[int, int]) -> tuple[int, int]:
        """(afn, block_start) a restart may begin at without losing a transaction: the block where the
        oldest still-open transaction began, or `current` (the next unread block) when none is open.
        Transactions completed after that point are replayed and skipped by their event ids."""
        return min([(s.afn, s.block_start) for s in self._open.values()] + [current])

    def expire_stale(self, max_blocks: int) -> list[dict]:
        """Drop transactions still open after more than `max_blocks` blocks (no ETR ever came) and
        describe them for the stale log: no events are made from them. 0 disables the limit."""
        if max_blocks <= 0:
            return []
        stale = [t for t, s in self._open.items() if self._blocks - s.opened_at_block > max_blocks]
        out = []
        for t in stale:
            s = self._open.pop(t)
            out.append({"txn_id": s.txn_id, "process_id": s.process_id, "began": {"afn": s.afn, "block_start": s.block_start},
                        "open_for_blocks": self._blocks - s.opened_at_block, "before_images": len(s.bio_by_key),
                        "after_images": len(s.dsm_by_key),
                        "records": [{"dataset_id": k[0], "record_addr": k[1]} for k in s.order]})
        return out

    def drain_pending(self) -> list[ChangeEvent]:
        """Return and clear the accumulated event queue."""
        events = self._pending
        self._pending = []
        return events

    def _state_for(self, record: ParsedRecord) -> Optional["_TxnState"]:
        """Resolve which open transaction a BIO/DSM image belongs to.

        When the record carries a txn_id (txn-tagged images), group by it so
        interleaved concurrent transactions are correlated exactly. Otherwise
        assume one writer at a time: the image belongs to the most recently begun
        open transaction (not the oldest, which may be one that never ends).
        """
        if record.txn_id is not None:
            return self._open.get(int(record.txn_id))
        return next(reversed(self._open.values()), None)

    def _assemble_events(self, state: _TxnState) -> None:
        """Convert a completed TxnState into ChangeEvent(s) and add to pending."""
        txn_int = int(state.txn_id)

        for key in state.order:                      # audit order, so consumers see changes as they happened
            dataset_id, record_addr = key
            before_bytes = state.bio_by_key.get(key)
            after_bytes  = state.dsm_by_key.get(key)
            before_raw = state.bio_raw_by_key.get(key)
            after_raw = state.dsm_raw_by_key.get(key)

            if after_bytes is not None and before_bytes is None:
                operation = "CREATE"
            elif after_bytes is not None and before_bytes is not None:
                operation = "MODIFY"
            else:
                operation = "DELETE"

            # From the settings' dataset_ids only; an unmapped id is shown as the number itself.
            ds_name = self.schema.dataset_name(dataset_id) or str(dataset_id)

            event_id = (
                f"{state.afn}-{state.block_start}-{txn_int}"
                f"-{dataset_id}-{record_addr}"
            )

            source_record_checksum = hashlib.sha256(
                b"before:" + (before_raw or b"")
                + b"\x00after:" + (after_raw or b"")
            ).hexdigest()

            self._pending.append(ChangeEvent(
                event_id=event_id,
                schema_version="1.0",
                operation=operation,
                dataset=ds_name,
                dataset_id=dataset_id,
                record_addr=record_addr,
                txn_id=state.txn_id,
                process_id=state.process_id,
                txn_timestamp_unix=state.timestamp,
                source_afn=state.afn,
                source_block_offset=state.block_start,
                source_record_checksum=source_record_checksum,
                before=decode_image(dataset_id, before_bytes, schema=self.schema) if before_bytes else None,
                after=decode_image(dataset_id, after_bytes, schema=self.schema) if after_bytes else None,
            ))
