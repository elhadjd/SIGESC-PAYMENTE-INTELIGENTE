"""Sprint A2.2 — MySQL 8.4 integration tests for storage reconciler."""

from __future__ import annotations

import os
import time
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from app.config import get_settings
from app.core.security import generate_api_key, hash_password
from app.database import Base
from app.models.application import ApiCredential, Application
from app.models.document import Document
from app.models.enums import ApplicationStatus, CredentialStatus, DocumentStatus
from app.models.mixins import new_uuid, utcnow
from app.models.tenant import AdminUser, Tenant
from app.services.storage import StorageService
from app.services.storage_reconciler import FindingKind, StorageReconciler
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

MYSQL_URL = os.environ.get(
    "MYSQL_TEST_URL",
    "mysql+pymysql://zpi:zpi@127.0.0.1:3307/zpi_a22_test?charset=utf8mb4",
)
MYSQL_ROOT_URL = os.environ.get(
    "MYSQL_ROOT_URL",
    "mysql+pymysql://root:zpiroot@127.0.0.1:3307/?charset=utf8mb4",
)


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


pytestmark = pytest.mark.skipif(
    not _mysql_available(),
    reason="MySQL test database unavailable (start Compose db on :3307)",
)


@pytest.fixture()
def mysql_env(tmp_path, monkeypatch):
    engine = create_engine(MYSQL_URL, pool_pre_ping=True, poolclass=NullPool)
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    storage_root = tmp_path / "storage"
    storage_root.mkdir()
    monkeypatch.setenv("STORAGE_ROOT", str(storage_root))
    get_settings.cache_clear()
    settings = get_settings()
    settings.storage_root = storage_root  # type: ignore[misc]
    settings.storage_reconcile_grace_seconds = 30  # type: ignore[misc]
    storage = StorageService(settings=settings)

    db = Session()
    tenant = Tenant(name="MySQL T", slug=f"mysql-{uuid.uuid4().hex[:8]}", is_active=True)
    db.add(tenant)
    db.flush()
    db.add(
        AdminUser(
            tenant_id=tenant.id,
            email=f"admin-{uuid.uuid4().hex[:6]}@example.com",
            full_name="Admin",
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

    yield {
        "Session": Session,
        "db": db,
        "tenant": tenant,
        "app": app,
        "storage": storage,
        "settings": settings,
    }
    db.close()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()
    get_settings.cache_clear()


def _age(path: Path, seconds: int) -> None:
    past = time.time() - seconds
    for p in [path, *path.rglob("*")] if path.is_dir() else [path, path.parent]:
        if p.exists():
            os.utime(p, (past, past))


def test_mysql_orphan_dry_run_and_apply(mysql_env):
    db = mysql_env["db"]
    storage = mysql_env["storage"]
    tenant = mysql_env["tenant"]
    doc_id = str(uuid.uuid4())
    path = storage.build_path(tenant.id, doc_id, ".pdf")
    path.write_bytes(b"%PDF orphan mysql")
    storage.mark_document_complete(str(path))
    _age(path.parent, 120)

    dry = StorageReconciler(db, storage=storage, settings=mysql_env["settings"]).run(
        dry_run=True, tenant_id=tenant.id
    )
    assert dry.stats.orphan_finals_found >= 1
    assert path.is_file()

    real = StorageReconciler(db, storage=storage, settings=mysql_env["settings"]).run(
        dry_run=False, tenant_id=tenant.id
    )
    assert real.stats.deleted >= 1
    assert not path.exists()


def test_mysql_valid_row_keeps_file(mysql_env):
    db = mysql_env["db"]
    storage = mysql_env["storage"]
    tenant = mysql_env["tenant"]
    app = mysql_env["app"]
    doc_id = new_uuid()
    path = storage.build_path(tenant.id, doc_id, ".pdf")
    path.write_bytes(b"%PDF valid")
    storage.mark_document_complete(str(path))
    db.add(
        Document(
            id=doc_id,
            tenant_id=tenant.id,
            application_id=app.id,
            original_filename="v.pdf",
            stored_path=str(path),
            mime_type="application/pdf",
            extension=".pdf",
            size_bytes=9,
            sha256="c" * 64,
            status=DocumentStatus.QUEUED.value,
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    )
    db.commit()
    _age(path.parent, 120)
    StorageReconciler(db, storage=storage, settings=mysql_env["settings"]).run(
        dry_run=False, tenant_id=tenant.id
    )
    assert path.is_file()


def test_mysql_missing_file_report_only(mysql_env):
    db = mysql_env["db"]
    storage = mysql_env["storage"]
    tenant = mysql_env["tenant"]
    app = mysql_env["app"]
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
            sha256="d" * 64,
            status=DocumentStatus.COMPLETED.value,
            created_at=utcnow() - timedelta(hours=3),
            updated_at=utcnow() - timedelta(hours=3),
        )
    )
    db.commit()
    report = StorageReconciler(db, storage=storage, settings=mysql_env["settings"]).run(
        dry_run=False, tenant_id=tenant.id
    )
    assert report.stats.missing_files_found >= 1
    assert any(f.kind == FindingKind.MISSING_FILE.value for f in report.findings)
    assert db.get(Document, doc_id) is not None
