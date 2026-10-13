"""AuditReader: follows the audit files and yields parsed records.

Two-layer read safety:
  1. Block-size guard: only parse a block when the whole block is present on disk.
  2. QP-anchored commits: service only advances the cursor on QP records.

The audit format itself (file names, record envelope, payloads) lives in audit_format.py.
"""
from pathlib import Path
from typing import Iterator

from .audit_format import ParsedRecord, audit_file_name, audit_file_numbers, parse_record, records_in_block
from .cursor import Cursor
from .schema import AuditSchemaConfig, default_dmsii_schema


class AuditReader:
    """Reads audit files starting from a cursor position.

    Call read_records() to get an iterator of (afn, block_start, ParsedRecord).
    After advancing past a block, position returns (afn, offset_past_that_block).
    The service saves position as the cursor when it processes a QP record.
    """

    def __init__(self, output_dir: Path, cursor: Cursor, schema: AuditSchemaConfig | None = None):
        self.schema = schema or default_dmsii_schema()
        self._output_dir = output_dir
        self._afn = cursor.afn
        self._offset = cursor.byte_offset
        # The cursor's file is missing on a first run (real AFNs rarely start at 1), after older files
        # were purged, or after the data was reset. Continue at the next file after it if there is one,
        # else start over at the lowest file present.
        if not self._audit_path(self._afn).exists():
            present = audit_file_numbers(self._output_dir, self.schema)
            later = [n for n in present if n > self._afn]
            if later or present:
                self._afn, self._offset = (later or present)[0], 0

    def _audit_path(self, afn: int) -> Path:
        return self._output_dir / audit_file_name(afn, self.schema)

    @property
    def position(self) -> tuple[int, int]:
        """Current (afn, byte_offset) — points past the last fully-read block."""
        return (self._afn, self._offset)

    def read_records(self) -> Iterator[tuple[int, int, ParsedRecord]]:
        """Yield (afn, block_start, record) for each record in available blocks.

        Stops (returns) when no complete block is available and the current
        audit file has not yet been superseded by AFN+1.  The service sleeps
        and calls read_records() again on the next poll.
        """
        while True:
            path = self._audit_path(self._afn)
            try:
                file_size = path.stat().st_size
            except FileNotFoundError:
                return  # audit file not yet created

            block_start = self._offset

            if file_size - block_start < self.schema.block_size:
                # No complete block here. Check for file rollover.
                next_path = self._audit_path(self._afn + 1)
                if next_path.exists():
                    # Current file is finalized — advance to next AFN
                    self._afn += 1
                    self._offset = 0
                    continue
                return  # at live tail; caller should sleep

            # Read exactly one block
            with open(path, "rb") as fh:
                fh.seek(block_start)
                block = fh.read(self.schema.block_size)

            if len(block) < self.schema.block_size:
                return  # short read (shouldn't happen after stat check; be safe)

            # Advance offset BEFORE yielding so position() is correct
            # when the service processes any record from this block.
            self._offset = block_start + self.schema.block_size

            for raw in records_in_block(block, self.schema):
                record = parse_record(raw, schema=self.schema)
                if record is not None:
                    yield (self._afn, block_start, record)
