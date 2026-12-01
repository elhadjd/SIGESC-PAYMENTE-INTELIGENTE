"""Redis-backed job queue for asynchronous document processing.

Sprint A2.5.3: critical processing→queue transitions use Lua so LREM+LPUSH
cannot lose a message if the process dies between the two commands.
"""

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

# Atomic: remove one matching element from source; if removed, LPUSH identical
# payload onto dest. Returns 1 if moved, 0 if source had no match.
_LUA_ATOMIC_MOVE = """
local removed = redis.call('LREM', KEYS[1], 1, ARGV[1])
if removed > 0 then
  redis.call('LPUSH', KEYS[2], ARGV[1])
  return 1
end
return 0
"""

# Atomic requeue with a (possibly mutated) payload: LREM old, LPUSH new.
_LUA_ATOMIC_REQUEUE = """
local removed = redis.call('LREM', KEYS[1], 1, ARGV[1])
if removed > 0 then
  redis.call('LPUSH', KEYS[2], ARGV[2])
  return 1
end
return 0
"""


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

    Crash recovery is MySQL-authoritative (Sprint A2.5+): ``recover_stale`` never
    drains the entire processing list blindly. Callers classify via ``decide``.
    Moves use Lua (A2.5.3) so recovery cannot drop messages mid-transition.
    """

    def __init__(self, settings: Settings | None = None, client: redis.Redis | None = None) -> None:
        self.settings = settings or get_settings()
        self._client = client
        self.queue_key = self.settings.queue_name
        self.processing_key = f"{self.queue_key}:processing"
        self.reconcile_lock_key = f"{self.queue_key}:reconcile_lock"
        self.recover_lock_key = f"{self.queue_key}:recover_lock"
        self._move_script: Any | None = None
        self._requeue_script: Any | None = None

    @property
    def client(self) -> redis.Redis:
        if self._client is None:
            self._client = redis.Redis.from_url(
                self.settings.redis_url, decode_responses=True
            )
        return self._client

    def _atomic_move(self, *, source: str, dest: str, raw: str) -> bool:
        if self._move_script is None:
            self._move_script = self.client.register_script(_LUA_ATOMIC_MOVE)
        result = self._move_script(keys=[source, dest], args=[raw])
        return int(result or 0) == 1

    def _atomic_requeue_payload(self, *, old_raw: str, new_raw: str) -> bool:
        if self._requeue_script is None:
            self._requeue_script = self.client.register_script(_LUA_ATOMIC_REQUEUE)
        result = self._requeue_script(
            keys=[self.processing_key, self.queue_key],
            args=[old_raw, new_raw],
        )
        return int(result or 0) == 1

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
        """Remove one matching processing entry (single Redis command — atomic)."""
        raw = json.dumps(payload)
        self.client.lrem(self.processing_key, 1, raw)

    def requeue(self, payload: dict[str, Any]) -> bool:
        """Atomically move processing → queue with attempt+1 (Lua)."""
        old_raw = json.dumps(payload)
        new_payload = dict(payload)
        new_payload["attempt"] = int(payload.get("attempt", 0)) + 1
        new_raw = json.dumps(new_payload)
        moved = self._atomic_requeue_payload(old_raw=old_raw, new_raw=new_raw)
        if not moved:
            logger.warning(
                "requeue_missed job_id=%s (already acked or moved)",
                payload.get("job_id"),
            )
        return moved

    def recover_stale(
        self,
        decide: Callable[[dict[str, Any]], str] | None = None,
    ) -> int:
        """Recover abandoned processing messages using MySQL ownership.

        ``decide(payload)`` must return one of:
        - ``leave`` — active lease; leave in processing
        - ``requeue`` — lease expired; atomic move back to main queue
        - ``discard`` — terminal/missing; ACK (remove) without requeue

        Without ``decide``, returns 0 and does not drain the list (safe multi-worker
        default). Requeue uses Lua so crash mid-move cannot drop the message.
        """
        if decide is None:
            logger.info("recover_stale skipped — no ownership classifier provided")
            return 0

        try:
            raw_items = self.client.lrange(self.processing_key, 0, -1)
        except redis.RedisError:
            logger.exception("recover_stale_redis_unavailable")
            return 0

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

            try:
                action = decide(payload)
            except Exception:
                logger.exception(
                    "recover_decide_failed job_id=%s — leave",
                    payload.get("job_id"),
                )
                continue

            if action == "leave":
                continue
            if action == "discard":
                removed = int(self.client.lrem(self.processing_key, 1, raw))
                if removed:
                    discarded += 1
                continue
            if action == "requeue":
                if self._atomic_move(
                    source=self.processing_key, dest=self.queue_key, raw=raw
                ):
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

    def try_acquire_lock(self, lock_key: str, owner: str, *, ttl_seconds: int) -> bool:
        """Best-effort Redis NX lock to avoid stampede across workers."""
        try:
            return bool(
                self.client.set(lock_key, owner, nx=True, ex=max(1, ttl_seconds))
            )
        except redis.RedisError:
            logger.exception("redis_lock_acquire_failed key=%s", lock_key)
            return False

    def release_lock(self, lock_key: str, owner: str) -> None:
        """Release lock only if we still own it (Lua compare-and-del)."""
        script = """
        if redis.call('GET', KEYS[1]) == ARGV[1] then
          return redis.call('DEL', KEYS[1])
        end
        return 0
        """
        try:
            self.client.eval(script, 1, lock_key, owner)
        except redis.RedisError:
            logger.exception("redis_lock_release_failed key=%s", lock_key)

    def list_job_ids(self) -> set[str]:
        """job_id values present in queue or processing (best-effort snapshot)."""
        ids: set[str] = set()
        try:
            for key in (self.queue_key, self.processing_key):
                for raw in self.client.lrange(key, 0, -1):
                    try:
                        data = json.loads(raw)
                    except (TypeError, json.JSONDecodeError):
                        continue
                    job_id = data.get("job_id")
                    if job_id:
                        ids.add(str(job_id))
        except redis.RedisError:
            logger.exception("list_job_ids_redis_unavailable")
            raise
        return ids

    def contains_job(self, job_id: str) -> bool:
        return job_id in self.list_job_ids()

    def ping(self) -> bool:
        try:
            return bool(self.client.ping())
        except redis.RedisError:
            return False

    def depth(self) -> int:
        return int(self.client.llen(self.queue_key))

    def processing_depth(self) -> int:
        return int(self.client.llen(self.processing_key))
