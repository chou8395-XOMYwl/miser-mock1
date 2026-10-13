"""DMSII live audit trail writer.

Produces MISER_AUDIT_0001, MISER_AUDIT_0002, ... files in OUTPUT_DIR.

Each file contains one or more 5,400-byte audit blocks (900 words × 6 bytes).
Each block has a 20-byte header followed by up to 5,380 bytes of audit records and padding;
with checksum_trailers=True the last 6 bytes are a checksum word instead (5,374 bytes of data).
When the current block's data area fills, a new block is started.  When the
file reaches MAX_BLOCKS_PER_AUDIT_FILE blocks, a new file is created (AFN rolls).

Audit record format [DECISION — see DMSII_SPEC.md sections 4.4-4.6]:
  byte 0:   record type code (AuditRecordType)
  bytes 1-2: total record length in bytes (uint16 big-endian, including header)
  byte 3:   flags (0x00 normally)
  bytes 4-9: timestamp (48-bit Burroughs REAL)
  bytes 10+: type-specific payload

Transaction wrapping:
  CREATE:  BTR → DSM → ETR → [QP if no pending txns]
  MODIFY:  BTR → BIO → DSM → ETR → [QP]
  DELETE:  BTR → BIO → ETR → [QP]
"""
import os
import struct
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from shared.dmsii.constants import (
    AuditRecordType, DatasetID,
    AUDIT_BLOCK_BYTES, AUDIT_BLOCK_HEADER_SIZE, AUDIT_DATA_AREA_SIZE,
    MAX_BLOCKS_PER_AUDIT_FILE, WORD_SIZE,
)
from shared.dmsii.encoding import encode_burroughs_real, encode_aa, decode_burroughs_real


# ── Internal helpers ──────────────────────────────────────────────────────────

def _now_real() -> bytes:
    """Current Unix timestamp encoded as a 48-bit Burroughs REAL."""
    return encode_burroughs_real(float(time.time()))


def _audit_record_header(rtype: AuditRecordType, total_len: int) -> bytes:
    """Build the 10-byte common header for all audit record types."""
    return bytes([rtype.value]) + struct.pack(">H", total_len) + b"\x00" + _now_real()


def _calculate_checksum(block_data: bytes) -> bytes:
    """Placeholder 6-byte checksum (byte sum, 48 bits); the DMSII algorithm is undocumented."""
    return struct.pack(">Q", sum(block_data) & 0xFFFFFFFFFFFF)[2:]


def _make_block_header(
    absn: int,
    afn: int,
    block_seq: int,
    record_count: int,
    data_len: int,
) -> bytes:
    """Build the 20-byte audit block header."""
    hdr = bytearray()
    hdr += encode_burroughs_real(float(absn))   # ABSN:         6 bytes
    hdr += struct.pack(">H", afn)               # AFN:          2 bytes
    hdr += struct.pack(">H", block_seq)         # BLOCK-SEQ:    2 bytes
    hdr += struct.pack(">H", record_count)      # RECORD-COUNT: 2 bytes
    hdr += _now_real()                          # TIMESTAMP:    6 bytes
    hdr += struct.pack(">H", data_len)          # DATA-LEN:     2 bytes
    assert len(hdr) == AUDIT_BLOCK_HEADER_SIZE
    return bytes(hdr)

def _max_txn_id(data: bytes) -> int:
    """Highest txn_id in the BTR records of one audit file's bytes (0 if none)."""
    highest = 0
    for block_start in range(0, len(data) - AUDIT_BLOCK_HEADER_SIZE + 1, AUDIT_BLOCK_BYTES):
        block = data[block_start: block_start + AUDIT_BLOCK_BYTES]
        data_len = struct.unpack(">H", block[18:20])[0]
        area = block[AUDIT_BLOCK_HEADER_SIZE: AUDIT_BLOCK_HEADER_SIZE + data_len]
        pos = 0
        while pos + 10 <= len(area):
            rec_len = struct.unpack(">H", area[pos + 1: pos + 3])[0]
            if rec_len < 10:
                break
            if area[pos] == AuditRecordType.BTR and pos + 16 <= len(area):
                highest = max(highest, int(decode_burroughs_real(area[pos + 10: pos + 16])))
            pos += rec_len
    return highest


# ── AuditWriter ───────────────────────────────────────────────────────────────

