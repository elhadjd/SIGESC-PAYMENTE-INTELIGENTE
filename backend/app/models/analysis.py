"""Analysis results, extracted fields, verification checks, and fraud alerts."""

from __future__ import annotations

from sqlalchemy import Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.enums import AlertSeverity, CheckResult, FinancialVerificationStatus
from app.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin


class Analysis(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "analyses"
    __table_args__ = (
        UniqueConstraint("document_id", name="uq_analysis_document"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    document_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("documents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    application_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("applications.id", ondelete="RESTRICT"), nullable=False
    )
    document_quality_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    fraud_risk_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    financial_verification_status: Mapped[str] = mapped_column(
        String(32),
        default=FinancialVerificationStatus.PENDING.value,
        nullable=False,
        index=True,
    )
    processing_status: Mapped[str] = mapped_column(String(32), nullable=False)
    raw_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    engine_version: Mapped[str] = mapped_column(String(32), default="0.1.0", nullable=False)

    document: Mapped[Document] = relationship(back_populates="analyses")  # noqa: F821
    extracted_fields: Mapped[list[ExtractedField]] = relationship(
        back_populates="analysis", cascade="all, delete-orphan"
    )
    verification_checks: Mapped[list[VerificationCheck]] = relationship(
        back_populates="analysis", cascade="all, delete-orphan"
    )
    fraud_alerts: Mapped[list[FraudAlert]] = relationship(
        back_populates="analysis", cascade="all, delete-orphan"
    )


class ExtractedField(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "extracted_fields"

    analysis_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("analyses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    field_name: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    field_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    page_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    evidence_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    source: Mapped[str] = mapped_column(String(32), default="ocr", nullable=False)

    analysis: Mapped[Analysis] = relationship(back_populates="extracted_fields")


class VerificationCheck(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "verification_checks"

    analysis_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("analyses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    check_name: Mapped[str] = mapped_column(String(64), nullable=False)
    result: Mapped[str] = mapped_column(
        String(16), default=CheckResult.SKIP.value, nullable=False
    )
    expected_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    actual_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    score: Mapped[float | None] = mapped_column(Float, nullable=True)

    analysis: Mapped[Analysis] = relationship(back_populates="verification_checks")


class FraudAlert(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "fraud_alerts"

    analysis_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("analyses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    alert_code: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    severity: Mapped[str] = mapped_column(
        String(16), default=AlertSeverity.LOW.value, nullable=False
    )
    message: Mapped[str] = mapped_column(Text, nullable=False)
    evidence: Mapped[str | None] = mapped_column(Text, nullable=True)
    score_contribution: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)

    analysis: Mapped[Analysis] = relationship(back_populates="fraud_alerts")
