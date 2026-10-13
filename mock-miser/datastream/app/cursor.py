"""Cursor: persists the last committed read position across restarts."""
import json
from dataclasses import dataclass, asdict
from pathlib import Path


@dataclass
class Cursor:
    afn: int = 1         # Audit File Number currently being tailed
    byte_offset: int = 0  # Byte offset immediately after last committed QP


def load_cursor(path: Path) -> Cursor:
    """Load cursor from JSON file; returns fresh cursor if file is missing/corrupt."""
    try:
        data = json.loads(path.read_text())
        return Cursor(afn=int(data["afn"]), byte_offset=int(data["byte_offset"]))
    except (FileNotFoundError, KeyError, ValueError, json.JSONDecodeError):
        return Cursor()


def save_cursor(path: Path, cursor: Cursor) -> None:
    """Persist cursor atomically (write to temp, rename)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(cursor)))
    tmp.replace(path)
