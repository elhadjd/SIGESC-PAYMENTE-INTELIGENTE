"""Sprint A1 — SHA dedup isolation and idempotency tests.

Uses the default SQLite fixtures for functional isolation tests.
Concurrency / UNIQUE enforcement against MySQL is in test_mysql_concurrency.py.
"""

from __future__ import annotations

from app.core.security import generate_api_key, hash_password
from app.models.application import ApiCredential, Application
from app.models.enums import ApplicationStatus, CredentialStatus
from app.models.processing_job import ProcessingJob
from app.models.tenant import AdminUser, Tenant
from app.services.processing import DocumentProcessor
from app.services.storage import StorageService

from tests.conftest import SAMPLE_RECEIPT_TEXT, make_synthetic_pdf


def _make_app(db, tenant_id: str, slug: str) -> tuple[Application, str]:
    app = Application(
        tenant_id=tenant_id,
        name=slug,
        slug=slug,
        status=ApplicationStatus.ACTIVE.value,
    )
    db.add(app)
    db.flush()
    full, prefix, kh = generate_api_key()
    db.add(
        ApiCredential(
            application_id=app.id,
            tenant_id=tenant_id,
            name="default",
            key_prefix=prefix,
            key_hash=kh,
            status=CredentialStatus.ACTIVE.value,
        )
    )
    db.commit()
    db.refresh(app)
    return app, full


def _process_queued(db_engine, queue):
    import json
    import uuid

    from app.services.job_claim import try_claim_job
    from sqlalchemy.orm import sessionmaker

    Session = sessionmaker(bind=db_engine)
    while True:
        raw = queue.client.rpop(queue.queue_key)
        if raw is None:
            break
        payload = json.loads(raw)
        db = Session()
        try:
            job = db.get(ProcessingJob, payload["job_id"])
            assert job is not None
            claim = try_claim_job(
                db,
                job.id,
                f"test-{uuid.uuid4().hex[:8]}",
                visibility_timeout_seconds=300,
            )
            assert claim is not None
            DocumentProcessor(db, storage=StorageService()).process(
                claim.job, ownership=claim.ownership
            )
        finally:
            db.close()


def test_idempotent_same_key_same_content(client, application_with_key):
    _, api_key = application_with_key
    pdf = make_synthetic_pdf("idem same content ZZZ-1")
    r1 = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": api_key},
        files={"file": ("a.pdf", pdf, "application/pdf")},
        data={
            "idempotency_key": "key-same",
            "expected_amount": "10.00",
            "expected_currency": "AOA",
        },
    )
    r2 = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": api_key},
        files={"file": ("a.pdf", pdf, "application/pdf")},
        data={
            "idempotency_key": "key-same",
            "expected_amount": "10.00",
            "expected_currency": "AOA",
        },
    )
    assert r1.status_code == 202 and r2.status_code == 202
    assert r1.json()["id"] == r2.json()["id"]
    assert "Idempotent" in r2.json()["message"]


def test_idempotent_same_key_different_content_conflict(client, application_with_key):
    _, api_key = application_with_key
    pdf1 = make_synthetic_pdf("content A for conflict")
    pdf2 = make_synthetic_pdf("content B for conflict")
    r1 = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": api_key},
        files={"file": ("a.pdf", pdf1, "application/pdf")},
        data={"idempotency_key": "key-conflict", "expected_amount": "10.00"},
    )
    assert r1.status_code == 202
    r2 = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": api_key},
        files={"file": ("b.pdf", pdf2, "application/pdf")},
        data={"idempotency_key": "key-conflict", "expected_amount": "10.00"},
    )
    assert r2.status_code == 409


def test_idempotent_same_key_different_expected_meta_conflict(client, application_with_key):
    _, api_key = application_with_key
    pdf = make_synthetic_pdf("meta conflict content")
    r1 = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": api_key},
        files={"file": ("a.pdf", pdf, "application/pdf")},
        data={"idempotency_key": "key-meta", "expected_amount": "10.00"},
    )
    assert r1.status_code == 202
    r2 = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": api_key},
        files={"file": ("a.pdf", pdf, "application/pdf")},
        data={"idempotency_key": "key-meta", "expected_amount": "99.00"},
    )
    assert r2.status_code == 409


