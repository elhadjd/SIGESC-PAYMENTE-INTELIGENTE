"""Document intake service — validate, store, enqueue (never OCR synchronously)."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.logging import get_logger
from app.models.document import Document
from app.models.enums import DocumentStatus, JobStatus
from app.models.mixins import new_uuid
from app.models.processing_job import ProcessingJob
from app.repositories.document_repo import DocumentRepository
from app.services.audit import write_audit
from app.services.file_validation import FileValidationError, validate_upload
from app.services.idempotency import fingerprints_match
from app.services.queue import DocumentQueue, QueueMessage
from app.services.storage import StorageService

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
        content: bytes,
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

        Returns (document, created) where created=False for idempotent replay.
        Raises FileValidationError / IdempotencyConflictError on rejection.

        Isolation rules:
        - Idempotency is scoped to (tenant_id, application_id, idempotency_key).
        - Document rows are never shared across applications.
        - Cross-app SHA-256 reuse may set a non-identifying antifraud flag only.
        """
        meta = {
            "external_reference": external_reference,
            "expected_amount": expected_amount,
            "expected_currency": expected_currency,
            "expected_beneficiary": expected_beneficiary,
            "expected_account": expected_account,
            "expected_reference": expected_reference,
            "expected_date": expected_date,
        }

        if idempotency_key:
            existing = self.repo.find_by_idempotency(tenant_id, application_id, idempotency_key)
            if existing:
                return self._resolve_idempotent_hit(
                    existing, content_sha_placeholder=None, content=content, meta=meta
                )

        validated = validate_upload(content, filename, settings=self.settings)

        if idempotency_key:
            # Re-check after validation with real content hash (covers race window partially)
            existing = self.repo.find_by_idempotency(tenant_id, application_id, idempotency_key)
            if existing:
                return self._resolve_idempotent_hit(
                    existing,
                    content_sha_placeholder=validated.sha256,
                    content=None,
                    meta=meta,
                )

        # Antifraud signal only — never reuse another application's row
        hash_seen_elsewhere = self.repo.hash_seen_elsewhere_in_tenant(
            tenant_id=tenant_id,
            sha256=validated.sha256,
            exclude_application_id=application_id,
        )

        document_id = new_uuid()
        stored_path = await self.storage.save(
            tenant_id, document_id, validated.extension, validated.content
        )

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
            # Non-identifying flag for worker antifraud — no foreign IDs
            error_message=(
                "hash_reused_in_tenant" if hash_seen_elsewhere else None
            ),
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

            message_id = self.queue.enqueue(
                QueueMessage(
                    job_id=job.id,
                    document_id=document.id,
                    tenant_id=tenant_id,
                    attempt=0,
                )
            )
            job.queue_message_id = message_id
            document.status = DocumentStatus.QUEUED.value
            job.status = JobStatus.PENDING.value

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
                    "hash_reused_in_tenant": hash_seen_elsewhere,
                    "application_id": application_id,
                },
            )
            self.db.commit()
            self.db.refresh(document)
            return document, True
        except IntegrityError:
            self.db.rollback()
            self._cleanup_orphan_file(stored_path)
            # Only idempotency UNIQUE collisions are expected here — never return
            # another application's document.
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

    @staticmethod
    def _cleanup_orphan_file(stored_path: str) -> None:
        try:
            path = Path(stored_path)
            if path.is_file():
                path.unlink()
                # remove empty parent dirs up to document folder
                parent = path.parent
                if parent.is_dir() and not any(parent.iterdir()):
                    parent.rmdir()
        except OSError as exc:
            logger.warning("Failed to cleanup orphan file %s: %s", stored_path, exc)


class DocumentIntakeError(Exception):
    pass


__all__ = [
    "DocumentService",
    "DocumentIntakeError",
    "FileValidationError",
    "IdempotencyConflictError",
]