class AuditWriter:
    """Writes DMSII audit trail records to MISER_AUDIT_NNNN files."""

    def __init__(self, output_dir: Path, tag_transactions: bool = False, checksum_trailers: bool = False):
        self._output_dir = output_dir
        self._output_dir.mkdir(parents=True, exist_ok=True)

        # When True, BIO/DSM records carry a leading txn_id so a reader can
        # correlate interleaved concurrent transactions exactly. Default False
        # preserves the original on-disk format.
        self._tag_transactions = tag_transactions

        # When True, each block ends with a one-word checksum after its padding (DASDL's CHECKSUM=TRUE
        # default appends a checksum word; its real position and algorithm are undocumented).
        self._checksum_trailers = checksum_trailers
        self._data_area = AUDIT_DATA_AREA_SIZE - (WORD_SIZE if checksum_trailers else 0)

        # State persisted across blocks / files
        self._afn   = 1     # Audit File Number (current)
        self._absn  = 1     # Audit Block Serial Number (monotone, across all files)
        self._txn_id_counter = 0
        self._open_txn_ids: set[int] = set()
        self._pending_txns = 0     # committed txns since last quiet point

        # Current block buffer
        self._record_buf: bytearray = bytearray()
        self._record_count = 0
        self._block_seq = 0        # block index within current file
        self._blocks_in_file = 0   # blocks written to current file

        self._file = None
        self._scan_existing()

    # ── Startup ───────────────────────────────────────────────────────────────

    def _scan_existing(self) -> None:
        """Find the highest existing AFN, ABSN and txn_id so we continue from there.

        txn_id is taken as the maximum over every audit file (not just the last)
        so a restarted writer never reuses a transaction number.
        """
        afn = 0
        for p in sorted(self._output_dir.glob("MISER_AUDIT_*.dat")):
            try:
                n = int(p.stem.split("_")[-1])
                afn = max(afn, n)
            except ValueError:
                pass
        # Also scan files without .dat extension
        for p in sorted(self._output_dir.glob("MISER_AUDIT_[0-9][0-9][0-9][0-9]")):
            try:
                n = int(p.name.split("_")[-1])
                afn = max(afn, n)
            except ValueError:
                pass
        for n in range(1, afn + 1):
            try:
                self._txn_id_counter = max(self._txn_id_counter, _max_txn_id(self._audit_path(n).read_bytes()))
            except (IOError, ValueError, struct.error):
                pass
        if afn > 0:
            self._afn = afn
            # Read last file to find highest ABSN and block count
            path = self._audit_path(afn)
            try:
                data = path.read_bytes()
                num_blocks = 0
                for block_start in range(0, len(data), AUDIT_BLOCK_BYTES):
                    block = data[block_start: block_start + AUDIT_BLOCK_BYTES]
                    if len(block) < AUDIT_BLOCK_HEADER_SIZE:
                        break
                    absn = int(decode_burroughs_real(block[0:6]))
                    if absn > 0:
                        self._absn = absn + 1
                    num_blocks += 1
                # Only roll to a new file if the existing one is full
                if num_blocks >= MAX_BLOCKS_PER_AUDIT_FILE:
                    self._afn += 1
                # Otherwise continue appending to the same file (_open_file will
                # position _block_seq / _blocks_in_file from actual file size)
            except (IOError, ValueError):
                self._afn = afn + 1

    def _audit_path(self, afn: int) -> Path:
        return self._output_dir / f"MISER_AUDIT_{afn:04d}"

    def _open_file(self) -> None:
        if self._file is not None:
            self._close_file()
        path = self._audit_path(self._afn)
        self._file = open(path, "ab")
        # Derive position from actual file size so we correctly continue an
        # existing file rather than overwriting its block sequence counters.
        try:
            existing_blocks = path.stat().st_size // AUDIT_BLOCK_BYTES
        except OSError:
            existing_blocks = 0
        self._block_seq = existing_blocks
        self._blocks_in_file = existing_blocks

    def _close_file(self) -> None:
        if self._file is not None:
            self._flush_block()
            self._file.close()
            self._file = None

    # ── Block management ──────────────────────────────────────────────────────

    def _flush_block(self) -> None:
        """Write the current record buffer as one complete block."""
        if self._file is None:
            return
        data = bytes(self._record_buf)
        pad = self._data_area - len(data)
        if pad < 0:
            raise RuntimeError(
                f"Audit block overflow: {len(data)} > {self._data_area}"
            )
        header = _make_block_header(
            absn=self._absn,
            afn=self._afn,
            block_seq=self._block_seq,
            record_count=self._record_count,
            data_len=len(data),
        )
        block = header + data + b"\x00" * pad
        if self._checksum_trailers:
            block += _calculate_checksum(block)
        self._file.write(block)
        self._file.flush()

        self._absn += 1
        self._block_seq += 1
        self._blocks_in_file += 1
        self._record_buf = bytearray()
        self._record_count = 0

    def _ensure_space(self, needed: int) -> None:
        """Ensure `needed` bytes fit in the current block; flush/roll if not."""
        if self._file is None:
            self._open_file()
        if len(self._record_buf) + needed > self._data_area:
            # Current block full — flush it
            self._flush_block()
            if self._blocks_in_file >= MAX_BLOCKS_PER_AUDIT_FILE:
                # Roll to a new audit file
                self._close_file()
                self._afn += 1
                self._open_file()

    # ── Append a raw record to the current block buffer ───────────────────────

    def _append(self, record_bytes: bytes) -> None:
        self._ensure_space(len(record_bytes))
        self._record_buf += record_bytes
        self._record_count += 1

    def _resolve_txn(self, txn_id: Optional[int]) -> int:
        """Pick the transaction id to stamp on an image record."""
        if txn_id is not None:
            return txn_id
        if self._open_txn_ids:
            return max(self._open_txn_ids)
        return self._txn_id_counter

    def _image_prefix(self, txn_id: Optional[int]) -> bytes:
        """Leading txn_id bytes for BIO/DSM records when tagging is enabled."""
        if not self._tag_transactions:
            return b""
        return encode_burroughs_real(float(self._resolve_txn(txn_id)))

    # ── Public API ────────────────────────────────────────────────────────────

    @property
    def tag_transactions(self) -> bool:
        """Whether BIO/DSM records carry a leading txn_id (see __init__)."""
        return self._tag_transactions

    @tag_transactions.setter
    def tag_transactions(self, value: bool) -> None:
        self._tag_transactions = bool(value)

    def begin_txn(self) -> int:
        """Write a BTR record and return a new transaction ID."""
        self._txn_id_counter += 1
        txn_id = self._txn_id_counter
        self._open_txn_ids.add(txn_id)

        payload = encode_burroughs_real(float(txn_id))  # TXN-ID: 6 bytes
        payload += struct.pack(">I", os.getpid())        # PROCESS-ID: 4 bytes
        total = 10 + len(payload)
        rec = _audit_record_header(AuditRecordType.BTR, total) + payload
        self._append(rec)
        return txn_id

    def commit_txn(self, txn_id: int) -> None:
        """Write an ETR record. Automatically writes a QP if no txns remain."""
        payload = encode_burroughs_real(float(txn_id))
        payload += struct.pack(">I", os.getpid())
        total = 10 + len(payload)
        rec = _audit_record_header(AuditRecordType.ETR, total) + payload
        self._append(rec)

        self._open_txn_ids.discard(txn_id)
        self._pending_txns += 1

        if not self._open_txn_ids:
            self.write_quiet_point()

    def write_create(
        self,
        dataset_id: DatasetID,
        record_addr: int,
        after_bytes: bytes,
        txn_id: Optional[int] = None,
    ) -> None:
        """Write a DSM record (create / after-image only)."""
        payload  = self._image_prefix(txn_id)
        payload += encode_aa(dataset_id.value)   # DATASET-ID: 6 bytes
        payload += encode_aa(record_addr)         # RECORD-ADDR: 6 bytes
        payload += after_bytes
        total = 10 + len(payload)
        rec = _audit_record_header(AuditRecordType.DSM, total) + payload
        self._append(rec)

    def write_modify(
        self,
        dataset_id: DatasetID,
        record_addr: int,
        before_bytes: bytes,
        after_bytes: bytes,
        txn_id: Optional[int] = None,
    ) -> None:
        """Write BIO (before image) + DSM (after image) for a record update."""
        prefix = self._image_prefix(txn_id)
        # BIO
        bio_payload  = prefix
        bio_payload += encode_aa(dataset_id.value)
        bio_payload += encode_aa(record_addr)
        bio_payload += before_bytes
        bio_total = 10 + len(bio_payload)
        self._append(_audit_record_header(AuditRecordType.BIO, bio_total) + bio_payload)

        # DSM
        dsm_payload  = prefix
        dsm_payload += encode_aa(dataset_id.value)
        dsm_payload += encode_aa(record_addr)
        dsm_payload += after_bytes
        dsm_total = 10 + len(dsm_payload)
        self._append(_audit_record_header(AuditRecordType.DSM, dsm_total) + dsm_payload)

    def write_delete(
        self,
        dataset_id: DatasetID,
        record_addr: int,
        before_bytes: bytes,
        txn_id: Optional[int] = None,
    ) -> None:
        """Write a BIO record for a logical delete (no DSM — record removed)."""
        payload  = self._image_prefix(txn_id)
        payload += encode_aa(dataset_id.value)
        payload += encode_aa(record_addr)
        payload += before_bytes
        total = 10 + len(payload)
        self._append(_audit_record_header(AuditRecordType.BIO, total) + payload)

    def write_quiet_point(self) -> None:
        """Write a QP record marking a safe restart position."""
        payload  = encode_burroughs_real(float(self._absn))  # current ABSN
        payload += struct.pack(">I", self._pending_txns)
        total = 10 + len(payload)
        rec = _audit_record_header(AuditRecordType.QP, total) + payload
        self._append(rec)
        self._pending_txns = 0
        self._flush_block()   # write to disk immediately at every quiet point

    def close(self) -> None:
        """Flush and close the current audit file."""
        self._close_file()
