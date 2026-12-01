"""Consumer application and API credential management (admin)."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.core.security import generate_api_key, mask_secret
from app.database import get_db
from app.models.application import ApiCredential, Application
from app.models.enums import ApplicationStatus, CredentialStatus
from app.schemas.application import (
    ApplicationCreate,
    ApplicationResponse,
    ApplicationUpdate,
    CredentialCreate,
    CredentialCreatedResponse,
    CredentialResponse,
)
from app.security.deps import AdminContext, get_admin_context
from app.services.audit import write_audit

router = APIRouter(prefix="/applications", tags=["applications"])


@router.get("", response_model=list[ApplicationResponse])
def list_applications(
    ctx: AdminContext = Depends(get_admin_context),
    db: Session = Depends(get_db),
) -> list[Application]:
    return (
        db.query(Application)
        .filter(Application.tenant_id == ctx.tenant_id)
        .order_by(Application.created_at.desc())
        .all()
    )


@router.post("", response_model=ApplicationResponse, status_code=201)
def create_application(
    body: ApplicationCreate,
    request: Request,
    ctx: AdminContext = Depends(get_admin_context),
    db: Session = Depends(get_db),
) -> Application:
    exists = (
        db.query(Application)
        .filter(Application.tenant_id == ctx.tenant_id, Application.slug == body.slug)
        .first()
    )
    if exists:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Application slug already exists")

    app = Application(
        tenant_id=ctx.tenant_id,
        name=body.name,
        slug=body.slug,
        description=body.description,
        webhook_url=body.webhook_url,
        status=ApplicationStatus.ACTIVE.value,
    )
    db.add(app)
    write_audit(
        db,
        action="application.create",
        actor_type="admin",
        actor_id=ctx.user.id,
        tenant_id=ctx.tenant_id,
        resource_type="application",
        ip_address=request.client.host if request.client else None,
        details={"slug": body.slug},
    )
    db.commit()
    db.refresh(app)
    return app


@router.get("/{application_id}", response_model=ApplicationResponse)
def get_application(
    application_id: str,
    ctx: AdminContext = Depends(get_admin_context),
    db: Session = Depends(get_db),
) -> Application:
    app = (
        db.query(Application)
        .filter(Application.id == application_id, Application.tenant_id == ctx.tenant_id)
        .first()
    )
    if not app:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Application not found")
    return app


@router.patch("/{application_id}", response_model=ApplicationResponse)
def update_application(
    application_id: str,
    body: ApplicationUpdate,
    ctx: AdminContext = Depends(get_admin_context),
    db: Session = Depends(get_db),
) -> Application:
    app = (
        db.query(Application)
        .filter(Application.id == application_id, Application.tenant_id == ctx.tenant_id)
        .first()
    )
    if not app:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Application not found")
    data = body.model_dump(exclude_unset=True)
    for key, value in data.items():
        setattr(app, key, value)
    db.commit()
    db.refresh(app)
    return app


@router.get("/{application_id}/credentials", response_model=list[CredentialResponse])
def list_credentials(
    application_id: str,
    ctx: AdminContext = Depends(get_admin_context),
    db: Session = Depends(get_db),
) -> list[ApiCredential]:
    app = (
        db.query(Application)
        .filter(Application.id == application_id, Application.tenant_id == ctx.tenant_id)
        .first()
    )
    if not app:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Application not found")
    return (
        db.query(ApiCredential)
        .filter(ApiCredential.application_id == application_id)
        .order_by(ApiCredential.created_at.desc())
        .all()
    )


@router.post(
    "/{application_id}/credentials",
    response_model=CredentialCreatedResponse,
    status_code=201,
)
def create_credential(
    application_id: str,
    body: CredentialCreate,
    request: Request,
    ctx: AdminContext = Depends(get_admin_context),
    db: Session = Depends(get_db),
) -> CredentialCreatedResponse:
    app = (
        db.query(Application)
        .filter(Application.id == application_id, Application.tenant_id == ctx.tenant_id)
        .first()
    )
    if not app:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Application not found")

    full_key, prefix, key_hash = generate_api_key()
    cred = ApiCredential(
        application_id=app.id,
        tenant_id=ctx.tenant_id,
        name=body.name,
        key_prefix=prefix,
        key_hash=key_hash,
        status=CredentialStatus.ACTIVE.value,
    )
    db.add(cred)
    write_audit(
        db,
        action="credential.create",
        actor_type="admin",
        actor_id=ctx.user.id,
        tenant_id=ctx.tenant_id,
        resource_type="api_credential",
        ip_address=request.client.host if request.client else None,
        details={"prefix": prefix, "name": body.name},
    )
    db.commit()
    db.refresh(cred)
    return CredentialCreatedResponse(
        id=cred.id,
        name=cred.name,
        key_prefix=cred.key_prefix,
        api_key=full_key,
        status=cred.status,
    )


@router.post(
    "/{application_id}/credentials/{credential_id}/revoke",
    response_model=CredentialResponse,
)
def revoke_credential(
    application_id: str,
    credential_id: str,
    request: Request,
    ctx: AdminContext = Depends(get_admin_context),
    db: Session = Depends(get_db),
) -> ApiCredential:
    cred = (
        db.query(ApiCredential)
        .filter(
            ApiCredential.id == credential_id,
            ApiCredential.application_id == application_id,
            ApiCredential.tenant_id == ctx.tenant_id,
        )
        .first()
    )
    if not cred:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Credential not found")
    cred.status = CredentialStatus.REVOKED.value
    cred.revoked_at = datetime.now(UTC).replace(tzinfo=None)
    write_audit(
        db,
        action="credential.revoke",
        actor_type="admin",
        actor_id=ctx.user.id,
        tenant_id=ctx.tenant_id,
        resource_type="api_credential",
        resource_id=cred.id,
        ip_address=request.client.host if request.client else None,
        details={"prefix": mask_secret(cred.key_prefix)},
    )
    db.commit()
    db.refresh(cred)
    return cred


@router.post(
    "/{application_id}/credentials/{credential_id}/rotate",
    response_model=CredentialCreatedResponse,
)
def rotate_credential(
    application_id: str,
    credential_id: str,
    request: Request,
    ctx: AdminContext = Depends(get_admin_context),
    db: Session = Depends(get_db),
) -> CredentialCreatedResponse:
    old = (
        db.query(ApiCredential)
        .filter(
            ApiCredential.id == credential_id,
            ApiCredential.application_id == application_id,
            ApiCredential.tenant_id == ctx.tenant_id,
        )
        .first()
    )
    if not old:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Credential not found")

    old.status = CredentialStatus.ROTATED.value
    old.revoked_at = datetime.now(UTC).replace(tzinfo=None)

    full_key, prefix, key_hash = generate_api_key()
    new_cred = ApiCredential(
        application_id=application_id,
        tenant_id=ctx.tenant_id,
        name=f"{old.name} (rotated)",
        key_prefix=prefix,
        key_hash=key_hash,
        status=CredentialStatus.ACTIVE.value,
        rotated_from_id=old.id,
    )
    db.add(new_cred)
    write_audit(
        db,
        action="credential.rotate",
        actor_type="admin",
        actor_id=ctx.user.id,
        tenant_id=ctx.tenant_id,
        resource_type="api_credential",
        resource_id=new_cred.id,
        ip_address=request.client.host if request.client else None,
        details={"old_prefix": old.key_prefix, "new_prefix": prefix},
    )
    db.commit()
    db.refresh(new_cred)
    return CredentialCreatedResponse(
        id=new_cred.id,
        name=new_cred.name,
        key_prefix=new_cred.key_prefix,
        api_key=full_key,
        status=new_cred.status,
    )
