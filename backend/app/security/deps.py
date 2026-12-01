"""FastAPI authentication dependencies."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import Depends, Header, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session, joinedload

from app.core.security import decode_access_token, hash_api_key
from app.database import get_db
from app.models.application import ApiCredential, Application
from app.models.enums import ApplicationStatus, CredentialStatus
from app.models.tenant import AdminUser

bearer_scheme = HTTPBearer(auto_error=False)


@dataclass
class AdminContext:
    user: AdminUser
    tenant_id: str


@dataclass
class AppContext:
    application: Application
    credential: ApiCredential
    tenant_id: str


def get_admin_context(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> AdminContext:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Missing bearer token")
    try:
        payload = decode_access_token(credentials.credentials)
    except ValueError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc
    if payload.get("type") != "admin":
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Invalid token type")
    user_id = payload.get("sub")
    user = db.get(AdminUser, user_id)
    if user is None or not user.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="User not found or inactive")
    return AdminContext(user=user, tenant_id=user.tenant_id)


def get_app_context(
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> AppContext:
    """Authenticate a consuming application via X-API-Key or Bearer API key."""
    api_key = x_api_key
    if not api_key and authorization and authorization.lower().startswith("bearer "):
        api_key = authorization[7:].strip()
    if not api_key:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="API key required")

    key_hash = hash_api_key(api_key)
    credential = (
        db.query(ApiCredential)
        .options(joinedload(ApiCredential.application))
        .filter(ApiCredential.key_hash == key_hash)
        .first()
    )
    if credential is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Invalid API key")
    if credential.status != CredentialStatus.ACTIVE.value:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="API key revoked or rotated")

    application = credential.application
    if application.status != ApplicationStatus.ACTIVE.value:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Application is not active")

    credential.last_used_at = datetime.now(UTC).replace(tzinfo=None)
    db.add(credential)
    db.commit()

    # Attach for audit middleware if needed
    request.state.tenant_id = credential.tenant_id
    request.state.application_id = application.id

    return AppContext(
        application=application,
        credential=credential,
        tenant_id=credential.tenant_id,
    )


def get_admin_or_app(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
    request: Request = None,  # type: ignore[assignment]
) -> AdminContext | AppContext:
    """Accept either admin JWT or application API key."""
    if x_api_key or (authorization and not (credentials and credentials.scheme.lower() == "bearer" and _looks_like_jwt(credentials.credentials))):
        return get_app_context(request, x_api_key, authorization, db)
    return get_admin_context(credentials, db)


def _looks_like_jwt(token: str) -> bool:
    return token.count(".") == 2
