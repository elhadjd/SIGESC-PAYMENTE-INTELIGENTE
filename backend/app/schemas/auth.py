"""Authentication schemas."""

from pydantic import BaseModel, EmailStr, Field


class BootstrapAdminRequest(BaseModel):
    bootstrap_token: str = Field(..., min_length=8)
    tenant_name: str = Field(..., min_length=2, max_length=255)
    tenant_slug: str = Field(..., min_length=2, max_length=100, pattern=r"^[a-z0-9-]+$")
    email: EmailStr
    full_name: str = Field(..., min_length=2, max_length=255)
    password: str = Field(..., min_length=10, max_length=128)


class AdminLoginRequest(BaseModel):
    email: EmailStr
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class AdminUserResponse(BaseModel):
    id: str
    email: str
    full_name: str
    tenant_id: str
    is_superadmin: bool
    is_active: bool
