"""Analysis result endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session, joinedload

from app.api.v1.documents import _resolve_reader
from app.database import get_db
from app.models.analysis import Analysis
from app.schemas.document import AnalysisResponse

router = APIRouter(prefix="/analyses", tags=["analyses"])


@router.get("/{analysis_id}", response_model=AnalysisResponse)
def get_analysis(
    analysis_id: str,
    request: Request,
    db: Session = Depends(get_db),
) -> AnalysisResponse:
    tenant_id, application_id_scope = _resolve_reader(request, db)
    analysis = (
        db.query(Analysis)
        .options(
            joinedload(Analysis.extracted_fields),
            joinedload(Analysis.verification_checks),
            joinedload(Analysis.fraud_alerts),
        )
        .filter(Analysis.id == analysis_id, Analysis.tenant_id == tenant_id)
        .first()
    )
    if not analysis:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Analysis not found")
    if application_id_scope and analysis.application_id != application_id_scope:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Analysis not found")
    return AnalysisResponse.model_validate(analysis)
