"""Admin settings / platform info."""

from fastapi import APIRouter, Depends

from app.config import get_settings
from app.schemas.document import SettingsResponse
from app.security.deps import AdminContext, get_admin_context

router = APIRouter(prefix="/settings", tags=["settings"])


@router.get("", response_model=SettingsResponse)
def get_platform_settings(
    ctx: AdminContext = Depends(get_admin_context),
) -> SettingsResponse:
    settings = get_settings()
    return SettingsResponse(
        app_name=settings.app_name,
        max_upload_bytes=settings.max_upload_bytes,
        max_pdf_pages=settings.max_pdf_pages,
        allowed_extensions=sorted(settings.allowed_extensions),
        ocr_engine=settings.ocr_engine,
        rate_limit_per_minute=settings.rate_limit_per_minute,
        extras={
            "tenant_id": ctx.tenant_id,
            "financial_confirmation": "Requires authorized financial source — never set by OCR/AI",
        },
    )
