"""Independent document processing worker.

Run: python -m app.workers.processor

Also ticks the transactional outbox dispatcher so PENDING events reach Redis
without a separate process (Sprint A2.3).
"""

from __future__ import annotations

import signal
import sys
import time
import uuid

from app.config import get_settings
from app.core.logging import get_logger, setup_logging
from app.database import SessionLocal
from app.models.enums import JobStatus
from app.models.processing_job import ProcessingJob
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


def run_worker() -> None:
    settings = get_settings()
    worker_id = f"worker-{uuid.uuid4().hex[:8]}"
    queue = DocumentQueue(settings)
    logger.info("Worker %s starting (queue=%s)", worker_id, settings.queue_name)

    # Recover interrupted jobs from previous crash (existing mechanism retained)
    recovered = queue.recover_stale()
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

        db = SessionLocal()
        try:
            job = db.get(ProcessingJob, job_id)
            if job is None:
                logger.warning("Job %s missing — acking", job_id)
                queue.ack(payload)
                continue

            # Idempotent skip if already succeeded (duplicate outbox publish)
            if job.status == JobStatus.SUCCEEDED.value:
                logger.info("Duplicate delivery for succeeded job %s — ack", job_id)
                queue.ack(payload)
                continue

            job.locked_by = worker_id
            from datetime import UTC, datetime

            job.locked_at = datetime.now(UTC).replace(tzinfo=None)
            db.commit()

            processor = DocumentProcessor(db)
            processor.process(job)
            queue.ack(payload)
        except Exception as exc:
            logger.exception("Job %s failed: %s", job_id, exc)
            db.rollback()
            db2 = SessionLocal()
            try:
                job = db2.get(ProcessingJob, job_id)
                if job and job.attempt < job.max_attempts and job.status != JobStatus.DEAD.value:
                    time.sleep(settings.job_retry_backoff_seconds)
                    queue.requeue(payload)
                else:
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
