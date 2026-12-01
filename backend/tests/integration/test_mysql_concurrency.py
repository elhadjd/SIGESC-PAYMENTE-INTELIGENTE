"""MySQL-backed concurrency and constraint tests for Sprint A1.

Requires Compose MySQL on :3307. Skipped when MySQL is unavailable.
Uses a thread-safe in-memory queue so Redis client sharing cannot
corrupt MySQL connection state under ThreadPoolExecutor.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed

import pytest
from app.core.security import generate_api_key, hash_password
from app.database import Base
from app.models.application import ApiCredential, Application
from app.models.document import Document
from app.models.enums import ApplicationStatus, CredentialStatus, DocumentStatus
from app.models.mixins import new_uuid, utcnow
from app.models.tenant import AdminUser, Tenant
from app.services.document_service import DocumentService, IdempotencyConflictError
from app.services.queue import DocumentQueue, QueueMessage
from app.services.storage import StorageService
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from tests.conftest import make_synthetic_pdf

MYSQL_URL = os.environ.get(
    "MYSQL_TEST_URL",
    "mysql+pymysql://zpi:zpi@127.0.0.1:3307/zpi_a1_test?charset=utf8mb4",
)
MYSQL_ROOT_URL = os.environ.get(
    "MYSQL_ROOT_URL",
    "mysql+pymysql://root:zpiroot@127.0.0.1:3307/?charset=utf8mb4",
)


class ThreadSafeMemoryQueue(DocumentQueue):
    """In-memory enqueue used by concurrency tests (no shared Redis socket)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.messages: list[tuple[str, QueueMessage]] = []
        self.queue_key = "zpi:test:memory"
        self.processing_key = "zpi:test:memory:processing"
        self._client = None  # type: ignore[assignment]
        self.settings = None  # type: ignore[assignment]

    def enqueue(self, message: QueueMessage) -> str:
        message_id = str(uuid.uuid4())
        with self._lock:
            self.messages.append((message_id, message))
        return message_id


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
def mysql_engine():
    engine = create_engine(
        MYSQL_URL,
        pool_pre_ping=True,
        poolclass=NullPool,
        connect_args={"connect_timeout": 10},
    )
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield engine
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


@pytest.fixture()
def mysql_session_factory(mysql_engine):
    return sessionmaker(bind=mysql_engine, autoflush=False, autocommit=False, expire_on_commit=False)


@pytest.fixture()
def mysql_env(mysql_session_factory, tmp_path, monkeypatch):
    storage = tmp_path / "storage"
    storage.mkdir()
    monkeypatch.setenv("STORAGE_ROOT", str(storage))
    from app.config import get_settings

    get_settings.cache_clear()
    settings = get_settings()
    settings.storage_root = storage  # type: ignore[misc]
    monkeypatch.setattr("app.config.get_settings", lambda: settings)

    async def _save_sync(self, tenant_id, document_id, extension, content):
        return self.save_sync(tenant_id, document_id, extension, content)

    monkeypatch.setattr(StorageService, "save", _save_sync)

    queue = ThreadSafeMemoryQueue()

    Session = mysql_session_factory
    db = Session()
    tenant = Tenant(name="MySQL Tenant", slug=f"mysql-{uuid.uuid4().hex[:8]}", is_active=True)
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

    def make_app(slug: str) -> Application:
        app = Application(
            tenant_id=tenant.id,
            name=slug,
            slug=slug,
            status=ApplicationStatus.ACTIVE.value,
        )
        db.add(app)
        db.flush()
        _full, prefix, kh = generate_api_key()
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
        db.refresh(app)
        return app

    app_a = make_app(f"app-a-{uuid.uuid4().hex[:6]}")
    app_b = make_app(f"app-b-{uuid.uuid4().hex[:6]}")
    # Detach fixtures from the setup session before concurrent workers run
    tenant_id = tenant.id
    app_a_id = app_a.id
    app_b_id = app_b.id
    db.close()

    yield {
        "Session": Session,
        "tenant_id": tenant_id,
        "app_a_id": app_a_id,
        "app_b_id": app_b_id,
        "queue": queue,
        "storage": storage,
        "url": MYSQL_URL,
    }
    get_settings.cache_clear()


