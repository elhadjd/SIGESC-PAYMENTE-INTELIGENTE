"""Independent document processing worker.

Run: python -m app.workers.processor

Also ticks the transactional outbox dispatcher so PENDING events reach Redis
without a separate process (Sprint A2.3).

Sprint A2.5 / A2.5.2: atomic MySQL claim, lease_token fencing, heartbeat renew.
Sprint A2.5.3: Lua-atomic recover/requeue, periodic recover + queue reconcile.
"""

from __future__ import annotations

import signal
import sys
import threading
import time
import uuid
from typing import Any

from app.config import get_settings
from app.core.logging import get_logger, setup_logging
from app.database import SessionLocal
from app.models.enums import JobStatus
from app.models.processing_job import ProcessingJob
from app.services.job_claim import (
    OwnershipLostError,
    ProcessingMessageAction,
    classify_processing_message,
    release_job_lock,
    renew_job_lease,
    try_claim_job,
)
from app.services.lease_heartbeat import LeaseHeartbeat
from app.services.outbox_dispatcher import OutboxDispatcher
from app.services.processing import DocumentProcessor
from app.services.queue import DocumentQueue
from app.services.queue_reconciler import QueueReconciler

setup_logging()
logger = get_logger("zpi.worker")

_running = True
_shutdown = threading.Event()


def _handle_signal(signum: int, frame: object) -> None:  # noqa: ARG001
    global _running
    logger.info("Received signal %s — shutting down", signum)
    _running = False
    _shutdown.set()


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


def _run_recover(
    queue: DocumentQueue,
    *,
    worker_id: str,
    visibility: int,
    lock_ttl: int,
) -> int:
    """Periodic/startup recover with Redis NX lock (multi-worker safe)."""
    owner = f"{worker_id}-recover"
    if not queue.try_acquire_lock(
        queue.recover_lock_key, owner, ttl_seconds=lock_ttl
    ):
        return 0
    try:
        return queue.recover_stale(decide=_make_recover_decide(visibility))
    except Exception:
        logger.exception("periodic_recover_failed")
        return 0
    finally:
        queue.release_lock(queue.recover_lock_key, owner)


def _run_reconcile(queue: DocumentQueue, *, worker_id: str) -> None:
    db = SessionLocal()
    try:
        stats = QueueReconciler(
            db, queue, owner_id=f"{worker_id}-reconcile"
        ).reconcile_batch()
        if stats.republished:
            logger.info(
                "reconcile_tick republished=%s scanned=%s",
                stats.republished,
                stats.scanned,
            )
    except Exception:
        logger.exception("periodic_reconcile_failed")
    finally:
        db.close()


