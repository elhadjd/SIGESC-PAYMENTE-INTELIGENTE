"""Sprint A2.5.3 — Lua atomic recovery, periodic reconcile (MySQL 8.4 + Redis).

Requires real Redis on :6380 and MySQL on :3307. Not substituted by fakeredis.
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import timedelta
from typing import Any
from unittest.mock import patch

import pytest
import redis
from app.core.security import generate_api_key, hash_password
from app.database import Base
from app.models.application import ApiCredential, Application
from app.models.document import Document
from app.models.enums import (
    ApplicationStatus,
    CredentialStatus,
    DocumentStatus,
    JobStatus,
)
from app.models.mixins import new_uuid, utcnow
from app.models.outbox import OutboxEvent, OutboxStatus
from app.models.processing_job import ProcessingJob
from app.models.tenant import AdminUser, Tenant
from app.services.job_claim import (
    ProcessingMessageAction,
    classify_processing_message,
    try_claim_job,
)
from app.services.queue import DocumentQueue, QueueMessage
from app.services.queue_reconciler import QueueReconciler
from app.services.storage import StorageService
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from tests.conftest import make_synthetic_pdf

MYSQL_URL = os.environ.get(
    "MYSQL_TEST_URL",
    "mysql+pymysql://zpi:zpi@127.0.0.1:3307/zpi_a253_test?charset=utf8mb4",
)
MYSQL_ROOT_URL = os.environ.get(
    "MYSQL_ROOT_URL",
    "mysql+pymysql://root:zpiroot@127.0.0.1:3307/?charset=utf8mb4",
)
REDIS_URL = os.environ.get("REDIS_TEST_URL", "redis://127.0.0.1:6380/11")
VISIBILITY = 2


def _mysql_available() -> bool:
    try:
        db_name = MYSQL_URL.rsplit("/", 1)[-1].split("?")[0]
        root = create_engine(MYSQL_ROOT_URL, pool_pre_ping=True)
        with root.connect() as conn:
            conn.execute(
                text(
                    f"CREATE DATABASE IF NOT EXISTS `{db_name}` "
                    "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
                )
            )
            conn.execute(text(f"GRANT ALL PRIVILEGES ON `{db_name}`.* TO 'zpi'@'%'"))
            conn.execute(text("FLUSH PRIVILEGES"))
            conn.commit()
        root.dispose()
        engine = create_engine(MYSQL_URL, pool_pre_ping=True)
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        engine.dispose()
        return True
    except Exception:
        return False


def _redis_available() -> bool:
    try:
        return bool(redis.Redis.from_url(REDIS_URL, decode_responses=True).ping())
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not (_mysql_available() and _redis_available()),
    reason="MySQL :3307 and Redis :6380 required for A2.5.3 recovery tests",
)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    engine = create_engine(MYSQL_URL, pool_pre_ping=True, poolclass=NullPool)
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(
        bind=engine, autoflush=False, autocommit=False, expire_on_commit=False
    )
    storage_root = tmp_path / "storage"
    storage_root.mkdir()
    monkeypatch.setenv("STORAGE_ROOT", str(storage_root))
    from app.config import get_settings

    get_settings.cache_clear()
    settings = get_settings()
    settings.storage_root = storage_root  # type: ignore[misc]
    settings.job_visibility_timeout_seconds = VISIBILITY  # type: ignore[misc]
    settings.job_reconcile_batch_size = 20  # type: ignore[misc]
    settings.job_reconcile_lock_seconds = 5  # type: ignore[misc]

    client = redis.Redis.from_url(REDIS_URL, decode_responses=True)
    queue = DocumentQueue(settings=settings, client=client)
    queue.queue_key = f"zpi:test:a253:{uuid.uuid4().hex}"
    queue.processing_key = f"{queue.queue_key}:processing"
    queue.reconcile_lock_key = f"{queue.queue_key}:reconcile_lock"
    queue.recover_lock_key = f"{queue.queue_key}:recover_lock"
    client.delete(
        queue.queue_key,
        queue.processing_key,
        queue.reconcile_lock_key,
        queue.recover_lock_key,
    )

    db = SessionLocal()
    tenant, app = _seed(db)
    yield {
        "engine": engine,
        "SessionLocal": SessionLocal,
        "db": db,
        "queue": queue,
        "client": client,
        "tenant": tenant,
        "app": app,
        "storage": StorageService(settings=settings),
        "settings": settings,
        "visibility": VISIBILITY,
    }
    db.close()
    client.delete(
        queue.queue_key,
        queue.processing_key,
        queue.reconcile_lock_key,
        queue.recover_lock_key,
    )
    Base.metadata.drop_all(bind=engine)
    engine.dispose()
    get_settings.cache_clear()


def _seed(db: Session) -> tuple[Tenant, Application]:
    tenant = Tenant(name="A253", slug=f"a253-{uuid.uuid4().hex[:8]}", is_active=True)
    db.add(tenant)
    db.flush()
    db.add(
        AdminUser(
            tenant_id=tenant.id,
            email=f"a253-{uuid.uuid4().hex[:6]}@example.com",
            full_name="A",
            password_hash=hash_password("secure-password-123"),
            is_active=True,
            is_superadmin=True,
        )
    )
    app = Application(
        tenant_id=tenant.id,
        name="app",
        slug=f"a253-app-{uuid.uuid4().hex[:6]}",
        status=ApplicationStatus.ACTIVE.value,
    )
    db.add(app)
    db.flush()
    _f, prefix, kh = generate_api_key()
    db.add(
        ApiCredential(
            application_id=app.id,
            tenant_id=tenant.id,
            name="k",
            key_prefix=prefix,
            key_hash=kh,
            status=CredentialStatus.ACTIVE.value,
        )
    )
    db.commit()
    return tenant, app


def _create_job(
    env: dict[str, Any],
    *,
    status: str = JobStatus.PENDING.value,
    locked: bool = False,
    expired: bool = False,
) -> tuple[Document, ProcessingJob]:
    db: Session = env["db"]
    tenant, app, storage = env["tenant"], env["app"], env["storage"]
    doc_id = new_uuid()
    job_id = new_uuid()
    path = storage.save_sync(tenant.id, doc_id, ".pdf", make_synthetic_pdf("a253"))
    doc = Document(
        id=doc_id,
        tenant_id=tenant.id,
        application_id=app.id,
        original_filename="a253.pdf",
        stored_path=path,
        mime_type="application/pdf",
        extension=".pdf",
        size_bytes=32,
        sha256=(uuid.uuid4().hex + uuid.uuid4().hex)[:64],
        status=DocumentStatus.QUEUED.value,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    job = ProcessingJob(
        id=job_id,
        tenant_id=tenant.id,
        document_id=doc_id,
        idempotency_key=f"doc:{doc_id}:process",
        status=status,
        attempt=0,
        max_attempts=3,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    if locked:
        job.locked_by = "worker-A"
        job.lease_token = str(uuid.uuid4())
        if expired:
            job.locked_at = utcnow() - timedelta(seconds=env["visibility"] + 1)
        else:
            job.locked_at = utcnow()
    db.add(doc)
    db.add(job)
    db.commit()
    return doc, job


def _decide_factory(SessionLocal, visibility: int):
    def decide(payload: dict[str, Any]) -> str:
        job_id = payload.get("job_id")
        if not job_id:
            return ProcessingMessageAction.DISCARD.value
        db = SessionLocal()
        try:
            return classify_processing_message(
                db, str(job_id), visibility_timeout_seconds=visibility
            ).value
        finally:
            db.close()

    return decide


# ---------------------------------------------------------------------------
# 1–2 Lua atomicity — no window between remove and requeue
# ---------------------------------------------------------------------------


def test_lua_atomic_move_never_loses_message(env):
    queue: DocumentQueue = env["queue"]
    doc, job = _create_job(env, status=JobStatus.RUNNING.value, locked=True, expired=True)
    msg = QueueMessage(job_id=job.id, document_id=doc.id, tenant_id=env["tenant"].id)
    queue.enqueue_with_id(msg, message_id="evt-atomic")
    payload = queue.dequeue(timeout=1)
    assert payload is not None
    assert queue.processing_depth() == 1
    assert queue.depth() == 0

    raw = json.dumps(payload)
    # Simulate "crash during recovery": only the Lua path runs — message must
    # end in exactly one list (queue), never neither.
    assert queue._atomic_move(
        source=queue.processing_key, dest=queue.queue_key, raw=raw
    )
    assert queue.processing_depth() == 0
    assert queue.depth() == 1
    # Second move of same raw must be a no-op (already gone)
    assert not queue._atomic_move(
        source=queue.processing_key, dest=queue.queue_key, raw=raw
    )
    assert queue.depth() == 1


def test_lua_requeue_increments_attempt_atomically(env):
    queue: DocumentQueue = env["queue"]
    doc, job = _create_job(env)
    msg = QueueMessage(
        job_id=job.id, document_id=doc.id, tenant_id=env["tenant"].id, attempt=0
    )
    queue.enqueue_with_id(msg, message_id="evt-rq")
    payload = queue.dequeue(timeout=1)
    assert payload is not None
    assert queue.requeue(payload) is True
    assert queue.processing_depth() == 0
    assert queue.depth() == 1
    again = queue.dequeue(timeout=1)
    assert again is not None
    assert again["attempt"] == 1
    # Requeue after ack miss
    queue.ack(again)
    assert queue.requeue(again) is False


# ---------------------------------------------------------------------------
# 3 Two workers recover concurrently
# ---------------------------------------------------------------------------


def test_two_workers_recover_same_message_once(env):
    queue: DocumentQueue = env["queue"]
    SessionLocal = env["SessionLocal"]
    doc, job = _create_job(
        env, status=JobStatus.RUNNING.value, locked=True, expired=True
    )
    msg = QueueMessage(job_id=job.id, document_id=doc.id, tenant_id=env["tenant"].id)
    queue.enqueue_with_id(msg, message_id="evt-dual-rec")
    assert queue.dequeue(timeout=1) is not None

    barrier = threading.Barrier(2)
    results: list[int] = []

    def run() -> int:
        barrier.wait(timeout=5)
        return queue.recover_stale(
            decide=_decide_factory(SessionLocal, env["visibility"])
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = [pool.submit(run), pool.submit(run)]
        for f in as_completed(futs):
            results.append(f.result())

    assert sum(results) == 1
    assert queue.processing_depth() == 0
    assert queue.depth() == 1


# ---------------------------------------------------------------------------
# 4 Duplicate messages in Redis
# ---------------------------------------------------------------------------


def test_duplicate_processing_entries_recover_both_or_safe(env):
    queue: DocumentQueue = env["queue"]
    SessionLocal = env["SessionLocal"]
    doc, job = _create_job(
        env, status=JobStatus.RUNNING.value, locked=True, expired=True
    )
    payload = {
        "message_id": "dup",
        "job_id": job.id,
        "document_id": doc.id,
        "tenant_id": env["tenant"].id,
        "attempt": 0,
    }
    raw = json.dumps(payload)
    # Two identical processing entries
    queue.client.lpush(queue.processing_key, raw)
    queue.client.lpush(queue.processing_key, raw)
    assert queue.processing_depth() == 2

    n = queue.recover_stale(decide=_decide_factory(SessionLocal, env["visibility"]))
    assert n == 2
    assert queue.processing_depth() == 0
    assert queue.depth() == 2


# ---------------------------------------------------------------------------
# 5 Redis temporarily unavailable
# ---------------------------------------------------------------------------


def test_recover_and_reconcile_fail_closed_when_redis_down(env):
    queue: DocumentQueue = env["queue"]
    db = env["db"]
    _doc, job = _create_job(env, status=JobStatus.PENDING.value)

    with (
        patch.object(queue, "ping", return_value=False),
        patch.object(
            type(queue.client),
            "lrange",
            side_effect=redis.RedisError("down"),
        ),
    ):
        assert queue.recover_stale(decide=lambda p: "requeue") == 0
        stats = QueueReconciler(db, queue, owner_id="t").reconcile_batch()
        assert stats.republished == 0
        assert stats.skipped_redis_error >= 1

    # MySQL job untouched
    db.expire_all()
    assert db.get(ProcessingJob, job.id).status == JobStatus.PENDING.value  # type: ignore[union-attr]


# ---------------------------------------------------------------------------
# 6 Redis restart → reconcile republishes
# ---------------------------------------------------------------------------


def test_redis_flush_reconcile_republishes_from_mysql(env):
    queue: DocumentQueue = env["queue"]
    db = env["db"]
    doc, job = _create_job(env, status=JobStatus.PENDING.value)
    event = OutboxEvent(
        tenant_id=env["tenant"].id,
        application_id=env["app"].id,
        document_id=doc.id,
        job_id=job.id,
        event_type="document.process",
        payload_json=json.dumps(
            {
                "job_id": job.id,
                "document_id": doc.id,
                "tenant_id": env["tenant"].id,
                "attempt": 0,
            }
        ),
        status=OutboxStatus.PUBLISHED,
        published_at=utcnow(),
        next_attempt_at=utcnow(),
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    db.add(event)
    job.queue_message_id = event.id
    db.commit()

    # Simulate Redis restart: empty lists, outbox still PUBLISHED
    assert queue.depth() == 0
    stats = QueueReconciler(db, queue, owner_id="r1").reconcile_batch()
    assert stats.republished == 1
    assert queue.depth() == 1
    assert queue.contains_job(job.id)

    # Second pass must not duplicate
    stats2 = QueueReconciler(db, queue, owner_id="r2").reconcile_batch()
    assert stats2.republished == 0
    assert stats2.skipped_present >= 1
    assert queue.depth() == 1


# ---------------------------------------------------------------------------
# 7 Worker A valid lease — B recover leaves message
# ---------------------------------------------------------------------------


def test_recover_respects_active_lease(env):
    queue: DocumentQueue = env["queue"]
    SessionLocal = env["SessionLocal"]
    doc, job = _create_job(
        env, status=JobStatus.RUNNING.value, locked=True, expired=False
    )
    msg = QueueMessage(job_id=job.id, document_id=doc.id, tenant_id=env["tenant"].id)
    queue.enqueue_with_id(msg, message_id="evt-lease")
    assert queue.dequeue(timeout=1) is not None

    n = queue.recover_stale(decide=_decide_factory(SessionLocal, env["visibility"]))
    assert n == 0
    assert queue.processing_depth() == 1
    assert queue.depth() == 0

    # Active RUNNING leases are not reconcile candidates — must not republish
    env["client"].delete(queue.reconcile_lock_key)
    stats = QueueReconciler(env["db"], queue, owner_id="lease-running").reconcile_batch()
    assert stats.republished == 0

    # PENDING with a fresh lock and no Redis message → scanned but skipped_leased
    _doc2, job2 = _create_job(
        env, status=JobStatus.PENDING.value, locked=True, expired=False
    )
    env["client"].delete(queue.reconcile_lock_key)
    stats2 = QueueReconciler(env["db"], queue, owner_id="lease-pending").reconcile_batch()
    assert stats2.republished == 0
    assert stats2.skipped_leased >= 1
    assert not queue.contains_job(job2.id)


# ---------------------------------------------------------------------------
# 8 Expired lease abandoned — recover moves
# ---------------------------------------------------------------------------


def test_expired_lease_recovered(env):
    queue: DocumentQueue = env["queue"]
    SessionLocal = env["SessionLocal"]
    doc, job = _create_job(
        env, status=JobStatus.RUNNING.value, locked=True, expired=True
    )
    msg = QueueMessage(job_id=job.id, document_id=doc.id, tenant_id=env["tenant"].id)
    queue.enqueue_with_id(msg, message_id="evt-exp")
    assert queue.dequeue(timeout=1) is not None
    n = queue.recover_stale(decide=_decide_factory(SessionLocal, env["visibility"]))
    assert n == 1
    assert queue.depth() == 1


# ---------------------------------------------------------------------------
# 9 Job recoverable in MySQL without Redis message
# ---------------------------------------------------------------------------


def test_reconcile_job_without_redis_message(env):
    queue: DocumentQueue = env["queue"]
    db = env["db"]
    _doc, job = _create_job(env, status=JobStatus.RETRYING.value)
    assert queue.depth() == 0
    stats = QueueReconciler(db, queue, owner_id="r").reconcile_batch()
    assert stats.republished == 1
    assert queue.contains_job(job.id)


# ---------------------------------------------------------------------------
# 10 Existing message — no unnecessary republish
# ---------------------------------------------------------------------------


def test_reconcile_skips_when_message_present(env):
    queue: DocumentQueue = env["queue"]
    db = env["db"]
    doc, job = _create_job(env, status=JobStatus.PENDING.value)
    queue.enqueue_with_id(
        QueueMessage(job_id=job.id, document_id=doc.id, tenant_id=env["tenant"].id),
        message_id="already",
    )
    stats = QueueReconciler(db, queue, owner_id="r").reconcile_batch()
    assert stats.republished == 0
    assert stats.skipped_present >= 1
    assert queue.depth() == 1


# ---------------------------------------------------------------------------
# 11 MySQL unavailable during reconcile
# ---------------------------------------------------------------------------


def test_reconcile_fail_closed_on_mysql_error(env):
    queue: DocumentQueue = env["queue"]
    db = env["db"]
    _create_job(env, status=JobStatus.PENDING.value)
    reconciler = QueueReconciler(db, queue, owner_id="r")
    with patch.object(reconciler, "_load_candidates", side_effect=RuntimeError("db")):
        stats = reconciler.reconcile_batch()
    assert stats.republished == 0
    assert stats.skipped_mysql_error == 1
    assert queue.depth() == 0


# ---------------------------------------------------------------------------
# 12 SUCCEEDED / DEAD never requeued
# ---------------------------------------------------------------------------


def test_terminal_jobs_not_republished_or_recovered(env):
    queue: DocumentQueue = env["queue"]
    SessionLocal = env["SessionLocal"]
    db = env["db"]
    doc_s, job_s = _create_job(env, status=JobStatus.SUCCEEDED.value)
    doc_d, job_d = _create_job(env, status=JobStatus.DEAD.value)

    # Stale processing leftovers for terminal jobs → discard
    for job, doc in ((job_s, doc_s), (job_d, doc_d)):
        payload = {
            "message_id": f"t-{job.id[:8]}",
            "job_id": job.id,
            "document_id": doc.id,
            "tenant_id": env["tenant"].id,
            "attempt": 0,
        }
        queue.client.lpush(queue.processing_key, json.dumps(payload))

    n = queue.recover_stale(decide=_decide_factory(SessionLocal, env["visibility"]))
    assert n == 0
    assert queue.processing_depth() == 0
    assert queue.depth() == 0

    stats = QueueReconciler(db, queue, owner_id="r").reconcile_batch()
    assert stats.republished == 0


# ---------------------------------------------------------------------------
# 13 Compatibility with outbox + lease_token claim
# ---------------------------------------------------------------------------


def test_reconcile_compatible_with_outbox_and_claim(env):
    queue: DocumentQueue = env["queue"]
    db = env["db"]
    doc, job = _create_job(env, status=JobStatus.PENDING.value)
    event_id = new_uuid()
    db.add(
        OutboxEvent(
            id=event_id,
            tenant_id=env["tenant"].id,
            application_id=env["app"].id,
            document_id=doc.id,
            job_id=job.id,
            event_type="document.process",
            payload_json=json.dumps(
                {
                    "job_id": job.id,
                    "document_id": doc.id,
                    "tenant_id": env["tenant"].id,
                    "attempt": 0,
                }
            ),
            status=OutboxStatus.PUBLISHED,
            published_at=utcnow(),
            next_attempt_at=utcnow(),
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    )
    db.commit()

    stats = QueueReconciler(db, queue, owner_id="r").reconcile_batch()
    assert stats.republished == 1
    payload = queue.dequeue(timeout=1)
    assert payload is not None
    assert payload["message_id"] == event_id

    claim = try_claim_job(
        db, job.id, "worker-X", visibility_timeout_seconds=env["visibility"]
    )
    assert claim is not None
    assert claim.ownership.lease_token
    assert claim.job.lease_token == claim.ownership.lease_token


def test_reconcile_lock_prevents_stampede(env):
    queue: DocumentQueue = env["queue"]
    db = env["db"]
    _create_job(env, status=JobStatus.PENDING.value)
    assert queue.try_acquire_lock(queue.reconcile_lock_key, "holder", ttl_seconds=30)
    stats = QueueReconciler(db, queue, owner_id="other").reconcile_batch()
    assert stats.republished == 0
    assert stats.scanned == 0
    queue.release_lock(queue.reconcile_lock_key, "holder")