def test_cross_app_same_sha_independent_documents(
    client, tenant_admin, db, db_engine, queue, storage_root
):
    tenant, _ = tenant_admin
    app_a, key_a = _make_app(db, tenant.id, "sigesc-a")
    app_b, key_b = _make_app(db, tenant.id, "hotel-b")
    pdf = make_synthetic_pdf(SAMPLE_RECEIPT_TEXT + "\nCROSS-APP-SHA")

    r_a = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": key_a},
        files={"file": ("a.pdf", pdf, "application/pdf")},
        data={"idempotency_key": "a-1", "expected_reference": "REF-A"},
    )
    r_b = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": key_b},
        files={"file": ("b.pdf", pdf, "application/pdf")},
        data={"idempotency_key": "b-1", "expected_reference": "REF-B"},
    )
    assert r_a.status_code == 202 and r_b.status_code == 202
    assert r_a.json()["sha256"] == r_b.json()["sha256"]
    assert r_a.json()["id"] != r_b.json()["id"]
    # Must not echo the other app's id/status as a shared resource
    assert r_b.json()["id"] != r_a.json()["id"]
    assert r_b.json()["status"] == "QUEUED"


def test_cross_tenant_same_sha_independent(client, tenant_admin, db, db_engine, queue):
    tenant_a, _ = tenant_admin
    tenant_b = Tenant(name="Tenant B", slug="tenant-b-iso", is_active=True)
    db.add(tenant_b)
    db.flush()
    db.add(
        AdminUser(
            tenant_id=tenant_b.id,
            email="admin-b@example.com",
            full_name="Admin B",
            password_hash=hash_password("secure-password-123"),
            is_active=True,
            is_superadmin=True,
        )
    )
    db.commit()
    _, key_a = _make_app(db, tenant_a.id, "app-ta")
    _, key_b = _make_app(db, tenant_b.id, "app-tb")
    pdf = make_synthetic_pdf("cross tenant sha content")

    r_a = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": key_a},
        files={"file": ("a.pdf", pdf, "application/pdf")},
    )
    r_b = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": key_b},
        files={"file": ("b.pdf", pdf, "application/pdf")},
    )
    assert r_a.status_code == 202 and r_b.status_code == 202
    assert r_a.json()["id"] != r_b.json()["id"]
    assert r_a.json()["sha256"] == r_b.json()["sha256"]


def test_app_b_cannot_read_app_a_document_or_analysis(
    client, tenant_admin, db, db_engine, queue, storage_root
):
    tenant, _ = tenant_admin
    _, key_a = _make_app(db, tenant.id, "app-read-a")
    _, key_b = _make_app(db, tenant.id, "app-read-b")
    pdf = make_synthetic_pdf(SAMPLE_RECEIPT_TEXT + "\nISO-READ")

    uploaded = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": key_a},
        files={"file": ("a.pdf", pdf, "application/pdf")},
        data={"expected_amount": "15000.00", "expected_currency": "AOA"},
    )
    assert uploaded.status_code == 202
    doc_id = uploaded.json()["id"]
    _process_queued(db_engine, queue)

    detail_a = client.get(f"/api/v1/documents/{doc_id}", headers={"X-API-Key": key_a})
    assert detail_a.status_code == 200
    analysis_id = detail_a.json()["latest_analysis_id"]
    assert analysis_id

    assert client.get(f"/api/v1/documents/{doc_id}", headers={"X-API-Key": key_b}).status_code == 404
    assert (
        client.get(f"/api/v1/analyses/{analysis_id}", headers={"X-API-Key": key_b}).status_code
        == 404
    )
    assert (
        client.get(f"/api/v1/documents/{doc_id}/file", headers={"X-API-Key": key_b}).status_code
        == 404
    )


def test_hash_collision_response_does_not_leak_other_app(
    client, tenant_admin, db, db_engine, queue
):
    tenant, _ = tenant_admin
    _, key_a = _make_app(db, tenant.id, "leak-a")
    _, key_b = _make_app(db, tenant.id, "leak-b")
    pdf = make_synthetic_pdf("leak test content unique")

    r_a = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": key_a},
        files={"file": ("a.pdf", pdf, "application/pdf")},
    )
    id_a = r_a.json()["id"]

    r_b = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": key_b},
        files={"file": ("b.pdf", pdf, "application/pdf")},
    )
    body = r_b.json()
    assert r_b.status_code == 202
    assert body["id"] != id_a
    assert id_a not in str(body)
    assert body["status"] == "QUEUED"


