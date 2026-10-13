"""Audit-source adapters for local and NFS-mounted DMSII journaling paths.

The important part is not whether the filesystem is local or mounted; the
reader only cares that the audit files are accessible as a normal path and that
we can track byte offsets deterministically.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .audit_format import audit_file_name


@dataclass
class AuditSourceConfig:
    root_dir: str | Path = "."
    source_type: str = "local"
    afn: int = 1
    byte_offset: int = 0


class AuditSource:
    """Shared contract for locating audit files and tracking offsets."""

    def __init__(self, config: AuditSourceConfig):
        self.root_dir = Path(config.root_dir)
        self.source_type = (config.source_type or "local").lower()
        self.afn = int(config.afn)
        self.byte_offset = int(config.byte_offset)

    @property
    def position(self) -> tuple[int, int]:
        return self.afn, self.byte_offset

    @property
    def cursor_key(self) -> str:
        return f"{self.source_type}:{self.afn}:{self.byte_offset}"

    def audit_path(self, afn: int) -> Path:
        return self.root_dir / audit_file_name(afn)

    def advance(self, bytes_read: int) -> None:
        self.byte_offset += max(0, int(bytes_read))


class LocalAuditSource(AuditSource):
    """Standard local filesystem source."""

    def __init__(self, config: AuditSourceConfig | None = None):
        cfg = config or AuditSourceConfig(root_dir=".", source_type="local")
        super().__init__(cfg)


class NfsAuditSource(AuditSource):
    """NFS-mounted audit source. The important behavior is still local offset tracking."""

    def __init__(self, config: AuditSourceConfig | None = None):
        cfg = config or AuditSourceConfig(root_dir=".", source_type="nfs")
        super().__init__(cfg)
