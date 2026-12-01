"""Independent document processing worker.

Run: python -m app.workers.processor

Also ticks the transactional outbox dispatcher so PENDING events reach Redis
without a separate process (Sprint A2.3).

Sprint A2.5: atomic MySQL job claim + MySQL-authoritative recover_stale.
"""

from __future__ import annotations

import signal
import sys
import time
import uuid
from typing import Any

from app.config import get_settings
from app.core.logging import get_logger, setup_logging
from app.database import SessionLocal
from app.models.enums import JobStatus
from app.models.processing_job import ProcessingJob
from app.services.job_claim import (
    ProcessingMessageAction,
    classify_processing_message,
    release_job_lock,
    renew_job_lease,
    try_claim_job,
)
from app.services.outbox_dispatcher import OutboxDispatcher
from app.services.processing import DocumentProcessor
from app.services.queue import DocumentQueue

setup_logging()
logger = get_logger("zpi.worker")

_running = True


def _handle_signal(signum: int, frame: object) -> None:  # noqa: ARG001
    global _running
    logger.info("Received signal %s — shutting down", signum)
    _running = False


def _dispatch_outbox(queue: DocumentQueue, owner: str) -> None:
    db = SessionLocal()
    try:
        stats = OutboxDispatcher(db, queue=queue, owner_id=owner).dispatch_batch()
        if stats.published or stats.retried or stats.failed:
            logger.info(
                "outbox_tick published=%s retried=%s failed=%s claimed=%s",
                stats.published,
                stats.retried,
                stats.failed,
                stats.claimed,
            )
    except Exception:
        logger.exception("outbox_tick_failed")
    finally:
        db.close()


def _make_recover_decide(visibility_timeout_seconds: int):
    def decide(payload: dict[str, Any]) -> str:
        job_id = payload.get("job_id")
        if not job_id:
            return ProcessingMessageAction.DISCARD.value
        db = SessionLocal()
        try:
            action = classify_processing_message(
                db,
                str(job_id),
                visibility_timeout_seconds=visibility_timeout_seconds,
            )
            return action.value
        except Exception:
            logger.exception("recover_classify_failed job_id=%s", job_id)
            # Fail closed: do not steal work on MySQL errors
            return ProcessingMessageAction.LEAVE.value
        finally:
            db.close()

    return decide


def run_worker() -> None:
    settings = get_settings()
    worker_id = f"worker-{uuid.uuid4().hex[:8]}"
    queue = DocumentQueue(settings)
    logger.info("Worker %s starting (queue=%s)", worker_id, settings.queue_name)

    # MySQL-authoritative recovery — never drains active leases (A2.5)
    recovered = queue.recover_stale(
        decide=_make_recover_decide(settings.job_visibility_timeout_seconds)
    )
    logger.info("Recovered %d stale jobs", recovered)

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    last_outbox = 0.0
    while _running:
        # Publish pending outbox events frequently
        now = time.monotonic()
        if now - last_outbox >= settings.outbox_poll_interval_seconds:
            _dispatch_outbox(queue, owner=f"{worker_id}-outbox")
            last_outbox = now

        payload = queue.dequeue(timeout=5)
        if payload is None:
            continue

        job_id = payload.get("job_id")
        document_id = payload.get("document_id")
        message_id = payload.get("message_id")
        logger.info(
            "Picked job %s document=%s message_id=%s",
            job_id,
            document_id,
            message_id,
        )

        if not job_id:
            logger.warning("Payload missing job_id — acking")
            queue.ack(payload)
            continue

        db = SessionLocal()
        try:
            job = db.get(ProcessingJob, job_id)
            if job is None:
                logger.warning("Job %s missing — acking", job_id)
                queue.ack(payload)
                continue

            # Fast-path: terminal jobs never re-enter OCR
            if job.status in (JobStatus.SUCCEEDED.value, JobStatus.DEAD.value):
                logger.info(
                    "Duplicate delivery for terminal job %s status=%s — ack",
                    job_id,
                    job.status,
                )
                queue.ack(payload)
                continue

            claimed = try_claim_job(
                db,
                str(job_id),
                worker_id,
                visibility_timeout_seconds=settings.job_visibility_timeout_seconds,
            )
            if claimed is None:
                # Another worker holds a fresh lease, or job not claimable —
                # ACK this delivery so we do not leave a stuck processing entry
                # and do not steal work.
                logger.info(
                    "Claim lost for job %s — ack duplicate/contended delivery",
                    job_id,
                )
                queue.ack(payload)
                continue

            if not renew_job_lease(db, claimed.id, worker_id):
                logger.warning("Lost lease before process job=%s — ack", job_id)
                queue.ack(payload)
                continue

            processor = DocumentProcessor(db)
            processor.process(claimed)
            queue.ack(payload)
        except Exception as exc:
            logger.exception("Job %s failed: %s", job_id, exc)
            db.rollback()
            db2 = SessionLocal()
            try:
                job = db2.get(ProcessingJob, job_id)
                if job and job.attempt < job.max_attempts and job.status != JobStatus.DEAD.value:
                    # Ensure another worker can claim after visibility/backoff
                    if job.status == JobStatus.RUNNING.value:
                        # process() may have rolled back before setting RETRYING
                        job.status = JobStatus.RETRYING.value
                        db2.commit()
                    release_job_lock(db2, str(job_id), worker_id=worker_id)
                    time.sleep(settings.job_retry_backoff_seconds)
                    queue.requeue(payload)
                else:
                    if job is not None:
                        release_job_lock(db2, str(job_id), worker_id=worker_id)
                    queue.ack(payload)
            finally:
                db2.close()
        finally:
            db.close()

    logger.info("Worker %s stopped", worker_id)


if __name__ == "__main__":
    try:
        run_worker()
    except Exception:
        logger.exception("Worker crashed")
        sys.exit(1)
