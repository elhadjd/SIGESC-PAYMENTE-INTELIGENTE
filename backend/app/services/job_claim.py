"""Atomic ProcessingJob claim and lease helpers (Sprint A2.5).

MySQL is the authority for job ownership. Redis remains an at-least-once
delivery bus; workers must claim via a compare-and-set UPDATE before OCR.
"""

from __future__ import annotations

from datetime import timedelta
from enum import StrEnum

from sqlalchemy import text, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.models.enums import JobStatus
from app.models.mixins import utcnow
from app.models.processing_job import ProcessingJob

logger = get_logger(__name__)

_CLAIMABLE_FRESH = (JobStatus.PENDING.value, JobStatus.RETRYING.value)
_TERMINAL = (JobStatus.SUCCEEDED.value, JobStatus.DEAD.value)


class ProcessingMessageAction(StrEnum):
    """What recover_stale should do with a Redis processing-list entry."""

    LEAVE = "leave"  # active MySQL lease — do not touch
    REQUEUE = "requeue"  # lease expired / unlocked — safe to redeliver
    DISCARD = "discard"  # terminal or missing — ACK without requeue


def lease_deadline(visibility_timeout_seconds: int):
    return utcnow() - timedelta(seconds=visibility_timeout_seconds)


def try_claim_job(
    db: Session,
    job_id: str,
    worker_id: str,
    *,
    visibility_timeout_seconds: int,
) -> ProcessingJob | None:
    """Atomically claim a job for ``worker_id``.

    Uses a single ``UPDATE … WHERE`` so only one concurrent caller can win
    (``rowcount == 1``). Never steals a fresh lock held by another worker.

    Claimable when:
    - status is PENDING/RETRYING and lock is absent or expired; or
    - status is RUNNING and the existing lock has expired (abandoned worker).

    On success: status→RUNNING, locked_by/locked_at set, attempt incremented
    only when transitioning from PENDING/RETRYING.

    Note: assignment order matters on MySQL (left-to-right). ``attempt`` /
    ``started_at`` adjustments must run *before* ``status`` is overwritten.
    """
    now = utcnow()
    deadline = lease_deadline(visibility_timeout_seconds)

    # Dialect-portable enough for MySQL 8.4; IF/IFNULL are MySQL builtins.
    # SQLite tests that need claim should use MySQL — A2.5 mandates real MySQL.
    result = db.execute(
        text(
            """
            UPDATE processing_jobs
            SET
                attempt = attempt + CASE
                    WHEN status IN ('PENDING', 'RETRYING') THEN 1
                    ELSE 0
                END,
                started_at = CASE
                    WHEN started_at IS NULL THEN :now
                    ELSE started_at
                END,
                status = 'RUNNING',
                locked_by = :worker_id,
                locked_at = :now,
                updated_at = :now,
                last_error = NULL
            WHERE id = :job_id
              AND (
                    (
                        status IN ('PENDING', 'RETRYING')
                        AND (locked_at IS NULL OR locked_at < :deadline)
                    )
                    OR (
                        status = 'RUNNING'
                        AND locked_at IS NOT NULL
                        AND locked_at < :deadline
                    )
              )
            """
        ),
        {
            "job_id": job_id,
            "worker_id": worker_id,
            "now": now,
            "deadline": deadline,
        },
    )
    rowcount = int(result.rowcount or 0) if isinstance(result, CursorResult) else 0
    if rowcount != 1:
        db.rollback()
        logger.info(
            "job_claim_missed job_id=%s worker=%s rowcount=%s",
            job_id,
            worker_id,
            rowcount,
        )
        return None

    db.commit()
    # Avoid returning a stale identity-map instance (expire_on_commit=False sessions)
    db.expire_all()
    job = db.get(ProcessingJob, job_id)
    if job is None:
        return None
    logger.info(
        "job_claimed job_id=%s worker=%s attempt=%s",
        job.id,
        worker_id,
        job.attempt,
    )
    return job


def renew_job_lease(
    db: Session,
    job_id: str,
    worker_id: str,
) -> bool:
    """Extend ``locked_at`` for the owning worker. Returns False if lost."""
    now = utcnow()
    result = db.execute(
        update(ProcessingJob)
        .where(
            ProcessingJob.id == job_id,
            ProcessingJob.locked_by == worker_id,
            ProcessingJob.status == JobStatus.RUNNING.value,
        )
        .values(locked_at=now, updated_at=now)
    )
    rowcount = int(result.rowcount or 0) if isinstance(result, CursorResult) else 0
    if rowcount != 1:
        db.rollback()
        return False
    db.commit()
    return True


def release_job_lock(db: Session, job_id: str, worker_id: str | None = None) -> None:
    """Clear lock fields (e.g. before requeue after handled failure)."""
    now = utcnow()
    clauses = [ProcessingJob.id == job_id]
    if worker_id is not None:
        clauses.append(ProcessingJob.locked_by == worker_id)
    db.execute(
        update(ProcessingJob)
        .where(*clauses)
        .values(locked_by=None, locked_at=None, updated_at=now)
    )
    db.commit()


def classify_processing_message(
    db: Session,
    job_id: str,
    *,
    visibility_timeout_seconds: int,
) -> ProcessingMessageAction:
    """Decide recover_stale action using MySQL as ownership authority."""
    job = db.get(ProcessingJob, job_id)
    if job is None:
        return ProcessingMessageAction.DISCARD
    if job.status in _TERMINAL:
        return ProcessingMessageAction.DISCARD

    deadline = lease_deadline(visibility_timeout_seconds)
    if job.locked_at is not None and job.locked_at >= deadline and job.locked_by:
        return ProcessingMessageAction.LEAVE

    if job.status in (*_CLAIMABLE_FRESH, JobStatus.RUNNING.value, JobStatus.FAILED.value):
        return ProcessingMessageAction.REQUEUE

    return ProcessingMessageAction.LEAVE
