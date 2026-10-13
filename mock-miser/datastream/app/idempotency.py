"""Idempotency / dedupe store for published event ids.

Publishing is at-least-once: the service may re-read audit blocks after a crash
that happened between writing an event and saving the cursor. This store records
which event ids have already been published so restarts skip duplicates, giving
effective exactly-once delivery keyed on the stable event id.
"""
from __future__ import annotations

from pathlib import Path


class DedupeStore:
    """Append-only log of published event ids, loaded into a set on startup."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._seen: set[str] = set()
        self._load()

    def _load(self) -> None:
        try:
            for line in self.path.read_text().splitlines():
                event_id = line.strip()
                if event_id:
                    self._seen.add(event_id)
        except FileNotFoundError:
            pass

    def seen(self, event_id: str) -> bool:
        return event_id in self._seen

    def add(self, event_id: str) -> None:
        if event_id in self._seen:
            return
        self._seen.add(event_id)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", buffering=1) as fh:
            fh.write(event_id + "\n")

    def __len__(self) -> int:
        return len(self._seen)
