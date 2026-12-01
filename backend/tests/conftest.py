"""Pytest fixtures — SQLite + fakeredis for isolated tests."""

from __future__ import annotations

import io
import os
from collections.abc import Generator
from pathlib import Path

import fakeredis
import fitz
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

# Force test env before importing app
os.environ["APP_ENV"] = "test"
os.environ["SECRET_KEY"] = "test-secret-key-not-for-production"
os.environ["BOOTSTRAP_ADMIN_TOKEN"] = "test-bootstrap-token-12345"
os.environ["DATABASE_URL"] = "sqlite://"
os.environ["REDIS_URL"] = "redis://localhost:6379/15"
os.environ["STORAGE_ROOT"] = str(Path("/tmp/zpi-test-storage"))

from app.config import get_settings
from app.core.security import generate_api_key, hash_password
from app.database import Base, get_db
from app.main import create_app
from app.models.application import ApiCredential, Application
from app.models.enums import ApplicationStatus, CredentialStatus
from app.models.tenant import AdminUser, Tenant
from app.services.queue import DocumentQueue

get_settings.cache_clear()


@pytest.fixture()
def storage_root(tmp_path: Path) -> Path:
    root = tmp_path / "storage"
    root.mkdir()
    os.environ["STORAGE_ROOT"] = str(root)
    get_settings.cache_clear()
    return root


@pytest.fixture()
def db_engine(storage_root: Path):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    yield engine
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


@pytest.fixture()
def db(db_engine) -> Generator[Session, None, None]:
    Session = sessionmaker(bind=db_engine, autoflush=False, autocommit=False)
    session = Session()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def fake_redis() -> fakeredis.FakeRedis:
    return fakeredis.FakeRedis(decode_responses=True)


@pytest.fixture()
def queue(fake_redis) -> DocumentQueue:
    return DocumentQueue(client=fake_redis)


@pytest.fixture()
def client(db_engine, storage_root, queue, monkeypatch) -> Generator[TestClient, None, None]:
    Session = sessionmaker(bind=db_engine, autoflush=False, autocommit=False)

    def _override_db():
        session = Session()
        try:
            yield session
        finally:
            session.close()

    app = create_app()
    app.dependency_overrides[get_db] = _override_db

    # Patch DocumentQueue used inside services to use fakeredis
    monkeypatch.setattr(
        "app.services.document_service.DocumentQueue",
        lambda *a, **k: queue,
    )
    monkeypatch.setattr("app.services.queue.DocumentQueue", lambda *a, **k: queue)
    monkeypatch.setattr("app.api.v1.health.DocumentQueue", lambda *a, **k: queue)

    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()
    get_settings.cache_clear()


@pytest.fixture()
def tenant_admin(db: Session) -> tuple[Tenant, AdminUser]:
    tenant = Tenant(name="Test Tenant", slug="test-tenant", is_active=True)
    db.add(tenant)
    db.flush()
    admin = AdminUser(
        tenant_id=tenant.id,
        email="admin@example.com",
        full_name="Test Admin",
        password_hash=hash_password("secure-password-123"),
        is_active=True,
        is_superadmin=True,
    )
    db.add(admin)
    db.commit()
    db.refresh(tenant)
    db.refresh(admin)
    return tenant, admin


@pytest.fixture()
def admin_token(client: TestClient, tenant_admin) -> str:
    resp = client.post(
        "/api/v1/auth/login",
        json={"email": "admin@example.com", "password": "secure-password-123"},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


@pytest.fixture()
def application_with_key(db: Session, tenant_admin) -> tuple[Application, str]:
    tenant, _ = tenant_admin
    app = Application(
        tenant_id=tenant.id,
        name="SIGESC Test",
        slug="sigesc-test",
        status=ApplicationStatus.ACTIVE.value,
    )
    db.add(app)
    db.flush()
    full_key, prefix, key_hash = generate_api_key()
    cred = ApiCredential(
        application_id=app.id,
        tenant_id=tenant.id,
        name="default",
        key_prefix=prefix,
        key_hash=key_hash,
        status=CredentialStatus.ACTIVE.value,
    )
    db.add(cred)
    db.commit()
    db.refresh(app)
    return app, full_key


def make_synthetic_pdf(text: str) -> bytes:
    """Create a synthetic PDF payment receipt (not a real customer document)."""
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((50, 72), text, fontsize=11)
    data = doc.tobytes()
    doc.close()
    return data


def make_synthetic_image(text_lines: list[str]) -> bytes:
    """Create a synthetic PNG receipt image."""
    img = Image.new("RGB", (800, 600), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    y = 40
    for line in text_lines:
        draw.text((40, y), line, fill=(0, 0, 0))
        y += 28
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


SAMPLE_RECEIPT_TEXT = """\
COMPROVATIVO DE TRANSFERENCIA
Banco origem: Banco Teste SA
Ordenante: Maria Teste
Beneficiario: ZYVO Lda
Banco beneficiario: Banco Destino
Conta origem: 1234567890
Conta destino: 9876543210
Valor: 15.000,00
Moeda: AOA
Data: 15/03/2026
Hora: 14:32:10
Referencia: REF-TEST-001
Identificador da transacao: TX-SYNTH-9999
"""