def _accept_with_session(
    Session,
    queue,
    *,
    tenant_id: str,
    application_id: str,
    content: bytes,
    idempotency_key: str | None,
    expected_amount: str | None = None,
):
    """Run accept_upload on a dedicated session (caller owns Session factory)."""
    db = Session()
    try:
        service = DocumentService(db, queue=queue)

        async def _run():
            return await service.accept_upload(
                tenant_id=tenant_id,
                application_id=application_id,
                filename="c.pdf",
                content=content,
                idempotency_key=idempotency_key,
                expected_amount=expected_amount,
            )

        return asyncio.run(_run())
    finally:
        db.close()


def _accept_isolated(
    url: str,
    queue,
    *,
    tenant_id: str,
    application_id: str,
    content: bytes,
    idempotency_key: str | None,
    expected_amount: str | None = None,
):
    """Each concurrent worker gets its own engine + connection (thread isolation)."""
    engine = create_engine(
        url,
        pool_pre_ping=True,
        poolclass=NullPool,
        connect_args={"connect_timeout": 10},
    )
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    try:
        return _accept_with_session(
            Session,
            queue,
            tenant_id=tenant_id,
            application_id=application_id,
            content=content,
            idempotency_key=idempotency_key,
            expected_amount=expected_amount,
        )
    finally:
        engine.dispose()


def test_mysql_concurrent_same_idempotency_key(mysql_env):
    tenant_id = mysql_env["tenant_id"]
    app_id = mysql_env["app_a_id"]
    queue = mysql_env["queue"]
    url = mysql_env["url"]
    pdf = make_synthetic_pdf("concurrent idempotency content")
    key = "concurrent-key-1"
    barrier = threading.Barrier(2)
    results: list[tuple[str, bool]] = []
    errors: list[BaseException] = []
    lock = threading.Lock()

    def worker() -> None:
        try:
            barrier.wait(timeout=15)
            doc, created = _accept_isolated(
                url,
                queue,
                tenant_id=tenant_id,
                application_id=app_id,
                content=pdf,
                idempotency_key=key,
                expected_amount="10.00",
            )
            with lock:
                results.append((doc.id, created))
        except BaseException as exc:  # noqa: BLE001
            with lock:
                errors.append(exc)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(worker), pool.submit(worker)]
        for f in as_completed(futures):
            f.result(timeout=60)

    assert not errors, errors
    assert len(results) == 2
    assert len({r[0] for r in results}) == 1
    assert sum(1 for _, created in results if created) == 1
    assert sum(1 for _, created in results if not created) == 1

    Session = mysql_env["Session"]
    db = Session()
    try:
        count = (
            db.query(Document)
            .filter(
                Document.tenant_id == tenant_id,
                Document.application_id == app_id,
                Document.idempotency_key == key,
            )
            .count()
        )
        assert count == 1
    finally:
        db.close()


def test_mysql_concurrent_different_keys_ok(mysql_env):
    tenant_id = mysql_env["tenant_id"]
    app_id = mysql_env["app_a_id"]
    queue = mysql_env["queue"]
    url = mysql_env["url"]
    pdf = make_synthetic_pdf("concurrent different keys")
    barrier = threading.Barrier(2)
    results: list[str] = []
    errors: list[BaseException] = []
    lock = threading.Lock()

    def worker(idem_key: str) -> None:
        try:
            barrier.wait(timeout=15)
            doc, _ = _accept_isolated(
                url,
                queue,
                tenant_id=tenant_id,
                application_id=app_id,
                content=pdf,
                idempotency_key=idem_key,
            )
            with lock:
                results.append(doc.id)
        except BaseException as exc:  # noqa: BLE001
            with lock:
                errors.append(exc)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(worker, "k1"), pool.submit(worker, "k2")]
        for f in as_completed(futures):
            f.result(timeout=60)

    assert not errors, errors
    assert len(set(results)) == 2


