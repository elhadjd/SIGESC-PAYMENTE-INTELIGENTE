"""Sprint A2.2 — storage reconciler unit tests."""

from __future__ import annotations

import os
import time
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from app.config import get_settings
from app.core.security import generate_api_key, hash_password
from app.models.application import ApiCredential, Application
from app.models.document import Document
from app.models.enums import ApplicationStatus, CredentialStatus, DocumentStatus
from app.models.mixins import new_uuid, utcnow
from app.models.tenant import AdminUser, Tenant
from app.services.storage import StorageService
from app.services.storage_reconciler import (
    FindingAction,
    FindingKind,
    MissingFileClass,
    StorageReconciler,
)
from sqlalchemy.orm import Session


@pytest.fixture()
def storage(storage_root: Path, monkeypatch) -> StorageService:
    get_settings.cache_clear()
    settings = get_settings()
    settings.storage_root = storage_root  # type: ignore[misc]
    settings.storage_reconcile_grace_seconds = 60  # type: ignore[misc]
    settings.storage_reconcile_lock_timeout_seconds = 2  # type: ignore[misc]
    return StorageService(settings=settings)


def _seed_tenant_app(db: Session) -> tuple[Tenant, Application]:
    tenant = Tenant(name="T", slug=f"t-{uuid.uuid4().hex[:8]}", is_active=True)
    db.add(tenant)
    db.flush()
    db.add(
        AdminUser(
            tenant_id=tenant.id,
            email=f"a-{uuid.uuid4().hex[:6]}@example.com",
            full_name="A",
            password_hash=hash_password("secure-password-123"),
            is_active=True,
            is_superadmin=True,
        )
    )
    app = Application(
        tenant_id=tenant.id,
        name="app",
        slug=f"app-{uuid.uuid4().hex[:6]}",
        status=ApplicationStatus.ACTIVE.value,
    )
    db.add(app)
    db.flush()
    _full, prefix, kh = generate_api_key()
    db.add(
        ApiCredential(
            application_id=app.id,
            tenant_id=tenant.id,
            name="default",
            key_prefix=prefix,
            key_hash=kh,
            status=CredentialStatus.ACTIVE.value,
        )
    )
    db.commit()
    return tenant, app


def _plant_final(
    storage: StorageService, tenant_id: str, document_id: str, *, complete: bool = True
) -> Path:
    path = storage.build_path(tenant_id, document_id, ".pdf")
    path.write_bytes(b"%PDF-1.4 orphan")
    path.chmod(0o600)
    if complete:
        storage.mark_document_complete(str(path))
    return path


def _age_path(path: Path, seconds: int) -> None:
    past = time.time() - seconds
    targets = [path]
    if path.is_dir():
        targets.extend(path.rglob("*"))
    elif path.is_file():
        targets.append(path.parent)
        targets.extend(path.parent.rglob("*"))
    for child in targets:
        if child.exists():
            os.utime(child, (past, past))


def test_orphan_identified_dry_run(db: Session, storage: StorageService):
    tenant, _app = _seed_tenant_app(db)
    doc_id = str(uuid.uuid4())
    path = _plant_final(storage, tenant.id, doc_id)
    _age_path(path.parent, 120)

    report = StorageReconciler(db, storage=storage, settings=storage.settings).run(
        dry_run=True, tenant_id=tenant.id
    )
    assert report.dry_run is True
    orphans = [f for f in report.findings if f.kind == FindingKind.ORPHAN_FINAL.value]
    assert len(orphans) >= 1
    assert all(f.action == FindingAction.WOULD_DELETE.value for f in orphans)
    assert path.is_file()


def test_dry_run_does_not_delete(db: Session, storage: StorageService):
    tenant, _ = _seed_tenant_app(db)
    doc_id = str(uuid.uuid4())
    path = _plant_final(storage, tenant.id, doc_id)
    _age_path(path.parent, 120)
    StorageReconciler(db, storage=storage, settings=storage.settings).run(
        dry_run=True, tenant_id=tenant.id
    )
    assert path.is_file()


def test_real_run_deletes_confirmed_orphan(db: Session, storage: StorageService):
    tenant, _ = _seed_tenant_app(db)
    doc_id = str(uuid.uuid4())
    path = _plant_final(storage, tenant.id, doc_id)
    _age_path(path.parent, 120)
    report = StorageReconciler(db, storage=storage, settings=storage.settings).run(
        dry_run=False, tenant_id=tenant.id
    )
    assert report.stats.deleted >= 1
    assert not path.exists()


