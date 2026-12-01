"""Document upload and response schemas."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class DocumentUploadMeta(BaseModel):
    """Optional expected payment data submitted with a document."""

    external_reference: str | None = Field(None, max_length=255)
    idempotency_key: str | None = Field(None, max_length=128)
    expected_amount: str | None = Field(None, max_length=64)
    expected_currency: str | None = Field(None, max_length=8)
    expected_beneficiary: str | None = Field(None, max_length=255)
    expected_account: str | None = Field(None, max_length=64)
    expected_reference: str | None = Field(None, max_length=255)
    expected_date: str | None = Field(None, max_length=32)


class DocumentAcceptedResponse(BaseModel):
    id: str
    status: str
    sha256: str
    message: str = "Document accepted for processing"
    analysis_id: str | None = None


class DocumentListItem(BaseModel):
    id: str
    application_id: str
    original_filename: str
    mime_type: str
    size_bytes: int
    sha256: str
    status: str
    external_reference: str | None
    expected_reference: str | None
    created_at: datetime
    processed_at: datetime | None

    model_config = {"from_attributes": True}


class DocumentDetailResponse(BaseModel):
    id: str
    tenant_id: str
    application_id: str
    original_filename: str
    mime_type: str
    extension: str
    size_bytes: int
    page_count: int | None
    sha256: str
    status: str
    error_message: str | None
    external_reference: str | None
    expected_amount: str | None
    expected_currency: str | None
    expected_beneficiary: str | None
    expected_account: str | None
    expected_reference: str | None
    expected_date: str | None
    created_at: datetime
    updated_at: datetime
    processed_at: datetime | None
    latest_analysis_id: str | None = None

    model_config = {"from_attributes": True}


class ExtractedFieldResponse(BaseModel):
    field_name: str
    field_value: str | None
    confidence: float | None
    page_number: int | None
    evidence_text: str | None
    source: str

    model_config = {"from_attributes": True}


class VerificationCheckResponse(BaseModel):
    check_name: str
    result: str
    expected_value: str | None
    actual_value: str | None
    message: str | None
    score: float | None

    model_config = {"from_attributes": True}


class FraudAlertResponse(BaseModel):
    alert_code: str
    severity: str
    message: str
    evidence: str | None
    score_contribution: float

    model_config = {"from_attributes": True}


class AnalysisResponse(BaseModel):
    id: str
    document_id: str
    application_id: str
    document_quality_score: float | None
    fraud_risk_score: float | None
    financial_verification_status: str
    processing_status: str
    summary: str | None
    engine_version: str
    created_at: datetime
    updated_at: datetime
    extracted_fields: list[ExtractedFieldResponse] = []
    verification_checks: list[VerificationCheckResponse] = []
    fraud_alerts: list[FraudAlertResponse] = []

    model_config = {"from_attributes": True}


class DocumentListResponse(BaseModel):
    items: list[DocumentListItem]
    total: int
    page: int
    page_size: int


class SettingsResponse(BaseModel):
    app_name: str
    max_upload_bytes: int
    max_pdf_pages: int
    allowed_extensions: list[str]
    ocr_engine: str
    rate_limit_per_minute: int
    extras: dict[str, Any] = {}
