"""Atomic ProcessingJob claim, lease heartbeat fencing, and CAS finalize (A2.5 / A2.5.2).

MySQL is the authority for job ownership. Each successful claim issues a unique
``lease_token``. Renew / release / success / failure paths must match that token
so a previous owner cannot mutate the job after another worker has claimed it.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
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


class OwnershipLostError(RuntimeError):
    """Raised when the worker no longer owns the job lease."""


class ProcessingMessageAction(StrEnum):
    """What recover_stale should do with a Redis processing-list entry."""

    LEAVE = "leave"
    REQUEUE = "requeue"
    DISCARD = "discard"


@dataclass(frozen=True, slots=True)
class JobOwnership:
    """Unequivocal lease identity for one successful claim."""

    job_id: str
    worker_id: str
    lease_token: str


@dataclass(slots=True)
class ClaimResult:
    job: ProcessingJob
    ownership: JobOwnership


def lease_deadline(visibility_timeout_seconds: int):
    return utcnow() - timedelta(seconds=visibility_timeout_seconds)


def new_lease_token() -> str:
    return str(uuid.uuid4())


def try_claim_job(
    db: Session,
    job_id: str,
    worker_id: str,
    *,
    visibility_timeout_seconds: int,
) -> ClaimResult | None:
    """Atomically claim a job and issue a fresh ``lease_token``.

    Uses a single ``UPDATE … WHERE`` (``rowcount == 1``). Never steals a fresh
    lock held by another worker. A later claim invalidates the previous token.
    """
    now = utcnow()
    deadline = lease_deadline(visibility_timeout_seconds)
    token = new_lease_token()

    # Assignment order matters on MySQL (left-to-right): bump attempt before
    # overwriting status.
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
                lease_token = :lease_token,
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
            "lease_token": token,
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
    db.expire_all()
    job = db.get(ProcessingJob, job_id)
    if job is None or job.lease_token != token:
        return None
    ownership = JobOwnership(job_id=job.id, worker_id=worker_id, lease_token=token)
    logger.info(
        "job_claimed job_id=%s worker=%s attempt=%s lease_prefix=%s",
        job.id,
        worker_id,
        job.attempt,
        token[:8],
    )
    return ClaimResult(job=job, ownership=ownership)


def renew_job_lease(
    db: Session,
    job_id: str,
    worker_id: str,
    *,
    lease_token: str,
) -> bool:
    """Extend ``locked_at`` only when worker + token still own a RUNNING job."""
    now = utcnow()
    result = db.execute(
        update(ProcessingJob)
        .where(
            ProcessingJob.id == job_id,
            ProcessingJob.locked_by == worker_id,
            ProcessingJob.lease_token == lease_token,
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


def release_job_lock(
    db: Session,
    job_id: str,
    worker_id: str,
    *,
    lease_token: str,
) -> bool:
    """Clear lock fields only if this ownership still holds. Never clears others."""
    now = utcnow()
    result = db.execute(
        update(ProcessingJob)
        .where(
            ProcessingJob.id == job_id,
            ProcessingJob.locked_by == worker_id,
            ProcessingJob.lease_token == lease_token,
        )
        .values(
            locked_by=None,
            locked_at=None,
            lease_token=None,
            updated_at=now,
        )
    )
    rowcount = int(result.rowcount or 0) if isinstance(result, CursorResult) else 0
    if rowcount != 1:
        db.rollback()
        logger.info(
            "job_release_skipped job_id=%s worker=%s (not owner)",
            job_id,
            worker_id,
        )
        return False
    db.commit()
    return True


def cas_mark_succeeded(
    db: Session,
    ownership: JobOwnership,
) -> bool:
    """Atomic finalize to SUCCEEDED + clear lock; same TX as caller commits."""
    now = utcnow()
    result = db.execute(
        text(
            """
            UPDATE processing_jobs
            SET
                status = 'SUCCEEDED',
                finished_at = :now,
                last_error = NULL,
                locked_by = NULL,
                locked_at = NULL,
                lease_token = NULL,
                updated_at = :now
            WHERE id = :job_id
              AND locked_by = :worker_id
              AND lease_token = :lease_token
              AND status = 'RUNNING'
            """
        ),
        {
            "job_id": ownership.job_id,
            "worker_id": ownership.worker_id,
            "lease_token": ownership.lease_token,
            "now": now,
        },
    )
    rowcount = int(result.rowcount or 0) if isinstance(result, CursorResult) else 0
    return rowcount == 1


def cas_mark_failure(
    db: Session,
    ownership: JobOwnership,
    *,
    dead: bool,
    last_error: str,
) -> bool:
    """Atomic failure/retry transition + clear lock; same TX as caller commits."""
    now = utcnow()
    new_status = JobStatus.DEAD.value if dead else JobStatus.RETRYING.value
    result = db.execute(
        text(
            """
            UPDATE processing_jobs
            SET
                status = :new_status,
                finished_at = :now,
                last_error = :last_error,
                locked_by = NULL,
                locked_at = NULL,
                lease_token = NULL,
                updated_at = :now
            WHERE id = :job_id
              AND locked_by = :worker_id
              AND lease_token = :lease_token
              AND status = 'RUNNING'
            """
        ),
        {
            "job_id": ownership.job_id,
            "worker_id": ownership.worker_id,
            "lease_token": ownership.lease_token,
            "now": now,
            "new_status": new_status,
            "last_error": last_error[:2000],
        },
    )
    rowcount = int(result.rowcount or 0) if isinstance(result, CursorResult) else 0
    return rowcount == 1


def verify_ownership_row(
    db: Session,
    ownership: JobOwnership,
) -> bool:
    """Read-only check that the current row still matches ownership."""
    job = db.get(ProcessingJob, ownership.job_id)
    if job is None:
        return False
    return (
        job.status == JobStatus.RUNNING.value
        and job.locked_by == ownership.worker_id
        and job.lease_token == ownership.lease_token
    )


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
