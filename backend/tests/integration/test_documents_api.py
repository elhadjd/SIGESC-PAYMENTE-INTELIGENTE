"""Document upload, processing, multi-tenant isolation tests."""

from __future__ import annotations

from app.models.processing_job import ProcessingJob
from app.services.processing import DocumentProcessor
from app.services.storage import StorageService

from tests.conftest import SAMPLE_RECEIPT_TEXT, make_synthetic_image, make_synthetic_pdf


def _process_queued(db_engine, queue, storage_root):
    """Synchronously drain queue and process jobs (simulates worker with claim)."""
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


def test_upload_pdf_and_process(client, application_with_key, db_engine, queue, storage_root):
    app, api_key = application_with_key
    pdf = make_synthetic_pdf(SAMPLE_RECEIPT_TEXT)
    resp = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": api_key},
        files={"file": ("receipt.pdf", pdf, "application/pdf")},
        data={
            "expected_amount": "15000.00",
            "expected_currency": "AOA",
            "expected_beneficiary": "ZYVO Lda",
            "expected_account": "9876543210",
            "expected_reference": "REF-TEST-001",
            "expected_date": "15/03/2026",
            "external_reference": "INV-100",
        },
    )
    assert resp.status_code == 202, resp.text
    doc_id = resp.json()["id"]
    assert resp.json()["status"] == "QUEUED"
    assert len(resp.json()["sha256"]) == 64

    _process_queued(db_engine, queue, storage_root)

    detail = client.get(
        f"/api/v1/documents/{doc_id}",
        headers={"X-API-Key": api_key},
    )
    assert detail.status_code == 200
    assert detail.json()["status"] in {"COMPLETED", "MANUAL_REVIEW"}
    analysis_id = detail.json()["latest_analysis_id"]
    assert analysis_id

    analysis = client.get(
        f"/api/v1/analyses/{analysis_id}",
        headers={"X-API-Key": api_key},
    )
    assert analysis.status_code == 200
    body = analysis.json()
    assert body["financial_verification_status"] == "PENDING"
    assert body["document_quality_score"] is not None
    assert body["fraud_risk_score"] is not None
    assert isinstance(body["extracted_fields"], list)
    assert isinstance(body["verification_checks"], list)
    field_names = {f["field_name"] for f in body["extracted_fields"]}
    assert "amount" in field_names


def test_upload_image(client, application_with_key, db_engine, queue, storage_root):
    _, api_key = application_with_key
    img = make_synthetic_image(
        [
            "Beneficiario: ZYVO Lda",
            "Valor: 250,00 AOA",
            "Referencia: IMG-REF-1",
            "Data: 10/03/2026",
        ]
    )
    resp = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": api_key},
        files={"file": ("scan.png", img, "image/png")},
        data={"expected_amount": "250.00", "expected_currency": "AOA"},
    )
    assert resp.status_code == 202
    _process_queued(db_engine, queue, storage_root)
    detail = client.get(f"/api/v1/documents/{resp.json()['id']}", headers={"X-API-Key": api_key})
    assert detail.status_code == 200


def test_reject_invalid_file(client, application_with_key):
    _, api_key = application_with_key
    resp = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": api_key},
        files={"file": ("bad.exe", b"MZ\x00\x00fake", "application/octet-stream")},
    )
    assert resp.status_code == 400


def test_same_app_same_sha_different_keys_creates_independent_docs(
    client, application_with_key, db_engine, queue, storage_root
):
    """Same app may register the same bytes under different idempotency keys."""
    _, api_key = application_with_key
    pdf = make_synthetic_pdf("unique content for dup test REF-DUP-X")
    r1 = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": api_key},
        files={"file": ("a.pdf", pdf, "application/pdf")},
        data={"idempotency_key": "idem-1"},
    )
    assert r1.status_code == 202
    r2 = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": api_key},
        files={"file": ("b.pdf", pdf, "application/pdf")},
        data={"idempotency_key": "idem-2"},
    )
    assert r2.status_code == 202
    assert r2.json()["sha256"] == r1.json()["sha256"]
    assert r2.json()["id"] != r1.json()["id"]


