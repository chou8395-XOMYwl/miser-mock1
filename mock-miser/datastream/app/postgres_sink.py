"""Optional Postgres sink for storing mock-miser events and current state."""
from __future__ import annotations

import os
from typing import Any, Mapping

try:
    import psycopg
except ImportError:  # pragma: no cover - dependency is optional
    psycopg = None


class PostgresEventSink:
    """Small adapter for appending event rows and materializing current state."""

    def __init__(self, dsn: str | None = None) -> None:
        self.dsn = dsn or os.getenv("POSTGRES_DSN", "postgresql://postgres:postgres@localhost:5432/miser")
        self._conn = None

    def connect(self):
        if psycopg is None:
            raise RuntimeError("psycopg is not installed; install the optional dependency first")
        self._conn = psycopg.connect(self.dsn)
        return self._conn

    @staticmethod
    def schema_sql() -> str:
        return """
        CREATE TABLE IF NOT EXISTS miser_events (
            event_id TEXT PRIMARY KEY,
            schema_version TEXT,
            operation TEXT,
            dataset TEXT,
            dataset_id INTEGER,
            record_addr INTEGER,
            payload JSONB,
            created_at TIMESTAMPTZ DEFAULT NOW()
        );

        CREATE TABLE IF NOT EXISTS miser_current_state (
            dataset TEXT,
            dataset_id INTEGER,
            record_addr INTEGER,
            payload JSONB,
            PRIMARY KEY (dataset, dataset_id, record_addr)
        );
        """

    def ingest_event(self, event: Mapping[str, Any]) -> None:
        if self._conn is None:
            self.connect()

        with self._conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO miser_events (event_id, schema_version, operation, dataset, dataset_id, record_addr, payload)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (event_id) DO NOTHING
                """,
                (
                    event.get("event_id"),
                    event.get("schema_version"),
                    event.get("operation"),
                    event.get("dataset"),
                    event.get("dataset_id"),
                    event.get("record_addr"),
                    event.get("after") or event.get("before") or {},
                ),
            )
            self._conn.commit()

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None
