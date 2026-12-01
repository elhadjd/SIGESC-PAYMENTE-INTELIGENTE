"""MySQL → Redis queue reconciliation (Sprint A2.5.3).

Finds recoverable ProcessingJobs that have no corresponding Redis message
(even when OutboxEvent is already PUBLISHED) and re-enqueues them safely.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import timedelta

import redis
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.core.logging import get_logger
from app.models.enums import JobStatus
from app.models.mixins import utcnow
from app.models.outbox import OutboxEvent, OutboxStatus
from app.models.processing_job import ProcessingJob
from app.services.job_claim import lease_deadline
from app.services.queue import DocumentQueue, QueueMessage

logger = get_logger(__name__)

_RECOVERABLE_UNLOCKED = (JobStatus.PENDING.value, JobStatus.RETRYING.value)


@dataclass
class ReconcileStats:
    scanned: int = 0
    republished: int = 0
    skipped_present: int = 0
    skipped_leased: int = 0
    skipped_terminal: int = 0
    skipped_mysql_error: int = 0
    skipped_redis_error: int = 0


class QueueReconciler:
    """Republish missing Redis messages for recoverable MySQL jobs."""

    def __init__(
        self,
        db: Session,
        queue: DocumentQueue,
        *,
        settings: Settings | None = None,
        owner_id: str = "reconciler",
    ) -> None:
        self.db = db
        self.queue = queue
        self.settings = settings or get_settings()
        self.owner_id = owner_id

    def reconcile_batch(self) -> ReconcileStats:
        stats = ReconcileStats()
        if not self.queue.ping():
            stats.skipped_redis_error += 1
            logger.warning("queue_reconcile_redis_down")
            return stats

        ttl = int(self.settings.job_reconcile_lock_seconds)
        if not self.queue.try_acquire_lock(
            self.queue.reconcile_lock_key, self.owner_id, ttl_seconds=ttl
        ):
            logger.info("queue_reconcile_skipped — lock held")
            return stats

        try:
            try:
                present = self.queue.list_job_ids()
            except redis.RedisError:
                stats.skipped_redis_error += 1
                return stats

            try:
                candidates = self._load_candidates()
            except Exception:
                logger.exception("queue_reconcile_mysql_failed")
                stats.skipped_mysql_error += 1
                return stats

            visibility = int(self.settings.job_visibility_timeout_seconds)
            deadline = lease_deadline(visibility)
            limit = int(self.settings.job_reconcile_batch_size)

            for job in candidates:
                stats.scanned += 1
                if stats.republished >= limit:
                    break

                if job.status in (JobStatus.SUCCEEDED.value, JobStatus.DEAD.value):
                    stats.skipped_terminal += 1
                    continue

                if self._has_active_lease(job, deadline):
                    stats.skipped_leased += 1
                    continue

                if job.id in present:
                    stats.skipped_present += 1
                    continue

                # Double-check Redis right before publish (TOCTOU shrink)
                try:
                    if self.queue.contains_job(job.id):
                        stats.skipped_present += 1
                        present.add(job.id)
                        continue
                except redis.RedisError:
                    stats.skipped_redis_error += 1
                    break

                message_id = self._stable_message_id(job)
                message = QueueMessage(
                    job_id=job.id,
                    document_id=job.document_id,
                    tenant_id=job.tenant_id,
                    attempt=int(job.attempt or 0),
                )
                try:
                    self.queue.enqueue_with_id(message, message_id=message_id)
                except redis.RedisError:
                    logger.exception(
                        "queue_reconcile_enqueue_failed job_id=%s", job.id
                    )
                    stats.skipped_redis_error += 1
                    break

                if not job.queue_message_id:
                    job.queue_message_id = message_id
                    try:
                        self.db.commit()
                    except Exception:
                        self.db.rollback()
                        logger.exception(
                            "queue_reconcile_persist_message_id_failed job_id=%s",
                            job.id,
                        )

                present.add(job.id)
                stats.republished += 1
                logger.warning(
                    "queue_reconcile_republished job_id=%s status=%s message_id=%s",
                    job.id,
                    job.status,
                    message_id,
                )
        finally:
            self.queue.release_lock(self.queue.reconcile_lock_key, self.owner_id)

        if stats.republished or stats.skipped_redis_error or stats.skipped_mysql_error:
            logger.info(
                "queue_reconcile scanned=%s republished=%s present=%s leased=%s "
                "terminal=%s redis_err=%s mysql_err=%s",
                stats.scanned,
                stats.republished,
                stats.skipped_present,
                stats.skipped_leased,
                stats.skipped_terminal,
                stats.skipped_redis_error,
                stats.skipped_mysql_error,
            )
        return stats

    def _load_candidates(self) -> list[ProcessingJob]:
        """PENDING/RETRYING always; RUNNING only when lease may be expired."""
        now = utcnow()
        visibility = int(self.settings.job_visibility_timeout_seconds)
        deadline = now - timedelta(seconds=visibility)
        limit = int(self.settings.job_reconcile_batch_size) * 3

        unlocked = (
            self.db.query(ProcessingJob)
            .filter(ProcessingJob.status.in_(_RECOVERABLE_UNLOCKED))
            .order_by(ProcessingJob.updated_at.asc())
            .limit(limit)
            .all()
        )
        abandoned_running = (
            self.db.query(ProcessingJob)
            .filter(
                ProcessingJob.status == JobStatus.RUNNING.value,
                ProcessingJob.locked_at.is_not(None),
                ProcessingJob.locked_at < deadline,
            )
            .order_by(ProcessingJob.locked_at.asc())
            .limit(limit)
            .all()
        )
        # Also RUNNING with null locked_at (inconsistent) — treat as recoverable
        running_unlocked = (
            self.db.query(ProcessingJob)
            .filter(
                ProcessingJob.status == JobStatus.RUNNING.value,
                ProcessingJob.locked_at.is_(None),
            )
            .order_by(ProcessingJob.updated_at.asc())
            .limit(limit)
            .all()
        )
        seen: set[str] = set()
        out: list[ProcessingJob] = []
        for job in (*unlocked, *abandoned_running, *running_unlocked):
            if job.id in seen:
                continue
            seen.add(job.id)
            out.append(job)
        return out

    @staticmethod
    def _has_active_lease(job: ProcessingJob, deadline) -> bool:
        return bool(
            job.locked_at is not None
            and job.locked_at >= deadline
            and job.locked_by
        )

    def _stable_message_id(self, job: ProcessingJob) -> str:
        if job.queue_message_id:
            return job.queue_message_id
        event = (
            self.db.query(OutboxEvent)
            .filter(OutboxEvent.job_id == job.id)
            .order_by(OutboxEvent.created_at.asc())
            .first()
        )
        # Prefer outbox id even when PUBLISHED — Redis may have lost the msg
        if event is not None and event.status in (
            OutboxStatus.PUBLISHED,
            OutboxStatus.PENDING,
            OutboxStatus.PUBLISHING,
            OutboxStatus.FAILED,
        ):
            return event.id
        return str(uuid.uuid4())
