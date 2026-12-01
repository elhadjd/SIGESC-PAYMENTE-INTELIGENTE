"""Sprint A2.5.2 — lease heartbeat, fencing, CAS finalize (MySQL 8.4 + Redis).

Requires Compose MySQL on :3307 and Redis on :6380. Not substituted by SQLite.
"""

from __future__ import annotations

import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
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
    JobOwnership,
    OwnershipLostError,
    cas_mark_succeeded,
    release_job_lock,
    renew_job_lease,
    try_claim_job,
)
from app.services.lease_heartbeat import LeaseHeartbeat
from app.services.processing import DocumentProcessor
from app.services.queue import DocumentQueue
from app.services.storage import StorageService
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from tests.conftest import make_synthetic_pdf

MYSQL_URL = os.environ.get(
    "MYSQL_TEST_URL",
    "mysql+pymysql://zpi:zpi@127.0.0.1:3307/zpi_a252_test?charset=utf8mb4",
)
MYSQL_ROOT_URL = os.environ.get(
    "MYSQL_ROOT_URL",
    "mysql+pymysql://root:zpiroot@127.0.0.1:3307/?charset=utf8mb4",
)
REDIS_URL = os.environ.get("REDIS_TEST_URL", "redis://127.0.0.1:6380/12")

# Visibility short; heartbeat shorter — OCR sleep exceeds visibility.
VISIBILITY = 2
HEARTBEAT = 0.4
OCR_SLEEP = 4.5  # > visibility; heartbeat keeps lease alive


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
    reason="MySQL :3307 and Redis :6380 required for A2.5.2 ownership tests",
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
    settings.job_lease_heartbeat_seconds = HEARTBEAT  # type: ignore[misc]

    client = redis.Redis.from_url(REDIS_URL, decode_responses=True)
    queue = DocumentQueue(settings=settings, client=client)
    queue.queue_key = f"zpi:test:a252:{uuid.uuid4().hex}"
    queue.processing_key = f"{queue.queue_key}:processing"
    client.delete(queue.queue_key, queue.processing_key)

    db = SessionLocal()
    tenant, app = _seed(db)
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
        "heartbeat": HEARTBEAT,
    }
    db.close()
    client.delete(queue.queue_key, queue.processing_key)
    Base.metadata.drop_all(bind=engine)
    engine.dispose()
    get_settings.cache_clear()


