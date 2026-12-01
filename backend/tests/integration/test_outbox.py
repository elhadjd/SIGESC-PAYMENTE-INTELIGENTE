"""Sprint A2.3 — transactional outbox + dispatcher tests."""

from __future__ import annotations

import json

import pytest
from app.models.document import Document
from app.models.enums import DocumentStatus, JobStatus
from app.models.mixins import utcnow
from app.models.outbox import OutboxEvent, OutboxStatus
from app.models.processing_job import ProcessingJob
from app.services.document_service import DocumentService
from app.services.outbox_dispatcher import OutboxDispatcher
from app.services.processing import DocumentProcessor
from sqlalchemy.orm import Session

from tests.conftest import make_synthetic_pdf


@pytest.mark.asyncio
async def test_document_job_outbox_same_transaction(db: Session, queue, storage_root):
    from app.core.security import generate_api_key, hash_password
    from app.models.application import ApiCredential, Application
    from app.models.enums import ApplicationStatus, CredentialStatus
    from app.models.tenant import AdminUser, Tenant

    tenant = Tenant(name="Obx", slug="obx-1", is_active=True)
    db.add(tenant)
    db.flush()
    db.add(
        AdminUser(
            tenant_id=tenant.id,
            email="obx@example.com",
            full_name="A",
            password_hash=hash_password("secure-password-123"),
            is_active=True,
            is_superadmin=True,
        )
    )
    app = Application(
        tenant_id=tenant.id,
        name="a",
        slug="obx-app",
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

    pdf = make_synthetic_pdf("outbox same tx")
    service = DocumentService(db, queue=queue)
    doc, created = await service.accept_upload(
        tenant_id=tenant.id,
        application_id=app.id,
        filename="a.pdf",
        content=pdf,
        idempotency_key="obx-1",
    )
    assert created
    job = db.query(ProcessingJob).filter(ProcessingJob.document_id == doc.id).one()
    event = db.query(OutboxEvent).filter(OutboxEvent.job_id == job.id).one()
    assert event.tenant_id == tenant.id
    assert event.application_id == app.id
    assert event.document_id == doc.id
    # Immediate publish should succeed with fakeredis
    assert event.status == OutboxStatus.PUBLISHED
    assert job.queue_message_id == event.id


@pytest.mark.asyncio
async def test_commit_failure_no_outbox(db: Session, queue, storage_root, monkeypatch):
    from app.core.security import generate_api_key, hash_password
    from app.models.application import ApiCredential, Application
    from app.models.enums import ApplicationStatus, CredentialStatus
    from app.models.tenant import AdminUser, Tenant

    tenant = Tenant(name="Obx2", slug="obx-2", is_active=True)
    db.add(tenant)
    db.flush()
    db.add(
        AdminUser(
            tenant_id=tenant.id,
            email="obx2@example.com",
            full_name="A",
            password_hash=hash_password("secure-password-123"),
            is_active=True,
            is_superadmin=True,
        )
    )
    app = Application(
        tenant_id=tenant.id,
        name="a",
        slug="obx-app-2",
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

    service = DocumentService(db, queue=queue)
    original_commit = db.commit

    def boom():
        raise RuntimeError("commit failed")

    monkeypatch.setattr(db, "commit", boom)
    with pytest.raises(RuntimeError, match="commit failed"):
        await service.accept_upload(
            tenant_id=tenant.id,
            application_id=app.id,
            filename="a.pdf",
            content=make_synthetic_pdf("no outbox"),
        )
    monkeypatch.setattr(db, "commit", original_commit)
    db.rollback()
    assert db.query(OutboxEvent).count() == 0
    assert db.query(Document).count() == 0


@pytest.mark.asyncio
async def test_redis_down_keeps_pending_outbox(db: Session, queue, storage_root, monkeypatch):
    from app.core.security import generate_api_key, hash_password
    from app.models.application import ApiCredential, Application
    from app.models.enums import ApplicationStatus, CredentialStatus
    from app.models.tenant import AdminUser, Tenant

    tenant = Tenant(name="Obx3", slug="obx-3", is_active=True)
    db.add(tenant)
    db.flush()
    db.add(
        AdminUser(
            tenant_id=tenant.id,
            email="obx3@example.com",
            full_name="A",
            password_hash=hash_password("secure-password-123"),
            is_active=True,
            is_superadmin=True,
        )
    )
    app = Application(
        tenant_id=tenant.id,
        name="a",
        slug="obx-app-3",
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

    monkeypatch.setattr(
        queue,
        "enqueue_with_id",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("redis down")),
    )
    service = DocumentService(db, queue=queue)
    doc, _ = await service.accept_upload(
        tenant_id=tenant.id,
        application_id=app.id,
        filename="a.pdf",
        content=make_synthetic_pdf("redis down outbox"),
    )
    event = db.query(OutboxEvent).filter(OutboxEvent.document_id == doc.id).one()
    assert event.status in {OutboxStatus.PENDING, OutboxStatus.PUBLISHING}
    # Document persisted
    assert db.get(Document, doc.id) is not None


def test_dispatcher_recovers_pending(db: Session, queue, storage_root):
    from app.core.security import generate_api_key, hash_password
    from app.models.application import ApiCredential, Application
    from app.models.enums import ApplicationStatus, CredentialStatus
    from app.models.mixins import new_uuid
    from app.models.tenant import AdminUser, Tenant

    tenant = Tenant(name="Obx4", slug="obx-4", is_active=True)
    db.add(tenant)
    db.flush()
    db.add(
        AdminUser(
            tenant_id=tenant.id,
            email="obx4@example.com",
            full_name="A",
            password_hash=hash_password("secure-password-123"),
            is_active=True,
            is_superadmin=True,
        )
    )
    app = Application(
        tenant_id=tenant.id,
        name="a",
        slug="obx-app-4",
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
    doc_id = new_uuid()
    job_id = new_uuid()
    db.add(
        Document(
            id=doc_id,
            tenant_id=tenant.id,
            application_id=app.id,
            original_filename="x.pdf",
            stored_path="/tmp/x",
            mime_type="application/pdf",
            extension=".pdf",
            size_bytes=1,
            sha256="e" * 64,
            status=DocumentStatus.QUEUED.value,
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    )
    db.add(
        ProcessingJob(
            id=job_id,
            tenant_id=tenant.id,
            document_id=doc_id,
            idempotency_key=f"doc:{doc_id}:process",
            status=JobStatus.PENDING.value,
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    )
    event = OutboxEvent(
        tenant_id=tenant.id,
        application_id=app.id,
        document_id=doc_id,
        job_id=job_id,
        event_type="document.process",
        payload_json=json.dumps(
            {"job_id": job_id, "document_id": doc_id, "tenant_id": tenant.id, "attempt": 0}
        ),
        status=OutboxStatus.PENDING,
        next_attempt_at=utcnow(),
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    db.add(event)
    db.commit()

    stats = OutboxDispatcher(db, queue=queue).dispatch_batch()
    assert stats.published == 1
    db.refresh(event)
    assert event.status == OutboxStatus.PUBLISHED
    raw = queue.client.rpop(queue.queue_key)
    assert raw is not None
    payload = json.loads(raw)
    assert payload["message_id"] == event.id
    assert payload["job_id"] == job_id


def test_duplicate_publish_worker_skips(db: Session, queue, storage_root):
    """Simulate Redis publish twice; processor must not regress COMPLETED."""
    from app.core.security import generate_api_key, hash_password
    from app.models.analysis import Analysis
    from app.models.application import ApiCredential, Application
    from app.models.enums import ApplicationStatus, CredentialStatus, FinancialVerificationStatus
    from app.models.mixins import new_uuid
    from app.models.tenant import AdminUser, Tenant
    from app.services.storage import StorageService

    tenant = Tenant(name="Obx5", slug="obx-5", is_active=True)
    db.add(tenant)
    db.flush()
    db.add(
        AdminUser(
            tenant_id=tenant.id,
            email="obx5@example.com",
            full_name="A",
            password_hash=hash_password("secure-password-123"),
            is_active=True,
            is_superadmin=True,
        )
    )
    app = Application(
        tenant_id=tenant.id,
        name="a",
        slug="obx-app-5",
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
    doc_id = new_uuid()
    job_id = new_uuid()
    storage = StorageService()
    path = storage.save_sync(tenant.id, doc_id, ".pdf", make_synthetic_pdf("dup"))
    db.add(
        Document(
            id=doc_id,
            tenant_id=tenant.id,
            application_id=app.id,
            original_filename="x.pdf",
            stored_path=path,
            mime_type="application/pdf",
            extension=".pdf",
            size_bytes=10,
            sha256="f" * 64,
            status=DocumentStatus.COMPLETED.value,
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    )
    db.add(
        ProcessingJob(
            id=job_id,
            tenant_id=tenant.id,
            document_id=doc_id,
            idempotency_key=f"doc:{doc_id}:process",
            status=JobStatus.SUCCEEDED.value,
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    )
    db.add(
        Analysis(
            tenant_id=tenant.id,
            document_id=doc_id,
            application_id=app.id,
            financial_verification_status=FinancialVerificationStatus.PENDING.value,
            processing_status=DocumentStatus.COMPLETED.value,
            engine_version="0.1.0",
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    )
    db.commit()

    from app.services.job_claim import JobOwnership

    job = db.get(ProcessingJob, job_id)
    assert job is not None
    result = DocumentProcessor(db, storage=storage).process(
        job,
        ownership=JobOwnership(
            job_id=job.id, worker_id="reentry", lease_token="unused"
        ),
    )
    db.refresh(db.get(Document, doc_id))
    assert db.get(Document, doc_id).status == DocumentStatus.COMPLETED.value
    assert result is not None
    assert db.query(Analysis).filter(Analysis.document_id == doc_id).count() == 1


def test_concurrent_dispatcher_leases(db: Session, queue, storage_root):
    from app.core.security import generate_api_key, hash_password
    from app.models.application import ApiCredential, Application
    from app.models.enums import ApplicationStatus, CredentialStatus
    from app.models.mixins import new_uuid
    from app.models.tenant import AdminUser, Tenant

    tenant = Tenant(name="Obx6", slug="obx-6", is_active=True)
    db.add(tenant)
    db.flush()
    db.add(
        AdminUser(
            tenant_id=tenant.id,
            email="obx6@example.com",
            full_name="A",
            password_hash=hash_password("secure-password-123"),
            is_active=True,
            is_superadmin=True,
        )
    )
    app = Application(
        tenant_id=tenant.id,
        name="a",
        slug="obx-app-6",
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
    doc_id = new_uuid()
    job_id = new_uuid()
    db.add(
        Document(
            id=doc_id,
            tenant_id=tenant.id,
            application_id=app.id,
            original_filename="x.pdf",
            stored_path="/tmp/x",
            mime_type="application/pdf",
            extension=".pdf",
            size_bytes=1,
            sha256="1" * 64,
            status=DocumentStatus.QUEUED.value,
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    )
    db.add(
        ProcessingJob(
            id=job_id,
            tenant_id=tenant.id,
            document_id=doc_id,
            idempotency_key=f"doc:{doc_id}:process",
            status=JobStatus.PENDING.value,
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    )
    event = OutboxEvent(
        tenant_id=tenant.id,
        application_id=app.id,
        document_id=doc_id,
        job_id=job_id,
        event_type="document.process",
        payload_json=json.dumps(
            {"job_id": job_id, "document_id": doc_id, "tenant_id": tenant.id, "attempt": 0}
        ),
        status=OutboxStatus.PENDING,
        next_attempt_at=utcnow(),
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    db.add(event)
    db.commit()

    d1 = OutboxDispatcher(db, queue=queue, owner_id="d1")
    # Claim via first dispatcher
    claimed = d1._claim_events(utcnow(), 10)
    assert len(claimed) == 1
    # Second dispatcher should not claim leased event (lease not expired)
    d2 = OutboxDispatcher(db, queue=queue, owner_id="d2")
    claimed2 = d2._claim_events(utcnow(), 10)
    assert claimed2 == []
