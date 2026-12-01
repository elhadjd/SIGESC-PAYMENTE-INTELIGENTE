"""Document intake service — validate, store, enqueue (never OCR synchronously)."""

from __future__ import annotations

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
from app.services.queue import DocumentQueue, QueueMessage
from app.services.storage import StorageService

logger = get_logger(__name__)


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
        Raises FileValidationError / ValueError on rejection.
        """
        if idempotency_key:
            existing = self.repo.find_by_idempotency(tenant_id, application_id, idempotency_key)
            if existing:
                return existing, False

        validated = validate_upload(content, filename, settings=self.settings)

        # Soft duplicate notice — still accept for processing but flag later;
        # unique constraint on (tenant_id, sha256) prevents true duplicates.
        prior = self.repo.find_by_sha256(tenant_id, validated.sha256)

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
            error_message=(
                f"Duplicate SHA-256 of document {prior.id}" if prior else None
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
                    "duplicate_of": prior.id if prior else None,
                },
            )
            self.db.commit()
            self.db.refresh(document)
            return document, True
        except IntegrityError:
            self.db.rollback()
            # Race on sha256 uniqueness or idempotency
            if idempotency_key:
                existing = self.repo.find_by_idempotency(
                    tenant_id, application_id, idempotency_key
                )
                if existing:
                    return existing, False
            existing = self.repo.find_by_sha256(tenant_id, validated.sha256)
            if existing:
                return existing, False
            raise

        except Exception:
            self.db.rollback()
            raise


class DocumentIntakeError(Exception):
    pass


# Re-export for API layer
__all__ = ["DocumentService", "DocumentIntakeError", "FileValidationError"]