def test_valid_document_preserved(db: Session, storage: StorageService):
    tenant, app = _seed_tenant_app(db)
    doc_id = new_uuid()
    path = _plant_final(storage, tenant.id, doc_id)
    db.add(
        Document(
            id=doc_id,
            tenant_id=tenant.id,
            application_id=app.id,
            original_filename="a.pdf",
            stored_path=str(path),
            mime_type="application/pdf",
            extension=".pdf",
            size_bytes=10,
            sha256="a" * 64,
            status=DocumentStatus.QUEUED.value,
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    )
    db.commit()
    _age_path(path.parent, 120)
    StorageReconciler(db, storage=storage, settings=storage.settings).run(
        dry_run=False, tenant_id=tenant.id
    )
    assert path.is_file()


def test_tenant_b_untouched(db: Session, storage: StorageService):
    tenant_a, _ = _seed_tenant_app(db)
    tenant_b, _ = _seed_tenant_app(db)
    path_a = _plant_final(storage, tenant_a.id, str(uuid.uuid4()))
    path_b = _plant_final(storage, tenant_b.id, str(uuid.uuid4()))
    _age_path(path_a.parent, 120)
    _age_path(path_b.parent, 120)
    StorageReconciler(db, storage=storage, settings=storage.settings).run(
        dry_run=False, tenant_id=tenant_a.id
    )
    assert not path_a.exists()
    assert path_b.is_file()


def test_recent_orphan_preserved(db: Session, storage: StorageService):
    tenant, _ = _seed_tenant_app(db)
    path = _plant_final(storage, tenant.id, str(uuid.uuid4()))
    report = StorageReconciler(db, storage=storage, settings=storage.settings).run(
        dry_run=False, tenant_id=tenant.id
    )
    assert path.is_file()
    assert any(f.kind == FindingKind.PRESERVED_RECENT.value for f in report.findings)


def test_active_staging_preserved(db: Session, storage: StorageService):
    staging = storage.create_staging()
    staging.path.write_bytes(b"partial")
    staging.touch_lease()
    report = StorageReconciler(db, storage=storage, settings=storage.settings).run(
        dry_run=False
    )
    assert staging.path.is_file()
    assert any(
        f.kind in {FindingKind.PRESERVED_ACTIVE.value, FindingKind.PRESERVED_RECENT.value}
        for f in report.findings
    )
    staging.cleanup()


def test_abandoned_staging_cleaned(db: Session, storage: StorageService):
    staging = storage.create_staging()
    staging.path.write_bytes(b"old")
    staging.touch_lease()
    _age_path(staging.path, 120)
    _age_path(staging.lease_path, 120)
    report = StorageReconciler(db, storage=storage, settings=storage.settings).run(
        dry_run=False
    )
    assert not staging.path.exists()
    assert report.stats.abandoned_staging_found >= 1


def test_db_failure_never_deletes(db: Session, storage: StorageService, monkeypatch):
    tenant, _ = _seed_tenant_app(db)
    path = _plant_final(storage, tenant.id, str(uuid.uuid4()))
    _age_path(path.parent, 120)

    from app.services import storage_reconciler as mod

    def fail_lookup(self, tenant_id, document_id):
        return mod._DB_ERROR

    monkeypatch.setattr(StorageReconciler, "_lookup_document", fail_lookup)
    report = StorageReconciler(db, storage=storage, settings=storage.settings).run(
        dry_run=False, tenant_id=tenant.id
    )
    assert path.is_file()
    assert any(f.kind == FindingKind.PRESERVED_UNSAFE.value for f in report.findings)


def test_missing_file_reported_not_deleted(db: Session, storage: StorageService):
    tenant, app = _seed_tenant_app(db)
    doc_id = new_uuid()
    missing = storage.root / tenant.id / "2099" / "01" / doc_id / "original.pdf"
    db.add(
        Document(
            id=doc_id,
            tenant_id=tenant.id,
            application_id=app.id,
            original_filename="gone.pdf",
            stored_path=str(missing),
            mime_type="application/pdf",
            extension=".pdf",
            size_bytes=1,
            sha256="b" * 64,
            status=DocumentStatus.COMPLETED.value,
            created_at=utcnow() - timedelta(hours=2),
            updated_at=utcnow() - timedelta(hours=2),
        )
    )
    db.commit()
    report = StorageReconciler(db, storage=storage, settings=storage.settings).run(
        dry_run=False, tenant_id=tenant.id
    )
    missing_findings = [f for f in report.findings if f.kind == FindingKind.MISSING_FILE.value]
    assert len(missing_findings) == 1
    assert missing_findings[0].action == FindingAction.REPORT_ONLY.value
    assert missing_findings[0].classification == MissingFileClass.LOST_DOCUMENT.value
    assert db.get(Document, doc_id) is not None


def test_unlink_failure_continues(db: Session, storage: StorageService, monkeypatch):
    tenant, _ = _seed_tenant_app(db)
    path1 = _plant_final(storage, tenant.id, str(uuid.uuid4()))
    path2 = _plant_final(storage, tenant.id, str(uuid.uuid4()))
    _age_path(path1.parent, 120)
    _age_path(path2.parent, 120)

    real_unlink = Path.unlink
    doomed = path1.resolve()

    def flaky_unlink(self, *a, **k):
        if self.resolve() == doomed:
            raise OSError("permission denied")
        return real_unlink(self, *a, **k)

    monkeypatch.setattr(Path, "unlink", flaky_unlink)
    report = StorageReconciler(db, storage=storage, settings=storage.settings).run(
        dry_run=False, tenant_id=tenant.id
    )
    assert report.stats.failures >= 1
    assert not path2.exists()


def test_concurrent_reconcile_lock(db: Session, storage: StorageService):
    tenant, _ = _seed_tenant_app(db)
    r1 = StorageReconciler(db, storage=storage, settings=storage.settings)
    lock = r1._acquire_lock(storage.root / ".reconcile.lock")
    try:
        storage.settings.storage_reconcile_lock_timeout_seconds = 0  # type: ignore[misc]
        report = StorageReconciler(db, storage=storage, settings=storage.settings).run(
            dry_run=True, tenant_id=tenant.id
        )
        assert any(f.kind == FindingKind.ERROR.value for f in report.findings)
    finally:
        r1._release_lock(lock, storage.root / ".reconcile.lock")


def test_admin_endpoint_dry_run(client, tenant_admin, admin_token, storage_root, monkeypatch):
    tenant, _admin = tenant_admin
    get_settings.cache_clear()
    settings = get_settings()
    monkeypatch.setattr(settings, "storage_reconcile_grace_seconds", 1)
    storage = StorageService(settings=settings)
    path = _plant_final(storage, tenant.id, str(uuid.uuid4()))
    _age_path(path.parent, 5)
    r = client.post(
        "/api/v1/admin/storage/reconcile?dry_run=true",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["dry_run"] is True
    assert "stats" in body
    blob = str(body)
    assert "/var/lib" not in blob
    assert path.is_file()
