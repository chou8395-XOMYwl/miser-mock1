"""DMSII dataset binary file I/O.

Each dataset file is a flat sequence of fixed-size records.
Records are addressable by byte offset — this enables in-place updates and
pointer patching without rewriting the entire file.
"""
from pathlib import Path
from typing import IO


class DatasetFile:
    """Read/write/patch a single DMSII dataset binary file.

    Records are all the same size (`record_size` bytes).  New records are
    appended; existing records can be overwritten in-place or partially
    patched (for pointer-field updates).
    """

    def __init__(self, path: Path, record_size: int):
        self._path = path
        self._record_size = record_size
        # Open for read+write (binary); create if missing
        if path.exists():
            self._file: IO[bytes] = open(path, "r+b")
        else:
            self._file = open(path, "w+b")

    # ── Write ─────────────────────────────────────────────────────────────────

    def append(self, record_bytes: bytes) -> int:
        """Append a record to the end of the file.

        Returns the byte offset at which the record was written.
        This offset is the record's Absolute Address for pointer encoding.
        """
        assert len(record_bytes) == self._record_size, (
            f"Expected {self._record_size} bytes, got {len(record_bytes)}"
        )
        self._file.seek(0, 2)          # seek to end
        offset = self._file.tell()
        self._file.write(record_bytes)
        self._file.flush()
        return offset

    def overwrite_at(self, offset: int, record_bytes: bytes) -> None:
        """Overwrite the entire record at `offset` with new bytes."""
        assert len(record_bytes) == self._record_size
        self._file.seek(offset)
        self._file.write(record_bytes)
        self._file.flush()

    def patch_at(self, record_offset: int, field_offset: int, data: bytes) -> None:
        """Overwrite specific bytes within a record.

        `record_offset` — byte offset of the record in the file.
        `field_offset`  — byte offset of the field within the record.
        `data`          — new bytes to write at that position.
        """
        self._file.seek(record_offset + field_offset)
        self._file.write(data)
        self._file.flush()

    # ── Read ──────────────────────────────────────────────────────────────────

    def read_at(self, offset: int) -> bytes:
        """Read and return the record at the given byte offset."""
        self._file.seek(offset)
        return self._file.read(self._record_size)

    def read_all(self) -> list[tuple[int, bytes]]:
        """Read every record in the file.

        Returns a list of (offset, record_bytes) tuples in file order.
        """
        self._file.seek(0, 2)
        file_size = self._file.tell()
        results: list[tuple[int, bytes]] = []
        offset = 0
        self._file.seek(0)
        while offset + self._record_size <= file_size:
            data = self._file.read(self._record_size)
            results.append((offset, data))
            offset += self._record_size
        return results

    @property
    def record_count(self) -> int:
        """Number of records currently in the file."""
        self._file.seek(0, 2)
        return self._file.tell() // self._record_size

    def close(self) -> None:
        self._file.close()
