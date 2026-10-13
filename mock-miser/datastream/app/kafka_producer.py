"""Optional Kafka producer for forwarding mock-miser change events.

The project intentionally keeps the default runtime working without a Kafka
broker. This module only becomes active when kafka-python is installed.
"""
from __future__ import annotations

import json
import os
from typing import Any, Mapping

try:
    from kafka import KafkaProducer
except ImportError:  # pragma: no cover - dependency is optional
    KafkaProducer = None


class KafkaEventProducer:
    """Send event dictionaries to a Kafka topic."""

    def __init__(
        self,
        bootstrap_servers: list[str] | None = None,
        topic: str | None = None,
    ) -> None:
        self.bootstrap_servers = bootstrap_servers or [
            os.getenv("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092")
        ]
        self.topic = topic or os.getenv("KAFKA_TOPIC", "miser-events")
        self._producer = None

        if KafkaProducer is not None:
            self._producer = KafkaProducer(
                bootstrap_servers=self.bootstrap_servers,
                value_serializer=lambda payload: json.dumps(payload).encode("utf-8"),
                key_serializer=lambda key: str(key).encode("utf-8"),
            )

    def send(self, event: Mapping[str, Any]) -> None:
        if self._producer is None:
            raise RuntimeError("kafka-python is not installed; install the optional dependency first")
        self._producer.send(self.topic, key=str(event.get("event_id", "unknown")), value=dict(event))

    def flush(self) -> None:
        if self._producer is not None:
            self._producer.flush()

    def close(self) -> None:
        if self._producer is not None:
            self._producer.close()