def test_mysql_cross_app_same_sha_two_rows(mysql_env):
    Session = mysql_env["Session"]
    queue = mysql_env["queue"]
    tenant_id = mysql_env["tenant_id"]
    pdf = make_synthetic_pdf("mysql cross app sha")
    sha = hashlib.sha256(pdf).hexdigest()

    doc_a, _ = _accept_with_session(
        Session,
        queue,
        tenant_id=tenant_id,
        application_id=mysql_env["app_a_id"],
        content=pdf,
        idempotency_key="a",
    )
    doc_b, _ = _accept_with_session(
        Session,
        queue,
        tenant_id=tenant_id,
        application_id=mysql_env["app_b_id"],
        content=pdf,
        idempotency_key="b",
    )
    assert doc_a.id != doc_b.id
    assert doc_a.sha256 == doc_b.sha256 == sha

    db = Session()
    try:
        count = (
            db.query(Document)
            .filter(Document.tenant_id == tenant_id, Document.sha256 == sha)
            .count()
        )
        assert count == 2
    finally:
        db.close()


def test_mysql_idempotency_conflict(mysql_env):
    Session = mysql_env["Session"]
    queue = mysql_env["queue"]
    tenant_id = mysql_env["tenant_id"]
    app_id = mysql_env["app_a_id"]
    pdf1 = make_synthetic_pdf("payload one")
    pdf2 = make_synthetic_pdf("payload two")

    _accept_with_session(
        Session,
        queue,
        tenant_id=tenant_id,
        application_id=app_id,
        content=pdf1,
        idempotency_key="conflict-key",
        expected_amount="1.00",
    )
    with pytest.raises(IdempotencyConflictError):
        _accept_with_session(
            Session,
            queue,
            tenant_id=tenant_id,
            application_id=app_id,
            content=pdf2,
            idempotency_key="conflict-key",
            expected_amount="1.00",
        )


def test_mysql_unique_idempotency_constraint_enforced(mysql_env):
    Session = mysql_env["Session"]
    tenant_id = mysql_env["tenant_id"]
    app_id = mysql_env["app_a_id"]
    db = Session()
    try:
        common = dict(
            tenant_id=tenant_id,
            application_id=app_id,
            idempotency_key="raw-unique",
            original_filename="x.pdf",
            stored_path="/tmp/x",
            mime_type="application/pdf",
            extension=".pdf",
            size_bytes=10,
            sha256="a" * 64,
            status=DocumentStatus.RECEIVED.value,
            created_at=utcnow(),
            updated_at=utcnow(),
        )
        db.add(Document(id=new_uuid(), **common))
        db.commit()
        db.add(Document(id=new_uuid(), **common))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()
    finally:
        db.close()


def test_mysql_redis_down_keeps_outbox_not_orphan(mysql_env, monkeypatch):
    """Sprint A2.3: Redis failure after commit keeps Document + PENDING outbox."""
    from app.models.outbox import OutboxEvent, OutboxStatus

    Session = mysql_env["Session"]
    queue = mysql_env["queue"]
    tenant_id = mysql_env["tenant_id"]
    app_id = mysql_env["app_a_id"]
    pdf = make_synthetic_pdf("orphan prevention")

    monkeypatch.setattr(
        queue,
        "enqueue_with_id",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("redis down")),
    )

    doc, created = _accept_with_session(
        Session,
        queue,
        tenant_id=tenant_id,
        application_id=app_id,
        content=pdf,
        idempotency_key="orphan-key",
    )
    assert created

    db = Session()
    try:
        count = (
            db.query(Document)
            .filter(
                Document.tenant_id == tenant_id,
                Document.application_id == app_id,
                Document.idempotency_key == "orphan-key",
            )
            .count()
        )
        assert count == 1
        event = db.query(OutboxEvent).filter(OutboxEvent.document_id == doc.id).one()
        assert event.status in {OutboxStatus.PENDING, OutboxStatus.PUBLISHING}
    finally:
        db.close()
