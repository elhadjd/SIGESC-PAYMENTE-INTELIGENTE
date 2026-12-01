"""Document processing orchestration used by the worker.

Idempotent: if an analysis already exists for the document, skip re-analysis.

Sprint A2.5.2: ``process`` requires a valid ``JobOwnership`` from ``try_claim_job``.
Final success/failure persistence uses CAS on ``lease_token`` so a stale owner
cannot clear another worker's lock or commit results after losing the lease.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.engines.antifraud import AntifraudEngine
from app.engines.extraction import ExtractionPipeline
from app.engines.verification import VerificationEngine
from app.engines.verification.engine import ExpectedPayment
from app.models.analysis import Analysis, ExtractedField, FraudAlert, VerificationCheck
from app.models.document import Document
from app.models.enums import DocumentStatus, FinancialVerificationStatus, JobStatus
from app.models.payment import Payment
from app.models.processing_job import ProcessingJob
from app.services.job_claim import (
    JobOwnership,
    OwnershipLostError,
    cas_mark_failure,
    cas_mark_succeeded,
    verify_ownership_row,
)
from app.services.storage import StorageService

logger = get_logger(__name__)
ENGINE_VERSION = "0.1.0"


class DocumentProcessor:
    def __init__(
        self,
        db: Session,
        storage: StorageService | None = None,
        extraction: ExtractionPipeline | None = None,
        verification: VerificationEngine | None = None,
        antifraud: AntifraudEngine | None = None,
    ) -> None:
        self.db = db
        self.storage = storage or StorageService()
        self.extraction = extraction or ExtractionPipeline()
        self.verification = verification or VerificationEngine()
        self.antifraud = antifraud or AntifraudEngine()

    def process(
        self,
        job: ProcessingJob,
        *,
        ownership: JobOwnership,
        lost_check: Callable[[], bool] | None = None,
    ) -> Analysis:
        """Process a claimed job. ``ownership`` is mandatory (no claim bypass)."""
        self._require_ownership(job, ownership)

        document = (
            self.db.query(Document)
            .filter(Document.id == job.document_id, Document.tenant_id == job.tenant_id)
            .first()
        )
        if document is None:
            raise ValueError(f"Document {job.document_id} not found")

        existing = (
            self.db.query(Analysis).filter(Analysis.document_id == document.id).first()
        )
        terminal_doc = {
            DocumentStatus.COMPLETED.value,
            DocumentStatus.MANUAL_REVIEW.value,
            DocumentStatus.FAILED.value,
        }

        if job.status == JobStatus.SUCCEEDED.value:
            logger.info("Skipping already succeeded job %s", job.id)
            if existing:
                return existing
            raise ValueError(f"Job {job.id} succeeded without analysis")

        if document.status in terminal_doc and existing is not None:
            logger.info(
                "Skipping terminal document %s status=%s (duplicate delivery)",
                document.id,
                document.status,
            )
            if job.status != JobStatus.SUCCEEDED.value:
                if not cas_mark_succeeded(self.db, ownership):
                    self.db.rollback()
                    raise OwnershipLostError(
                        f"Lost ownership marking terminal job {job.id}"
                    )
                self.db.commit()
                self.db.expire_all()
            return existing

        if document.status in terminal_doc and existing is None:
            logger.warning(
                "Terminal document %s without analysis — not reprocessing",
                document.id,
            )
            if not cas_mark_succeeded(self.db, ownership):
                self.db.rollback()
                raise OwnershipLostError(
                    f"Lost ownership on terminal-without-analysis job {job.id}"
                )
            self.db.commit()
            raise ValueError(f"Document {document.id} terminal without analysis")

        if job.status != JobStatus.RUNNING.value:
            raise OwnershipLostError(
                f"Job {job.id} not RUNNING under ownership (status={job.status})"
            )

        now = datetime.now(UTC).replace(tzinfo=None)
        if job.started_at is None:
            job.started_at = now
        document.status = DocumentStatus.PROCESSING.value
        self.db.commit()

        def _abort_if_lost() -> None:
            if lost_check is not None and lost_check():
                raise OwnershipLostError(f"Lease lost during processing job={job.id}")
            if not verify_ownership_row(self.db, ownership):
                raise OwnershipLostError(f"Ownership fence failed job={job.id}")

        try:
            _abort_if_lost()
            content = self.storage.read(document.stored_path)
            _abort_if_lost()
            extraction = self.extraction.extract(content, document.mime_type)
            _abort_if_lost()

            ref_field = next(
                (
                    f
                    for f in extraction.fields
                    if f.field_name in {"reference", "transaction_id"} and f.field_value
                ),
                None,
            )
            duplicate_ref = False
            if ref_field and ref_field.field_value:
                prior_field = (
                    self.db.query(ExtractedField.id)
                    .join(Analysis)
                    .filter(
                        ExtractedField.tenant_id == document.tenant_id,
                        ExtractedField.field_name.in_(["reference", "transaction_id"]),
                        ExtractedField.field_value == ref_field.field_value,
                        Analysis.document_id != document.id,
                    )
                    .first()
                )
                duplicate_ref = prior_field is not None

            duplicate_hash = bool(document.duplicate_hash_in_tenant)
            if not duplicate_hash:
                other = (
                    self.db.query(Document.id)
                    .filter(
                        Document.tenant_id == document.tenant_id,
                        Document.sha256 == document.sha256,
                        Document.id != document.id,
                    )
                    .first()
                )
                duplicate_hash = other is not None
                if duplicate_hash:
                    document.duplicate_hash_in_tenant = True

            expected = ExpectedPayment(
                amount=document.expected_amount,
                currency=document.expected_currency,
                beneficiary=document.expected_beneficiary,
                account=document.expected_account,
                reference=document.expected_reference,
                date=document.expected_date,
            )
            verification = self.verification.verify(
                extraction.fields,
                expected,
                duplicate_hash=duplicate_hash,
                duplicate_reference=duplicate_ref,
                duplicate_reference_id=None,
            )

            near_dup = False
            phash_probe = self.antifraud.compute_phash(content, document.mime_type)
            if phash_probe:
                similar = (
                    self.db.query(Document.id)
                    .filter(
                        Document.tenant_id == document.tenant_id,
                        Document.perceptual_hash == phash_probe,
                        Document.id != document.id,
                    )
                    .first()
                )
                near_dup = similar is not None

            antifraud = self.antifraud.analyze(
                content=content,
                mime_type=document.mime_type,
                sha256=document.sha256,
                fields=extraction.fields,
                verification_checks=verification.checks,
                duplicate_hash=duplicate_hash,
                near_duplicate_phash=near_dup,
                near_duplicate_id=None,
                duplicate_reference=duplicate_ref,
            )
            document.perceptual_hash = antifraud.perceptual_hash or document.perceptual_hash

            needs_review = (
                antifraud.fraud_risk_score >= 0.45
                or verification.documentary_status
                == FinancialVerificationStatus.INCONCLUSIVE.value
                or extraction.quality_score < 0.35
            )
            final_status = (
                DocumentStatus.MANUAL_REVIEW.value
                if needs_review
                else DocumentStatus.COMPLETED.value
            )

            _abort_if_lost()

            analysis = existing or Analysis(
                tenant_id=document.tenant_id,
                document_id=document.id,
                application_id=document.application_id,
            )
            analysis.document_quality_score = extraction.quality_score
            analysis.fraud_risk_score = antifraud.fraud_risk_score
            analysis.financial_verification_status = (
                verification.financial_verification_status
            )
            analysis.processing_status = final_status
            analysis.raw_text = extraction.raw_text[:50000] if extraction.raw_text else None
            analysis.summary = (
                f"documentary={verification.documentary_status}; "
                f"quality={extraction.quality_score}; "
                f"fraud_risk={antifraud.fraud_risk_score}; "
                f"financial=PENDING"
            )
            analysis.engine_version = ENGINE_VERSION

            if existing:
                self.db.query(ExtractedField).filter(
                    ExtractedField.analysis_id == analysis.id
                ).delete()
                self.db.query(VerificationCheck).filter(
                    VerificationCheck.analysis_id == analysis.id
                ).delete()
                self.db.query(FraudAlert).filter(
                    FraudAlert.analysis_id == analysis.id
                ).delete()
            else:
                self.db.add(analysis)
                self.db.flush()

            for f in extraction.fields:
                self.db.add(
                    ExtractedField(
                        analysis_id=analysis.id,
                        tenant_id=document.tenant_id,
                        field_name=f.field_name,
                        field_value=f.field_value,
                        confidence=f.confidence,
                        page_number=f.page_number,
                        evidence_text=f.evidence_text,
                        source=f.source,
                    )
                )
            for c in verification.checks:
                self.db.add(
                    VerificationCheck(
                        analysis_id=analysis.id,
                        tenant_id=document.tenant_id,
                        check_name=c.check_name,
                        result=c.result,
                        expected_value=c.expected_value,
                        actual_value=c.actual_value,
                        message=c.message,
                        score=c.score,
                    )
                )
            for a in antifraud.alerts:
                self.db.add(
                    FraudAlert(
                        analysis_id=analysis.id,
                        tenant_id=document.tenant_id,
                        alert_code=a.alert_code,
                        severity=a.severity,
                        message=a.message,
                        evidence=a.evidence,
                        score_contribution=a.score_contribution,
                    )
                )

            payment = (
                self.db.query(Payment)
                .filter(Payment.document_id == document.id)
                .first()
            )
            if payment is None:
                amount_val = None
                amount_field = next(
                    (f for f in extraction.fields if f.field_name == "amount"), None
                )
                if amount_field and amount_field.field_value:
                    try:
                        amount_val = float(amount_field.field_value)
                    except ValueError:
                        amount_val = None
                currency = next(
                    (f.field_value for f in extraction.fields if f.field_name == "currency"),
                    document.expected_currency,
                )
                self.db.add(
                    Payment(
                        tenant_id=document.tenant_id,
                        application_id=document.application_id,
                        document_id=document.id,
                        external_reference=document.external_reference,
                        amount=amount_val,
                        currency=currency,
                        beneficiary_name=next(
                            (
                                f.field_value
                                for f in extraction.fields
                                if f.field_name == "beneficiary_name"
                            ),
                            document.expected_beneficiary,
                        ),
                        beneficiary_account=next(
                            (
                                f.field_value
                                for f in extraction.fields
                                if f.field_name == "destination_account"
                            ),
                            document.expected_account,
                        ),
                        transaction_reference=ref_field.field_value if ref_field else None,
                        status="PENDING",
                        notes="Financial confirmation requires authorized financial source",
                    )
                )

            document.status = final_status
            document.processed_at = datetime.now(UTC).replace(tzinfo=None)
            document.error_message = (
                None
                if final_status != DocumentStatus.FAILED.value
                else document.error_message
            )

            # CAS finalize — must succeed in this same transaction
            if not cas_mark_succeeded(self.db, ownership):
                self.db.rollback()
                raise OwnershipLostError(
                    f"CAS finalize failed — lost ownership job={job.id}"
                )

            try:
                self.db.commit()
            except IntegrityError:
                self.db.rollback()
                # Re-apply under ownership: reuse winning analysis, CAS again
                existing_analysis = (
                    self.db.query(Analysis)
                    .filter(Analysis.document_id == document.id)
                    .first()
                )
                reloaded_doc = self.db.get(Document, document.id)
                if existing_analysis is None or reloaded_doc is None:
                    raise
                if not verify_ownership_row(self.db, ownership):
                    raise OwnershipLostError(
                        f"Lost ownership after IntegrityError job={job.id}"
                    ) from None
                if reloaded_doc.status not in terminal_doc:
                    reloaded_doc.status = final_status
                    reloaded_doc.processed_at = datetime.now(UTC).replace(tzinfo=None)
                if not cas_mark_succeeded(self.db, ownership):
                    self.db.rollback()
                    raise OwnershipLostError(
                        f"CAS finalize failed after IntegrityError job={job.id}"
                    ) from None
                self.db.commit()
                self.db.refresh(existing_analysis)
                logger.info(
                    "Reused concurrent analysis for document %s (IntegrityError)",
                    document.id,
                )
                return existing_analysis

            self.db.expire_all()
            self.db.refresh(analysis)
            logger.info(
                "Processed document %s → %s (quality=%.2f risk=%.2f)",
                document.id,
                final_status,
                extraction.quality_score,
                antifraud.fraud_risk_score,
            )
            return analysis

        except OwnershipLostError:
            self.db.rollback()
            raise
        except Exception as exc:
            logger.exception("Processing failed for document %s", document.id)
            self.db.rollback()
            reloaded_doc = self.db.get(Document, job.document_id)
            reloaded_job = self.db.get(ProcessingJob, job.id)
            if reloaded_doc is None or reloaded_job is None:
                raise
            dead = reloaded_job.attempt >= reloaded_job.max_attempts
            if not cas_mark_failure(
                self.db,
                ownership,
                dead=dead,
                last_error=str(exc),
            ):
                # Not the owner anymore — do not touch the other worker's lock
                self.db.rollback()
                raise OwnershipLostError(
                    f"Lost ownership while recording failure job={job.id}"
                ) from exc
            if dead:
                reloaded_doc.status = DocumentStatus.FAILED.value
                reloaded_doc.error_message = str(exc)[:2000]
            else:
                reloaded_doc.status = DocumentStatus.QUEUED.value
            self.db.commit()
            raise

    @staticmethod
    def _require_ownership(job: ProcessingJob, ownership: JobOwnership) -> None:
        if ownership.job_id != job.id:
            raise OwnershipLostError("ownership.job_id mismatch")
        if job.status == JobStatus.SUCCEEDED.value:
            return
        if job.status != JobStatus.RUNNING.value:
            raise OwnershipLostError(
                f"process requires claimed RUNNING job (got {job.status})"
            )
        if job.locked_by != ownership.worker_id:
            raise OwnershipLostError("locked_by mismatch — claim required")
        if not job.lease_token or job.lease_token != ownership.lease_token:
            raise OwnershipLostError("lease_token mismatch — claim required")