def test_antifraud_hash_reuse_does_not_expose_foreign_ids(
    client, tenant_admin, db, db_engine, queue, storage_root
):
    from app.models.document import Document

    tenant, _ = tenant_admin
    _, key_a = _make_app(db, tenant.id, "fraud-a")
    _, key_b = _make_app(db, tenant.id, "fraud-b")
    pdf = make_synthetic_pdf(SAMPLE_RECEIPT_TEXT + "\nFRAUD-HASH")

    r_a = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": key_a},
        files={"file": ("a.pdf", pdf, "application/pdf")},
    )
    id_a = r_a.json()["id"]
    r_b = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": key_b},
        files={"file": ("b.pdf", pdf, "application/pdf")},
    )
    id_b = r_b.json()["id"]

    doc_b = db.get(Document, id_b)
    assert doc_b is not None
    assert doc_b.duplicate_hash_in_tenant is True
    assert doc_b.error_message is None
    assert "hash_reused" not in (doc_b.error_message or "")

    detail_b_pre = client.get(f"/api/v1/documents/{id_b}", headers={"X-API-Key": key_b})
    assert detail_b_pre.status_code == 200
    # Internal antifraud column is not part of the consumer API contract
    assert "duplicate_hash_in_tenant" not in detail_b_pre.json()
    assert detail_b_pre.json().get("error_message") is None

    _process_queued(db_engine, queue)

    detail_b = client.get(f"/api/v1/documents/{id_b}", headers={"X-API-Key": key_b})
    analysis_id = detail_b.json()["latest_analysis_id"]
    analysis = client.get(
        f"/api/v1/analyses/{analysis_id}", headers={"X-API-Key": key_b}
    ).json()

    assert analysis["financial_verification_status"] == "PENDING"

    db.refresh(doc_b)
    assert doc_b.duplicate_hash_in_tenant is True
    assert doc_b.error_message is None

    blob = str(analysis)
    assert id_a not in blob
    for alert in analysis.get("fraud_alerts", []):
        assert id_a not in (alert.get("evidence") or "")
        assert id_a not in (alert.get("message") or "")
    for check in analysis.get("verification_checks", []):
        assert id_a not in (check.get("actual_value") or "")
        assert id_a not in (check.get("message") or "")


def test_idempotency_key_with_pipe_in_metadata(client, application_with_key):
    _, api_key = application_with_key
    pdf = make_synthetic_pdf("pipe meta fingerprint")
    r1 = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": api_key},
        files={"file": ("a.pdf", pdf, "application/pdf")},
        data={
            "idempotency_key": "pipe-key",
            "external_reference": "foo|bar",
            "expected_amount": "10.00",
        },
    )
    r2 = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": api_key},
        files={"file": ("a.pdf", pdf, "application/pdf")},
        data={
            "idempotency_key": "pipe-key",
            "external_reference": "foo|bar",
            "expected_amount": "10.00",
        },
    )
    assert r1.status_code == 202 and r2.status_code == 202
    assert r1.json()["id"] == r2.json()["id"]

    r3 = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": api_key},
        files={"file": ("a.pdf", pdf, "application/pdf")},
        data={
            "idempotency_key": "pipe-key",
            "external_reference": "foo",
            "expected_amount": "bar|10.00",
        },
    )
    assert r3.status_code == 409


def test_different_apps_do_not_share_idempotency_key(
    client, tenant_admin, db, db_engine, queue
):
    tenant, _ = tenant_admin
    _, key_a = _make_app(db, tenant.id, "idem-a")
    _, key_b = _make_app(db, tenant.id, "idem-b")
    pdf = make_synthetic_pdf("shared key different apps")

    r_a = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": key_a},
        files={"file": ("a.pdf", pdf, "application/pdf")},
        data={"idempotency_key": "shared-key"},
    )
    r_b = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": key_b},
        files={"file": ("b.pdf", pdf, "application/pdf")},
        data={"idempotency_key": "shared-key"},
    )
    assert r_a.status_code == 202 and r_b.status_code == 202
    assert r_a.json()["id"] != r_b.json()["id"]
