"""Document repository with tenant and application isolation."""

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

    def hash_seen_elsewhere_in_tenant(
        self,
        *,
        tenant_id: str,
        sha256: str,
        exclude_application_id: str,
        exclude_document_id: str | None = None,
    ) -> bool:
        """
        Antifraud signal: identical content already registered under another app
        in this tenant. Does not return identifiers.
        """
        q = self.db.query(Document.id).filter(
            Document.tenant_id == tenant_id,
            Document.sha256 == sha256,
            Document.application_id != exclude_application_id,
        )
        if exclude_document_id:
            q = q.filter(Document.id != exclude_document_id)
        return q.first() is not None

    def hash_seen_in_tenant(
        self,
        *,
        tenant_id: str,
        sha256: str,
        exclude_document_id: str,
    ) -> bool:
        """True if any other document in the tenant shares this SHA-256."""
        return (
            self.db.query(Document.id)
            .filter(
                Document.tenant_id == tenant_id,
                Document.sha256 == sha256,
                Document.id != exclude_document_id,
            )
            .first()
            is not None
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
