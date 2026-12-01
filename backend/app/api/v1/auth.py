"""Admin authentication and bootstrap registration."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.security import create_access_token, hash_password, verify_password
from app.database import get_db
from app.models.tenant import AdminUser, Tenant
from app.schemas.auth import (
    AdminLoginRequest,
    AdminUserResponse,
    BootstrapAdminRequest,
    TokenResponse,
)
from app.security.deps import AdminContext, get_admin_context
from app.services.audit import write_audit

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/bootstrap", response_model=AdminUserResponse, status_code=201)
def bootstrap_admin(
    body: BootstrapAdminRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> AdminUser:
    """Create the first tenant + admin. Protected by BOOTSTRAP_ADMIN_TOKEN."""
    settings = get_settings()
    if not settings.bootstrap_admin_token:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail="Bootstrap is disabled (BOOTSTRAP_ADMIN_TOKEN not set)",
        )
    if body.bootstrap_token != settings.bootstrap_admin_token:
        write_audit(
            db,
            action="admin.bootstrap",
            actor_type="anonymous",
            outcome="failure",
            ip_address=request.client.host if request.client else None,
            details={"reason": "invalid_token"},
        )
        db.commit()
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Invalid bootstrap token")

    if db.query(AdminUser).count() > 0:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail="Admin already exists — bootstrap is one-time only",
        )

    if db.query(Tenant).filter(Tenant.slug == body.tenant_slug).first():
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Tenant slug already exists")

    tenant = Tenant(name=body.tenant_name, slug=body.tenant_slug, is_active=True)
    db.add(tenant)
    db.flush()

    user = AdminUser(
        tenant_id=tenant.id,
        email=body.email.lower(),
        full_name=body.full_name,
        password_hash=hash_password(body.password),
        is_active=True,
        is_superadmin=True,
    )
    db.add(user)
    write_audit(
        db,
        action="admin.bootstrap",
        actor_type="admin",
        actor_id=None,
        tenant_id=tenant.id,
        resource_type="admin_user",
        ip_address=request.client.host if request.client else None,
        details={"email": body.email.lower()},
    )
    db.commit()
    db.refresh(user)
    return user


@router.post("/login", response_model=TokenResponse)
def login(
    body: AdminLoginRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> TokenResponse:
    user = (
        db.query(AdminUser)
        .filter(AdminUser.email == body.email.lower(), AdminUser.is_active.is_(True))
        .first()
    )
    if user is None or not verify_password(body.password, user.password_hash):
        write_audit(
            db,
            action="admin.login",
            actor_type="anonymous",
            outcome="failure",
            ip_address=request.client.host if request.client else None,
            details={"email": body.email.lower()},
        )
        db.commit()
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")

    settings = get_settings()
    token = create_access_token(
        user.id,
        claims={"tenant_id": user.tenant_id, "email": user.email},
    )
    user.last_login_at = datetime.now(UTC).isoformat()
    write_audit(
        db,
        action="admin.login",
        actor_type="admin",
        actor_id=user.id,
        tenant_id=user.tenant_id,
        ip_address=request.client.host if request.client else None,
    )
    db.commit()
    return TokenResponse(
        access_token=token,
        expires_in=settings.access_token_expire_minutes * 60,
    )


@router.get("/me", response_model=AdminUserResponse)
def me(ctx: AdminContext = Depends(get_admin_context)) -> AdminUser:
    return ctx.user