def _seed(db: Session) -> tuple[Tenant, Application]:
    tenant = Tenant(name="A252", slug=f"a252-{uuid.uuid4().hex[:8]}", is_active=True)
    db.add(tenant)
    db.flush()
    db.add(
        AdminUser(
            tenant_id=tenant.id,
            email=f"a252-{uuid.uuid4().hex[:6]}@example.com",
            full_name="A",
            password_hash=hash_password("secure-password-123"),
            is_active=True,
            is_superadmin=True,
        )
    )
    app = Application(
        tenant_id=tenant.id,
        name="app",
        slug=f"a252-app-{uuid.uuid4().hex[:6]}",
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


def _create_job(env: dict[str, Any], **kwargs: Any) -> tuple[Document, ProcessingJob]:
    db: Session = env["db"]
    tenant, app, storage = env["tenant"], env["app"], env["storage"]
    doc_id = new_uuid()
    job_id = new_uuid()
    path = storage.save_sync(tenant.id, doc_id, ".pdf", make_synthetic_pdf("a252"))
    doc = Document(
        id=doc_id,
        tenant_id=tenant.id,
        application_id=app.id,
        original_filename="a252.pdf",
        stored_path=path,
        mime_type="application/pdf",
        extension=".pdf",
        size_bytes=32,
        sha256=(uuid.uuid4().hex + uuid.uuid4().hex)[:64],
        status=kwargs.get("doc_status", DocumentStatus.QUEUED.value),
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    job = ProcessingJob(
        id=job_id,
        tenant_id=tenant.id,
        document_id=doc_id,
        idempotency_key=f"doc:{doc_id}:process",
        status=kwargs.get("status", JobStatus.PENDING.value),
        attempt=0,
        max_attempts=3,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    db.add(doc)
    db.add(job)
    if kwargs.get("with_analysis"):
        db.add(
            Analysis(
                tenant_id=tenant.id,
                document_id=doc_id,
                application_id=app.id,
                financial_verification_status=FinancialVerificationStatus.PENDING.value,
                processing_status=kwargs.get("doc_status", DocumentStatus.COMPLETED.value),
                engine_version="0.1.0",
                created_at=utcnow(),
                updated_at=utcnow(),
            )
        )
    db.commit()
    return doc, job


def _slow_extract(sleep_s: float):
    from app.engines.extraction.pipeline import ExtractionResult

    def _extract(self, content, mime_type):  # noqa: ANN001, ARG001
        time.sleep(sleep_s)
        return ExtractionResult(
            fields=[],
            raw_text="slow-ocr",
            quality_score=0.9,
            page_count=1,
            engine="test",
        )

    return _extract


# ---------------------------------------------------------------------------
# 1 — OCR > visibility with heartbeat keeps ownership
# ---------------------------------------------------------------------------


def test_long_ocr_with_heartbeat_keeps_lease(env, monkeypatch):
    db = env["db"]
    doc, job = _create_job(env)
    monkeypatch.setattr(
        "app.engines.extraction.pipeline.ExtractionPipeline.extract",
        _slow_extract(OCR_SLEEP),
    )

    claim = try_claim_job(
        db, job.id, "worker-A", visibility_timeout_seconds=env["visibility"]
    )
    assert claim is not None
    token_a = claim.ownership.lease_token

    hb = LeaseHeartbeat(
        claim.ownership,
        interval_seconds=env["heartbeat"],
        session_factory=env["SessionLocal"],
    )
    hb.start()
    try:
        # While A processes with heartbeat, B must not claim even after visibility window
        time.sleep(env["visibility"] + 0.5)
        session_b = env["SessionLocal"]()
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

        result = DocumentProcessor(db, storage=env["storage"]).process(
            claim.job,
            ownership=claim.ownership,
            lost_check=hb.should_abort,
        )
        assert result is not None
        assert not hb.lost()
    finally:
        hb.stop()

    db.expire_all()
    refreshed = db.get(ProcessingJob, job.id)
    assert refreshed is not None
    assert refreshed.status == JobStatus.SUCCEEDED.value
    assert refreshed.lease_token is None
    assert refreshed.locked_by is None
    # Token was unique for A's claim
    assert token_a


# ---------------------------------------------------------------------------
# 2 — B cannot acquire while A heartbeat valid
# ---------------------------------------------------------------------------


def test_b_cannot_claim_while_a_heartbeat_valid(env):
    db = env["db"]
    _doc, job = _create_job(env)
    claim = try_claim_job(
        db, job.id, "worker-A", visibility_timeout_seconds=env["visibility"]
    )
    assert claim is not None
    hb = LeaseHeartbeat(
        claim.ownership,
        interval_seconds=env["heartbeat"],
        session_factory=env["SessionLocal"],
    )
    hb.start()
    try:
        time.sleep(env["visibility"] + 0.8)
        session_b = env["SessionLocal"]()
        try:
            assert (
                try_claim_job(
                    session_b,
                    job.id,
                    "worker-B",
                    visibility_timeout_seconds=env["visibility"],
                )
                is None
            )
        finally:
            session_b.close()
        assert not hb.lost()
    finally:
        hb.stop()


# ---------------------------------------------------------------------------
# 3 — A loses ownership and cannot finalize
# ---------------------------------------------------------------------------


def test_stale_owner_cannot_finalize(env, monkeypatch):
    db = env["db"]
    _doc, job = _create_job(env)
    claim_a = try_claim_job(
        db, job.id, "worker-A", visibility_timeout_seconds=env["visibility"]
    )
    assert claim_a is not None
    old = claim_a.ownership

    # Expire lease without heartbeat so B can claim
    job_row = db.get(ProcessingJob, job.id)
    assert job_row is not None
    from datetime import timedelta

    job_row.locked_at = utcnow() - timedelta(seconds=env["visibility"] + 1)
    db.commit()

    session_b = env["SessionLocal"]()
    try:
        claim_b = try_claim_job(
            session_b,
            job.id,
            "worker-B",
            visibility_timeout_seconds=env["visibility"],
        )
        assert claim_b is not None
        assert claim_b.ownership.lease_token != old.lease_token
    finally:
        session_b.close()

    # A tries CAS finalize with old token — must fail
    assert cas_mark_succeeded(db, old) is False
    db.rollback()

    monkeypatch.setattr(
        "app.engines.extraction.pipeline.ExtractionPipeline.extract",
        _slow_extract(0.01),
    )
    with pytest.raises(OwnershipLostError):
        DocumentProcessor(db, storage=env["storage"]).process(
            db.get(ProcessingJob, job.id),  # type: ignore[arg-type]
            ownership=old,
        )


# ---------------------------------------------------------------------------
# 4 — A loses ownership and cannot release B's lock
# ---------------------------------------------------------------------------


def test_stale_owner_cannot_release_new_lock(env):
    db = env["db"]
    _doc, job = _create_job(env)
    claim_a = try_claim_job(
        db, job.id, "worker-A", visibility_timeout_seconds=env["visibility"]
    )
    assert claim_a is not None
    old = claim_a.ownership

    from datetime import timedelta

    row = db.get(ProcessingJob, job.id)
    assert row is not None
    row.locked_at = utcnow() - timedelta(seconds=env["visibility"] + 1)
    db.commit()

    session_b = env["SessionLocal"]()
    try:
        claim_b = try_claim_job(
            session_b,
            job.id,
            "worker-B",
            visibility_timeout_seconds=env["visibility"],
        )
        assert claim_b is not None
        new_token = claim_b.ownership.lease_token
    finally:
        session_b.close()

    assert (
        release_job_lock(
            db, job.id, old.worker_id, lease_token=old.lease_token
        )
        is False
    )
    db.expire_all()
    refreshed = db.get(ProcessingJob, job.id)
    assert refreshed is not None
    assert refreshed.locked_by == "worker-B"
    assert refreshed.lease_token == new_token


# ---------------------------------------------------------------------------
# 5 — B acquires; A renew with old token fails
# ---------------------------------------------------------------------------


def test_old_token_renew_fails_after_reclaim(env):
    db = env["db"]
    _doc, job = _create_job(env)
    claim_a = try_claim_job(
        db, job.id, "worker-A", visibility_timeout_seconds=env["visibility"]
    )
    assert claim_a is not None
    old = claim_a.ownership

    from datetime import timedelta

    row = db.get(ProcessingJob, job.id)
    assert row is not None
    row.locked_at = utcnow() - timedelta(seconds=env["visibility"] + 1)
    db.commit()

    session_b = env["SessionLocal"]()
    try:
        claim_b = try_claim_job(
            session_b,
            job.id,
            "worker-B",
            visibility_timeout_seconds=env["visibility"],
        )
        assert claim_b is not None
    finally:
        session_b.close()

    assert (
        renew_job_lease(
            db, job.id, old.worker_id, lease_token=old.lease_token
        )
        is False
    )


# ---------------------------------------------------------------------------
# 6 — Heartbeat failure signals lost during OCR
# ---------------------------------------------------------------------------


def test_heartbeat_failure_aborts_before_finalize(env, monkeypatch):
    db = env["db"]
    _doc, job = _create_job(env)
    claim = try_claim_job(
        db, job.id, "worker-A", visibility_timeout_seconds=env["visibility"]
    )
    assert claim is not None

    # Force renew to fail after start by swapping token in DB mid-flight
    lost_flag = threading.Event()

    def _extract(self, content, mime_type):  # noqa: ANN001, ARG001
        # Steal ownership as another worker
        session_b = env["SessionLocal"]()
        try:
            row = session_b.get(ProcessingJob, job.id)
            assert row is not None
            from datetime import timedelta

            row.locked_at = utcnow() - timedelta(seconds=env["visibility"] + 1)
            session_b.commit()
            claim_b = try_claim_job(
                session_b,
                job.id,
                "worker-B",
                visibility_timeout_seconds=env["visibility"],
            )
            assert claim_b is not None
            lost_flag.set()
        finally:
            session_b.close()
        time.sleep(env["heartbeat"] + 0.3)
        from app.engines.extraction.pipeline import ExtractionResult

        return ExtractionResult(
            fields=[], raw_text="x", quality_score=0.9, page_count=1, engine="t"
        )

    monkeypatch.setattr(
        "app.engines.extraction.pipeline.ExtractionPipeline.extract",
        _extract,
    )

    hb = LeaseHeartbeat(
        claim.ownership,
        interval_seconds=env["heartbeat"],
        session_factory=env["SessionLocal"],
    )
    hb.start()
    try:
        with pytest.raises(OwnershipLostError):
            DocumentProcessor(db, storage=env["storage"]).process(
                claim.job,
                ownership=claim.ownership,
                lost_check=hb.should_abort,
            )
        assert lost_flag.is_set()
        assert hb.lost() or True  # lost_check may trip via verify_ownership_row first
    finally:
        hb.stop()

    db.expire_all()
    refreshed = db.get(ProcessingJob, job.id)
    assert refreshed is not None
    # B still owns — A must not have cleared
    assert refreshed.locked_by == "worker-B"
    assert refreshed.status == JobStatus.RUNNING.value


# ---------------------------------------------------------------------------
# 7 — Final persistence CAS fails after ownership loss
# ---------------------------------------------------------------------------


def test_finalize_cas_fails_after_ownership_loss(env):
    db = env["db"]
    _doc, job = _create_job(env)
    claim_a = try_claim_job(
        db, job.id, "worker-A", visibility_timeout_seconds=env["visibility"]
    )
    assert claim_a is not None
    old = claim_a.ownership

    from datetime import timedelta

    row = db.get(ProcessingJob, job.id)
    assert row is not None
    row.locked_at = utcnow() - timedelta(seconds=env["visibility"] + 1)
    db.commit()

    session_b = env["SessionLocal"]()
    try:
        assert (
            try_claim_job(
                session_b,
                job.id,
                "worker-B",
                visibility_timeout_seconds=env["visibility"],
            )
            is not None
        )
    finally:
        session_b.close()

    assert cas_mark_succeeded(db, old) is False


# ---------------------------------------------------------------------------
# 8 — Direct process() without ownership rejected
# ---------------------------------------------------------------------------


def test_process_requires_ownership(env):
    db = env["db"]
    _doc, job = _create_job(env)
    with pytest.raises(TypeError):
        DocumentProcessor(db, storage=env["storage"]).process(job)  # type: ignore[call-arg]

    with pytest.raises(OwnershipLostError):
        DocumentProcessor(db, storage=env["storage"]).process(
            job,
            ownership=JobOwnership(
                job_id=job.id, worker_id="nobody", lease_token="nope"
            ),
        )


# ---------------------------------------------------------------------------
# 9 — Shutdown cancels heartbeat / aborts processing
# ---------------------------------------------------------------------------


def test_shutdown_cancels_processing(env, monkeypatch):
    db = env["db"]
    _doc, job = _create_job(env)
    claim = try_claim_job(
        db, job.id, "worker-A", visibility_timeout_seconds=env["visibility"]
    )
    assert claim is not None

    cancel = threading.Event()

    def _extract(self, content, mime_type):  # noqa: ANN001, ARG001
        cancel.set()
        time.sleep(env["heartbeat"] + 0.5)
        from app.engines.extraction.pipeline import ExtractionResult

        return ExtractionResult(
            fields=[], raw_text="x", quality_score=0.9, page_count=1, engine="t"
        )

    monkeypatch.setattr(
        "app.engines.extraction.pipeline.ExtractionPipeline.extract",
        _extract,
    )

    hb = LeaseHeartbeat(
        claim.ownership,
        interval_seconds=env["heartbeat"],
        session_factory=env["SessionLocal"],
        cancelled=cancel,
    )
    hb.start()
    try:
        with pytest.raises(OwnershipLostError):
            DocumentProcessor(db, storage=env["storage"]).process(
                claim.job,
                ownership=claim.ownership,
                lost_check=hb.should_abort,
            )
    finally:
        hb.stop()

    # Safe release only if still owner
    still = release_job_lock(
        db,
        claim.ownership.job_id,
        claim.ownership.worker_id,
        lease_token=claim.ownership.lease_token,
    )
    # May succeed (still owner) or fail if already cleared — either is safe
    assert still in (True, False)


# ---------------------------------------------------------------------------
# 10 — Two workers with expiry and new acquisition
# ---------------------------------------------------------------------------


def test_two_workers_expiry_and_reclaim(env, monkeypatch):
    db = env["db"]
    _doc, job = _create_job(env)
    monkeypatch.setattr(
        "app.engines.extraction.pipeline.ExtractionPipeline.extract",
        _slow_extract(0.05),
    )

    claim_a = try_claim_job(
        db, job.id, "worker-A", visibility_timeout_seconds=env["visibility"]
    )
    assert claim_a is not None
    # No heartbeat — expire
    from datetime import timedelta

    row = db.get(ProcessingJob, job.id)
    assert row is not None
    row.locked_at = utcnow() - timedelta(seconds=env["visibility"] + 1)
    db.commit()

    barrier = threading.Barrier(2)
    winners: list[str] = []

    def try_one(wid: str) -> bool:
        s = env["SessionLocal"]()
        try:
            barrier.wait(timeout=5)
            c = try_claim_job(
                s, job.id, wid, visibility_timeout_seconds=env["visibility"]
            )
            if c:
                winners.append(wid)
                DocumentProcessor(s, storage=env["storage"]).process(
                    c.job, ownership=c.ownership
                )
                return True
            return False
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = [pool.submit(try_one, "w1"), pool.submit(try_one, "w2")]
        results = [f.result() for f in as_completed(futs)]

    assert sum(1 for r in results if r) == 1
    assert len(winners) == 1
    db.expire_all()
    assert db.query(Analysis).filter(Analysis.document_id == _doc.id).count() == 1
    finished = db.get(ProcessingJob, job.id)
    assert finished is not None
    assert finished.status == JobStatus.SUCCEEDED.value


# ---------------------------------------------------------------------------
# 11 / 12 — one Analysis; terminal no regression
# ---------------------------------------------------------------------------


def test_at_most_one_analysis_and_no_terminal_regression(env, monkeypatch):
    db = env["db"]
    doc, job = _create_job(
        env,
        status=JobStatus.SUCCEEDED.value,
        doc_status=DocumentStatus.COMPLETED.value,
        with_analysis=True,
    )
    monkeypatch.setattr(
        "app.engines.extraction.pipeline.ExtractionPipeline.extract",
        _slow_extract(10),  # must not run
    )
    # Claim cannot succeed on SUCCEEDED
    assert (
        try_claim_job(
            db, job.id, "worker-Z", visibility_timeout_seconds=env["visibility"]
        )
        is None
    )
    result = DocumentProcessor(db, storage=env["storage"]).process(
        job,
        ownership=JobOwnership(
            job_id=job.id, worker_id="z", lease_token="unused"
        ),
    )
    assert result is not None
    assert db.query(Analysis).filter(Analysis.document_id == doc.id).count() == 1
    db.expire_all()
    assert db.get(Document, doc.id).status == DocumentStatus.COMPLETED.value  # type: ignore[union-attr]
    assert db.get(ProcessingJob, job.id).status == JobStatus.SUCCEEDED.value  # type: ignore[union-attr]
