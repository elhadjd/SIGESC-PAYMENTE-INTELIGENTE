"""Sprint A1: replace tenant SHA uniqueness with app-scoped idempotency

Revision ID: 002
Revises: 001
Create Date: 2026-03-20

Changes:
- DROP UniqueConstraint uq_document_tenant_sha256
  (same SHA may exist for different applications as independent documents)
- ADD UniqueConstraint uq_document_tenant_app_idempotency
  on (tenant_id, application_id, idempotency_key)
- ADD supporting indexes for antifraud SHA lookups

MySQL allows multiple NULL idempotency_key values under a UNIQUE index,
so uploads without a key remain independent rows.

Downgrade limitation:
- Re-adding uq_document_tenant_sha256 will FAIL if the same SHA exists
  for more than one document in a tenant (expected after this upgrade).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "002"
down_revision: str | None = "001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _diagnose_idempotency_collisions(conn) -> None:
    """Abort if existing rows would violate the new UNIQUE constraint."""
    rows = conn.execute(
        sa.text(
            """
            SELECT tenant_id, application_id, idempotency_key, COUNT(*) AS cnt
            FROM documents
            WHERE idempotency_key IS NOT NULL
            GROUP BY tenant_id, application_id, idempotency_key
            HAVING COUNT(*) > 1
            """
        )
    ).fetchall()
    if rows:
        details = ", ".join(
            f"(tenant={r.tenant_id}, app={r.application_id}, key={r.idempotency_key!r}, count={r.cnt})"
            for r in rows[:20]
        )
        raise RuntimeError(
            "Cannot apply Sprint A1 migration: duplicate "
            "(tenant_id, application_id, idempotency_key) rows exist. "
            "Resolve manually before upgrading. Conflicts: " + details
        )


def upgrade() -> None:
    conn = op.get_bind()
    _diagnose_idempotency_collisions(conn)

    # Drop legacy tenant-wide SHA uniqueness
    op.drop_constraint("uq_document_tenant_sha256", "documents", type_="unique")

    # App-scoped idempotency (NULL keys allowed multiple times in MySQL)
    op.create_unique_constraint(
        "uq_document_tenant_app_idempotency",
        "documents",
        ["tenant_id", "application_id", "idempotency_key"],
    )

    # Antifraud / lookup indexes (non-unique)
    op.create_index(
        "ix_documents_tenant_sha256",
        "documents",
        ["tenant_id", "sha256"],
        unique=False,
    )
    op.create_index(
        "ix_documents_tenant_app_sha256",
        "documents",
        ["tenant_id", "application_id", "sha256"],
        unique=False,
    )


def downgrade() -> None:
    """
    Attempt to restore Phase-1 constraints.

    Will abort with a clear error if any tenant has multiple documents
    sharing the same SHA-256 (common after this upgrade).
    """
    conn = op.get_bind()
    collisions = conn.execute(
        sa.text(
            """
            SELECT tenant_id, sha256, COUNT(*) AS cnt
            FROM documents
            GROUP BY tenant_id, sha256
            HAVING COUNT(*) > 1
            """
        )
    ).fetchall()
    if collisions:
        details = ", ".join(
            f"(tenant={r.tenant_id}, sha256={r.sha256[:12]}…, count={r.cnt})"
            for r in collisions[:20]
        )
        raise RuntimeError(
            "Cannot downgrade Sprint A1: duplicate (tenant_id, sha256) rows exist. "
            "Remove or merge them before downgrading. Conflicts: " + details
        )

    op.drop_index("ix_documents_tenant_app_sha256", table_name="documents")
    op.drop_index("ix_documents_tenant_sha256", table_name="documents")
    op.drop_constraint("uq_document_tenant_app_idempotency", "documents", type_="unique")
    op.create_unique_constraint(
        "uq_document_tenant_sha256",
        "documents",
        ["tenant_id", "sha256"],
    )
