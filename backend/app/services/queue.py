"""Redis-backed job queue for asynchronous document processing."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

import redis

from app.config import Settings, get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)


@dataclass
class QueueMessage:
    job_id: str
    document_id: str
    tenant_id: str
    attempt: int = 0

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_json(cls, raw: str) -> QueueMessage:
        data = json.loads(raw)
        return cls(**data)


class DocumentQueue:
    """Reliable queue using Redis LIST + processing list.

    Crash recovery is MySQL-authoritative (Sprint A2.5): ``recover_stale`` never
    drains the entire processing list. Callers must classify each message via
    ``decide`` using ProcessingJob leases.
    """

    def __init__(self, settings: Settings | None = None, client: redis.Redis | None = None) -> None:
        self.settings = settings or get_settings()
        self._client = client
        self.queue_key = self.settings.queue_name
        self.processing_key = f"{self.queue_key}:processing"

    @property
    def client(self) -> redis.Redis:
        if self._client is None:
            self._client = redis.Redis.from_url(
                self.settings.redis_url, decode_responses=True
            )
        return self._client

    def enqueue(self, message: QueueMessage) -> str:
        return self.enqueue_with_id(message, message_id=str(uuid.uuid4()))

    def enqueue_with_id(self, message: QueueMessage, *, message_id: str) -> str:
        """Enqueue using a stable message_id (outbox event id) for dedupe identity."""
        payload = {"message_id": message_id, **asdict(message)}
        self.client.lpush(self.queue_key, json.dumps(payload))
        logger.info(
            "Enqueued job %s for document %s (message_id=%s)",
            message.job_id,
            message.document_id,
            message_id,
        )
        return message_id

    def dequeue(self, timeout: int = 5) -> dict[str, Any] | None:
        """Blocking pop from queue into processing list (BRPOPLPUSH semantics)."""
        raw = self.client.brpoplpush(self.queue_key, self.processing_key, timeout=timeout)
        if raw is None:
            return None
        return json.loads(raw)

    def ack(self, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload)
        self.client.lrem(self.processing_key, 1, raw)

    def requeue(self, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload)
        self.client.lrem(self.processing_key, 1, raw)
        payload["attempt"] = int(payload.get("attempt", 0)) + 1
        self.client.lpush(self.queue_key, json.dumps(payload))

    def recover_stale(
        self,
        decide: Callable[[dict[str, Any]], str] | None = None,
    ) -> int:
        """Recover abandoned processing messages using MySQL ownership.

        ``decide(payload)`` must return one of:
        - ``leave`` — active lease; leave in processing
        - ``requeue`` — lease expired; move back to main queue
        - ``discard`` — terminal/missing; ACK (remove) without requeue

        Without ``decide``, returns 0 and does not drain the list (safe multi-worker
        default). Never blindly RPOPLPUSH the entire processing list.
        """
        if decide is None:
            logger.info("recover_stale skipped — no ownership classifier provided")
            return 0

        raw_items = self.client.lrange(self.processing_key, 0, -1)
        if not raw_items:
            return 0

        requeued = 0
        discarded = 0
        for raw in raw_items:
            try:
                payload = json.loads(raw)
            except (TypeError, json.JSONDecodeError):
                removed = int(self.client.lrem(self.processing_key, 1, raw))
                if removed:
                    discarded += 1
                continue

            action = decide(payload)
            if action == "leave":
                continue
            if action == "discard":
                removed = int(self.client.lrem(self.processing_key, 1, raw))
                if removed:
                    discarded += 1
                continue
            if action == "requeue":
                # Only requeue if we still own the processing entry (avoid races
                # with a concurrent ACK from the active worker).
                removed = int(self.client.lrem(self.processing_key, 1, raw))
                if removed:
                    self.client.lpush(self.queue_key, raw)
                    requeued += 1
                continue

            logger.warning(
                "recover_stale_unknown_action action=%s job_id=%s",
                action,
                payload.get("job_id"),
            )

        if requeued or discarded:
            logger.warning(
                "Recovered stale processing jobs requeued=%s discarded=%s",
                requeued,
                discarded,
            )
        return requeued

    def ping(self) -> bool:
        try:
            return bool(self.client.ping())
        except redis.RedisError:
            return False

    def depth(self) -> int:
        return int(self.client.llen(self.queue_key))

    def processing_depth(self) -> int:
        return int(self.client.llen(self.processing_key))
