"""Application and credential schemas."""

from datetime import datetime

from pydantic import BaseModel, Field


class ApplicationCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=255)
    slug: str = Field(..., min_length=2, max_length=100, pattern=r"^[a-z0-9-]+$")
    description: str | None = None
    webhook_url: str | None = None


class ApplicationUpdate(BaseModel):
    name: str | None = Field(None, min_length=2, max_length=255)
    description: str | None = None
    webhook_url: str | None = None
    status: str | None = None


class ApplicationResponse(BaseModel):
    id: str
    tenant_id: str
    name: str
    slug: str
    description: str | None
    status: str
    webhook_url: str | None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class CredentialCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=255)


class CredentialCreatedResponse(BaseModel):
    """Returned only once when a credential is created or rotated."""

    id: str
    name: str
    key_prefix: str
    api_key: str  # full key — shown once only
    status: str
    message: str = "Store this API key securely. It will not be shown again."


class CredentialResponse(BaseModel):
    id: str
    name: str
    key_prefix: str
    status: str
    last_used_at: datetime | None
    created_at: datetime
    revoked_at: datetime | None

    model_config = {"from_attributes": True}
