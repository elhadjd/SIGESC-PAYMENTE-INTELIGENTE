"""Document upload and retrieval endpoints."""

from __future__ import annotations

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from starlette.requests import ClientDisconnect

from app.database import get_db
from app.models.analysis import Analysis
from app.models.document import Document
from app.repositories.document_repo import DocumentRepository
from app.schemas.document import (
    DocumentAcceptedResponse,
    DocumentDetailResponse,
    DocumentListItem,
    DocumentListResponse,
)
from app.security.deps import AdminContext, AppContext, get_admin_context, get_app_context
from app.services.document_service import (
    DocumentService,
    FileValidationError,
    IdempotencyConflictError,
)
from app.services.storage import StorageService
from app.services.upload_stream import stream_upload_to_staging

router = APIRouter(prefix="/documents", tags=["documents"])


@router.post("", response_model=DocumentAcceptedResponse, status_code=202)
async def upload_document(
    request: Request,
    file: UploadFile = File(...),
    external_reference: str | None = Form(None),
    idempotency_key: str | None = Form(None),
    expected_amount: str | None = Form(None),
    expected_currency: str | None = Form(None),
    expected_beneficiary: str | None = Form(None),
    expected_account: str | None = Form(None),
    expected_reference: str | None = Form(None),
    expected_date: str | None = Form(None),
    ctx: AppContext = Depends(get_app_context),
    db: Session = Depends(get_db),
) -> DocumentAcceptedResponse:
    """Accept a payment proof for async processing. Returns HTTP 202.

    Sprint A2.1: streams the body in chunks into a staging file with a hard
    size cap — never ``await file.read()`` of the whole payload.
    """
    storage = StorageService()
    streamed = None
    try:
        streamed = await stream_upload_to_staging(
            file,
            storage,
            content_length=request.headers.get("content-length"),
        )
        service = DocumentService(db, storage=storage)
        document, created = await service.accept_upload(
            tenant_id=ctx.tenant_id,
            application_id=ctx.application.id,
            filename=streamed.filename,
            streamed=streamed,
            external_reference=external_reference,
            idempotency_key=idempotency_key or request.headers.get("Idempotency-Key"),
            expected_amount=expected_amount,
            expected_currency=expected_currency,
            expected_beneficiary=expected_beneficiary,
            expected_account=expected_account,
            expected_reference=expected_reference,
            expected_date=expected_date,
            actor_type="application",
            actor_id=ctx.application.id,
            ip_address=request.client.host if request.client else None,
        )
    except ClientDisconnect:
        if streamed is not None:
            streamed.cleanup()
        raise
    except FileValidationError as exc:
        if streamed is not None:
            streamed.cleanup()
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except IdempotencyConflictError as exc:
        if streamed is not None:
            streamed.cleanup()
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except Exception:
        if streamed is not None:
            streamed.cleanup()
        raise

    return DocumentAcceptedResponse(
        id=document.id,
        status=document.status,
        sha256=document.sha256,
        message=(
            "Document accepted for processing"
            if created
            else "Idempotent replay — existing document returned"
        ),
    )


@router.get("", response_model=DocumentListResponse)
def list_documents(
    status_filter: str | None = Query(None, alias="status"),
    reference: str | None = Query(None),
    application_id: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    ctx: AdminContext = Depends(get_admin_context),
    db: Session = Depends(get_db),
) -> DocumentListResponse:
    repo = DocumentRepository(db)
    items, total = repo.list(
        ctx.tenant_id,
        status=status_filter,
        reference=reference,
        application_id=application_id,
        page=page,
        page_size=page_size,
    )
    return DocumentListResponse(
        items=[DocumentListItem.model_validate(i) for i in items],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/manual-review/queue", response_model=DocumentListResponse)
def manual_review_queue(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    ctx: AdminContext = Depends(get_admin_context),
    db: Session = Depends(get_db),
) -> DocumentListResponse:
    repo = DocumentRepository(db)
    items, total = repo.list(
        ctx.tenant_id, status="MANUAL_REVIEW", page=page, page_size=page_size
    )
    return DocumentListResponse(
        items=[DocumentListItem.model_validate(i) for i in items],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/{document_id}", response_model=DocumentDetailResponse)
def get_document(
    document_id: str,
    request: Request,
    db: Session = Depends(get_db),
    x_api_key: str | None = None,
) -> DocumentDetailResponse:
    """Retrieve document metadata. Admin JWT or application API key."""
    tenant_id, application_id_scope = _resolve_reader(request, db)

    doc = (
        db.query(Document)
        .filter(Document.id == document_id, Document.tenant_id == tenant_id)
        .first()
    )
    if not doc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Document not found")
    if application_id_scope and doc.application_id != application_id_scope:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Document not found")

    analysis = (
        db.query(Analysis)
        .filter(Analysis.document_id == doc.id)
        .order_by(Analysis.created_at.desc())
        .first()
    )
    data = DocumentDetailResponse.model_validate(doc)
    data.latest_analysis_id = analysis.id if analysis else None
    return data


def _resolve_reader(request: Request, db: Session) -> tuple[str, str | None]:
    """Return (tenant_id, optional application_id scope)."""
    auth = request.headers.get("Authorization")
    api_key = request.headers.get("X-API-Key")
    if api_key or (auth and auth.lower().startswith("bearer ") and auth.count(".") != 2):
        app_ctx = get_app_context(request, api_key, auth, db)
        return app_ctx.tenant_id, app_ctx.application.id
    credentials = None
    if auth and auth.lower().startswith("bearer "):
        from fastapi.security import HTTPAuthorizationCredentials

        credentials = HTTPAuthorizationCredentials(
            scheme="Bearer", credentials=auth.split(" ", 1)[1]
        )
    admin_ctx = get_admin_context(credentials, db)
    return admin_ctx.tenant_id, None


@router.get("/{document_id}/file")
def download_document_file(
    document_id: str,
    request: Request,
    db: Session = Depends(get_db),
) -> FileResponse:
    """Secure, authorized document download — never publicly accessible."""
    tenant_id, application_id_scope = _resolve_reader(request, db)
    doc = (
        db.query(Document)
        .filter(Document.id == document_id, Document.tenant_id == tenant_id)
        .first()
    )
    if not doc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Document not found")
    if application_id_scope and doc.application_id != application_id_scope:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Document not found")

    storage = StorageService()
    try:
        storage.read(doc.stored_path)
    except FileNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="File missing") from exc
    except PermissionError as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Access denied") from exc

    return FileResponse(
        path=doc.stored_path,
        media_type=doc.mime_type,
        filename=doc.original_filename,
        content_disposition_type="inline",
    )
