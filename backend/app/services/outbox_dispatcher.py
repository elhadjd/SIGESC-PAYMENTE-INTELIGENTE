"""Transactional outbox dispatcher — publish MySQL events to Redis (Sprint A2.3)."""

from __future__ import annotations

import json
import uuid
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import or_
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.core.logging import get_logger
from app.models.mixins import utcnow
from app.models.outbox import OutboxEvent, OutboxStatus
from app.models.processing_job import ProcessingJob
from app.services.queue import DocumentQueue, QueueMessage

logger = get_logger(__name__)


@dataclass
class DispatcherStats:
    claimed: int = 0
    published: int = 0
    retried: int = 0
    failed: int = 0
    lease_reclaimed: int = 0
    duplicates_seen: int = 0
    pending: int = 0
    oldest_pending_age_seconds: float | None = None
    errors: list[str] = field(default_factory=list)


class OutboxDispatcher:
    """
    Claims PENDING/expired-lease outbox rows, publishes to the existing Redis
    queue (same message contract), then marks PUBLISHED.

    Safe under concurrent dispatchers via FOR UPDATE SKIP LOCKED + leases.
    """

    def __init__(
        self,
        db: Session,
        queue: DocumentQueue | None = None,
        settings: Settings | None = None,
        owner_id: str | None = None,
    ) -> None:
        self.db = db
        self.queue = queue or DocumentQueue()
        self.settings = settings or get_settings()
        self.owner_id = owner_id or f"dispatcher-{uuid.uuid4().hex[:8]}"

    def stats_snapshot(self) -> DispatcherStats:
        stats = DispatcherStats()
        now = utcnow()
        pending = (
            self.db.query(OutboxEvent)
            .filter(OutboxEvent.status.in_([OutboxStatus.PENDING, OutboxStatus.PUBLISHING]))
            .all()
        )
        stats.pending = len(pending)
        ages = []
        for ev in pending:
            if ev.created_at:
                ages.append((now - ev.created_at).total_seconds())
        if ages:
            stats.oldest_pending_age_seconds = max(ages)
        return stats

    def dispatch_batch(self, limit: int | None = None) -> DispatcherStats:
        stats = DispatcherStats()
        batch = limit or self.settings.outbox_batch_size
        now = utcnow()

        try:
            events = self._claim_events(now, batch)
        except SQLAlchemyError as exc:
            self.db.rollback()
            stats.errors.append(type(exc).__name__)
            logger.warning("outbox_claim_failed error_type=%s", type(exc).__name__)
            return stats

        stats.claimed = len(events)
        for event in events:
            if event.lease_expires_at and event.lease_expires_at < now and event.attempts > 0:
                stats.lease_reclaimed += 1
            try:
                self._publish_one(event, stats)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "outbox_publish_failed event=%s error_type=%s",
                    event.id,
                    type(exc).__name__,
                )
                self._schedule_retry(event, error=type(exc).__name__, stats=stats)
        return stats

    def publish_event_id(self, event_id: str) -> bool:
        """Best-effort immediate publish after intake commit (same Redis contract)."""
        event = self.db.get(OutboxEvent, event_id)
        if event is None:
            return False
        if event.status == OutboxStatus.PUBLISHED:
            return True
        now = utcnow()
        if not self._try_claim_single(event, now):
            return event.status == OutboxStatus.PUBLISHED
        stats = DispatcherStats()
        try:
            self._publish_one(event, stats)
            return True
        except Exception as exc:  # noqa: BLE001
            self._schedule_retry(event, error=type(exc).__name__, stats=stats)
            return False

    def _claim_events(self, now: datetime, limit: int) -> list[OutboxEvent]:
        q = (
            self.db.query(OutboxEvent)
            .filter(
                or_(
                    OutboxEvent.status == OutboxStatus.PENDING,
                    OutboxEvent.status == OutboxStatus.PUBLISHING,
                ),
                OutboxEvent.next_attempt_at <= now,
                or_(
                    OutboxEvent.lease_expires_at.is_(None),
                    OutboxEvent.lease_expires_at < now,
                ),
            )
            .order_by(OutboxEvent.created_at.asc())
            .limit(limit)
        )
        # MySQL 8 / PostgreSQL: skip locked rows held by other dispatchers
        try:
            events = q.with_for_update(skip_locked=True).all()
        except SQLAlchemyError:
            # SQLite tests: no SKIP LOCKED — plain lock / no-op
            self.db.rollback()
            events = (
                self.db.query(OutboxEvent)
                .filter(
                    or_(
                        OutboxEvent.status == OutboxStatus.PENDING,
                        OutboxEvent.status == OutboxStatus.PUBLISHING,
                    ),
                    OutboxEvent.next_attempt_at <= now,
                    or_(
                        OutboxEvent.lease_expires_at.is_(None),
                        OutboxEvent.lease_expires_at < now,
                    ),
                )
                .order_by(OutboxEvent.created_at.asc())
                .limit(limit)
                .all()
            )

        lease_until = now + timedelta(seconds=self.settings.outbox_lease_seconds)
        for ev in events:
            ev.status = OutboxStatus.PUBLISHING
            ev.lease_owner = self.owner_id
            ev.lease_expires_at = lease_until
        self.db.commit()
        return events

    def _try_claim_single(self, event: OutboxEvent, now: datetime) -> bool:
        if event.status == OutboxStatus.PUBLISHED:
            return False
        if (
            event.lease_expires_at
            and event.lease_expires_at >= now
            and event.lease_owner
            and event.lease_owner != self.owner_id
        ):
            return False
        event.status = OutboxStatus.PUBLISHING
        event.lease_owner = self.owner_id
        event.lease_expires_at = now + timedelta(seconds=self.settings.outbox_lease_seconds)
        event.next_attempt_at = now
        self.db.commit()
        return True

    def _publish_one(self, event: OutboxEvent, stats: DispatcherStats) -> None:
        payload = json.loads(event.payload_json)
        message = QueueMessage(
            job_id=payload["job_id"],
            document_id=payload["document_id"],
            tenant_id=payload["tenant_id"],
            attempt=int(payload.get("attempt", 0)),
        )
        # Stable message_id = outbox event id (idempotent identity across retries)
        message_id = self.queue.enqueue_with_id(message, message_id=event.id)

        event.status = OutboxStatus.PUBLISHED
        event.published_at = utcnow()
        event.lease_owner = None
        event.lease_expires_at = None
        event.last_error = None
        event.attempts += 1

        job = self.db.get(ProcessingJob, event.job_id)
        if job is not None and not job.queue_message_id:
            job.queue_message_id = message_id

        self.db.commit()
        stats.published += 1
        logger.info(
            "outbox_published event=%s job=%s document=%s",
            event.id,
            event.job_id,
            event.document_id,
        )

    def _schedule_retry(self, event: OutboxEvent, *, error: str, stats: DispatcherStats) -> None:
        with suppress(SQLAlchemyError):
            self.db.rollback()
        ev = self.db.get(OutboxEvent, event.id)
        if ev is None:
            return
        ev.attempts += 1
        ev.last_error = error[:500]
        ev.lease_owner = None
        ev.lease_expires_at = None
        if ev.attempts >= ev.max_attempts:
            ev.status = OutboxStatus.FAILED
            stats.failed += 1
        else:
            ev.status = OutboxStatus.PENDING
            backoff = min(
                self.settings.outbox_backoff_max_seconds,
                self.settings.outbox_backoff_base_seconds * (2 ** max(ev.attempts - 1, 0)),
            )
            ev.next_attempt_at = utcnow() + timedelta(seconds=backoff)
            stats.retried += 1
        self.db.commit()
