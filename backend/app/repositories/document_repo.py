"""Document repository with tenant isolation."""

from __future__ import annotations

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.document import Document


class DocumentRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def get_by_id(self, document_id: str, tenant_id: str) -> Document | None:
        return (
            self.db.query(Document)
            .filter(Document.id == document_id, Document.tenant_id == tenant_id)
            .first()
        )

    def find_by_sha256(self, tenant_id: str, sha256: str) -> Document | None:
        return (
            self.db.query(Document)
            .filter(Document.tenant_id == tenant_id, Document.sha256 == sha256)
            .first()
        )

    def find_by_idempotency(
        self, tenant_id: str, application_id: str, key: str
    ) -> Document | None:
        return (
            self.db.query(Document)
            .filter(
                Document.tenant_id == tenant_id,
                Document.application_id == application_id,
                Document.idempotency_key == key,
            )
            .first()
        )

    def list(
        self,
        tenant_id: str,
        *,
        status: str | None = None,
        reference: str | None = None,
        application_id: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[Document], int]:
        q = self.db.query(Document).filter(Document.tenant_id == tenant_id)
        if status:
            q = q.filter(Document.status == status)
        if application_id:
            q = q.filter(Document.application_id == application_id)
        if reference:
            like = f"%{reference}%"
            q = q.filter(
                (Document.external_reference.ilike(like))
                | (Document.expected_reference.ilike(like))
            )
        total = q.with_entities(func.count(Document.id)).scalar() or 0
        items = (
            q.order_by(Document.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
            .all()
        )
        return items, int(total)

    def add(self, document: Document) -> Document:
        self.db.add(document)
        self.db.flush()
        return document
