"""Sprint A2.5 — atomic job claim + safe recover_stale (MySQL 8.4 + Redis).

These tests require Compose MySQL on :3307 and Redis on :6380.
SQLite/fakeredis are not used as substitutes.
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import timedelta
from typing import Any

import pytest
import redis
from app.core.security import generate_api_key, hash_password
from app.database import Base
from app.models.analysis import Analysis
from app.models.application import ApiCredential, Application
from app.models.document import Document
from app.models.enums import (
    ApplicationStatus,
    CredentialStatus,
    DocumentStatus,
    FinancialVerificationStatus,
    JobStatus,
)
from app.models.mixins import new_uuid, utcnow
from app.models.processing_job import ProcessingJob
from app.models.tenant import AdminUser, Tenant
from app.services.job_claim import (
    ProcessingMessageAction,
    classify_processing_message,
    try_claim_job,
)
from app.services.processing import DocumentProcessor
from app.services.queue import DocumentQueue, QueueMessage
from app.services.storage import StorageService
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from tests.conftest import make_synthetic_pdf

MYSQL_URL = os.environ.get(
    "MYSQL_TEST_URL",
    "mysql+pymysql://zpi:zpi@127.0.0.1:3307/zpi_a25_test?charset=utf8mb4",
)
MYSQL_ROOT_URL = os.environ.get(
    "MYSQL_ROOT_URL",
    "mysql+pymysql://root:zpiroot@127.0.0.1:3307/?charset=utf8mb4",
)
REDIS_URL = os.environ.get("REDIS_TEST_URL", "redis://127.0.0.1:6380/13")
VISIBILITY = 2  # short lease for recovery tests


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
        client = redis.Redis.from_url(REDIS_URL, decode_responses=True)
        return bool(client.ping())
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not (_mysql_available() and _redis_available()),
    reason="MySQL :3307 and Redis :6380 required for A2.5 worker claim tests",
)


@pytest.fixture()
def mysql_redis_env(tmp_path, monkeypatch):
    engine = create_engine(MYSQL_URL, pool_pre_ping=True, poolclass=NullPool)
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(
        bind=engine, autoflush=False, autocommit=False, expire_on_commit=False
    )

    storage = tmp_path / "storage"
    storage.mkdir()
    monkeypatch.setenv("STORAGE_ROOT", str(storage))
    from app.config import get_settings

    get_settings.cache_clear()
    settings = get_settings()
    settings.storage_root = storage  # type: ignore[misc]
    settings.job_visibility_timeout_seconds = VISIBILITY  # type: ignore[misc]

    client = redis.Redis.from_url(REDIS_URL, decode_responses=True)
    queue = DocumentQueue(settings=settings, client=client)
    queue.queue_key = f"zpi:test:a25:{uuid.uuid4().hex}"
    queue.processing_key = f"{queue.queue_key}:processing"
    client.delete(queue.queue_key, queue.processing_key)

    db = SessionLocal()
    tenant, app = _seed_tenant_app(db)

    yield {
        "engine": engine,
        "SessionLocal": SessionLocal,
        "db": db,
        "queue": queue,
        "tenant": tenant,
        "app": app,
        "storage": StorageService(settings=settings),
        "settings": settings,
        "visibility": VISIBILITY,
    }

    db.close()
    client.delete(queue.queue_key, queue.processing_key)
    Base.metadata.drop_all(bind=engine)
    engine.dispose()
    get_settings.cache_clear()


def _seed_tenant_app(db: Session) -> tuple[Tenant, Application]:
    tenant = Tenant(name="A25", slug=f"a25-{uuid.uuid4().hex[:8]}", is_active=True)
    db.add(tenant)
    db.flush()
    db.add(
        AdminUser(
            tenant_id=tenant.id,
            email=f"a25-{uuid.uuid4().hex[:6]}@example.com",
            full_name="A",
            password_hash=hash_password("secure-password-123"),
            is_active=True,
            is_superadmin=True,
        )
    )
    app = Application(
        tenant_id=tenant.id,
        name="app",
        slug=f"a25-app-{uuid.uuid4().hex[:6]}",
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
    db: Session,
    *,
    tenant: Tenant,
    app: Application,
    storage: StorageService,
    status: str = JobStatus.PENDING.value,
    doc_status: str = DocumentStatus.QUEUED.value,
    with_analysis: bool = False,
) -> tuple[Document, ProcessingJob]:
    doc_id = new_uuid()
    job_id = new_uuid()
    path = storage.save_sync(tenant.id, doc_id, ".pdf", make_synthetic_pdf("a25"))
    doc = Document(
        id=doc_id,
        tenant_id=tenant.id,
        application_id=app.id,
        original_filename="a25.pdf",
        stored_path=path,
        mime_type="application/pdf",
        extension=".pdf",
        size_bytes=32,
        sha256=(uuid.uuid4().hex + uuid.uuid4().hex)[:64],
        status=doc_status,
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
    db.add(doc)
    db.add(job)
    if with_analysis:
        db.add(
            Analysis(
                tenant_id=tenant.id,
                document_id=doc_id,
                application_id=app.id,
                financial_verification_status=FinancialVerificationStatus.PENDING.value,
                processing_status=doc_status,
                engine_version="0.1.0",
                created_at=utcnow(),
                updated_at=utcnow(),
            )
        )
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
# Test 1 — two workers, same job
# ---------------------------------------------------------------------------


def test_two_workers_only_one_claims(mysql_redis_env):
    env = mysql_redis_env
    SessionLocal = env["SessionLocal"]
    db = env["db"]
    _doc, job = _create_job(
        db, tenant=env["tenant"], app=env["app"], storage=env["storage"]
    )
    job_id = job.id
    visibility = env["visibility"]
    barrier = threading.Barrier(2)
    results: list[str | None] = []

    def claim_worker(worker_id: str) -> str | None:
        session = SessionLocal()
        try:
            barrier.wait(timeout=5)
            claimed = try_claim_job(
                session,
                job_id,
                worker_id,
                visibility_timeout_seconds=visibility,
            )
            return claimed.ownership.worker_id if claimed else None
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(claim_worker, "worker-A"),
            pool.submit(claim_worker, "worker-B"),
        ]
        for fut in as_completed(futures):
            results.append(fut.result())

    winners = [r for r in results if r is not None]
    assert len(winners) == 1
    assert set(results) == {winners[0], None}

    db.expire_all()
    refreshed = db.get(ProcessingJob, job_id)
    assert refreshed is not None
    assert refreshed.status == JobStatus.RUNNING.value
    assert refreshed.locked_by == winners[0]
    assert refreshed.attempt == 1


# ---------------------------------------------------------------------------
# Test 2 — duplicate Redis messages
# ---------------------------------------------------------------------------


def test_duplicate_redis_messages_single_process(mysql_redis_env, monkeypatch):
    env = mysql_redis_env
    SessionLocal = env["SessionLocal"]
    db = env["db"]
    queue: DocumentQueue = env["queue"]
    doc, job = _create_job(
        db, tenant=env["tenant"], app=env["app"], storage=env["storage"]
    )

    msg = QueueMessage(
        job_id=job.id, document_id=doc.id, tenant_id=env["tenant"].id, attempt=0
    )
    queue.enqueue_with_id(msg, message_id="evt-dup-1")
    queue.enqueue_with_id(msg, message_id="evt-dup-1")  # same stable id, two LPUSH

    process_calls: list[str] = []

    def _fake_process(self, claimed_job, *, ownership=None, lost_check=None):  # noqa: ANN001, ARG001
        process_calls.append(claimed_job.id)
        claimed_job.status = JobStatus.SUCCEEDED.value
        claimed_job.locked_by = None
        claimed_job.locked_at = None
        claimed_job.lease_token = None
        doc_row = self.db.get(Document, claimed_job.document_id)
        if doc_row:
            doc_row.status = DocumentStatus.COMPLETED.value
        self.db.commit()
        return None

    monkeypatch.setattr(DocumentProcessor, "process", _fake_process)

    payloads = [queue.dequeue(timeout=1), queue.dequeue(timeout=1)]
    assert all(p is not None for p in payloads)

    def handle(payload: dict[str, Any], worker_id: str) -> str:
        session = SessionLocal()
        try:
            claimed = try_claim_job(
                session,
                payload["job_id"],
                worker_id,
                visibility_timeout_seconds=env["visibility"],
            )
            if claimed is None:
                queue.ack(payload)
                return "ack-no-claim"
            DocumentProcessor(session).process(
                claimed.job, ownership=claimed.ownership
            )
            queue.ack(payload)
            return "processed"
        finally:
            session.close()

    barrier = threading.Barrier(2)
    outcomes: list[str] = []

    def run(worker_id: str, payload: dict[str, Any]) -> str:
        barrier.wait(timeout=5)
        return handle(payload, worker_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = [
            pool.submit(run, "w1", payloads[0]),  # type: ignore[arg-type]
            pool.submit(run, "w2", payloads[1]),  # type: ignore[arg-type]
        ]
        for fut in as_completed(futs):
            outcomes.append(fut.result())

    assert outcomes.count("processed") == 1
    assert outcomes.count("ack-no-claim") == 1
    assert process_calls == [job.id]
    assert queue.processing_depth() == 0


# ---------------------------------------------------------------------------
# Test 3 — worker B restart while A active
# ---------------------------------------------------------------------------


def test_recover_stale_does_not_steal_active_lease(mysql_redis_env):
    env = mysql_redis_env
    db = env["db"]
    queue: DocumentQueue = env["queue"]
    SessionLocal = env["SessionLocal"]
    doc, job = _create_job(
        db, tenant=env["tenant"], app=env["app"], storage=env["storage"]
    )

    msg = QueueMessage(
        job_id=job.id, document_id=doc.id, tenant_id=env["tenant"].id
    )
    queue.enqueue_with_id(msg, message_id="evt-active")
    payload = queue.dequeue(timeout=1)
    assert payload is not None
    assert queue.processing_depth() == 1

    claimed = try_claim_job(
        db,
        job.id,
        "worker-A",
        visibility_timeout_seconds=env["visibility"],
    )
    assert claimed is not None
    assert claimed.ownership.worker_id == "worker-A"
    assert claimed.job.locked_by == "worker-A"

    # Worker B boots and runs recover_stale — must leave A's message alone
    requeued = queue.recover_stale(
        decide=_decide_factory(SessionLocal, env["visibility"])
    )
    assert requeued == 0
    assert queue.processing_depth() == 1
    assert queue.depth() == 0

    # Worker B cannot claim while lease is fresh
    session_b = SessionLocal()
    try:
        stolen = try_claim_job(
            session_b,
            job.id,
            "worker-B",
            visibility_timeout_seconds=env["visibility"],
        )
        assert stolen is None
    finally:
        session_b.close()


# ---------------------------------------------------------------------------
# Test 4 — interrupted worker; recover after lease expiry
# ---------------------------------------------------------------------------


def test_abandoned_job_recoverable_after_lease_expiry(mysql_redis_env):
    env = mysql_redis_env
    db = env["db"]
    queue: DocumentQueue = env["queue"]
    SessionLocal = env["SessionLocal"]
    doc, job = _create_job(
        db, tenant=env["tenant"], app=env["app"], storage=env["storage"]
    )

    msg = QueueMessage(
        job_id=job.id, document_id=doc.id, tenant_id=env["tenant"].id
    )
    queue.enqueue_with_id(msg, message_id="evt-crash")
    payload = queue.dequeue(timeout=1)
    assert payload is not None

    claimed = try_claim_job(
        db,
        job.id,
        "worker-A",
        visibility_timeout_seconds=env["visibility"],
    )
    assert claimed is not None

    # Simulate abrupt death: age the lock beyond visibility timeout
    claimed.job.locked_at = utcnow() - timedelta(seconds=env["visibility"] + 1)
    db.commit()

    action = classify_processing_message(
        db, job.id, visibility_timeout_seconds=env["visibility"]
    )
    assert action == ProcessingMessageAction.REQUEUE

    requeued = queue.recover_stale(
        decide=_decide_factory(SessionLocal, env["visibility"])
    )
    assert requeued == 1
    assert queue.processing_depth() == 0
    assert queue.depth() == 1

    payload2 = queue.dequeue(timeout=1)
    assert payload2 is not None

    session_b = SessionLocal()
    try:
        reclaimed = try_claim_job(
            session_b,
            job.id,
            "worker-B",
            visibility_timeout_seconds=env["visibility"],
        )
        assert reclaimed is not None
        assert reclaimed.job.locked_by == "worker-B"
        assert reclaimed.job.status == JobStatus.RUNNING.value
        assert reclaimed.ownership.lease_token != claimed.ownership.lease_token
        # attempt not incremented again when reclaiming abandoned RUNNING
        assert reclaimed.job.attempt == 1
    finally:
        session_b.close()

    # Still cannot double-claim
    session_c = SessionLocal()
    try:
        assert (
            try_claim_job(
                session_c,
                job.id,
                "worker-C",
                visibility_timeout_seconds=env["visibility"],
            )
            is None
        )
    finally:
        session_c.close()


# ---------------------------------------------------------------------------
# Test 5 — completed job does not regress
# ---------------------------------------------------------------------------


def test_completed_job_duplicate_message_no_regression(mysql_redis_env, monkeypatch):
    env = mysql_redis_env
    db = env["db"]
    queue: DocumentQueue = env["queue"]
    doc, job = _create_job(
        db,
        tenant=env["tenant"],
        app=env["app"],
        storage=env["storage"],
        status=JobStatus.SUCCEEDED.value,
        doc_status=DocumentStatus.COMPLETED.value,
        with_analysis=True,
    )

    process_calls = 0

    def _boom(self, claimed_job, *, ownership=None, lost_check=None):  # noqa: ANN001, ARG001
        nonlocal process_calls
        process_calls += 1
        raise AssertionError("process must not run for succeeded job")

    monkeypatch.setattr(DocumentProcessor, "process", _boom)

    msg = QueueMessage(
        job_id=job.id, document_id=doc.id, tenant_id=env["tenant"].id
    )
    queue.enqueue_with_id(msg, message_id="evt-done")
    payload = queue.dequeue(timeout=1)
    assert payload is not None

    claimed = try_claim_job(
        db,
        job.id,
        "worker-Z",
        visibility_timeout_seconds=env["visibility"],
    )
    assert claimed is None
    queue.ack(payload)

    db.expire_all()
    refreshed_job = db.get(ProcessingJob, job.id)
    refreshed_doc = db.get(Document, doc.id)
    assert refreshed_job is not None and refreshed_doc is not None
    assert refreshed_job.status == JobStatus.SUCCEEDED.value
    assert refreshed_doc.status == DocumentStatus.COMPLETED.value
    assert db.query(Analysis).filter(Analysis.document_id == doc.id).count() == 1
    assert process_calls == 0

    # recover_stale should discard terminal processing leftovers
    # (simulate stuck processing entry after crash post-success)
    queue.client.lpush(queue.processing_key, json.dumps(payload))
    discarded_requeue = queue.recover_stale(
        decide=_decide_factory(env["SessionLocal"], env["visibility"])
    )
    assert discarded_requeue == 0
    assert queue.processing_depth() == 0


# ---------------------------------------------------------------------------
# Test 6 — repeated concurrent claim cycles
# ---------------------------------------------------------------------------


def test_repeated_concurrent_claims_single_winner_per_cycle(mysql_redis_env):
    env = mysql_redis_env
    SessionLocal = env["SessionLocal"]
    db = env["db"]
    _doc, job = _create_job(
        db, tenant=env["tenant"], app=env["app"], storage=env["storage"]
    )
    job_id = job.id
    visibility = env["visibility"]

    def claim_one(
        worker_id: str,
        barrier: threading.Barrier,
        winners: list[str],
        lock: threading.Lock,
    ) -> bool:
        session = SessionLocal()
        try:
            barrier.wait(timeout=5)
            claimed = try_claim_job(
                session,
                job_id,
                worker_id,
                visibility_timeout_seconds=visibility,
            )
            if claimed is not None:
                with lock:
                    winners.append(worker_id)
                return True
            return False
        finally:
            session.close()

    for cycle in range(3):
        cycle_barrier = threading.Barrier(4)
        cycle_winners: list[str] = []
        cycle_lock = threading.Lock()

        with ThreadPoolExecutor(max_workers=4) as pool:
            futs = [
                pool.submit(
                    claim_one,
                    f"w{cycle}-{i}",
                    cycle_barrier,
                    cycle_winners,
                    cycle_lock,
                )
                for i in range(4)
            ]
            results = [f.result() for f in as_completed(futs)]

        assert sum(1 for r in results if r) == 1
        assert len(cycle_winners) == 1

        # Release ownership for next cycle (simulate success + unlock)
        owner_session = SessionLocal()
        try:
            owned = owner_session.get(ProcessingJob, job_id)
            assert owned is not None
            assert owned.locked_by == cycle_winners[0]
            owned.status = JobStatus.RETRYING.value
            owned.locked_by = None
            owned.locked_at = None
            owned.lease_token = None
            owner_session.commit()
        finally:
            owner_session.close()


def test_recover_stale_without_decide_is_noop(mysql_redis_env):
    """Safe default: never drain processing without MySQL classifier."""
    env = mysql_redis_env
    queue: DocumentQueue = env["queue"]
    db = env["db"]
    doc, job = _create_job(
        db, tenant=env["tenant"], app=env["app"], storage=env["storage"]
    )
    msg = QueueMessage(
        job_id=job.id, document_id=doc.id, tenant_id=env["tenant"].id
    )
    queue.enqueue_with_id(msg, message_id="evt-noop")
    assert queue.dequeue(timeout=1) is not None
    assert queue.processing_depth() == 1
    assert queue.recover_stale() == 0
    assert queue.processing_depth() == 1
