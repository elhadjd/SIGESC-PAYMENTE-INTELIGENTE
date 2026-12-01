"""Document intake service — validate, store, enqueue (never OCR synchronously)."""

from __future__ import annotations

import json

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.logging import get_logger
from app.models.document import Document
from app.models.enums import DocumentStatus, JobStatus
from app.models.mixins import new_uuid, utcnow
from app.models.outbox import OutboxEvent, OutboxEventType, OutboxStatus
from app.models.processing_job import ProcessingJob
from app.repositories.document_repo import DocumentRepository
from app.services.audit import write_audit
from app.services.file_validation import FileValidationError, validate_upload, validate_upload_path
from app.services.idempotency import fingerprints_match
from app.services.outbox_dispatcher import OutboxDispatcher
from app.services.queue import DocumentQueue
from app.services.storage import StorageService
from app.services.upload_stream import StreamedUpload

logger = get_logger(__name__)


class IdempotencyConflictError(Exception):
    """Same idempotency key reused with a different payload."""

    def __init__(self, message: str = "Idempotency key reused with a different request") -> None:
        super().__init__(message)


class DocumentService:
    def __init__(
        self,
        db: Session,
        storage: StorageService | None = None,
        queue: DocumentQueue | None = None,
    ) -> None:
        self.db = db
        self.repo = DocumentRepository(db)
        self.storage = storage or StorageService()
        self.queue = queue or DocumentQueue()
        self.settings = get_settings()

    async def accept_upload(
        self,
        *,
        tenant_id: str,
        application_id: str,
        filename: str,
        content: bytes | None = None,
        streamed: StreamedUpload | None = None,
        external_reference: str | None = None,
        idempotency_key: str | None = None,
        expected_amount: str | None = None,
        expected_currency: str | None = None,
        expected_beneficiary: str | None = None,
        expected_account: str | None = None,
        expected_reference: str | None = None,
        expected_date: str | None = None,
        actor_type: str = "application",
        actor_id: str | None = None,
        ip_address: str | None = None,
    ) -> tuple[Document, bool]:
        """
        Accept a document upload.

        Prefer ``streamed`` (Sprint A2.1): staging file + sha256/size from the
        chunked reader. ``content`` remains for tests / compatibility and is
        staged atomically without keeping a second full copy beyond the buffer
        already held by the caller.

        Returns (document, created) where created=False for idempotent replay.
        """
        if streamed is None and content is None:
            raise ValueError("Either streamed or content is required")

        meta = {
            "external_reference": external_reference,
            "expected_amount": expected_amount,
            "expected_currency": expected_currency,
            "expected_beneficiary": expected_beneficiary,
            "expected_account": expected_account,
            "expected_reference": expected_reference,
            "expected_date": expected_date,
        }

        # Early idempotency using streamed hash or raw bytes (no finalize yet)
        content_sha = streamed.sha256 if streamed is not None else None
        if idempotency_key:
            existing = self.repo.find_by_idempotency(tenant_id, application_id, idempotency_key)
            if existing:
                try:
                    return self._resolve_idempotent_hit(
                        existing,
                        content_sha_placeholder=content_sha,
                        content=content if streamed is None else None,
                        meta=meta,
                    )
                finally:
                    if streamed is not None:
                        streamed.cleanup()

        try:
            if streamed is not None:
                validated = validate_upload_path(
                    streamed.path,
                    filename,
                    size_bytes=streamed.size_bytes,
                    sha256=streamed.sha256,
                    settings=self.settings,
                )
            else:
                assert content is not None
                validated = validate_upload(content, filename, settings=self.settings)
        except Exception:
            if streamed is not None:
                streamed.cleanup()
            raise

        if idempotency_key:
            existing = self.repo.find_by_idempotency(tenant_id, application_id, idempotency_key)
            if existing:
                try:
                    return self._resolve_idempotent_hit(
                        existing,
                        content_sha_placeholder=validated.sha256,
                        content=None,
                        meta=meta,
                    )
                finally:
                    if streamed is not None:
                        streamed.cleanup()

        hash_seen_elsewhere = self.repo.hash_seen_elsewhere_in_tenant(
            tenant_id=tenant_id,
            sha256=validated.sha256,
            exclude_application_id=application_id,
        )

        document_id = new_uuid()
        stored_path: str | None = None
        try:
            if streamed is not None:
                stored_path = await self.storage.finalize_staging(
                    streamed.staging,
                    tenant_id=tenant_id,
                    document_id=document_id,
                    extension=validated.extension,
                )
            else:
                assert content is not None
                stored_path = await self.storage.save(
                    tenant_id, document_id, validated.extension, content
                )
        except Exception:
            if streamed is not None:
                streamed.cleanup()
            raise

        document = Document(
            id=document_id,
            tenant_id=tenant_id,
            application_id=application_id,
            external_reference=external_reference,
            idempotency_key=idempotency_key,
            original_filename=filename,
            stored_path=stored_path,
            mime_type=validated.mime_type,
            extension=validated.extension,
            size_bytes=validated.size_bytes,
            page_count=validated.page_count,
            sha256=validated.sha256,
            status=DocumentStatus.RECEIVED.value,
            expected_amount=expected_amount,
            expected_currency=expected_currency,
            expected_beneficiary=expected_beneficiary,
            expected_account=expected_account,
            expected_reference=expected_reference,
            expected_date=expected_date,
            duplicate_hash_in_tenant=hash_seen_elsewhere,
        )

        job = ProcessingJob(
            tenant_id=tenant_id,
            document_id=document_id,
            idempotency_key=f"doc:{document_id}:process",
            status=JobStatus.PENDING.value,
            max_attempts=self.settings.job_max_retries,
        )

        try:
            self.repo.add(document)
            self.db.add(job)
            self.db.flush()

            # Same MySQL transaction: Document + Job + Outbox (no Redis yet)
            document.status = DocumentStatus.QUEUED.value
            job.status = JobStatus.PENDING.value
            outbox = OutboxEvent(
                tenant_id=tenant_id,
                application_id=application_id,
                document_id=document_id,
                job_id=job.id,
                event_type=OutboxEventType.DOCUMENT_PROCESS,
                payload_json=json.dumps(
                    {
                        "job_id": job.id,
                        "document_id": document_id,
                        "tenant_id": tenant_id,
                        "attempt": 0,
                    }
                ),
                status=OutboxStatus.PENDING,
                attempts=0,
                max_attempts=self.settings.outbox_max_attempts,
                next_attempt_at=utcnow(),
            )
            self.db.add(outbox)

            write_audit(
                self.db,
                action="document.upload",
                actor_type=actor_type,
                actor_id=actor_id,
                tenant_id=tenant_id,
                resource_type="document",
                resource_id=document.id,
                ip_address=ip_address,
                details={
                    "sha256_prefix": validated.sha256[:12],
                    "mime_type": validated.mime_type,
                    "size_bytes": validated.size_bytes,
                    "duplicate_hash_in_tenant": hash_seen_elsewhere,
                    "application_id": application_id,
                },
            )
            self.db.commit()
            self.db.refresh(document)
            self.db.refresh(outbox)
            # Marker used by storage reconciler to distinguish finalized docs
            if stored_path:
                self.storage.mark_document_complete(stored_path)

            # Best-effort immediate publish; failures leave PENDING for dispatcher
            try:
                OutboxDispatcher(self.db, queue=self.queue, settings=self.settings).publish_event_id(
                    outbox.id
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "outbox_immediate_publish_deferred error_type=%s",
                    type(exc).__name__,
                )

            return document, True
        except IntegrityError:
            self.db.rollback()
            self._cleanup_orphan_file(stored_path)
            if idempotency_key:
                existing = self.repo.find_by_idempotency(
                    tenant_id, application_id, idempotency_key
                )
                if existing:
                    return self._resolve_idempotent_hit(
                        existing,
                        content_sha_placeholder=validated.sha256,
                        content=None,
                        meta=meta,
                    )
            raise

        except Exception:
            self.db.rollback()
            self._cleanup_orphan_file(stored_path)
            raise

    def _resolve_idempotent_hit(
        self,
        existing: Document,
        *,
        content_sha_placeholder: str | None,
        content: bytes | None,
        meta: dict,
    ) -> tuple[Document, bool]:
        if content is not None:
            import hashlib

            content_sha = hashlib.sha256(content).hexdigest()
        else:
            assert content_sha_placeholder is not None
            content_sha = content_sha_placeholder

        if not fingerprints_match(existing, content_sha256=content_sha, meta=meta):
            raise IdempotencyConflictError(
                "Idempotency key was already used with a different document or expected payment data"
            )
        return existing, False

    def _cleanup_orphan_file(self, stored_path: str | None) -> None:
        if not stored_path:
            return
        try:
            self.storage.cleanup_path(stored_path)
        except Exception as exc:  # noqa: BLE001 — never mask original failure
            logger.warning(
                "orphan_cleanup_failed error_type=%s",
                type(exc).__name__,
            )


__all__ = [
    "DocumentService",
    "FileValidationError",
    "IdempotencyConflictError",
]