def test_idempotency(client, application_with_key):
    _, api_key = application_with_key
    pdf = make_synthetic_pdf("idempotency content AAA")
    r1 = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": api_key, "Idempotency-Key": "same-key"},
        files={"file": ("a.pdf", pdf, "application/pdf")},
    )
    r2 = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": api_key, "Idempotency-Key": "same-key"},
        files={"file": ("a.pdf", pdf, "application/pdf")},
    )
    assert r1.status_code == 202 and r2.status_code == 202
    assert r1.json()["id"] == r2.json()["id"]


def test_multi_tenant_isolation(client, admin_token, application_with_key, db, db_engine, queue):
    from app.core.security import generate_api_key, hash_password
    from app.models.application import ApiCredential, Application
    from app.models.enums import ApplicationStatus, CredentialStatus
    from app.models.tenant import AdminUser, Tenant

    app_a, key_a = application_with_key
    # Create second tenant + app
    tenant_b = Tenant(name="Other", slug="other-tenant", is_active=True)
    db.add(tenant_b)
    db.flush()
    db.add(
        AdminUser(
            tenant_id=tenant_b.id,
            email="other@example.com",
            full_name="Other",
            password_hash=hash_password("secure-password-123"),
            is_active=True,
            is_superadmin=True,
        )
    )
    app_b = Application(
        tenant_id=tenant_b.id,
        name="Other App",
        slug="other-app",
        status=ApplicationStatus.ACTIVE.value,
    )
    db.add(app_b)
    db.flush()
    full, prefix, kh = generate_api_key()
    db.add(
        ApiCredential(
            application_id=app_b.id,
            tenant_id=tenant_b.id,
            name="k",
            key_prefix=prefix,
            key_hash=kh,
            status=CredentialStatus.ACTIVE.value,
        )
    )
    db.commit()

    pdf = make_synthetic_pdf("tenant A secret doc")
    uploaded = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": key_a},
        files={"file": ("a.pdf", pdf, "application/pdf")},
    )
    doc_id = uploaded.json()["id"]

    # Tenant B must not see it
    denied = client.get(f"/api/v1/documents/{doc_id}", headers={"X-API-Key": full})
    assert denied.status_code == 404


def test_document_file_protected(client, application_with_key, db_engine, queue, storage_root):
    _, api_key = application_with_key
    pdf = make_synthetic_pdf("protected file content")
    uploaded = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": api_key},
        files={"file": ("p.pdf", pdf, "application/pdf")},
    )
    doc_id = uploaded.json()["id"]

    # Unauthenticated
    assert client.get(f"/api/v1/documents/{doc_id}/file").status_code == 401

    # Authenticated
    ok = client.get(f"/api/v1/documents/{doc_id}/file", headers={"X-API-Key": api_key})
    assert ok.status_code == 200
    assert ok.content[:4] == b"%PDF"


def test_health_endpoints(client):
    live = client.get("/api/v1/health/live")
    assert live.status_code == 200
    ready = client.get("/api/v1/health/ready")
    assert ready.status_code == 200
    assert ready.json()["status"] == "ready"


def test_processing_idempotent(client, application_with_key, db_engine, queue, storage_root):
    """Re-processing a completed document must not create duplicate analyses."""
    from app.models.analysis import Analysis
    from sqlalchemy.orm import sessionmaker

    _, api_key = application_with_key
    pdf = make_synthetic_pdf(SAMPLE_RECEIPT_TEXT + "\nUNIQUE-PROC-1")
    resp = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": api_key},
        files={"file": ("r.pdf", pdf, "application/pdf")},
    )
    doc_id = resp.json()["id"]
    _process_queued(db_engine, queue, storage_root)

    Session = sessionmaker(bind=db_engine)
    db = Session()
    try:
        from app.services.job_claim import JobOwnership

        job = db.query(ProcessingJob).filter(ProcessingJob.document_id == doc_id).first()
        assert job is not None
        # Force re-run of already-SUCCEEDED job (ownership token unused on terminal skip)
        processor = DocumentProcessor(db, storage=StorageService())
        processor.process(
            job,
            ownership=JobOwnership(
                job_id=job.id, worker_id="reentry", lease_token="unused"
            ),
        )
        count = db.query(Analysis).filter(Analysis.document_id == doc_id).count()
        assert count == 1
    finally:
        db.close()
