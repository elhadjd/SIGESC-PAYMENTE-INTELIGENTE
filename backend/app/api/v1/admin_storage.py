"""Admin-only storage reconciliation endpoints (Sprint A2.2)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.security.deps import AdminContext, get_admin_context
from app.services.storage_reconciler import StorageReconciler

router = APIRouter(prefix="/admin/storage", tags=["admin-storage"])


class ReconcileResponse(BaseModel):
    dry_run: bool
    grace_seconds: int
    started_at: str
    finished_at: str | None
    stats: dict
    findings: list[dict] = Field(default_factory=list)


@router.post("/reconcile", response_model=ReconcileResponse)
def reconcile_storage(
    dry_run: bool = Query(
        True,
        description="Default true — identify only; set false to apply authorized deletes",
    ),
    ctx: AdminContext = Depends(get_admin_context),
    db: Session = Depends(get_db),
) -> ReconcileResponse:
    """
    Run storage ↔ MySQL reconciliation for the authenticated admin's tenant.

    Requires admin JWT. Never walks other tenants. Does not expose absolute paths.
    """
    report = StorageReconciler(db).run(dry_run=dry_run, tenant_id=ctx.tenant_id)
    return ReconcileResponse(**report.to_public_dict())
