"""Sprint A2.3 — MySQL 8.4 outbox integration."""

from __future__ import annotations

import json
import os
import uuid
from datetime import timedelta

import pytest
from app.config import get_settings
from app.core.security import generate_api_key, hash_password
from app.database import Base
from app.models.application import ApiCredential, Application
from app.models.document import Document
from app.models.enums import ApplicationStatus, CredentialStatus
from app.models.mixins import utcnow
from app.models.outbox import OutboxEvent, OutboxStatus
from app.models.tenant import AdminUser, Tenant
from app.services.document_service import DocumentService
from app.services.outbox_dispatcher import OutboxDispatcher
from app.services.queue import DocumentQueue
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from tests.conftest import make_synthetic_pdf

MYSQL_URL = os.environ.get(
    "MYSQL_TEST_URL",
    "mysql+pymysql://zpi:zpi@127.0.0.1:3307/zpi_a23_test?charset=utf8mb4",
)
MYSQL_ROOT_URL = os.environ.get(
    "MYSQL_ROOT_URL",
    "mysql+pymysql://root:zpiroot@127.0.0.1:3307/?charset=utf8mb4",
)
REDIS_URL = os.environ.get("REDIS_TEST_URL", "redis://127.0.0.1:6380/14")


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


def _redis_queue():
    try:
        import redis

        client = redis.Redis.from_url(REDIS_URL, decode_responses=True)
        client.ping()
        q = DocumentQueue(client=client)
        q.queue_key = f"zpi:test:outbox:{uuid.uuid4().hex}"
        q.processing_key = f"{q.queue_key}:processing"
        return q
    except Exception:
        import fakeredis

        return DocumentQueue(client=fakeredis.FakeRedis(decode_responses=True))


pytestmark = pytest.mark.skipif(
    not _mysql_available(),
    reason="MySQL unavailable on :3307",
)


@pytest.fixture()
def mysql_outbox_env(tmp_path, monkeypatch):
    engine = create_engine(MYSQL_URL, pool_pre_ping=True, poolclass=NullPool)
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    storage = tmp_path / "storage"
    storage.mkdir()
    monkeypatch.setenv("STORAGE_ROOT", str(storage))
    get_settings.cache_clear()
    settings = get_settings()
    settings.storage_root = storage  # type: ignore[misc]

    from app.services.storage import StorageService

    async def _save_sync(self, tenant_id, document_id, extension, content):
        return self.save_sync(tenant_id, document_id, extension, content)

    monkeypatch.setattr(StorageService, "save", _save_sync)

    queue = _redis_queue()
    db = Session()
    tenant = Tenant(name="OBX", slug=f"obx-{uuid.uuid4().hex[:6]}", is_active=True)
    db.add(tenant)
    db.flush()
    db.add(
        AdminUser(
            tenant_id=tenant.id,
            email=f"o-{uuid.uuid4().hex[:6]}@example.com",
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
        "queue": queue,
        "settings": settings,
    }
    db.close()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_mysql_outbox_commit_then_dispatch(mysql_outbox_env, monkeypatch):
    db = mysql_outbox_env["db"]
    queue = mysql_outbox_env["queue"]
    tenant = mysql_outbox_env["tenant"]
    app = mysql_outbox_env["app"]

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
        content=make_synthetic_pdf("mysql outbox"),
        idempotency_key="m-obx",
    )
    event = db.query(OutboxEvent).filter(OutboxEvent.document_id == doc.id).one()
    assert event.status in {OutboxStatus.PENDING, OutboxStatus.PUBLISHING, OutboxStatus.FAILED}
    assert db.get(Document, doc.id) is not None

    # Recover with a healthy queue — reset scheduling fields explicitly
    working = _redis_queue()
    db.expire_all()
    event = db.query(OutboxEvent).filter(OutboxEvent.document_id == doc.id).one()
    event.status = OutboxStatus.PENDING
    event.lease_expires_at = None
    event.lease_owner = None
    event.next_attempt_at = utcnow() - timedelta(seconds=1)
    event.attempts = 0
    db.commit()

    stats = OutboxDispatcher(db, queue=working, owner_id="mysql-test-dispatcher").dispatch_batch()
    db.expire_all()
    event = db.query(OutboxEvent).filter(OutboxEvent.document_id == doc.id).one()
    assert stats.published >= 1 or event.status == OutboxStatus.PUBLISHED, (
        stats,
        event.status,
        event.last_error,
        event.lease_expires_at,
        event.next_attempt_at,
    )
    assert event.status == OutboxStatus.PUBLISHED
    raw = working.client.rpop(working.queue_key)
    assert raw is not None
    assert json.loads(raw)["job_id"] == event.job_id
