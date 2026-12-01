"""Document storage and metadata model."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.enums import DocumentStatus
from app.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin


class Document(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """
    Document registration is scoped per application.

    Constraints:
    - UNIQUE (tenant_id, application_id, idempotency_key) for request idempotency
      (MySQL allows multiple NULLs, so uploads without a key remain independent).
    - No UNIQUE on (tenant_id, sha256): the same file may be registered by
      different applications as independent documents.
    - Non-unique indexes on sha256 support antifraud lookups without sharing rows.
    - duplicate_hash_in_tenant is the antifraud reuse flag (not error_message).
    """

    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "application_id",
            "idempotency_key",
            name="uq_document_tenant_app_idempotency",
        ),
        Index("ix_documents_tenant_sha256", "tenant_id", "sha256"),
        Index(
            "ix_documents_tenant_app_sha256",
            "tenant_id",
            "application_id",
            "sha256",
        ),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    application_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("applications.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    external_reference: Mapped[str | None] = mapped_column(
        String(255), nullable=True, index=True
    )
    idempotency_key: Mapped[str | None] = mapped_column(
        String(128), nullable=True, index=True
    )
    original_filename: Mapped[str] = mapped_column(String(512), nullable=False)
    stored_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(128), nullable=False)
    extension: Mapped[str] = mapped_column(String(16), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    perceptual_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    status: Mapped[str] = mapped_column(
        String(32), default=DocumentStatus.RECEIVED.value, nullable=False, index=True
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Antifraud intake signal — independent of operational error_message (Sprint A1.1)
    duplicate_hash_in_tenant: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False, server_default="0"
    )
    expected_amount: Mapped[str | None] = mapped_column(String(64), nullable=True)
    expected_currency: Mapped[str | None] = mapped_column(String(8), nullable=True)
    expected_beneficiary: Mapped[str | None] = mapped_column(String(255), nullable=True)
    expected_account: Mapped[str | None] = mapped_column(String(64), nullable=True)
    expected_reference: Mapped[str | None] = mapped_column(String(255), nullable=True)
    expected_date: Mapped[str | None] = mapped_column(String(32), nullable=True)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    application: Mapped[Application] = relationship(back_populates="documents")  # noqa: F821
    analyses: Mapped[list[Analysis]] = relationship(  # noqa: F821
        back_populates="document", cascade="all, delete-orphan"
    )
    processing_jobs: Mapped[list[ProcessingJob]] = relationship(  # noqa: F821
        back_populates="document", cascade="all, delete-orphan"
    )