def run_worker() -> None:
    settings = get_settings()
    worker_id = f"worker-{uuid.uuid4().hex[:8]}"
    queue = DocumentQueue(settings)
    heartbeat_interval = float(settings.job_lease_heartbeat_seconds)
    visibility = int(settings.job_visibility_timeout_seconds)
    recover_interval = float(settings.job_recover_interval_seconds)
    reconcile_interval = float(settings.job_reconcile_interval_seconds)
    if heartbeat_interval >= visibility:
        raise RuntimeError(
            "job_lease_heartbeat_seconds must be < job_visibility_timeout_seconds"
        )

    logger.info(
        "Worker %s starting (queue=%s heartbeat=%ss visibility=%ss "
        "recover=%ss reconcile=%ss)",
        worker_id,
        settings.queue_name,
        heartbeat_interval,
        visibility,
        recover_interval,
        reconcile_interval,
    )

    recovered = _run_recover(
        queue,
        worker_id=worker_id,
        visibility=visibility,
        lock_ttl=max(5, int(recover_interval)),
    )
    logger.info("Recovered %d stale jobs", recovered)

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    last_outbox = 0.0
    last_recover = time.monotonic()
    last_reconcile = time.monotonic()
    while _running and not _shutdown.is_set():
        now = time.monotonic()
        if now - last_outbox >= settings.outbox_poll_interval_seconds:
            _dispatch_outbox(queue, owner=f"{worker_id}-outbox")
            last_outbox = now

        if now - last_recover >= recover_interval:
            n = _run_recover(
                queue,
                worker_id=worker_id,
                visibility=visibility,
                lock_ttl=max(5, int(recover_interval)),
            )
            if n:
                logger.info("periodic_recover requeued=%s", n)
            last_recover = now

        if now - last_reconcile >= reconcile_interval:
            _run_reconcile(queue, worker_id=worker_id)
            last_reconcile = now

        if _shutdown.is_set():
            break

        payload = queue.dequeue(timeout=5)
        if payload is None:
            continue

        if _shutdown.is_set():
            # Stop accepting work: put message back without claiming
            queue.requeue(payload)
            break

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
        heartbeat: LeaseHeartbeat | None = None
        ownership = None
        try:
            job = db.get(ProcessingJob, job_id)
            if job is None:
                logger.warning("Job %s missing — acking", job_id)
                queue.ack(payload)
                continue

            if job.status in (JobStatus.SUCCEEDED.value, JobStatus.DEAD.value):
                logger.info(
                    "Duplicate delivery for terminal job %s status=%s — ack",
                    job_id,
                    job.status,
                )
                queue.ack(payload)
                continue

            claim = try_claim_job(
                db,
                str(job_id),
                worker_id,
                visibility_timeout_seconds=visibility,
            )
            if claim is None:
                logger.info(
                    "Claim lost for job %s — ack duplicate/contended delivery",
                    job_id,
                )
                queue.ack(payload)
                continue

            ownership = claim.ownership
            if not renew_job_lease(
                db,
                ownership.job_id,
                ownership.worker_id,
                lease_token=ownership.lease_token,
            ):
                logger.warning("Lost lease before process job=%s — ack", job_id)
                queue.ack(payload)
                continue

            heartbeat = LeaseHeartbeat(
                ownership,
                interval_seconds=heartbeat_interval,
                session_factory=SessionLocal,
                cancelled=_shutdown,
            )
            heartbeat.start()

            processor = DocumentProcessor(db)
            processor.process(
                claim.job,
                ownership=ownership,
                lost_check=heartbeat.should_abort,
            )
            queue.ack(payload)
        except OwnershipLostError as exc:
            logger.warning("Ownership lost job=%s: %s — ack", job_id, exc)
            # Do not release — another worker may own the lease
            queue.ack(payload)
        except Exception as exc:
            logger.exception("Job %s failed: %s", job_id, exc)
            db.rollback()
            db2 = SessionLocal()
            try:
                job = db2.get(ProcessingJob, job_id)
                if (
                    job
                    and ownership is not None
                    and job.attempt < job.max_attempts
                    and job.status != JobStatus.DEAD.value
                ):
                    if job.status == JobStatus.RUNNING.value:
                        release_job_lock(
                            db2,
                            ownership.job_id,
                            ownership.worker_id,
                            lease_token=ownership.lease_token,
                        )
                    time.sleep(settings.job_retry_backoff_seconds)
                    db2.expire_all()
                    job2 = db2.get(ProcessingJob, job_id)
                    if job2 and job2.status == JobStatus.RETRYING.value:
                        queue.requeue(payload)
                    else:
                        queue.ack(payload)
                else:
                    if ownership is not None:
                        release_job_lock(
                            db2,
                            ownership.job_id,
                            ownership.worker_id,
                            lease_token=ownership.lease_token,
                        )
                    queue.ack(payload)
            finally:
                db2.close()
        finally:
            if heartbeat is not None:
                heartbeat.stop()
            db.close()

    logger.info("Worker %s stopped", worker_id)


if __name__ == "__main__":
    try:
        run_worker()
    except Exception:
        logger.exception("Worker crashed")
        sys.exit(1)
